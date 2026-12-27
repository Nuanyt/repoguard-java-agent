"""P2 IntelliJ 插件：模拟 IntelliJ 协议（中文路径/未保存/选区/跳转/降级）与插件静态检查。"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.ui.ide_bridge import PROTOCOL_VERSION

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
WS_HEADERS = {"Host": "127.0.0.1:8000", "Origin": UI_BASE}
REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = REPO_ROOT / "ide" / "intellij"
CHINESE_FILE = "src/main/java/com/示例/订单服务.java"

JAVA_DISK = """package com.demo;
public class OrderServiceImpl {
    public void createOrder() {}
}
"""

JAVA_UNSAVED = """package com.demo;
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
        // unsaved marker 未保存中文标记
    }
}
"""


def _sha(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "中文项目"
    target = root / CHINESE_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(JAVA_DISK, encoding="utf-8", newline="\n")
    return root


def _new_client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ide-intellij-api-secret",
        db_path=str(tmp_path / "intellij.db"),
    )
    app = create_app(settings, enable_ui=True)
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _hello(token: str, project: Path, *, request_id: str = "ij-hello") -> dict:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "type": "hello",
        "request_id": request_id,
        "token": token,
        "client_type": "intellij",
        "project_root": str(project),
        "capabilities": [
            "active_context",
            "scan_current_file",
            "scan_selection",
            "jump_to",
            "ping",
        ],
        "extension_version": "0.1.0",
    }


def _intellij_context(
    *,
    file_path: str = CHINESE_FILE,
    text_hash: str,
    version: int = 2,
    dirty: bool = True,
    cursor_line: int = 9,
    selection: tuple[int, int] | None = (8, 13),
) -> dict:
    payload = {
        "protocol_version": PROTOCOL_VERSION,
        "type": "active_context",
        "request_id": f"ij-ctx-{version}",
        "file_path": file_path,
        "content_hash": text_hash,
        "document_version": version,
        "is_dirty": dirty,
        "cursor_line": cursor_line,
    }
    if selection is not None:
        payload["selection"] = {"line_start": selection[0], "line_end": selection[1]}
    return payload


def _intellij_scan_payload(
    kind: str,
    *,
    text: str,
    version: int,
    selection: tuple[int, int] | None = None,
    file_path: str = CHINESE_FILE,
    request_id: str | None = None,
) -> dict:
    payload = {
        "protocol_version": PROTOCOL_VERSION,
        "type": kind,
        "request_id": request_id or f"ij-scan-{version}",
        "file_path": file_path,
        "text": text,
        "document_version": version,
        "is_dirty": True,
        "content_hash": _sha(text),
        "mode": "rules_fast",
        "max_findings": 20,
        "rules": ["TX-001"],
    }
    if selection is not None and kind == "scan_selection":
        payload["line_start"] = selection[0]
        payload["line_end"] = selection[1]
    return payload


def _wait_terminal(client: TestClient, scan_id: str, *, timeout: float = 10.0) -> dict:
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


def test_intellij_protocol_handshake_token_protocol_and_source_label(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path)
    token = app.state.ide_bridge.token
    try:
        # 未连接时的磁盘降级说明明确包含无法读取未保存内容与复制路径:行号。
        disconnected = client.get("/ui/api/ide/status", headers=UI_HEADERS)
        assert disconnected.status_code == 200
        body = disconnected.json()
        assert body["connected"] is False
        assert body["disk_only"] is True
        assert body["fallback_notice"] == "未连接 IntelliJ 插件，仅扫描磁盘文件，无法读取未保存内容（VS Code 插件未连接时同理）"
        assert token not in disconnected.text

        # 令牌错误：拒绝并关闭，不回显令牌。
        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as bad:
            bad.send_json(_hello("wrong-intellij-token", project, request_id="ij-bad"))
            error = bad.receive_json()
            assert error["type"] == "error"
            assert error["code"] == "IDE_UNAUTHORIZED"
            assert error["request_id"] == "ij-bad"
            assert "wrong-intellij-token" not in json.dumps(error)
            assert token not in json.dumps(error)

        # 协议版本不一致：拒绝。
        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as wrong_version:
            wrong_version.send_json(
                {**_hello(token, project, request_id="ij-v99"), "protocol_version": 99}
            )
            error = wrong_version.receive_json()
            assert error["code"] == "UNSUPPORTED_PROTOCOL"
            assert error["protocol_version"] == PROTOCOL_VERSION
            assert "99" not in error["message"]

        # 正常握手：client_type=intellij -> source=ide_intellij，回执带协议与能力。
        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as ws:
            ws.send_json(_hello(token, project, request_id="ij-ok"))
            ack = ws.receive_json()
            assert ack["type"] == "hello_ack"
            assert ack["protocol_version"] == PROTOCOL_VERSION
            assert ack["request_id"] == "ij-ok"
            assert ack["client_type"] == "intellij"
            assert ack["source"] == "ide_intellij"
            assert ack["project_root"].endswith("中文项目")
            assert ack["capabilities_supported"] == [
                "active_context",
                "scan_current_file",
                "scan_selection",
                "jump_to",
                "ping",
            ]
            assert token not in json.dumps(ack, ensure_ascii=False)

            status = _wait_ide_status(client, lambda data: data["connected"] is True)
            assert status["client_type"] == "intellij"
            assert status["source"] == "ide_intellij"
            assert status["disk_only"] is False
            assert status["protocol_version"] == PROTOCOL_VERSION
            assert token not in json.dumps(status, ensure_ascii=False)

            # 协议版本不匹配的后续消息被拒绝但不泄露会话令牌。
            ws.send_json({"protocol_version": 2, "type": "ping", "request_id": "ij-p2"})
            error = ws.receive_json()
            assert error["type"] == "error"
            assert error["code"] == "UNSUPPORTED_PROTOCOL"
            assert error["request_id"] == "ij-p2"
            assert token not in json.dumps(error)

            ws.send_json({"protocol_version": PROTOCOL_VERSION, "type": "ping", "request_id": "ij-p1"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"
            assert pong["request_id"] == "ij-p1"
            assert pong["protocol_version"] == PROTOCOL_VERSION
    finally:
        client.close()


def test_intellij_chinese_path_unsaved_current_file_and_selection_scans(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path)
    token = app.state.ide_bridge.token
    unsaved_hash = _sha(JAVA_UNSAVED)
    try:
        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as ws:
            ws.send_json(_hello(token, project))
            assert ws.receive_json()["source"] == "ide_intellij"

            # 活动上下文只发送元数据（中文相对路径、hash、版本、选区），不发送源码正文。
            ws.send_json(_intellij_context(text_hash=unsaved_hash))
            status = _wait_ide_status(client, lambda data: data["active_context"] is not None)
            active = status["active_context"]
            assert active["file_path"] == CHINESE_FILE
            assert active["content_hash"] == unsaved_hash
            assert active["document_version"] == "2"
            assert active["is_dirty"] is True
            assert active["selection"] == {"cursor_line": 9, "line_start": 8, "line_end": 13}
            assert "unsaved marker" not in json.dumps(status, ensure_ascii=False)
            assert JAVA_UNSAVED not in json.dumps(status, ensure_ascii=False)

            # 扫描当前文件：发送 Document.getText()（含未保存修改），磁盘文件保持不变。
            ws.send_json(
                _intellij_scan_payload(
                    "scan_current_file",
                    text=JAVA_UNSAVED,
                    version=2,
                    request_id="ij-scan-file",
                )
            )
            accepted = ws.receive_json()
            assert accepted["type"] == "scan_accepted"
            assert accepted["protocol_version"] == PROTOCOL_VERSION
            assert accepted["source"] == "ide_intellij"
            assert accepted["file_path"] == CHINESE_FILE
            assert accepted["is_dirty"] is True
            assert accepted["scope"] == "file"
            assert accepted["content_hash"] == unsaved_hash
            assert "unsaved marker" not in json.dumps(accepted, ensure_ascii=False)
            assert JAVA_UNSAVED not in json.dumps(accepted, ensure_ascii=False)

            scan_id = accepted["scan_id"]
            scan = _wait_terminal(client, scan_id)
            assert scan["status"] in ("completed", "degraded")
            assert scan["source"] == "ide_intellij"
            assert scan["is_dirty"] is True
            assert scan["stale"] is False
            assert scan["primary_file"] == CHINESE_FILE
            assert "unsaved marker" not in json.dumps(scan, ensure_ascii=False)
            assert JAVA_UNSAVED not in json.dumps(scan, ensure_ascii=False)
            assert (project / CHINESE_FILE).read_text(encoding="utf-8") == JAVA_DISK

            # 经批准的只读代码查看接口可展示未保存快照行。
            code = client.get(
                f"/ui/api/scans/{scan_id}/code",
                params={"file_path": CHINESE_FILE, "start_line": 1, "end_line": 20},
                headers=UI_HEADERS,
            )
            assert code.status_code == 200, code.text
            lines = code.json()["lines"]
            assert any("unsaved marker 未保存中文标记" in line["text"] for line in lines)
            assert any(line["state"] == "confirmed" for line in lines)

            # 扫描选区：使用 SelectionModel 计算的 1 基行范围，仅检查选区行。
            ws.send_json(
                _intellij_scan_payload(
                    "scan_selection",
                    text=JAVA_UNSAVED,
                    version=3,
                    selection=(8, 13),
                    request_id="ij-scan-selection",
                )
            )
            selection_accepted = ws.receive_json()
            assert selection_accepted["type"] == "scan_accepted"
            assert selection_accepted["source"] == "ide_intellij"
            assert selection_accepted["scope"] == "selection"
            assert selection_accepted["target_scope"] == "selection"
            assert selection_accepted["document_version"] == "3"
            selection_scan = _wait_terminal(client, selection_accepted["scan_id"])
            assert selection_scan["source"] == "ide_intellij"
            assert selection_scan["stats"]["target_lines"] == 6
            assert selection_scan["primary_file"] == CHINESE_FILE
            for finding in selection_scan["report"]["findings"]:
                assert 8 <= int(finding["line_start"]) <= 13
            assert "unsaved marker" not in json.dumps(selection_scan, ensure_ascii=False)

            # 编辑器选区为空/未保存版本更新后，旧扫描标记已过期（不自动后台重扫）。
            ws.send_json(
                _intellij_context(
                    text_hash="c" * 64,
                    version=4,
                    selection=(1, 3),
                    cursor_line=1,
                )
            )
            stale = _wait_ide_status(client, lambda data: data["stale"] is True)
            assert stale["stale_reason"] == "content_hash_changed"
            stale_scan = client.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS).json()
            assert stale_scan["stale"] is True

            # 工作台发出 request_scan（选区），模拟 IntelliJ 插件接收并返回选区扫描。
            requested = client.post(
                "/ui/api/ide/scan",
                params={"target": "selection"},
                headers=UI_HEADERS,
                json={"mode": "rules_fast", "max_findings": 5, "rules": ["TX-001"]},
            )
            assert requested.status_code == 202, requested.text
            request_message = ws.receive_json()
            assert request_message["type"] == "request_scan"
            assert request_message["protocol_version"] == PROTOCOL_VERSION
            assert request_message["target"] == "scan_selection"
            assert request_message["options"]["max_findings"] == 5
            assert "text" not in request_message
            assert "unsaved marker" not in json.dumps(request_message, ensure_ascii=False)
    finally:
        client.close()


def test_intellij_jump_success_failure_ack_and_disk_fallback(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path)
    token = app.state.ide_bridge.token
    try:
        with client.websocket_connect("/ui/ide/ws", headers=WS_HEADERS) as ws:
            ws.send_json(_hello(token, project))
            assert ws.receive_json()["source"] == "ide_intellij"

            # jump_to 成功：中文路径、行范围、protocol_version=1；插件成功 ack。
            result: dict = {}

            def run_jump(payload: dict) -> None:
                response = client.post("/ui/api/ide/jump", headers=UI_HEADERS, json=payload)
                result["status"] = response.status_code
                result["body"] = response.json()

            thread = threading.Thread(
                target=run_jump,
                args=({"file_path": CHINESE_FILE, "line_start": 12, "line_end": 13},),
            )
            thread.start()
            jump_message = ws.receive_json()
            assert jump_message["type"] == "jump_to"
            assert jump_message["protocol_version"] == PROTOCOL_VERSION
            assert jump_message["file_path"] == CHINESE_FILE
            assert jump_message["line_start"] == 12
            assert jump_message["line_end"] == 13
            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "jump_ack",
                    "request_id": jump_message["request_id"],
                    "success": True,
                    "message": f"已定位到 {CHINESE_FILE}:12",
                }
            )
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert result["status"] == 200, result["body"]
            assert result["body"]["delivered"] is True
            assert result["body"]["protocol_version"] == PROTOCOL_VERSION
            assert result["body"]["file_path"] == CHINESE_FILE
            assert result["body"]["line_start"] == 12
            assert result["body"]["line_end"] == 13

            # jump_to 失败：插件返回失败 ack（文件不存在/越界等），工作台降级复制路径:行号。
            result.clear()
            thread = threading.Thread(
                target=run_jump,
                args=({"file_path": CHINESE_FILE, "line_start": 13},),
            )
            thread.start()
            jump_message = ws.receive_json()
            ws.send_json(
                {
                    "protocol_version": PROTOCOL_VERSION,
                    "type": "jump_ack",
                    "request_id": jump_message["request_id"],
                    "success": False,
                    "message": "目标文件不存在",
                }
            )
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert result["status"] == 422, result["body"]
            error = result["body"]["error"]
            assert error["code"] == "IDE_JUMP_FAILED"
            assert "目标文件不存在" in error["message"]
            assert error["details"] == {
                "fallback": "copy_path_line",
                "copy_text": f"{CHINESE_FILE}:13",
            }

            # 缺少 request_id 的 jump_ack 返回 INVALID_MESSAGE 且不匹配/完成等待。
            ws.send_json({"protocol_version": PROTOCOL_VERSION, "type": "jump_ack", "success": True})
            error = ws.receive_json()
            assert error["type"] == "error"
            assert error["code"] == "INVALID_MESSAGE"

        # 断开后跳转：409 IDE_NOT_CONNECTED + 明确磁盘降级与复制文本。
        status = _wait_ide_status(client, lambda data: data["connected"] is False)
        assert status["disk_only"] is True
        assert "无法读取未保存内容" in status["fallback_notice"]
        fallback = client.post(
            "/ui/api/ide/jump",
            headers=UI_HEADERS,
            json={"file_path": CHINESE_FILE, "line_start": 13},
        )
        assert fallback.status_code == 409
        error = fallback.json()["error"]
        assert error["code"] == "IDE_NOT_CONNECTED"
        assert "仅扫描磁盘文件" in error["message"]
        assert error["details"] == {
            "fallback": "copy_path_line",
            "copy_text": f"{CHINESE_FILE}:13",
        }
        # 跳转路径非法在任何状态下都被拒绝。
        invalid = client.post(
            "/ui/api/ide/jump",
            headers=UI_HEADERS,
            json={"file_path": "../escape.java", "line_start": 1},
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "INVALID_IDE_FILE_PATH"
    finally:
        client.close()


def _plugin_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(PLUGIN_ROOT.rglob("*")):
        if path.is_file() and path.suffix in {".java", ".xml", ".kts", ".properties", ".md", ".txt"}:
            files[path.relative_to(PLUGIN_ROOT).as_posix()] = path.read_text(encoding="utf-8")
    return files


def test_intellij_plugin_static_structure_descriptor_actions_and_docs():
    assert (PLUGIN_ROOT / "LICENSE").is_file()
    license_text = (PLUGIN_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License")
    assert "Permission is hereby granted" in license_text

    files = _plugin_files()
    expected_java = {
        "BridgeEndpoint.java",
        "Json.java",
        "RepoGuardConfigurable.java",
        "RepoGuardConnectAction.java",
        "RepoGuardPanel.java",
        "RepoGuardScanCurrentFileAction.java",
        "RepoGuardScanSelectionAction.java",
        "RepoGuardService.java",
        "RepoGuardSettings.java",
        "RepoGuardStatusAction.java",
        "RepoGuardToolWindowFactory.java",
    }
    java_names = {
        Path(name).name
        for name in files
        if name.endswith(".java")
    }
    assert java_names == expected_java
    # 不提交构建产物 jar/zip/build 目录。
    assert not list(PLUGIN_ROOT.rglob("*.jar"))
    assert not list(PLUGIN_ROOT.rglob("*.zip"))
    assert not (PLUGIN_ROOT / "build").exists()

    plugin_xml = files["src/main/resources/META-INF/plugin.xml"]
    root = ET.fromstring(plugin_xml)
    assert root.tag == "idea-plugin"
    assert root.findtext("id") == "com.repoguard.intellij"
    assert root.findtext("name") == "RepoGuard Local Bridge"
    assert root.findtext("version") == "0.1.0"
    assert root.find("idea-version").attrib["since-build"] == "231"
    description = root.findtext("description") or ""
    assert "Document.getText()" in description
    assert "未保存" in description
    assert "不自动后台扫描" in description
    assert "不执行仓库代码" in description
    depends = [item.text for item in root.findall("depends")]
    assert "com.intellij.modules.platform" in depends

    extensions = root.find("extensions")
    assert extensions is not None
    extension_map = {child.tag: child for child in extensions}
    assert extension_map["applicationService"].attrib["serviceImplementation"] == (
        "com.repoguard.intellij.RepoGuardSettings"
    )
    assert extension_map["projectService"].attrib["serviceImplementation"] == (
        "com.repoguard.intellij.RepoGuardService"
    )
    assert extension_map["projectConfigurable"].attrib["instance"] == (
        "com.repoguard.intellij.RepoGuardConfigurable"
    )
    assert extension_map["projectConfigurable"].attrib["parentId"] == "tools"
    assert extension_map["toolWindow"].attrib["id"] == "RepoGuard"
    assert extension_map["toolWindow"].attrib["factoryClass"] == (
        "com.repoguard.intellij.RepoGuardToolWindowFactory"
    )

    actions = {action.attrib["id"]: action for action in root.findall("./actions/action")}
    assert set(actions) == {
        "RepoGuard.Connect",
        "RepoGuard.ScanCurrentFile",
        "RepoGuard.ScanSelection",
        "RepoGuard.Status",
    }
    assert actions["RepoGuard.Connect"].attrib["class"].endswith("RepoGuardConnectAction")
    assert "连接本地工作台" in actions["RepoGuard.Connect"].attrib["text"]
    assert actions["RepoGuard.ScanCurrentFile"].attrib["class"].endswith(
        "RepoGuardScanCurrentFileAction"
    )
    assert actions["RepoGuard.ScanSelection"].attrib["class"].endswith(
        "RepoGuardScanSelectionAction"
    )
    assert actions["RepoGuard.Status"].attrib["class"].endswith("RepoGuardStatusAction")
    groups = {
        action.attrib["id"]: [child.attrib["group-id"] for child in action.findall("add-to-group")]
        for action in actions.values()
    }
    assert "ToolsMenu" in groups["RepoGuard.Connect"]
    assert "ToolsMenu" in groups["RepoGuard.Status"]
    assert "EditorPopupMenu" in groups["RepoGuard.ScanCurrentFile"]
    assert "EditorPopupMenu" in groups["RepoGuard.ScanSelection"]

    build = files["build.gradle.kts"]
    assert 'id("org.jetbrains.intellij") version "1.17.4"' in build
    assert 'version.set("2023.3")' in build
    assert 'type.set("IC")' in build
    assert "JavaVersion.VERSION_17" in build
    assert 'sinceBuild.set("231")' in build
    assert 'untilBuild.set("253.*")' in build
    assert 'rootProject.name = "repoguard-local-bridge-intellij"' in files["settings.gradle.kts"]
    assert "org.gradle.jvmargs" in files["gradle.properties"]

    readme = files["README.md"]
    for required in (
        "JDK 17",
        "gradle buildPlugin",
        "Install Plugin from Disk",
        "zip",
        "磁盘",
        "Document.getText()",
        "SelectionModel",
        "OpenFileDescriptor(project, virtualFile, line - 1, column - 1).navigate(true)",
        "protocol_version = 1",
        "协议版本不兼容",
        "令牌只从描述文件或本机插件设置读取",
        "未连接 IntelliJ 插件",
        "仅扫描磁盘文件，无法读取未保存内容",
        "复制",
        "排障",
        "MIT",
    ):
        assert required in readme, required


def test_intellij_plugin_static_security_and_protocol_invariants():
    files = _plugin_files()
    java = {
        Path(name).name: content
        for name, content in files.items()
        if name.endswith(".java")
    }
    all_java = "\n".join(java.values())
    service = java["RepoGuardService.java"]
    endpoint = java["BridgeEndpoint.java"]
    panel = java["RepoGuardPanel.java"]
    configurable = java["RepoGuardConfigurable.java"]

    # 协议版本固定为 1，握手带 client_type=intellij 与能力列表。
    assert "static final int PROTOCOL_VERSION = 1;" in endpoint
    assert service.count('hello.put("protocol_version", BridgeEndpoint.PROTOCOL_VERSION)') >= 1
    assert 'hello.put("client_type", "intellij")' in service
    assert 'static final String[] CAPABILITIES = {"active_context", "scan_current_file", "scan_selection", "jump_to", "ping"};' in service
    assert "((Number) version).intValue() != BridgeEndpoint.PROTOCOL_VERSION" in service
    assert "((Number) version).intValue() != PROTOCOL_VERSION" in endpoint
    assert 'code.equals("UNSUPPORTED_PROTOCOL")' in service
    assert "协议版本不兼容" in service
    assert "protocol_version" in endpoint
    assert 'map.get("protocol_version")' in endpoint

    # 回环限制与描述文件读取。
    assert 'DESCRIPTOR_RELATIVE = ".repoguard/run/ide-bridge.json"' in endpoint
    assert "MAX_DESCRIPTOR_BYTES = 64 * 1024" in endpoint
    assert "isLoopbackHost" in endpoint
    assert 'value.equals("localhost") || value.equals("::1")' in endpoint
    assert 'parts[0].equals("127")' in endpoint
    assert "IDE Bridge 仅允许连接本机回环地址" in endpoint
    assert 'return "ws://" + schemeHost + ":" + port + "/ui/ide/ws";' in endpoint
    assert "port < 1 || port > 65535" in endpoint
    assert "token.length() < 8 || token.length() > 512" in endpoint
    assert "未找到 RepoGuard IDE Bridge 运行描述文件" in endpoint

    # 编辑器 API：Document.getText()（未保存内容）、VirtualFile 相对路径、SelectionModel 行号。
    assert "import com.intellij.openapi.editor.Document;" in service
    assert "import com.intellij.openapi.editor.SelectionModel;" in service
    assert "import com.intellij.openapi.vfs.VirtualFile;" in service
    assert "import com.intellij.openapi.fileEditor.OpenFileDescriptor;" in service
    assert "FileDocumentManager.getInstance().getFile(document)" in service
    assert "FileDocumentManager.getInstance().isDocumentUnsaved(document)" in service
    assert "String text = document.getText();" in service
    assert "sha256Normalized(document.getText())" in service
    assert "VfsUtilCore.getRelativePath(file, baseDir, '/')" in service
    assert "project.getBasePath()" in service
    assert "selection.hasSelection()" in service
    assert "selection.getSelectionStart()" in service
    assert "selection.getSelectionEnd()" in service
    assert "document.getLineNumber(selection.getSelectionStart()) + 1" in service
    assert "document.getLineNumber(selection.getSelectionEnd()) + 1" in service
    assert "selectionOnly ? \"scan_selection\" : \"scan_current_file\"" in service
    assert 'message.put("line_start", lines[0])' in service
    assert 'message.put("line_end", lines[1])' in service
    assert 'message.put("text", text)' in service
    assert 'message.put("content_hash", sha256Normalized(text))' in service
    # 扫描当前文件始终扫描整个文档；仅扫描选区时携带 SelectionModel 行范围。
    trigger_block = service[service.index("private void triggerScan"):service.index("private void sendJumpAck")]
    assert 'if (selectionOnly) {' in trigger_block
    assert 'message.put("selection"' not in trigger_block
    assert 'line_start' in trigger_block and 'line_end' in trigger_block

    # 主动上下文不包含源码正文 key。
    active_start = service.index("private void sendActiveContext()")
    active_end = service.index("private static int[] selectionLines", active_start)
    active_block = service[active_start:active_end]
    assert 'payload.put("text"' not in active_block
    assert 'context.put("text"' not in active_block
    assert "String text = document.getText();" not in active_block
    assert "sha256Normalized(document.getText())" in active_block
    # 只有显式扫描方法发送 text。
    assert service.count('put("text"') == 1
    scan_block = service[service.index("private void triggerScan"):service.index("private void sendJumpAck")]
    assert 'put("text"' in scan_block
    assert "document.getText()" in scan_block

    # 只有用户手动触发（工具栏/右键动作/服务端用户发起 request_scan）才调用扫描。
    scan_action = java["RepoGuardScanCurrentFileAction.java"]
    selection_action = java["RepoGuardScanSelectionAction.java"]
    assert ".scanCurrentFile();" in scan_action
    assert ".scanSelection();" in selection_action
    assert "ApplicationManager.getApplication().invokeLater" in service
    # 不包含后台自动扫描定时器发送文本；contextAlarm 仅调度 metadata。
    assert "contextAlarm.addRequest(this::sendActiveContext" in service
    assert "contextAlarm.addRequest(this::scan" not in service
    assert 'if (type.equals("request_scan"))' in service

    # 跳转：OpenFileDescriptor(project, virtualFile, line - 1, column - 1).navigate(true)，失败返回失败 ack。
    assert "new OpenFileDescriptor(project, virtualFile, lineStart - 1, column - 1)" in service
    assert "descriptor.navigate(true);" in service
    assert "sendJumpAck(requestId, false," in service
    assert "sendJumpAck(requestId, true," in service
    assert "filePath.contains(\"..\")" in service
    assert "target.startsWith(baseDir)" in service
    assert "目标行号超出当前文件范围" in service
    assert "无法定位目标文件或行号" in service
    assert 'ack.put("type", "jump_ack")' in service
    assert 'ack.put("request_id", requestId == null ? nextRequestId("jump") : requestId)' in service
    assert "jump_ack" not in active_block

    # 令牌不写入状态/日志/提示；状态明确磁盘降级说明。
    status_start = service.index("public String statusSummary()")
    status_end = service.index("public String statusText()", status_start)
    status_block = service[status_start:status_end]
    assert ".token" not in status_block
    assert "resolved.token" not in status_block
    assert "仅扫描磁盘文件，无法读取未保存内容" in status_block
    assert "IntelliJ 插件" in status_block
    assert "仅在手动触发时发送当前文档文本（含未保存内容）" in status_block
    assert 'hello.put("token", resolved.token);' in service
    # token 只在 hello 与 endpoint/settings 存储/解析中出现，不进入错误提示或面板显示。
    assert ".token" not in panel
    assert "System.out" not in all_java
    assert "System.err" not in all_java
    assert "printStackTrace" not in all_java
    assert "ProcessBuilder" not in all_java
    assert "Runtime.getRuntime().exec" not in all_java
    assert "java.util.logging" not in all_java
    assert "org.slf4j" not in all_java
    assert "token" in configurable  # 设置页可录入，但字段为密码框且不回显到状态文本
    assert "JBPasswordField" in configurable
    assert "state.token" in configurable
    assert "tokenField.setText(state.token == null ? \"\" : state.token);" in configurable
    # 设置页状态提示包含仅元数据/不自动扫描。
    assert "不自动扫描" in configurable
    assert "仅在手动点击“扫描当前文件/扫描选区”时发送编辑器缓冲区文本" in panel
    assert "未连接时工作台仅能扫描磁盘文件，无法读取未保存内容" in panel
    # 不自动启动连接（仅在按钮/动作触发 connect），不使用 autoConnect 做后台扫描。
    assert "autoConnect" in configurable
    assert "contextAlarm" in service
    assert not re.search(r"Timer\s*\(|scheduleAtFixedRate|ScheduledExecutorService", service)
