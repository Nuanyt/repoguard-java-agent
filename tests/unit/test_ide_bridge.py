"""P1 IDE Bridge：WebSocket 握手鉴权、活动上下文、过期判定、跳转回执与安全边界。"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.ui.ide_bridge import IDEBridge, IDEConnection, PROTOCOL_VERSION

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
WS_HEADERS = {"Host": "127.0.0.1:8000", "Origin": UI_BASE}
FILE_PATH = "src/main/java/com/demo/OrderServiceImpl.java"
JAVA_WITH_TX = """package com.demo;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
@Service
public class OrderServiceImpl {
    @Transactional(rollbackFor = Exception.class)
    public void createOrder() {
        this.saveOrderItem();
    }
    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public void saveOrderItem() {
        this.update();
    }
}
"""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _new_client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ide-api-secret",
        db_path=str(tmp_path / "ide.db"),
    )
    app = create_app(settings, enable_ui=True)
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "ide-project"
    target = root / FILE_PATH
    target.parent.mkdir(parents=True)
    target.write_text(
        'package com.demo;\npublic class OrderServiceImpl {\n    public void createOrder() {}\n}\n',
        encoding="utf-8",
        newline="\n",
    )
    return root


def _hello(token: str, project: Path, *, client_type: str = "vscode", request_id: str = "h1") -> dict:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "hello",
        "request_id": request_id,
        "token": token,
        "client_type": client_type,
        "project_root": str(project),
        "capabilities": ["active_context", "scan_current_file", "scan_selection", "jump_to", "ping"],
        "extension_version": "0.1.0",
    }


def _wait_scan_terminal(client: TestClient, scan_id: str, *, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in ("completed", "degraded", "failed", "cancelled"):
            return body
        time.sleep(0.03)
    raise AssertionError(f"scan {scan_id} did not finish")


def _wait_ide_status(client: TestClient, predicate, *, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        response = client.get("/ui/api/ide/status", headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        last = response.json()
        if predicate(last):
            return last
        time.sleep(0.02)
    raise AssertionError(f"IDE status did not match: {last}")


class _FakeWebSocket:
    def __init__(
        self,
        *,
        headers: dict[str, str],
        messages: list[str] | None = None,
        client_host: str = "127.0.0.1",
    ) -> None:
        self.headers = headers
        self.client = SimpleNamespace(host=client_host)
        self._messages = list(messages or [])
        self.accepted = False
        self.closed: list[tuple[int, str | None]] = []
        self.sent: list[str] = []

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed.append((code, reason))

    async def receive_text(self) -> str:
        if self._messages:
            return self._messages.pop(0)
        raise RuntimeError("closed")

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


def test_ide_bridge_ws_handshake_rejects_bad_host_origin_and_loopback_client():
    bridge = IDEBridge(token="tok")
    cases = [
        ({"host": "evil.example"}, "127.0.0.1", "invalid host"),
        ({"host": "127.0.0.1:8000", "origin": "https://evil.example"}, "127.0.0.1", "invalid origin"),
        ({"host": "127.0.0.1:8000"}, "10.0.0.5", "loopback only"),
    ]
    for headers, client_host, reason in cases:
        fake = _FakeWebSocket(headers=headers, client_host=client_host)
        asyncio.run(bridge.handle_websocket(fake))
        assert fake.accepted is False
        assert fake.closed and fake.closed[0][0] == 1008
        assert fake.closed[0][1] == reason


def test_ide_bridge_ws_hello_and_message_validation_errors():
    bridge = IDEBridge(token="tok")
    headers = {"host": "127.0.0.1:8000"}
    hello_base = {
        "protocol_version": PROTOCOL_VERSION,
        "type": "hello",
        "request_id": "h",
        "token": "tok",
        "client_type": "vscode",
        "project_root": ".",
    }
    scenarios = [
        (["not-json"], "INVALID_MESSAGE", None),
        ([json.dumps({"type": "ping"})], "IDE_HELLO_REQUIRED", None),
        ([json.dumps({**hello_base, "token": "wrong"})], "IDE_UNAUTHORIZED", "h"),
        (
            [json.dumps({**hello_base, "protocol_version": 99})],
            "UNSUPPORTED_PROTOCOL",
            "h",
        ),
        ([json.dumps({**hello_base, "client_type": "vim"})], "INVALID_CLIENT_TYPE", "h"),
        ([json.dumps({**hello_base, "project_root": str(Path(__file__))})], "INVALID_PROJECT_ROOT", "h"),
    ]
    for messages, code, request_id in scenarios:
        fake = _FakeWebSocket(headers=headers, messages=messages)
        asyncio.run(bridge.handle_websocket(fake))
        assert fake.accepted is True
        assert fake.closed and fake.closed[0][0] == 1008
        payloads = [json.loads(item) for item in fake.sent]
        assert any(item.get("type") == "error" and item.get("code") == code for item in payloads), payloads
        if request_id is not None:
            assert any(item.get("request_id") == request_id for item in payloads)
        assert "tok" not in json.dumps(payloads)


def test_ide_bridge_ws_invalid_messages_after_handshake_and_scan_errors(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path)
    token = app.state.ide_bridge.token
    try:
        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as ws:
            ws.send_json(_hello(token, project))
            assert ws.receive_json()["type"] == "hello_ack"

            ws.send_text("{not-json")
            error = ws.receive_json()
            assert error["type"] == "error" and error["code"] == "INVALID_MESSAGE"

            ws.send_json({"type": "unknown_type", "request_id": "u1"})
            error = ws.receive_json()
            assert error["type"] == "error" and error["code"] == "UNKNOWN_MESSAGE_TYPE"
            assert error["request_id"] == "u1"

            ws.send_json({"protocol_version": 2, "type": "ping", "request_id": "p2"})
            error = ws.receive_json()
            assert error["type"] == "error" and error["code"] == "UNSUPPORTED_PROTOCOL"

            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "active_context",
                    "request_id": "ctx-out",
                    "file_path": "../outside.java",
                    "content_hash": _sha("x"),
                    "document_version": 1,
                }
            )
            error = ws.receive_json()
            assert error["type"] == "error" and error["code"] == "INVALID_IDE_FILE_PATH"

            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "scan_current_file",
                    "request_id": "s-bad",
                    "file_path": FILE_PATH,
                }
            )
            error = ws.receive_json()
            assert error["type"] == "error" and error["code"] == "INVALID_DOCUMENT_TEXT"
    finally:
        client.close()


def test_ide_bridge_end_to_end_context_stale_scan_jump_and_disconnect(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path)
    bridge = app.state.ide_bridge
    token = bridge.token
    unsaved = JAVA_WITH_TX.replace("this.update();", "this.update();\n        // unsaved marker")
    unsaved_hash = _sha(unsaved)
    original_hash = _sha(
        'package com.demo;\npublic class OrderServiceImpl {\n    public void createOrder() {}\n}\n'
    )
    try:
        disconnected = client.get("/ui/api/ide/status", headers=UI_HEADERS)
        assert disconnected.status_code == 200
        assert disconnected.json()["connected"] is False

        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as bad:
            bad.send_json(_hello("wrong-token", project, request_id="bad"))
            error = bad.receive_json()
            assert error["type"] == "error" and error["code"] == "IDE_UNAUTHORIZED"
            assert "wrong-token" not in json.dumps(error)

        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as ws:
            ws.send_json(_hello(token, project))
            ack = ws.receive_json()
            assert ack["type"] == "hello_ack"
            assert ack["source"] == "ide_vscode"
            assert token not in json.dumps(ack)
            assert "capabilities_supported" in ack

            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "active_context",
                    "request_id": "ctx1",
                    "file_path": FILE_PATH,
                    "content_hash": original_hash,
                    "document_version": 1,
                    "is_dirty": False,
                    "cursor_line": 3,
                }
            )
            status = _wait_ide_status(
                client, lambda body: body["active_context"] is not None
            )
            assert status["connected"] is True
            assert status["source"] == "ide_vscode"
            assert status["active_context"]["file_path"] == FILE_PATH
            assert status["active_context"]["content_hash"] == original_hash
            assert status["active_context"]["document_version"] == "1"
            assert status["active_context"]["selection"] == {"cursor_line": 3}
            assert token not in json.dumps(status)

            requested = client.post(
                "/ui/api/ide/scan",
                params={"target": "current_file"},
                headers=UI_HEADERS,
                json={"mode": "rules_fast", "max_findings": 5, "rules": ["TX-001"]},
            )
            assert requested.status_code == 202, requested.text
            request_message = ws.receive_json()
            assert request_message["type"] == "request_scan"
            assert request_message["target"] == "scan_current_file"
            assert request_message["options"]["max_findings"] == 5
            assert request_message["options"]["rules"] == ["TX-001"]

            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "scan_current_file",
                    "request_id": "s1",
                    "file_path": FILE_PATH,
                    "text": unsaved,
                    "document_version": 2,
                    "is_dirty": True,
                    "content_hash": unsaved_hash,
                    "mode": "rules_fast",
                    "max_findings": 5,
                    "rules": ["TX-001"],
                }
            )
            accepted = ws.receive_json()
            assert accepted["type"] == "scan_accepted"
            assert accepted["scan_id"].startswith("scan-")
            assert accepted["is_dirty"] is True
            assert accepted["content_hash"] == unsaved_hash
            assert accepted["scope"] == "file"
            assert "text" not in accepted
            assert unsaved not in json.dumps(accepted)

            scan_id = accepted["scan_id"]
            scan = _wait_scan_terminal(client, scan_id)
            assert scan["status"] in ("completed", "degraded")
            assert scan["source"] == "ide_vscode"
            assert scan["is_dirty"] is True
            assert scan["stale"] is False
            assert unsaved not in json.dumps(scan, ensure_ascii=False)

            code = client.get(
                f"/ui/api/scans/{scan_id}/code",
                params={"file_path": FILE_PATH, "start_line": 1, "end_line": 20},
                headers=UI_HEADERS,
            )
            assert code.status_code == 200, code.text
            lines = code.json()["lines"]
            assert any("unsaved marker" in line["text"] for line in lines)
            assert any(line["state"] == "confirmed" for line in lines)

            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "active_context",
                    "request_id": "ctx2",
                    "file_path": FILE_PATH,
                    "content_hash": "b" * 64,
                    "document_version": 3,
                    "is_dirty": True,
                }
            )
            stale = _wait_ide_status(client, lambda body: body["stale"] is True)
            assert stale["stale_reason"] == "content_hash_changed"
            assert stale["last_scan"]["stale"] is True
            stale_scan = client.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS).json()
            assert stale_scan["stale"] is True
            assert stale_scan["stale_reason"] == "content_hash_changed"

            # 同一内容 hash 但文档版本变化：判定 document_version_changed
            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "active_context",
                    "request_id": "ctx3",
                    "file_path": FILE_PATH,
                    "content_hash": unsaved_hash,
                    "document_version": 99,
                    "is_dirty": False,
                }
            )
            version_stale = _wait_ide_status(
                client, lambda body: body["stale_reason"] == "document_version_changed"
            )
            assert version_stale["stale"] is True

            # 显式选区扫描：只检查选区行
            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "scan_selection",
                    "request_id": "s-sel",
                    "file_path": FILE_PATH,
                    "text": unsaved,
                    "document_version": 4,
                    "is_dirty": True,
                    "selection": [1, 7],
                    "rules": ["TX-001"],
                }
            )
            selection_accept = ws.receive_json()
            assert selection_accept["type"] == "scan_accepted"
            assert selection_accept["scope"] == "selection"
            assert selection_accept["target_scope"] == "selection"
            selection_scan = _wait_scan_terminal(client, selection_accept["scan_id"])
            assert selection_scan["stats"]["target_lines"] == 7
            assert selection_scan["report"]["findings"] == []
            assert selection_scan["stale"] is False

            # 跳转成功
            jump_result: dict = {}

            def run_jump():
                response = client.post(
                    "/ui/api/ide/jump",
                    headers=UI_HEADERS,
                    json={"file_path": FILE_PATH, "line_start": 8, "line_end": 12},
                )
                jump_result["status"] = response.status_code
                jump_result["body"] = response.text

            thread = threading.Thread(target=run_jump)
            thread.start()
            jump_message = ws.receive_json()
            assert jump_message["type"] == "jump_to"
            assert jump_message["file_path"] == FILE_PATH
            assert jump_message["line_start"] == 8
            assert jump_message["line_end"] == 12
            ws.send_json(
                {
                    "type": "jump_ack",
                    "request_id": jump_message["request_id"],
                    "success": True,
                    "message": "已定位",
                }
            )
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert jump_result["status"] == 200
            jump_payload = json.loads(jump_result["body"])
            assert jump_payload["delivered"] is True
            assert jump_payload["request_id"] == jump_message["request_id"]

            # 跳转失败：返回 422 与复制降级信息
            jump_result.clear()
            thread = threading.Thread(target=run_jump)
            thread.start()
            jump_message = ws.receive_json()
            ws.send_json(
                {
                    "type": "jump_ack",
                    "request_id": jump_message["request_id"],
                    "success": False,
                    "message": "文件不存在",
                }
            )
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert jump_result["status"] == 422
            failed = json.loads(jump_result["body"])["error"]
            assert failed["code"] == "IDE_JUMP_FAILED"
            assert failed["details"]["fallback"] == "copy_path_line"

            ws.send_json({"type": "ping", "request_id": "p1"})
            pong = ws.receive_json()
            assert pong["type"] == "pong" and pong["request_id"] == "p1"

            selection_request = client.post(
                "/ui/api/ide/scan", params={"target": "selection"}, headers=UI_HEADERS
            )
            assert selection_request.status_code == 202, selection_request.text
            selection_message = ws.receive_json()
            assert selection_message["type"] == "request_scan"
            assert selection_message["target"] == "scan_selection"

        status = _wait_ide_status(client, lambda body: body["connected"] is False)
        assert status["connection_state"] == "disconnected"
        fallback = client.post(
            "/ui/api/ide/jump",
            headers=UI_HEADERS,
            json={"file_path": FILE_PATH, "line_start": 3},
        )
        assert fallback.status_code == 409
        error = fallback.json()["error"]
        assert error["code"] == "IDE_NOT_CONNECTED"
        assert error["details"] == {"fallback": "copy_path_line", "copy_text": f"{FILE_PATH}:3"}
    finally:
        client.close()


def test_ide_bridge_pending_ack_owner_isolation():
    bridge = IDEBridge(token="tok")
    loop = asyncio.new_event_loop()
    try:
        conn_old = IDEConnection(
            connection_id="conn-old",
            client_type="vscode",
            source="ide_vscode",
            project_root=Path("."),
            project_root_display=".",
            capabilities=(),
            websocket=object(),
            loop=loop,
        )
        conn_new = IDEConnection(
            connection_id="conn-new",
            client_type="vscode",
            source="ide_vscode",
            project_root=Path("."),
            project_root_display=".",
            capabilities=(),
            websocket=object(),
            loop=loop,
        )
        future: concurrent.futures.Future[dict] = concurrent.futures.Future()
        with bridge._lock:
            bridge._connections["conn-old"] = conn_old
            bridge._connections["conn-new"] = conn_new
            bridge._active_id = "conn-new"
            bridge._pending_acks["jump-1"] = ("conn-new", future)

        fake = _FakeWebSocket(headers={"host": "127.0.0.1:8000"})
        asyncio.run(
            bridge._handle_message(
                conn_old,
                fake,
                {"type": "jump_ack", "request_id": "jump-1", "success": True, "message": "spoof"},
                request_id=None,
            )
        )
        assert not future.done()

        asyncio.run(
            bridge._handle_message(
                conn_new,
                fake,
                {"type": "jump_ack", "request_id": "jump-1", "success": True, "message": "ok"},
                request_id=None,
            )
        )
        assert future.result(timeout=1) == {"success": True, "message": "ok"}
    finally:
        loop.close()
