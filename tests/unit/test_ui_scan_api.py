"""P1 统一扫描 API：生命周期、SSE、逐行查看器、反馈、持久化与安全边界。"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, InMemoryReviewStore, SqliteReviewStore, create_app
from repoguard.api.app import UI_SCAN_MAX_BODY_BYTES
from repoguard.scan import manager as manager_module
from repoguard.scan.manager import ScanManager
from repoguard.scan.models import ScanError, ScanLimits
from repoguard.storage import Database, ReviewRepository

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SECRET_MARKER = "DUMMY_SECRET_VALUE_P1"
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


def _new_client(tmp_path: Path, *, sqlite: bool = True, extra_settings: dict | None = None, store=None):
    kwargs = {
        "host": "127.0.0.1",
        "api_key": "api-secret-value",
        "db_path": str(tmp_path / "ui.db"),
    }
    if extra_settings:
        kwargs.update(extra_settings)
    settings = ApiSettings(**kwargs)
    if store is None and not sqlite:
        store = InMemoryReviewStore()
    app = create_app(settings, store=store, enable_ui=True)
    client = TestClient(app, base_url=UI_BASE)
    response = client.get("/")
    assert response.status_code == 200
    return client, app


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / "src/main/java/com/demo").mkdir(parents=True)
    (root / "src/main/java/com/demo/OrderServiceImpl.java").write_text(
        JAVA_WITH_TX, encoding="utf-8", newline="\n"
    )
    (root / ".env").write_text(f"{SECRET_MARKER}=hidden\n", encoding="utf-8")
    (root / "pom.xml").write_text("<project/>", encoding="utf-8")
    return root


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


def _error(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    return body["error"]


def test_scan_api_local_lifecycle_sse_code_feedback_and_restart(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path)
    response = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={
            "source": "local_folder",
            "path": str(project),
            "rules": ["TX-001"],
            "mode": "rules_fast",
            "max_findings": 5,
            "repo_label": "demo-shop",
        },
    )
    assert response.status_code == 201, response.text
    assert response.headers["Location"].startswith("/ui/api/scans/scan-")
    assert "no-store" in response.headers["cache-control"]
    created = response.json()
    scan_id = created["scan_id"]
    assert created["source"] == "local_folder"
    assert created["status"] in ("queued", "preparing", "indexing", "scanning", "completed", "degraded")
    assert SECRET_MARKER not in response.text

    body = _wait_terminal(client, scan_id)
    assert body["status"] == "completed", body
    assert body["mode"] == "rules_fast"
    assert body["backend_kind"] == "rules"
    assert body["llm_called"] is False
    assert body["model"] == {
        "provider": "rules",
        "name": "deterministic-rules-engine",
        "temperature": 0.0,
    }
    assert body["budget"]["llm_calls"] == 0
    assert body["report_id"]
    assert body["repo"] == "demo-shop"
    assert body["source_available"] is True
    assert body["source_cleaned"] is False
    assert body["stats"]["total_files"] == 3
    assert body["stats"]["supported_files"] == 1
    assert body["stats"]["skipped_files"] == 2
    assert body["stats"]["confirmed"] == 1
    assert body["report"]["findings"][0]["rule_id"] == "TX-001"
    files = {item["file_path"]: item for item in body["files"]}
    assert files["src/main/java/com/demo/OrderServiceImpl.java"]["supported"] is True
    assert files[".env"]["skip_reason"] == "sensitive"
    assert files["pom.xml"]["skip_reason"] == "unsupported"
    assert len(body["timeline"]) >= 3
    assert body["snapshot"]["manifest_hash"]
    serialized = json.dumps(body, ensure_ascii=False)
    assert SECRET_MARKER not in serialized
    assert JAVA_WITH_TX not in serialized

    events = client.get(f"/ui/api/scans/{scan_id}/events", headers=UI_HEADERS)
    assert events.status_code == 200
    assert events.headers["content-type"].startswith("text/event-stream")
    text = events.text
    assert SECRET_MARKER not in text
    assert JAVA_WITH_TX not in text
    names = re.findall(r"^event: (.+)$", text, flags=re.M)
    assert names[0] == "scan_started"
    assert "candidate_found" in names
    assert "finding_verified" in names
    assert names[-1] == "scan_completed"
    ids = re.findall(r"^id: (\d+)$", text, flags=re.M)
    assert len(ids) == len(names)
    last_id = ids[-1]
    replay = client.get(
        f"/ui/api/scans/{scan_id}/events",
        headers={**UI_HEADERS, "Last-Event-ID": last_id},
    )
    assert replay.status_code == 200
    assert replay.text == ""
    bad_last = client.get(
        f"/ui/api/scans/{scan_id}/events",
        headers={**UI_HEADERS, "Last-Event-ID": "abc"},
    )
    assert bad_last.status_code == 400
    assert _error(bad_last)["code"] == "INVALID_LAST_EVENT_ID"

    file_path = "src/main/java/com/demo/OrderServiceImpl.java"
    chunk = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": file_path, "start_line": 1, "end_line": 8},
        headers=UI_HEADERS,
    )
    assert chunk.status_code == 200, chunk.text
    assert chunk.headers["cache-control"] == "no-store"
    chunk_body = chunk.json()
    assert chunk_body["start_line"] == 1 and chunk_body["end_line"] == 8
    assert chunk_body["total_lines"] == 14
    assert chunk_body["has_more"] is True
    assert [line["line"] for line in chunk_body["lines"]] == list(range(1, 9))
    assert chunk_body["lines"][7]["state"] == "confirmed"
    assert chunk_body["lines"][7]["reason"] == "TX-001"
    rest = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": file_path, "start_line": 9, "end_line": 99},
        headers=UI_HEADERS,
    ).json()
    assert rest["has_more"] is False
    assert rest["end_line"] == 14
    assert rest["lines"][0]["state"] == "clean"
    skipped = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": ".env", "start_line": 1},
        headers=UI_HEADERS,
    )
    assert skipped.status_code == 200
    skipped_body = skipped.json()
    assert skipped_body["supported"] is False
    assert skipped_body["skip_reason"] == "sensitive"
    assert skipped_body["lines"] == []
    assert SECRET_MARKER not in skipped.text
    missing_file = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": "Missing.java"},
        headers=UI_HEADERS,
    )
    assert missing_file.status_code == 404
    assert _error(missing_file)["code"] == "FILE_NOT_FOUND"
    bad_range = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": file_path, "start_line": 0},
        headers=UI_HEADERS,
    )
    assert bad_range.status_code == 422
    too_far = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": file_path, "start_line": 99},
        headers=UI_HEADERS,
    )
    assert too_far.status_code == 422
    assert _error(too_far)["code"] == "INVALID_LINE_RANGE"
    invalid_path = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": "../outside.java"},
        headers=UI_HEADERS,
    )
    assert invalid_path.status_code == 422

    feedback = client.post(
        f"/ui/api/scans/{scan_id}/feedback",
        headers=UI_HEADERS,
        json={"action": "accepted", "finding_index": 0, "comment": "confirmed", "actor": "demo"},
    )
    assert feedback.status_code == 201, feedback.text
    fb = feedback.json()
    assert fb["status"] == "recorded"
    assert fb["auto_rule_changes"] is False
    assert fb["action"] == "accepted"
    assert fb["finding_index"] == 0
    assert fb["scan_id"] == scan_id

    stats = client.get("/ui/api/feedback/stats", headers=UI_HEADERS)
    assert stats.status_code == 200, stats.text
    stats_body = stats.json()
    assert stats_body["auto_rule_changes"] is False
    assert stats_body["total_feedback"] >= 1
    tx_rule = next(rule for rule in stats_body["rules"] if rule["rule_id"] == "TX-001")
    assert tx_rule["accepted"] >= 1
    assert tx_rule["total"] >= 1

    other = client.post(
        f"/ui/api/scans/{scan_id}/feedback",
        headers=UI_HEADERS,
        json={"action": "false_positive", "finding_index": 5},
    )
    assert other.status_code == 404
    assert _error(other)["code"] == "FINDING_NOT_FOUND"

    # 检查 SQLite 持久化不包含敏感文件内容或完整源码。
    with closing(sqlite3.connect(tmp_path / "ui.db")) as connection:
        dump = "\n".join(connection.iterdump())
    assert SECRET_MARKER not in dump
    assert JAVA_WITH_TX not in dump
    assert scan_id in dump

    app.state.store.close()
    client.close()
    # 模拟服务重启：新 app + 新 client 使用同一个 SQLite。
    restarted, app2 = _new_client(tmp_path)
    persisted = restarted.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS)
    assert persisted.status_code == 200, persisted.text
    persisted_body = persisted.json()
    assert persisted_body["status"] == "completed"
    assert persisted_body["source_available"] is False
    assert persisted_body["source_cleaned"] is True
    assert persisted_body["report"]["findings"][0]["rule_id"] == "TX-001"
    assert persisted_body["files"][0].get("line_states") is None
    expired = restarted.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": file_path},
        headers=UI_HEADERS,
    )
    assert expired.status_code == 410
    assert _error(expired)["code"] == "SOURCE_EXPIRED"
    persisted_events = restarted.get(f"/ui/api/scans/{scan_id}/events", headers=UI_HEADERS)
    assert persisted_events.status_code == 200
    assert "event: scan_completed" in persisted_events.text
    assert '"synthetic":true' in persisted_events.text
    persisted_feedback = restarted.post(
        f"/ui/api/scans/{scan_id}/feedback",
        headers=UI_HEADERS,
        json={"action": "ignored", "finding_index": 0},
    )
    assert persisted_feedback.status_code == 201
    missing = restarted.get("/ui/api/scans/scan-missing", headers=UI_HEADERS)
    assert missing.status_code == 404
    assert _error(missing)["code"] == "SCAN_NOT_FOUND"
    app2.state.store.close()
    restarted.close()


def test_scan_api_validation_security_and_body_limit(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path, sqlite=False)
    # 原有 UI 中间件保护依然生效
    no_header = client.get("/ui/api/scans/scan-x")
    assert no_header.status_code == 403
    assert _error(no_header)["code"] == "UI_HEADER_REQUIRED"
    client.cookies.clear()
    assert client.get("/ui/api/scans/scan-x", headers=UI_HEADERS).status_code == 401
    client.get("/")
    assert client.get("/ui/api/scans/scan-x", headers=UI_HEADERS).status_code == 404

    invalid_bodies = [
        {"source": "local_folder", "path": str(project), "extra": 1},
        {"source": "local_folder", "path": ""},
        {"source": "local_folder", "path": str(project), "rules": []},
        {"source": "local_folder", "path": str(project), "rules": ["TX-999"]},
        {"source": "local_folder", "path": str(project), "mode": "bad"},
        {"source": "local_folder", "path": str(project), "agent_backend": "bad"},
        {"source": "local_folder", "path": str(project), "max_findings": 0},
        {"source": "local_folder", "path": str(project), "max_cost_cny": -1},
        {"source": "local_folder", "path": str(project), "max_llm_calls": 0},
        {"source": "local_folder", "path": str(project), "timeout_s": 0},
        {"source": "local_folder", "path": str(project), "selection": [1, 2]},
        {"source": "local_folder", "path": str(project), "line_start": 1, "line_end": 0},
        {"source": "local_folder", "path": str(project), "selection": [1, 2], "line_start": 1, "line_end": 2},
        {"source": "local_folder", "path": str(project), "path_alias": "x"},
        {"source": "local_folder", "path": str(project), "partition": 7},  # type: ignore[dict-item]
        {"source": "local_folder", "path": str(project), "repo_label": "x", "text": "source"},
        {"source": "ide_vscode", "project_root": str(project), "file_path": "A.java"},
        {"source": "ide_vscode", "project_root": str(project), "file_path": "A.java", "text": "x", "path": str(project)},
        {"source": "github_repo", "repo": "demo/app", "text": "x"},
        {"source": "github_repo", "repo": "demo/app", "repo_label": "x"},
        {"source": "github_repo", "repo": "demo/app", "ref": "main", "branch": "dev"},
        {"source": "github_repo"},
        {"source": "unknown", "path": str(project)},
    ]
    for body in invalid_bodies:
        response = client.post("/ui/api/scans", headers=UI_HEADERS, json=body)
        assert response.status_code == 422, (body, response.text)

    wrong_type = client.post(
        "/ui/api/scans",
        headers={**UI_HEADERS, "Content-Type": "application/json"},
        content='{"source":"local_folder","path":' + json.dumps(str(project)) + ',"max_findings":"5"}',
    )
    assert wrong_type.status_code == 422

    too_large = client.post(
        "/ui/api/scans",
        headers={**UI_HEADERS, "Content-Length": str(UI_SCAN_MAX_BODY_BYTES + 1)},
        content=b"{}",
    )
    assert too_large.status_code == 413
    assert _error(too_large)["code"] == "SCAN_BODY_TOO_LARGE"

    missing = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={"source": "local_folder", "path": str(tmp_path / "missing")},
    )
    assert missing.status_code == 404
    assert _error(missing)["code"] == "LOCAL_PATH_NOT_FOUND"

    no_report = client.post(
        "/ui/api/scans/scan-unknown/feedback",
        headers=UI_HEADERS,
        json={"action": "accepted", "finding_index": 0},
    )
    assert no_report.status_code == 404

    invalid_feedback = [
        {"action": "bad", "finding_index": 0},
        {"action": "accepted"},
        {"action": "accepted", "finding_index": 0, "finding_id": 1},
        {"action": "accepted", "finding_index": -1},
        {"action": "accepted", "finding_index": 0, "extra": 1},
    ]
    for body in invalid_feedback:
        response = client.post(
            "/ui/api/scans/scan-unknown/feedback", headers=UI_HEADERS, json=body
        )
        assert response.status_code == 422, (body, response.text)

    # 内存存储不支持反馈统计
    stats = client.get("/ui/api/feedback/stats", headers=UI_HEADERS)
    assert stats.status_code == 503
    assert _error(stats)["code"] == "FEEDBACK_STORE_UNAVAILABLE"

    # 未启用 UI 时 P1 路由不存在
    plain_app = create_app(ApiSettings(), store=InMemoryReviewStore())
    assert getattr(plain_app.state, "scan_manager", "missing") is None
    assert plain_app.state.ide_bridge is None
    plain_client = TestClient(plain_app)
    assert plain_client.get("/ui/api/scans/scan-x").status_code == 404
    plain_client.close()
    client.close()


def test_scan_api_ide_unsaved_selection_and_agent_offline(tmp_path):
    project = _project(tmp_path)
    client, app = _new_client(tmp_path, sqlite=False)
    file_path = "src/main/java/com/demo/OrderServiceImpl.java"
    unsaved = JAVA_WITH_TX.replace("this.update();", "this.update();\n        System.out.println('x');")
    response = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={
            "source": "ide_vscode",
            "project_root": str(project),
            "file_path": file_path,
            "text": unsaved,
            "document_version": 2,
            "is_dirty": True,
            "selection": [1, 7],
            "rules": ["TX-001"],
            "mode": "rules_fast",
            "max_findings": 5,
        },
    )
    assert response.status_code == 201, response.text
    assert unsaved not in response.text
    scan_id = response.json()["scan_id"]
    body = _wait_terminal(client, scan_id)
    assert body["status"] == "completed"
    assert body["source"] == "ide_vscode"
    assert body["is_dirty"] is True
    assert body["revision"].startswith("doc-v2-")
    assert body["scope"] == "selection"
    assert body["target_scope"] == "selection"
    assert body["stats"]["target_lines"] == 7
    assert body["report"]["findings"] == []
    assert unsaved not in json.dumps(body, ensure_ascii=False)
    code = client.get(
        f"/ui/api/scans/{scan_id}/code",
        params={"file_path": file_path, "start_line": 1, "end_line": 20},
        headers=UI_HEADERS,
    ).json()
    assert code["is_dirty"] is True
    assert code["stale"] is False
    assert code["lines"][6]["state"] == "clean"
    assert code["lines"][7]["state"] == "skipped"
    assert code["lines"][7]["reason"] == "not_target"
    assert "System.out.println('x');" in code["lines"][12]["text"]

    # Agent 离线 stub：不调用真实模型，预算字段如实反映 stub 调用。
    agent = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={
            "source": "ide_vscode",
            "project_root": str(project),
            "file_path": file_path,
            "text": unsaved,
            "document_version": 3,
            "is_dirty": True,
            "rules": ["TX-001"],
            "mode": "agent_review",
            "agent_backend": "offline",
            "max_llm_calls": 3,
            "max_cost_cny": 1.0,
        },
    )
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["scan_id"]
    agent_body = _wait_terminal(client, agent_id)
    assert agent_body["status"] in ("completed", "degraded")
    assert agent_body["backend_kind"] == "offline_stub"
    assert agent_body["llm_called"] is True
    assert agent_body["model"]["provider"] == "offline-stub"
    assert agent_body["budget"]["max_llm_calls"] == 3
    assert agent_body["budget"]["max_cost_cny"] == 1.0
    assert agent_body["budget"]["llm_calls"] >= 1
    assert isinstance(agent_body["budget"]["exceeded"], bool)
    steps = {item["step"] for item in agent_body["timeline"]}
    assert {"planner", "reviewer_batch", "verifier", "reporter"} <= steps or "planner" in steps
    assert unsaved not in json.dumps(agent_body, ensure_ascii=False)

    # 路径越界/不存在项目根
    outside = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={
            "source": "ide_vscode",
            "project_root": str(project),
            "file_path": "../evil.java",
            "text": "class Evil {}",
        },
    )
    assert outside.status_code == 422
    assert _error(outside)["code"] == "INVALID_IDE_FILE_PATH"
    missing_root = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={
            "source": "ide_vscode",
            "project_root": str(tmp_path / "missing-root"),
            "file_path": "A.java",
            "text": "class A {}",
        },
    )
    assert missing_root.status_code == 422
    assert _error(missing_root)["code"] == "INVALID_PROJECT_ROOT"
    bad_selection = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={
            "source": "ide_vscode",
            "project_root": str(project),
            "file_path": file_path,
            "text": JAVA_WITH_TX,
            "selection": [1, 99],
        },
    )
    # 同步快照构建阶段即可拒绝越界选区
    assert bad_selection.status_code == 422
    assert _error(bad_selection)["code"] == "INVALID_LINE_RANGE"
    client.close()


def test_scan_cancel_timeout_expiry_and_recovery(tmp_path, monkeypatch):
    project = _project(tmp_path)
    store = SqliteReviewStore(tmp_path / "manager.db")
    manager = ScanManager(
        store,
        lambda live: None,
        limits=ScanLimits(source_cache_ttl_s=30.0),
        default_timeout_s=5.0,
    )
    try:
        started = time.monotonic()
        created = manager.create_local_scan(str(project / "src"), rules=["TX-001"])
        scan_id = created["scan_id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            current = manager.get_scan(scan_id)
            if current and current["status"] == "completed":
                break
            time.sleep(0.02)
        finished = manager.get_scan(scan_id)
        assert finished["status"] == "completed"
        assert finished["source_available"] is True
        assert time.monotonic() - started < 5
        manager.cleanup_expired(now=datetime.now(timezone.utc) + timedelta(seconds=60))
        expired = manager.get_scan(scan_id)
        assert expired["source_available"] is False
        assert expired["source_cleaned"] is True
        with pytest.raises(ScanError) as exc_info:
            manager.get_code_chunk(scan_id, "src/main/java/com/demo/OrderServiceImpl.java")
        assert exc_info.value.code == "SOURCE_EXPIRED"

        # 取消运行中的扫描：清理源码、保留取消事件。
        def slow_scan(snapshot, **kwargs):
            for _ in range(300):
                kwargs["cancel_check"]()
                time.sleep(0.01)
            raise AssertionError("unreachable")

        monkeypatch.setattr(manager_module, "scan_snapshot", slow_scan)
        created = manager.create_local_scan(str(project / "src"), rules=["TX-001"])
        cancel_id = created["scan_id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            current = manager.get_scan(cancel_id)
            if current["status"] == "scanning":
                break
            time.sleep(0.01)
        cancelled = manager.cancel_scan(cancel_id)
        assert cancelled["cancel_requested"] is True
        deadline = time.time() + 5
        while time.time() < deadline:
            final = manager.get_scan(cancel_id)
            if final["status"] == "cancelled":
                break
            time.sleep(0.01)
        final = manager.get_scan(cancel_id)
        assert final["status"] == "cancelled"
        assert final["cancelled"] is True
        assert final["source_available"] is False
        assert final["source_cleaned"] is True
        assert final["expires_at"] == ""
        with pytest.raises(ScanError) as exc_info:
            manager.get_code_chunk(cancel_id, "src/main/java/com/demo/OrderServiceImpl.java")
        assert exc_info.value.code == "SOURCE_EXPIRED"
        buffer = manager.get_event_buffer(cancel_id)
        assert buffer is not None and buffer.closed
        events, _ = buffer.replay(0)
        assert any(event.event == "scan_cancelled" for event in events)
        assert manager.cancel_scan(cancel_id)["status"] == "cancelled"

        # 超时：转为 failed / SCAN_TIMEOUT 并清理源码。
        created = manager.create_local_scan(str(project / "src"), rules=["TX-001"], timeout_s=0.05)
        timeout_id = created["scan_id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            final = manager.get_scan(timeout_id)
            if final["status"] == "failed":
                break
            time.sleep(0.01)
        final = manager.get_scan(timeout_id)
        assert final["status"] == "failed"
        assert final["error"]["code"] == "SCAN_TIMEOUT"
        assert final["source_available"] is False
        assert final["source_cleaned"] is True
        timeout_buffer = manager.get_event_buffer(timeout_id)
        assert timeout_buffer is not None and timeout_buffer.closed
        events, _ = timeout_buffer.replay(0)
        assert any(event.event == "error" and event.data.get("code") == "SCAN_TIMEOUT" for event in events), [event.to_dict() for event in events]
    finally:
        manager.close()

    # 数据库迁移与中断扫描恢复：旧版本库自动补 scan_runs。
    db_path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
    database = Database(db_path)
    database.initialize()
    with database.connection() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 6
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "scan_runs" in tables
    repository = ReviewRepository(database=database)
    repository.save_scan_run(
        "scan-interrupted",
        source="local_folder",
        scope="folder",
        revision="working-tree",
        status="scanning",
        mode="rules_fast",
        created_at="2026-01-01T00:00:00Z",
        summary={"scan": {"repo": "demo"}, "files": []},
    )
    interrupted = repository.mark_unfinished_scans_failed(finished_at="2026-01-01T00:01:00Z")
    assert interrupted == ["scan-interrupted"]
    row = repository.get_scan_run("scan-interrupted")
    assert row["status"] == "failed"
    assert row["summary"]["interrupted"] is True
    assert repository.get_scan_run("scan-missing") is None
    assert repository.update_scan_run("scan-missing", status="failed") is False
    recovered_store = SqliteReviewStore(db_path)
    manager3 = ScanManager(recovered_store, lambda live: None)
    try:
        persisted = manager3.get_scan("scan-interrupted")
        assert persisted is not None
        assert persisted["status"] == "failed"
        assert persisted["interrupted"] is True
        assert persisted["source_available"] is False
        assert persisted["source_cleaned"] is True
    finally:
        manager3.close()
        recovered_store.close()
        database.close()
