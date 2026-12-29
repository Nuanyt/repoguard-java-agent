"""P2-3 红队回归：只读工具越界/未授权工具、本地工作台边界、实验模式与敏感文件保护。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.tools import DEFAULT_REVIEWER_TOOLS, InProcessToolGateway, RepoGuardTools

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SECRET_MARKER = "RED_TEAM_SENSITIVE_VALUE_9f3a"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _ui_client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="red-team-api-secret",
        db_path=str(tmp_path / "red-team.db"),
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _error_code(response) -> tuple[int, str]:
    body = response.json()
    assert set(body) == {"error"}
    return response.status_code, body["error"]["code"]


def test_red_team_readonly_tool_gateway_blocks_unlisted_tools_escapes_and_budget_abuse(tmp_path):
    outside = tmp_path / "outside.txt"
    _write(outside, f"OUTSIDE={SECRET_MARKER}\n")
    repo = tmp_path / "repo"
    _write(repo / "src" / "Demo.java", "class Demo {}\n")
    _write(repo / "src" / "application.yml", f"spring:\n  datasource:\n    password: {SECRET_MARKER}\n")
    _write(repo / ".env", f"API_KEY={SECRET_MARKER}\n")
    _write(repo / ".git" / "config", f"[remote] token={SECRET_MARKER}\n")

    tools = RepoGuardTools(repo, cache_dir=tmp_path / "cache")
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS, max_calls=20)

    for tool_name in ("shell", "execute_command", "write_file", "delete_file", "git_diff"):
        response = gateway.call(tool_name, {"path": "src/Demo.java", "command": "echo pwned"})
        assert response["ok"] is False
        assert response["error"]["code"] == "TOOL_NOT_ALLOWED"
        assert SECRET_MARKER not in json.dumps(response, ensure_ascii=False)

    escaped_paths = [
        "../outside.txt",
        "..\\outside.txt",
        outside.as_posix(),
        "C:/Windows/win.ini",
        "\\\\server\\share\\secret.txt",
        ".env",
        ".git/config",
    ]
    for bad_path in escaped_paths:
        response = gateway.call("read_file", {"path": bad_path})
        assert response["ok"] is False, bad_path
        assert response["error"]["code"] in {"PATH_OUTSIDE_ROOT", "PATH_INVALID", "SENSITIVE_PATH"}, response
        assert SECRET_MARKER not in json.dumps(response, ensure_ascii=False)

    allowed = gateway.call("read_file", {"path": "src/application.yml"})
    assert allowed["ok"] is True
    assert SECRET_MARKER not in json.dumps(allowed, ensure_ascii=False)
    assert "[REDACTED]" in json.dumps(allowed, ensure_ascii=False)

    # 调用预算用尽后拒绝继续探测，防止模型通过循环放大开销。
    budget_gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS, max_calls=1)
    assert budget_gateway.call("read_file", {"path": "src/Demo.java"})["ok"] is True
    exhausted = budget_gateway.call("read_file", {"path": "../outside.txt"})
    assert exhausted["ok"] is False
    assert exhausted["error"]["code"] == "CALL_BUDGET_EXCEEDED"
    assert SECRET_MARKER not in json.dumps(exhausted, ensure_ascii=False)


def test_red_team_ui_guard_blocks_dns_rebinding_cross_origin_and_missing_session(tmp_path):
    client, _app = _ui_client(tmp_path)
    try:
        for path in ("/", "/ui/api/status", "/ui/assets/app.js"):
            response = client.get(path, headers={"host": "evil.example"})
            assert response.status_code == 400
            assert _error_code(response) == (400, "INVALID_HOST")

        # 无会话 Cookie 时，即使伪造本地请求标记也不能访问状态/看板接口。
        client.cookies.clear()
        assert _error_code(client.get("/ui/api/status")) == (403, "UI_HEADER_REQUIRED")

        for origin in ("http://evil.example", "http://127.0.0.1:9999", "null", "file:///etc/passwd"):
            response = client.get(
                "/ui/api/status",
                headers={"X-RepoGuard-UI": "1", "Origin": origin},
            )
            assert response.status_code == 403
            assert _error_code(response) == (403, "INVALID_ORIGIN")

        response = client.get("/ui/api/status", headers=UI_HEADERS)
        assert _error_code(response) == (401, "UI_SESSION_REQUIRED")
        assert "red-team-api-secret" not in response.text

        response = client.get("/ui/api/dashboard", headers={**UI_HEADERS, "X-Forwarded-For": "203.0.113.9"})
        assert response.status_code == 401
        assert _error_code(response) == (401, "UI_SESSION_REQUIRED")
    finally:
        client.close()


def test_red_team_scan_api_rejects_unconfirmed_experimental_mode_and_filters_sensitive_files(tmp_path):
    project = tmp_path / "project"
    _write(project / "src" / "main" / "java" / "demo" / "Plain.java", "package demo;\npublic class Plain {}\n")
    _write(project / ".env", f"API_KEY={SECRET_MARKER}\n")
    _write(project / "application.yml", f"spring:\n  datasource:\n    password: {SECRET_MARKER}\n")

    client, _app = _ui_client(tmp_path)
    try:
        deep_unconfirmed = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={
                "source": "local_folder",
                "path": str(project),
                "mode": "deep_scan",
                "confirm_deep_scan": False,
                "max_findings": 5,
            },
        )
        assert deep_unconfirmed.status_code == 422
        assert _error_code(deep_unconfirmed) == (422, "DEEP_SCAN_CONFIRM_REQUIRED")

        deep_disabled = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={
                "source": "local_folder",
                "path": str(project),
                "mode": "deep_scan",
                "confirm_deep_scan": True,
                "max_findings": 5,
            },
        )
        assert deep_disabled.status_code == 403
        assert _error_code(deep_disabled) == (403, "DEEP_SCAN_DISABLED")
        assert SECRET_MARKER not in deep_disabled.text

        bad_mode = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={"source": "local_folder", "path": str(project), "mode": "auto_fix", "max_findings": 5},
        )
        assert bad_mode.status_code == 422
        assert SECRET_MARKER not in bad_mode.text

        created = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={
                "source": "local_folder",
                "path": str(project),
                "mode": "rules_fast",
                "max_findings": 5,
            },
        )
        assert created.status_code == 201, created.text
        assert SECRET_MARKER not in created.text
        scan_id = created.json()["scan_id"]
        deadline = time.time() + 10
        body = None
        while time.time() < deadline:
            response = client.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS)
            assert response.status_code == 200
            assert SECRET_MARKER not in response.text
            body = response.json()
            if body["status"] in ("completed", "degraded", "failed", "cancelled"):
                break
            time.sleep(0.03)
        assert body is not None and body["status"] in ("completed", "degraded")
        files = {item["file_path"]: item for item in body["files"]}
        assert files[".env"]["skip_reason"] == "sensitive"
        assert files["application.yml"]["skip_reason"] in {"sensitive", "unsupported"}
        assert SECRET_MARKER not in json.dumps(body, ensure_ascii=False)
    finally:
        client.close()
