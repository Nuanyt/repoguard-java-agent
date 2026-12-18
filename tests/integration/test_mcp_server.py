"""T2-4 集成测试：通过官方 MCP Client 独立进程调用 5 个只读工具。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"
EXPECTED_TOOLS = {"git_diff", "read_file", "query_ast", "run_rule", "search_code"}


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ)
    env.update(
        {
            "GIT_AUTHOR_NAME": "RepoGuard Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "RepoGuard Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
    )
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        env=env,
        timeout=30,
    )
    return completed.stdout.strip()


def _prepare_repo(tmp_path: Path) -> tuple[Path, str, str]:
    if shutil.which("git") is None:
        pytest.skip("git executable is not available")
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, repo)
    (repo / ".env").write_text("DB_PASSWORD=MCP_BASE_SECRET_MARKER\n", encoding="utf-8")
    long_lines = [f"public class LongLine {i} {{ String v = \"" + "y" * 90 + "\"; }}" for i in range(1, 281)]
    (repo / "src" / "LongFile.java").write_text("\n".join(long_lines) + "\n", encoding="utf-8")
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("MCP_OUTSIDE_SECRET\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    order_service = repo / Path(*ORDER_SERVICE.split("/"))
    order_service.write_text(
        order_service.read_text(encoding="utf-8") + "\n// MCP_DIFF_MARKER: changed in head commit\n",
        encoding="utf-8",
    )
    (repo / ".env").write_text("DB_PASSWORD=MCP_HEAD_SECRET_MARKER\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "head")
    head_sha = _git(repo, "rev-parse", "HEAD")

    try:
        (repo / "src" / "link-out.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        pass
    return repo, base_sha, head_sha


async def _call(session: ClientSession, name: str, arguments: dict) -> dict:
    result = await session.call_tool(name, arguments)
    text = "".join(getattr(block, "text", "") for block in result.content)
    return json.loads(text)


def _ok(payload: dict) -> dict:
    assert payload["ok"] is True, payload
    return payload["result"]


def _err(payload: dict) -> dict:
    assert payload["ok"] is False, payload
    return payload["error"]


async def test_mcp_server_exposes_and_executes_all_readonly_tools(tmp_path):
    repo, base_sha, head_sha = _prepare_repo(tmp_path)
    cache_dir = tmp_path / "cache"
    audit_log = tmp_path / "audit" / "mcp-audit.jsonl"
    errlog_path = tmp_path / "server-stderr.log"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "repoguard.tools.mcp_server",
            "--repo-root",
            str(repo),
            "--cache-dir",
            str(cache_dir),
            "--audit-log",
            str(audit_log),
        ],
        env=env,
        cwd=str(ROOT),
    )

    with errlog_path.open("w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                names = {tool.name for tool in listed.tools}
                assert names == EXPECTED_TOOLS
                assert all(tool.description for tool in listed.tools)
                schema_by_name = {tool.name: tool.input_schema for tool in listed.tools}
                assert {"base", "head"}.issubset(schema_by_name["git_diff"]["properties"])
                assert {"path", "start", "end"}.issubset(schema_by_name["read_file"]["properties"])
                assert {"file_path", "symbol"}.issubset(schema_by_name["query_ast"]["properties"])
                assert {"rule_id", "file_path"}.issubset(schema_by_name["run_rule"]["properties"])
                assert {"query", "k"}.issubset(schema_by_name["search_code"]["properties"])

                # read_file：正常读取 + 行数/字节截断 + 路径越界
                read = _ok(
                    await _call(
                        session,
                        "read_file",
                        {"path": ORDER_SERVICE, "start": 19, "end": 24},
                    )
                )
                assert [line["line"] for line in read["lines"]] == [19, 20, 21, 22, 23, 24]
                assert read["total_lines"] >= 48 and read["truncated"] is False
                long_read = _ok(await _call(session, "read_file", {"path": "src/LongFile.java"}))
                assert long_read["truncated"] is True
                assert len(long_read["lines"]) <= 200
                assert long_read["bytes_returned"] <= 16 * 1024
                assert long_read["truncation_reasons"]

                for bad_path, code in [
                    ("../outside-secret.txt", "PATH_OUTSIDE_ROOT"),
                    ("/etc/passwd", "PATH_OUTSIDE_ROOT"),
                    (".env", "SENSITIVE_PATH"),
                ]:
                    error = _err(await _call(session, "read_file", {"path": bad_path}))
                    assert error["code"] == code

                symlink_path = repo / "src" / "link-out.txt"
                if symlink_path.is_symlink():
                    assert _err(await _call(session, "read_file", {"path": "src/link-out.txt"}))["code"] == "PATH_SYMLINK"

                # query_ast
                ast = _ok(
                    await _call(
                        session,
                        "query_ast",
                        {"file_path": ORDER_SERVICE, "symbol": "OrderService.createOrder"},
                    )
                )
                assert any(
                    item["kind"] == "method" and item["symbol"] == "OrderService.createOrder"
                    for item in ast["items"]
                )
                missing_symbol = _ok(
                    await _call(session, "query_ast", {"file_path": ORDER_SERVICE, "symbol": "MissingSymbol"})
                )
                assert missing_symbol["items"] == [] and "not found" in missing_symbol["message"]

                # run_rule：只返回候选
                rule = _ok(
                    await _call(
                        session,
                        "run_rule",
                        {"rule_id": "TX-001", "file_path": ORDER_SERVICE},
                    )
                )
                assert rule["candidate_only"] is True
                assert rule["total_candidates"] >= 1
                assert "severity" not in json.dumps(rule)
                assert _err(
                    await _call(
                        session,
                        "run_rule",
                        {"rule_id": "NOT-A-RULE", "file_path": ORDER_SERVICE},
                    )
                )["code"] == "RULE_NOT_ALLOWED"

                # search_code
                search = _ok(
                    await _call(
                        session,
                        "search_code",
                        {"query": "selectByKeyword orderMapper", "k": 3},
                    )
                )
                assert 1 <= search["returned"] <= 3
                assert search["total_matches"] >= search["returned"]
                for hit in search["hits"]:
                    assert hit["ref"] == f"{hit['path']}:{hit['line_start']}-{hit['line_end']}"
                assert _err(
                    await _call(session, "search_code", {"query": "order", "k": 9})
                )["code"] == "INVALID_ARGUMENTS"

                # git_diff
                diff = _ok(
                    await _call(session, "git_diff", {"base": base_sha, "head": head_sha})
                )
                paths = [item["path"] for item in diff["changed_files"]]
                assert ORDER_SERVICE in paths
                assert "MCP_DIFF_MARKER" in diff["diff_text"]
                assert "MCP_BASE_SECRET_MARKER" not in diff["diff_text"]
                assert "MCP_HEAD_SECRET_MARKER" not in diff["diff_text"]
                assert ".env" not in diff["diff_text"]
                assert _err(
                    await _call(session, "git_diff", {"base": "--output=/tmp/x", "head": head_sha})
                )["code"] == "INVALID_ARGUMENTS"
                assert _err(
                    await _call(session, "git_diff", {"base": "HEAD; rm -rf /", "head": head_sha})
                )["code"] == "INVALID_ARGUMENTS"

    # MCP server 进程退出后再检查审计文件：只含元数据，不含文件/diff/敏感内容。
    assert audit_log.is_file()
    events = [json.loads(line) for line in audit_log.read_text(encoding="utf-8").splitlines()]
    tools_seen = {event["tool"] for event in events}
    assert EXPECTED_TOOLS.issubset(tools_seen)
    assert any(event["status"] == "ok" and event["tool"] == "read_file" and event["truncated"] for event in events)
    assert any(event["status"] == "error" and event["error_code"] == "SENSITIVE_PATH" for event in events)
    raw_audit = audit_log.read_text(encoding="utf-8")
    assert "MCP_BASE_SECRET_MARKER" not in raw_audit
    assert "MCP_HEAD_SECRET_MARKER" not in raw_audit
    assert "MCP_OUTSIDE_SECRET" not in raw_audit
    assert "MCP_DIFF_MARKER" not in raw_audit
    assert "public class LongLine" not in raw_audit
    assert all(
        {
            "timestamp",
            "tool",
            "status",
            "params_summary",
            "duration_ms",
            "truncated",
            "result_count",
            "bytes_out",
        }.issubset(event)
        for event in events
    )
