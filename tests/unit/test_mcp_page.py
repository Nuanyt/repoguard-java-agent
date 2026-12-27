"""P2 MCP 配置助手：单一事实来源、固定 stdio 命令、仓库校验、只读自检与路由安全。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.tools.mcp_server import MCP_TOOL_DEFINITIONS, MCP_TOOL_NAMES, SERVER_NAME
from repoguard.ui import mcp_page
from repoguard.ui.mcp_page import (
    MCPConfigAssistant,
    MCPPageError,
    build_mcp_client_config,
    build_mcp_server_command,
    run_stdio_self_check,
)

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SECRET_MARKER = "MCP_SECRET_CONTENT_MUST_NOT_LEAK"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src" / "main" / "java" / "com" / "demo").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "main" / "java" / "com" / "demo" / "App.java").write_text(
        "package com.demo;\nclass App { String name = \"repoguard\"; }\n",
        encoding="utf-8",
    )
    (repo / ".env").write_text(f"REPOGUARD_SECRET={SECRET_MARKER}\n", encoding="utf-8")
    return repo


def _ok_runner(seen: list[tuple[Path, float]] | None = None, **overrides):
    def runner(repo_root: Path, timeout_s: float):
        if seen is not None:
            seen.append((repo_root, timeout_s))
        payload = {
            "server_name": SERVER_NAME,
            "protocol_version": "2025-06-18",
            "tools": list(MCP_TOOL_NAMES),
            "call_ok": True,
            "result_chars": 42,
            # 不应被摘要接口透传的任何原始内容/路径。
            "content": f"source {SECRET_MARKER} C:/secret/path/.env",
            "stderr": f"stderr {SECRET_MARKER}",
            "path": "C:/secret/path/.env",
        }
        payload.update(overrides)
        return payload

    return runner


def test_mcp_config_matches_single_source_tools_and_fixed_stdio_command(tmp_path):
    repo = _repo(tmp_path)
    resolved = repo.resolve()
    command = build_mcp_server_command(resolved)
    assert command == [sys.executable, "-m", "repoguard", "mcp", "--repo-root", str(resolved)]
    config = build_mcp_client_config(resolved)
    assert config == {
        "mcpServers": {
            SERVER_NAME: {
                "command": sys.executable,
                "args": ["-m", "repoguard", "mcp", "--repo-root", str(resolved)],
                "transport": "stdio",
            }
        }
    }

    assistant = MCPConfigAssistant(tmp_path)
    payload = assistant.config_payload(str(repo))
    assert payload["schema_version"] == 1
    assert payload["server_name"] == SERVER_NAME
    assert payload["transport"] == "stdio"
    assert payload["repo_root"] == str(resolved)
    assert payload["python_executable"] == sys.executable
    assert payload["command"] == command
    assert payload["config"] == config
    assert json.loads(payload["config_json"]) == config
    assert payload["snippet"] == payload["config_json"]
    assert payload["copyable"] is True

    # 工具列表与 MCP server 定义完全一致，且是副本。
    assert len(MCP_TOOL_DEFINITIONS) == 5
    assert payload["tool_count"] == len(MCP_TOOL_DEFINITIONS) == 5
    assert payload["tool_names"] == list(MCP_TOOL_NAMES)
    assert [tool["name"] for tool in payload["tools"]] == list(MCP_TOOL_NAMES)
    for tool in payload["tools"]:
        definition = next(item for item in MCP_TOOL_DEFINITIONS if item["name"] == tool["name"])
        assert tool["description"] == definition["description"]
        assert tool["read_only"] is True
    assert set(payload["tool_names"]) == {
        "git_diff",
        "read_file",
        "query_ast",
        "run_rule",
        "search_code",
    }
    payload["tools"][0]["name"] = "mutated"
    assert assistant.tools()[0]["name"] == MCP_TOOL_NAMES[0]

    instructions = "\n".join(payload["instructions"])
    assert "stdio" in instructions
    assert "标准输入输出" in instructions
    security = "\n".join(payload["security_notes"])
    assert "stdio" in security
    assert "只读" in security
    assert "公网" in instructions

    # 相对路径基于项目根目录解析；空值默认项目根目录。
    relative = assistant.config_payload("repo")
    assert relative["repo_root"] == str(resolved)
    default_payload = assistant.config_payload("")
    assert default_payload["repo_root"] == str(tmp_path.resolve())
    assert default_payload["command"] == build_mcp_server_command(tmp_path.resolve())


def test_mcp_repo_root_validation_without_path_leaks(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    assistant = MCPConfigAssistant(tmp_path)
    missing_path = str(tmp_path / "secret-missing-dir")
    with pytest.raises(MCPPageError) as exc_info:
        assistant.config_payload(missing_path)
    assert exc_info.value.code == "REPO_ROOT_NOT_FOUND"
    assert "secret-missing-dir" not in exc_info.value.message
    assert SECRET_MARKER not in exc_info.value.message

    file_path = tmp_path / "secret-file.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(MCPPageError) as exc_info:
        assistant.config_payload(str(file_path))
    assert exc_info.value.code == "REPO_ROOT_NOT_FOUND"
    assert "secret-file.txt" not in exc_info.value.message

    for bad in ("bad\npath", "bad\x00path", "bad\tpath", "x" * 4097, 123, object()):
        with pytest.raises(MCPPageError) as exc_info:
            assistant.config_payload(bad)
        assert exc_info.value.code == "INVALID_REPO_ROOT"

    real_access = mcp_page.os.access
    monkeypatch.setattr(
        mcp_page.os,
        "access",
        lambda path, mode: False if Path(path) == repo.resolve() else real_access(path, mode),
    )
    with pytest.raises(MCPPageError) as exc_info:
        assistant.config_payload(str(repo))
    assert exc_info.value.code == "REPO_ROOT_NOT_READABLE"
    assert str(repo) not in exc_info.value.message


def test_mcp_self_check_success_mismatch_failure_timeout_and_no_content_leak(tmp_path):
    repo = _repo(tmp_path)
    resolved = repo.resolve()
    seen: list[tuple[Path, float]] = []
    assistant = MCPConfigAssistant(tmp_path, self_check_runner=_ok_runner(seen))
    result = assistant.self_check(str(repo))
    assert result["success"] is True
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["category"] is None
    assert result["repo_root"] == str(resolved)
    assert result["server_name"] == SERVER_NAME
    assert result["protocol_version"] == "2025-06-18"
    assert result["transport"] == "stdio"
    assert result["tools"] == list(MCP_TOOL_NAMES)
    assert result["tool_count"] == 5
    assert result["expected_tool_count"] == 5
    assert result["tools_match"] is True
    assert result["checked_tool"] == "search_code"
    assert result["call_ok"] is True
    assert result["result_chars"] == 42
    assert result["latency_ms"] >= 0
    assert "initialize" in result["message"] and "list_tools" in result["message"]
    assert result["error"] is None
    serialized = json.dumps(result, ensure_ascii=False)
    assert SECRET_MARKER not in serialized
    assert "C:/secret" not in serialized
    assert "source " not in serialized
    assert "stderr" not in serialized
    assert seen and seen[0][0] == resolved and seen[0][1] == 20.0

    # 超时参数被限制在 [1, 60] 秒。
    assistant.self_check(str(repo), timeout_s=0.001)
    assistant.self_check(str(repo), timeout_s=999)
    assert seen[-2][1] == 1.0
    assert seen[-1][1] == 60.0

    # 只读调用失败。
    failed_tool = MCPConfigAssistant(
        tmp_path, self_check_runner=_ok_runner(call_ok=False)
    ).self_check(str(repo))
    assert failed_tool["success"] is False
    assert failed_tool["call_ok"] is False
    assert failed_tool["error"]["code"] == "MCP_SELF_CHECK_TOOL_FAILED"
    assert failed_tool["error"]["status_code"] == 502
    assert SECRET_MARKER not in json.dumps(failed_tool, ensure_ascii=False)

    # 工具列表不一致。
    mismatch = MCPConfigAssistant(
        tmp_path,
        self_check_runner=_ok_runner(tools=["git_diff", "read_file", "search_code"]),
    ).self_check(str(repo))
    assert mismatch["success"] is False
    assert mismatch["error"]["code"] == "MCP_TOOL_MISMATCH"
    assert mismatch["details"] == {"expected_count": 5, "actual_count": 3}
    assert "tools_match" not in mismatch
    assert "tools" not in mismatch

    # 自检超时/异常均返回分类错误，不泄露异常文本或路径。
    def timeout_runner(root: Path, timeout: float):
        raise MCPPageError("MCP_SELF_CHECK_TIMEOUT", "MCP 只读自检超时，已终止子进程", status_code=504)

    timeout_result = MCPConfigAssistant(tmp_path, self_check_runner=timeout_runner).self_check(str(repo))
    assert timeout_result["success"] is False
    assert timeout_result["error"]["code"] == "MCP_SELF_CHECK_TIMEOUT"
    assert timeout_result["error"]["status_code"] == 504
    assert timeout_result["category"] == "self_check_error"

    def exploding_runner(root: Path, timeout: float):
        raise RuntimeError(f"boom {SECRET_MARKER} {root} C:/secret/path")

    exploded = MCPConfigAssistant(tmp_path, self_check_runner=exploding_runner).self_check(str(repo))
    assert exploded["success"] is False
    assert exploded["error"]["code"] == "MCP_SELF_CHECK_FAILED"
    assert exploded["message"] == "MCP 只读自检失败，请检查本地服务与仓库索引配置"
    serialized = json.dumps(exploded, ensure_ascii=False)
    assert SECRET_MARKER not in serialized
    assert "C:/secret" not in serialized
    assert "boom" not in serialized

    # snapshot 同时返回配置与自检摘要。
    snapshot = assistant.snapshot(str(repo))
    assert snapshot["config"] == build_mcp_client_config(resolved)
    assert snapshot["self_check"]["success"] is True
    assert SECRET_MARKER not in json.dumps(snapshot, ensure_ascii=False)


def test_mcp_routes_auth_config_tools_self_check_and_errors(tmp_path):
    repo = _repo(tmp_path)
    resolved = repo.resolve()
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-api-secret-key",
        db_path=str(tmp_path / "mcp.db"),
    )
    app = create_app(
        settings,
        store=InMemoryReviewStore(),
        enable_ui=True,
        project_root=tmp_path,
        environ={},
    )
    seen: list[tuple[Path, float]] = []
    app.state.mcp_assistant = MCPConfigAssistant(tmp_path, self_check_runner=_ok_runner(seen))
    client = TestClient(app, base_url=UI_BASE)
    try:
        assert client.get("/ui/api/mcp").status_code in (401, 403)
        assert client.get("/ui/api/mcp/config").status_code in (401, 403)
        assert client.get("/ui/api/mcp/tools").status_code in (401, 403)
        assert client.post("/ui/api/mcp/config", json={}).status_code in (401, 403)
        assert client.post("/ui/api/mcp/self-check", json={}).status_code in (401, 403)

        assert client.get("/").status_code == 200

        page = client.get("/ui/api/mcp", params={"repo_root": str(repo)}, headers=UI_HEADERS)
        assert page.status_code == 200, page.text
        assert page.headers["cache-control"] == "no-store"
        body = page.json()
        assert body["repo_root"] == str(resolved)
        assert body["command"] == [sys.executable, "-m", "repoguard", "mcp", "--repo-root", str(resolved)]
        assert body["tool_count"] == 5
        assert body["tool_names"] == list(MCP_TOOL_NAMES)
        assert SECRET_MARKER not in page.text

        config_response = client.get(
            "/ui/api/mcp/config", params={"repo_root": str(repo)}, headers=UI_HEADERS
        )
        assert config_response.status_code == 200
        assert config_response.json()["config"] == build_mcp_client_config(resolved)

        tools_response = client.get("/ui/api/mcp/tools", headers=UI_HEADERS)
        assert tools_response.status_code == 200
        assert tools_response.headers["cache-control"] == "no-store"
        tools_body = tools_response.json()
        assert tools_body["server_name"] == SERVER_NAME
        assert tools_body["transport"] == "stdio"
        assert tools_body["tool_count"] == 5
        assert [item["name"] for item in tools_body["tools"]] == list(MCP_TOOL_NAMES)
        assert all(item["read_only"] is True for item in tools_body["tools"])

        # POST config 支持 repo_root/repo/path 别名与默认根目录。
        for payload in ({"repo_root": str(repo)}, {"repo": str(repo)}, {"path": str(repo)}):
            posted = client.post("/ui/api/mcp/config", headers=UI_HEADERS, json=payload)
            assert posted.status_code == 200, posted.text
            assert posted.json()["repo_root"] == str(resolved)
        default_post = client.post("/ui/api/mcp/config", headers=UI_HEADERS, json={})
        assert default_post.status_code == 200
        assert default_post.json()["repo_root"] == str(tmp_path.resolve())

        # 自检成功摘要：200，不包含原始内容/路径。
        checked = client.post(
            "/ui/api/mcp/self-check",
            headers=UI_HEADERS,
            json={"repo_root": str(repo), "timeout_s": 5},
        )
        assert checked.status_code == 200, checked.text
        assert checked.headers["cache-control"] == "no-store"
        checked_body = checked.json()
        assert checked_body["success"] is True
        assert checked_body["tool_count"] == 5
        assert checked_body["checked_tool"] == "search_code"
        assert seen[-1][1] == 5.0
        assert SECRET_MARKER not in checked.text
        assert "C:/secret" not in checked.text

        alias_checked = client.post(
            "/ui/api/mcp/check", headers=UI_HEADERS, json={"repo": str(repo)}
        )
        assert alias_checked.status_code == 200
        assert alias_checked.json()["success"] is True

        # 校验错误映射统一错误载荷且不回显路径。
        unknown = client.post(
            "/ui/api/mcp/config", headers=UI_HEADERS, json={"command": "whoami"}
        )
        assert unknown.status_code == 422
        assert unknown.json()["error"]["code"] == "UNKNOWN_MCP_PARAM"
        non_object = client.post("/ui/api/mcp/config", headers=UI_HEADERS, json=["repo"])
        assert non_object.status_code == 422
        assert non_object.json()["error"]["code"] == "INVALID_MCP_REQUEST"
        unknown_check = client.post(
            "/ui/api/mcp/self-check", headers=UI_HEADERS, json={"shell": True}
        )
        assert unknown_check.status_code == 422
        assert unknown_check.json()["error"]["code"] == "UNKNOWN_MCP_PARAM"
        bad_timeout = client.post(
            "/ui/api/mcp/self-check", headers=UI_HEADERS, json={"repo_root": str(repo), "timeout_s": "fast"}
        )
        assert bad_timeout.status_code == 422
        assert bad_timeout.json()["error"]["code"] == "INVALID_SELF_CHECK_TIMEOUT"

        missing_path = tmp_path / "mcp-secret-missing"
        missing = client.get("/ui/api/mcp", params={"repo_root": str(missing_path)}, headers=UI_HEADERS)
        assert missing.status_code == 422
        assert missing.json()["error"]["code"] == "REPO_ROOT_NOT_FOUND"
        assert "mcp-secret-missing" not in missing.text
        missing_check = client.post(
            "/ui/api/mcp/self-check",
            headers=UI_HEADERS,
            json={"repo_root": str(tmp_path / "secret-file.txt")},
        )
        assert missing_check.status_code == 422
        assert missing_check.json()["error"]["code"] == "REPO_ROOT_NOT_FOUND"

        # 自检失败返回 502 且不回显内容。
        app.state.mcp_assistant = MCPConfigAssistant(
            tmp_path, self_check_runner=_ok_runner(call_ok=False)
        )
        failed = client.post(
            "/ui/api/mcp/self-check", headers=UI_HEADERS, json={"repo_root": str(repo)}
        )
        assert failed.status_code == 502
        assert failed.json()["success"] is False
        assert failed.json()["error"]["code"] == "MCP_SELF_CHECK_TOOL_FAILED"
        assert SECRET_MARKER not in failed.text
        assert "C:/secret" not in failed.text

        # 状态接口暴露 MCP 可用标记。
        status = client.get("/ui/api/status", headers=UI_HEADERS)
        assert status.status_code == 200
        status_body = status.json()
        assert status_body["features"]["mcp_config"] is True
        assert status_body["mcp"]["available"] is True
    finally:
        client.close()


def test_real_stdio_self_check_returns_only_summary(tmp_path):
    repo = _repo(tmp_path)
    result = run_stdio_self_check(repo, timeout_s=30)
    assert result["call_ok"] is True
    assert set(result["tools"]) == set(MCP_TOOL_NAMES)
    assert result["server_name"] == SERVER_NAME
    assert result["result_chars"] > 0
    serialized = json.dumps(result, ensure_ascii=False)
    assert SECRET_MARKER not in serialized
    assert "class App" not in serialized
    assert ".env" not in serialized

    assistant = MCPConfigAssistant(tmp_path)
    self_check = assistant.self_check(repo, timeout_s=30)
    assert self_check["success"] is True, self_check
    assert self_check["tools_match"] is True
    assert self_check["call_ok"] is True
    assert SECRET_MARKER not in json.dumps(self_check, ensure_ascii=False)
