"""T4-5 单元测试：MCP 适配层在不启动子进程的情况下覆盖注册、参数映射与入口错误处理。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from repoguard.tools import mcp_server
from repoguard.tools.repo_tools import ToolInitError


class _RecordingTools:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def execute_json(self, name: str, arguments: dict) -> str:
        self.calls.append((name, arguments))
        return json.dumps({"ok": True, "name": name, "arguments": arguments})


def test_mcp_server_registers_five_tools_and_forwards_optional_arguments():
    fake = _RecordingTools()
    server = mcp_server.create_mcp_server(fake, name="repoguard-test")
    registered = server._tool_manager._tools
    assert set(registered) == {"git_diff", "read_file", "query_ast", "run_rule", "search_code"}
    assert all(tool.description for tool in registered.values())

    assert json.loads(registered["git_diff"].fn("base", "head")) == {
        "ok": True,
        "name": "git_diff",
        "arguments": {"base": "base", "head": "head"},
    }
    registered["read_file"].fn("src/A.java")
    registered["read_file"].fn("src/A.java", 2, 5)
    registered["query_ast"].fn("src/A.java")
    registered["query_ast"].fn("src/A.java", "Demo.run")
    registered["run_rule"].fn("TX-001", "src/A.java")
    registered["search_code"].fn("事务", 3)

    assert fake.calls == [
        ("git_diff", {"base": "base", "head": "head"}),
        ("read_file", {"path": "src/A.java", "start": 1}),
        ("read_file", {"path": "src/A.java", "start": 2, "end": 5}),
        ("query_ast", {"file_path": "src/A.java"}),
        ("query_ast", {"file_path": "src/A.java", "symbol": "Demo.run"}),
        ("run_rule", {"rule_id": "TX-001", "file_path": "src/A.java"}),
        ("search_code", {"query": "事务", "k": 3}),
    ]


def test_mcp_server_main_parses_args_and_reports_init_errors(monkeypatch, capsys):
    captured: dict = {}

    def fake_run(repo_root, *, cache_dir=None, audit_log=None):
        captured["run"] = (repo_root, cache_dir, audit_log)

    monkeypatch.setattr(mcp_server, "run_mcp_server_stdio", fake_run)
    assert mcp_server.main(["--repo-root", "repo", "--cache-dir", "cache", "--audit-log", "a.jsonl"]) == 0
    assert captured["run"] == ("repo", "cache", "a.jsonl")

    def failing_run(*args, **kwargs):
        raise ToolInitError("bad repository root")

    monkeypatch.setattr(mcp_server, "run_mcp_server_stdio", failing_run)
    assert mcp_server.main([]) == 1
    assert "bad repository root" in capsys.readouterr().err


def test_run_mcp_server_stdio_wires_tools_and_transport(monkeypatch, tmp_path):
    events: dict = {}

    class FakeAuditLog:
        def __init__(self, *, path=None):
            self.path = path
            events["audit_path"] = path
            events["audit_instance"] = self

    class FakeUserTools:
        def __init__(self, repo_root, *, cache_dir=None, audit_log=None):
            self.args = (repo_root, cache_dir, audit_log)
            events["tools"] = self

    class FakeServer:
        def run(self, *, transport):
            events["transport"] = transport

    created: dict = {}

    def fake_create(tools):
        created["tools"] = tools
        return FakeServer()

    monkeypatch.setattr(mcp_server, "AuditLog", FakeAuditLog)
    monkeypatch.setattr(mcp_server, "RepoGuardTools", FakeUserTools)
    monkeypatch.setattr(mcp_server, "create_mcp_server", fake_create)

    audit = SimpleNamespace(name="audit")
    mcp_server.run_mcp_server_stdio(tmp_path, cache_dir="cfg", audit_log=audit)
    assert events["audit_path"] is audit
    assert events["tools"].args == (tmp_path, "cfg", events["audit_instance"])
    assert created["tools"] is events["tools"]
    assert events["transport"] == "stdio"
