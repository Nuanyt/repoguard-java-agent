"""T2-4 只读工具、路径 jail、上限、审计与 Gateway 单测。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from repoguard.cli import app
from repoguard.index import build_index
from repoguard.tools import (
    ALLOWED_TOOLS,
    DEFAULT_REVIEWER_TOOLS,
    AuditLog,
    InProcessToolGateway,
    RepoGuardTools,
    ToolInitError,
    ToolLimits,
    summarize_params,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"
ORDER_MAPPER_XML = "src/main/resources/mapper/OrderMapper.xml"
ORDER_MAPPER_JAVA = "src/main/java/com/repoguard/fixture/OrderMapper.java"
APP_YML = "src/main/resources/application.yml"


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")


def _make_tools(repo: Path, tmp_path: Path, **kwargs) -> RepoGuardTools:
    kwargs.setdefault("cache_dir", tmp_path / "cache")
    return RepoGuardTools(repo, **kwargs)


def _ok(payload: dict) -> dict:
    assert payload["ok"] is True, payload
    return payload["result"]


def _err(payload: dict) -> dict:
    assert payload["ok"] is False, payload
    return payload["error"]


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


def _make_git_repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str, str]:
    if shutil.which("git") is None:
        pytest.skip("git executable is not available")
    repo = tmp_path / "git-repo"
    repo.mkdir(parents=True, exist_ok=True)
    _write_files(repo, files)
    _git(repo, "init")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    return repo, base, ""


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    _write_files(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


# --------------------------------------------------------------------- 基础与校验


def test_tool_registry_validation_and_init(tmp_path):
    assert ALLOWED_TOOLS == ("git_diff", "read_file", "query_ast", "run_rule", "search_code")
    assert "git_diff" not in DEFAULT_REVIEWER_TOOLS
    with pytest.raises(ToolInitError):
        RepoGuardTools(tmp_path / "missing", cache_dir=tmp_path / "cache")
    with pytest.raises(ValueError):
        ToolLimits(max_read_lines=0)
    with pytest.raises(ValueError):
        _make_tools(FIXTURE_REPO, tmp_path, timeouts={"read_file": 0})
    with pytest.raises(ValueError):
        _make_tools(FIXTURE_REPO, tmp_path, timeouts={"nope": 1})

    tools = _make_tools(FIXTURE_REPO, tmp_path)
    assert _err(tools.execute("unknown", {}))["code"] == "UNKNOWN_TOOL"
    assert _err(tools.execute("read_file", []))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("read_file", {"path": ORDER_SERVICE, "unexpected": 1}))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("read_file", {"path": ORDER_SERVICE, "start": True}))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("read_file", {"path": ORDER_SERVICE, "start": 5, "end": 2}))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("search_code", {"query": "x", "k": 0}))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("search_code", {"query": "x", "k": 9}))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("search_code", {"query": "   ", "k": 1}))["code"] == "INVALID_ARGUMENTS"
    assert _err(tools.execute("query_ast", {"file_path": ORDER_SERVICE, "symbol": ""}))["code"] == "INVALID_ARGUMENTS"


# --------------------------------------------------------------------- read_file


def test_read_file_ranges_and_truncation(tmp_path):
    tools = _make_tools(FIXTURE_REPO, tmp_path)
    result = _ok(tools.execute("read_file", {"path": ORDER_SERVICE, "start": 19, "end": 24}))
    assert result["path"] == ORDER_SERVICE
    assert result["start_line"] == 19 and result["end_line"] == 24
    assert result["total_lines"] >= 48
    assert [line["line"] for line in result["lines"]] == [19, 20, 21, 22, 23, 24]
    assert any("@Transactional" in line["text"] for line in result["lines"])
    assert result["truncated"] is False
    assert result["max_lines"] == 200 and result["max_bytes"] == 16 * 1024

    # 不指定 end：超过 200 行时返回 200 行并标记截断。
    limited = _make_tools(FIXTURE_REPO, tmp_path, limits=ToolLimits(max_read_lines=7))
    result = _ok(limited.execute("read_file", {"path": ORDER_SERVICE}))
    assert result["line_count"] == 7
    assert [line["line"] for line in result["lines"]] == list(range(1, 8))
    assert result["truncated"] is True
    assert result["truncation_reasons"] == ["max_lines"]
    assert result["next_start"] == 8

    # 超出文件末尾但请求范围合法：返回实际内容，不算截断。
    tail = _ok(tools.execute("read_file", {"path": ORDER_SERVICE, "start": 45, "end": 999}))
    assert tail["end_line"] == tail["total_lines"]
    assert tail["truncated"] is False
    beyond = _ok(tools.execute("read_file", {"path": ORDER_SERVICE, "start": 999}))
    assert beyond["lines"] == [] and beyond["truncated"] is False
    assert beyond["start_line"] == 999 and beyond["end_line"] == 998

    # 字节上限：超长单行被裁剪，响应不超过 16KB 上限。
    repo = tmp_path / "big-repo"
    _write_files(
        repo,
        {
            "src/Big.java": "\n".join(f"line {i} " + "x" * 300 for i in range(1, 61)) + "\n",
        },
    )
    small = _make_tools(repo, tmp_path, limits=ToolLimits(max_read_bytes=120))
    clipped = _ok(small.execute("read_file", {"path": "src/Big.java", "start": 1, "end": 10}))
    assert clipped["truncated"] is True
    assert "max_bytes" in clipped["truncation_reasons"]
    assert clipped["bytes_returned"] <= 120
    assert clipped["line_count"] >= 1
    assert clipped["lines"][0]["line"] == 1
    assert sum(len(line["text"].encode("utf-8")) + 1 for line in clipped["lines"]) <= 130

    # 总响应 cap：读取 60 行、每行约 300 字节，返回内容受限。
    normal = _make_tools(repo, tmp_path)
    capped = _ok(normal.execute("read_file", {"path": "src/Big.java"}))
    assert 0 < capped["line_count"] < 60
    assert capped["truncated"] is True
    assert "max_bytes" in capped["truncation_reasons"]
    assert capped["bytes_returned"] <= 16 * 1024


def test_read_file_path_jail_sensitive_binary_and_redaction(tmp_path):
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("OUTSIDE_SECRET_MARKER\n", encoding="utf-8")
    repo = tmp_path / "repo"
    _write_files(
        repo,
        {
            "src/Ok.java": "class Ok {}\n",
            "src/Empty.java": "",
            "src/binary.dat": "abc\u0000def\n",
            "target/Generated.java": "class Generated {}\n",
            ".env": "DB_PASSWORD=ENV_SECRET_MARKER\n",
            "config/application.yml": (
                "spring:\n"
                "  redis:\n"
                "    password: CONFIG_SECRET_MARKER\n"
                "  datasource:\n"
                "    url: jdbc:mysql://user:URL_SECRET_MARKER@localhost/db\n"
                "  transaction:\n"
                "    default-timeout: 30\n"
            ),
        },
    )
    # 非 UTF-8 字节
    (repo / "src" / "gbk.txt").write_bytes(b"\xff\xfe\xfd")
    # 符号链接：若系统不支持创建则跳过该断言。
    symlink_created = False
    try:
        (repo / "src" / "link-out.txt").symlink_to(outside)
        symlink_created = True
    except (OSError, NotImplementedError):
        pass

    tools = _make_tools(repo, tmp_path)

    for bad_path, code in [
        ("../outside-secret.txt", "PATH_OUTSIDE_ROOT"),
        ("/etc/passwd", "PATH_OUTSIDE_ROOT"),
        ("C:/Windows/win.ini", "PATH_OUTSIDE_ROOT"),
        ("C:\\Windows\\win.ini", "PATH_INVALID"),
        ("src\\Ok.java", "PATH_INVALID"),
        ("src/../../outside-secret.txt", "PATH_OUTSIDE_ROOT"),
        (".env", "SENSITIVE_PATH"),
        ("target/Generated.java", "GENERATED_PATH"),
    ]:
        error = _err(tools.execute("read_file", {"path": bad_path}))
        assert error["code"] == code, (bad_path, error)
        assert "OUTSIDE_SECRET_MARKER" not in json.dumps(error)
        assert "ENV_SECRET_MARKER" not in json.dumps(error)

    assert _err(tools.execute("read_file", {"path": "src/missing.java"}))["code"] == "FILE_NOT_FOUND"
    assert _err(tools.execute("read_file", {"path": "src"}))["code"] == "NOT_A_FILE"
    assert _err(tools.execute("read_file", {"path": "src/binary.dat"}))["code"] == "BINARY_FILE"
    assert _err(tools.execute("read_file", {"path": "src/gbk.txt"}))["code"] == "BINARY_FILE"
    if symlink_created:
        assert _err(tools.execute("read_file", {"path": "src/link-out.txt"}))["code"] == "PATH_SYMLINK"
    empty = _ok(tools.execute("read_file", {"path": "src/Empty.java"}))
    assert empty["lines"] == [] and empty["total_lines"] == 0

    config = _ok(tools.execute("read_file", {"path": "config/application.yml"}))
    config_text = "\n".join(line["text"] for line in config["lines"])
    assert "CONFIG_SECRET_MARKER" not in config_text
    assert "URL_SECRET_MARKER" not in config_text
    assert "[REDACTED]" in config_text
    assert "default-timeout: 30" in config_text

    tiny = _make_tools(repo, tmp_path, limits=ToolLimits(max_read_full_bytes=10))
    assert _err(tiny.execute("read_file", {"path": "src/Ok.java"}))["code"] == "FILE_TOO_LARGE"


# --------------------------------------------------------------------- query_ast


def test_query_ast_indexed_symbols_and_not_found(tmp_path):
    tools = _make_tools(FIXTURE_REPO, tmp_path)
    result = _ok(tools.execute("query_ast", {"file_path": ORDER_SERVICE}))
    kinds = {item["kind"] for item in result["items"]}
    assert {"type", "field", "method", "annotation", "call"}.issubset(kinds)
    assert result["message"] == ""
    assert result["total"] == result["returned"]
    assert all(item["ref"].startswith(ORDER_SERVICE + ":") for item in result["items"])

    method = _ok(tools.execute("query_ast", {"file_path": ORDER_SERVICE, "symbol": "OrderService.createOrder"}))
    assert method["symbol"] == "OrderService.createOrder"
    assert any(item["kind"] == "method" and item["symbol"] == "OrderService.createOrder" for item in method["items"])
    assert any(item["kind"] == "annotation" and item["name"] == "Transactional" for item in method["items"])
    assert any(item["kind"] == "call" and item["name"] == "insert" for item in method["items"])
    assert not any(item.get("name") == "submit" for item in method["items"])

    by_name = _ok(tools.execute("query_ast", {"file_path": ORDER_SERVICE, "symbol": "createOrder"}))
    assert any(item["kind"] == "method" and item["name"] == "createOrder" for item in by_name["items"])

    class_view = _ok(tools.execute("query_ast", {"file_path": ORDER_SERVICE, "symbol": "OrderService"}))
    assert any(item["kind"] == "type" and item["name"] == "OrderService" for item in class_view["items"])
    method_symbols = {item.get("symbol") for item in class_view["items"] if item["kind"] == "method"}
    assert "OrderService.submit" in method_symbols and "OrderService.createOrder" in method_symbols
    assert any(item["kind"] == "field" and item["name"] == "orderMapper" for item in class_view["items"])

    xml = _ok(tools.execute("query_ast", {"file_path": ORDER_MAPPER_XML, "symbol": "selectByKeyword"}))
    assert xml["total"] == 1
    statement = xml["items"][0]
    assert statement["kind"] == "xml_statement"
    assert statement["symbol"].endswith(".selectByKeyword")
    assert "${orderBy}" in statement["placeholders"]
    assert "ORDER BY ${orderBy}" in statement["sql"]

    sql = _ok(tools.execute("query_ast", {"file_path": ORDER_MAPPER_JAVA, "symbol": "selectByKeyword"}))
    assert any(item["kind"] == "sql_annotation" and item["name"] == "Select" for item in sql["items"])
    assert any("${orderBy}" in item.get("sql", "") for item in sql["items"])

    missing = _ok(tools.execute("query_ast", {"file_path": ORDER_SERVICE, "symbol": "NoSuchSymbol"}))
    assert missing["items"] == [] and missing["total"] == 0
    assert "not found" in missing["message"]

    assert _err(tools.execute("query_ast", {"file_path": "src/NotIndexed.java"}))["code"] == "NOT_INDEXED"
    assert _err(tools.execute("query_ast", {"file_path": ".env"}))["code"] == "SENSITIVE_PATH"
    assert _err(tools.execute("query_ast", {"file_path": "../outside.txt"}))["code"] == "PATH_OUTSIDE_ROOT"

    limited = _make_tools(FIXTURE_REPO, tmp_path, limits=ToolLimits(max_query_ast_items=4))
    capped = _ok(limited.execute("query_ast", {"file_path": ORDER_SERVICE}))
    assert capped["returned"] == 4 and capped["total"] > 4 and capped["truncated"] is True


def test_query_ast_config_is_sanitized(tmp_path):
    repo = tmp_path / "repo"
    secret = "AST_CONFIG_SECRET_MARKER"
    _write_files(
        repo,
        {
            "src/main/resources/application.yml": (
                "spring:\n"
                "  redis:\n"
                f"    password: {secret}\n"
                "  transaction:\n"
                "    default-timeout: 30\n"
            )
        },
    )
    tools = _make_tools(repo, tmp_path)
    result = _ok(tools.execute("query_ast", {"file_path": "src/main/resources/application.yml"}))
    payload_text = json.dumps(result, ensure_ascii=False)
    assert secret not in payload_text
    assert any(item["kind"] == "config" and item["name"] == "spring.redis.password" for item in result["items"])
    config_item = next(item for item in result["items"] if item["name"] == "spring.redis.password")
    assert config_item["value"] == "[REDACTED]"
    timeout_item = next(item for item in result["items"] if item["name"] == "spring.transaction.default-timeout")
    assert timeout_item["value"] == "30"


# --------------------------------------------------------------------- run_rule


def test_run_rule_candidates_only_and_limits(tmp_path):
    tools = _make_tools(FIXTURE_REPO, tmp_path)
    result = _ok(tools.execute("run_rule", {"rule_id": "TX-001", "file_path": ORDER_SERVICE}))
    assert result["candidate_only"] is True
    assert result["rule_id"] == "TX-001"
    assert result["file_path"] == ORDER_SERVICE
    assert result["total_candidates"] >= 1
    assert "severity" not in json.dumps(result)
    for candidate in result["candidates"]:
        assert candidate["rule_id"] == "TX-001"
        assert candidate["candidate_only"] is True
        assert candidate["line_start"] <= candidate["line_end"]
        assert candidate["evidence"]

    xml = _ok(tools.execute("run_rule", {"rule_id": "MB-002", "file_path": ORDER_MAPPER_XML}))
    assert xml["total_candidates"] >= 1

    assert _err(tools.execute("run_rule", {"rule_id": "NOPE", "file_path": ORDER_SERVICE}))["code"] == "RULE_NOT_ALLOWED"
    assert _err(tools.execute("run_rule", {"rule_id": "tx-001", "file_path": ORDER_SERVICE}))["code"] == "RULE_NOT_ALLOWED"
    assert _err(tools.execute("run_rule", {"rule_id": "TX-001", "file_path": "src/missing.java"}))["code"] == "NOT_INDEXED"
    assert _err(tools.execute("run_rule", {"rule_id": "TX-001", "file_path": ".env"}))["code"] == "SENSITIVE_PATH"
    assert _err(tools.execute("run_rule", {"rule_id": "TX-001", "file_path": APP_YML}))["code"] == "UNSUPPORTED_FILE"

    tiny = _make_tools(FIXTURE_REPO, tmp_path, limits=ToolLimits(max_rule_file_bytes=100))
    assert _err(tiny.execute("run_rule", {"rule_id": "TX-001", "file_path": ORDER_SERVICE}))["code"] == "FILE_TOO_LARGE"


# --------------------------------------------------------------------- search_code


def test_search_code_bounds_refs_and_response_cap(tmp_path):
    tools = _make_tools(FIXTURE_REPO, tmp_path)
    result = _ok(tools.execute("search_code", {"query": "selectByKeyword orderMapper", "k": 3}))
    assert result["query"] == "selectByKeyword orderMapper"
    assert result["k"] == 3
    assert 1 <= result["returned"] <= 3
    assert result["total_matches"] >= result["returned"]
    assert result["truncated"] is False
    refs = [hit["ref"] for hit in result["hits"]]
    assert any(ref.startswith(ORDER_MAPPER_JAVA + ":") for ref in refs)
    assert any(ref.startswith(ORDER_MAPPER_XML + ":") for ref in refs)
    for hit in result["hits"]:
        assert hit["ref"] == f"{hit['path']}:{hit['line_start']}-{hit['line_end']}"
        assert hit["text"] and hit["score"] > 0
        assert 1 <= hit["rank"] <= 3
    assert [hit["rank"] for hit in result["hits"]] == list(range(1, len(result["hits"]) + 1))
    assert len(_ok(tools.execute("search_code", {"query": "selectByKeyword orderMapper", "k": 1}))["hits"]) <= 1

    no_hits = _ok(tools.execute("search_code", {"query": "qqqqzzzzxxxx", "k": 5}))
    assert no_hits["hits"] == [] and no_hits["total_matches"] == 0
    assert "no indexed chunks" in no_hits["message"]

    long_query_tools = _make_tools(FIXTURE_REPO, tmp_path, limits=ToolLimits(max_search_query_chars=10))
    assert _err(long_query_tools.execute("search_code", {"query": "x" * 11, "k": 1}))["code"] == "INVALID_ARGUMENTS"
    k_tools = _make_tools(FIXTURE_REPO, tmp_path, limits=ToolLimits(max_search_k=2))
    assert _err(k_tools.execute("search_code", {"query": "order", "k": 3}))["code"] == "INVALID_ARGUMENTS"

    capped_tools = _make_tools(FIXTURE_REPO, tmp_path, limits=ToolLimits(max_search_bytes=600, max_search_hit_chars=120))
    capped = _ok(capped_tools.execute("search_code", {"query": "orderMapper selectByKeyword insert update delete", "k": 8}))
    assert capped["truncated"] is True
    assert len(capped["hits"]) < 8
    assert capped.get("omitted_hits", 0) >= 1
    encoded = json.dumps(capped, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= 600


def test_search_code_sanitized_config_not_searchable_by_secret(tmp_path):
    repo = tmp_path / "repo"
    secret = "SEARCH_CONFIG_SECRET_MARKER"
    _write_files(
        repo,
        {
            "src/main/resources/application.yml": (
                "spring:\n"
                "  transaction:\n"
                "    default-timeout: 30\n"
                "  redis:\n"
                f"    password: {secret}\n"
            )
        },
    )
    tools = _make_tools(repo, tmp_path)
    no_hits = _ok(tools.execute("search_code", {"query": secret, "k": 5}))
    assert all(secret not in hit["text"] for hit in no_hits["hits"])
    config_hits = _ok(tools.execute("search_code", {"query": "spring.redis.password", "k": 5}))
    payload = json.dumps(config_hits, ensure_ascii=False)
    assert secret not in payload
    assert any("[REDACTED]" in hit["text"] for hit in config_hits["hits"])


# --------------------------------------------------------------------- git_diff


def test_git_diff_safety_truncation_and_injection(tmp_path):
    base_files = {
        "src/A.java": "class A {\n    int value = 1;\n}\n",
        "src/B.java": "class B {\n    int value = 1;\n}\n",
        ".env": "DB_PASSWORD=BASE_ENV_SECRET\n",
        "target/Gen.java": "class Gen {}\n",
    }
    repo, base_sha, _ = _make_git_repo(tmp_path, base_files)
    head_sha = _commit(
        repo,
        {
            "src/A.java": "class A {\n    int value = 2;\n    int extra = 3;\n}\n",
            "src/B.java": "class B {\n    int value = 2;\n}\n",
            ".env": "DB_PASSWORD=HEAD_ENV_SECRET\n",
            "target/Gen.java": "class Gen { int x = 1; }\n",
        },
        "head changes",
    )
    tools = _make_tools(repo, tmp_path)
    result = _ok(tools.execute("git_diff", {"base": base_sha, "head": head_sha}))
    assert result["base"] == base_sha and result["head"] == head_sha
    paths = [item["path"] for item in result["changed_files"]]
    assert paths == ["src/A.java", "src/B.java"]
    assert result["total_changed_files"] == 2
    assert result["truncated"] is False
    assert "int extra = 3;" in result["diff_text"]
    assert "HEAD_ENV_SECRET" not in result["diff_text"]
    assert ".env" not in result["diff_text"]
    assert "Gen.java" not in result["diff_text"]
    skipped = {item["path"]: item["reason"] for item in result["skipped_files"]}
    assert skipped[".env"] == "sensitive"
    assert skipped["target/Gen.java"] == "generated"

    # 字节上限：截断并标记，不泄露敏感文件。
    tiny = _make_tools(repo, tmp_path, limits=ToolLimits(max_git_diff_bytes=80))
    clipped = _ok(tiny.execute("git_diff", {"base": base_sha, "head": head_sha}))
    assert clipped["truncated"] is True
    assert "max_bytes" in clipped["truncation_reasons"]
    assert len(clipped["diff_text"].encode("utf-8")) <= 80
    assert "HEAD_ENV_SECRET" not in clipped["diff_text"]

    # 文件数上限。
    one_file = _make_tools(repo, tmp_path, limits=ToolLimits(max_git_diff_files=1))
    capped = _ok(one_file.execute("git_diff", {"base": base_sha, "head": head_sha}))
    assert len(capped["changed_files"]) == 1
    assert capped["total_changed_files"] == 2
    assert capped["truncated"] is True
    assert "max_files" in capped["truncation_reasons"]
    assert "src/B.java" not in capped["diff_text"]

    # 注入/选项 ref 在调用 git 前被拒绝。
    calls: list[list[str]] = []

    def recording_runner(command, timeout):
        calls.append(command)
        raise AssertionError("git runner must not be called for invalid refs")

    guarded = _make_tools(repo, tmp_path, git_runner=recording_runner)
    for bad in ("--output=/tmp/x", "HEAD~1..HEAD", "-p", "HEAD; rm -rf /", "HEAD extra"):
        error = _err(guarded.execute("git_diff", {"base": bad, "head": head_sha}))
        assert error["code"] == "INVALID_ARGUMENTS"
        assert calls == []


def test_git_diff_command_shape_error_and_timeout(tmp_path):
    repo, base_sha, _ = _make_git_repo(tmp_path, {"src/A.java": "class A {}\n"})
    head_sha = _commit(repo, {"src/A.java": "class A { int x; }\n"}, "change")
    seen: list[list[str]] = []

    def fake_runner(command, timeout):
        seen.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    tools = _make_tools(repo, tmp_path, git_runner=fake_runner)
    result = _ok(tools.execute("git_diff", {"base": base_sha, "head": head_sha}))
    assert result["truncated"] is False
    assert len(seen) == 2
    for command in seen:
        assert command[0] == "git"
        assert "--no-pager" in command
        assert "--no-color" in command and "--no-ext-diff" in command and "--no-textconv" in command
        assert "-C" in command and command[command.index("-C") + 1] == str(repo.resolve())
        assert command[-3:] == [base_sha, head_sha, "--"]

    def failing_runner(command, timeout):
        return subprocess.CompletedProcess(command, 128, stdout=b"", stderr=b"fatal: bad revision")

    failed = _make_tools(repo, tmp_path, git_runner=failing_runner)
    error = _err(failed.execute("git_diff", {"base": "HEAD", "head": "HEAD~1"}))
    assert error["code"] == "GIT_ERROR"
    assert "bad revision" in error["message"]

    def timeout_runner(command, timeout):
        raise subprocess.TimeoutExpired(command, timeout)

    timed = _make_tools(repo, tmp_path, git_runner=timeout_runner)
    assert _err(timed.execute("git_diff", {"base": "HEAD", "head": "HEAD"}))["code"] == "TIMEOUT"

    def slow_runner(command, timeout):
        time.sleep(0.8)
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    started = time.perf_counter()
    slow = _make_tools(repo, tmp_path, git_runner=slow_runner, timeouts={"git_diff": 0.02})
    assert _err(slow.execute("git_diff", {"base": "HEAD", "head": "HEAD"}))["code"] == "TIMEOUT"
    assert time.perf_counter() - started < 0.8


# --------------------------------------------------------------------- 审计与 Gateway


def test_audit_log_records_metadata_without_content(tmp_path):
    repo = tmp_path / "repo"
    marker = "AUDIT_SECRET_FILE_CONTENT_MARKER"
    _write_files(repo, {"src/Secret.java": f"class Secret {{ String value = \"{marker}\"; }}\n"})
    audit_file = tmp_path / "logs" / "audit.jsonl"
    clock = lambda: datetime(2026, 12, 18, 1, 2, 3, tzinfo=timezone.utc)
    audit = AuditLog(audit_file, clock=clock)
    tools = _make_tools(repo, tmp_path, audit_log=audit)

    assert _ok(tools.execute("read_file", {"path": "src/Secret.java"}))["line_count"] == 1
    _err(tools.execute("read_file", {"path": "../outside.txt"}))
    _ok(tools.execute("search_code", {"query": "Secret " + "x" * 120, "k": 1}))

    events = audit.entries
    assert len(events) == 3
    first = events[0]
    assert first.timestamp == "2026-12-18T01:02:03Z"
    assert first.tool == "read_file" and first.status == "ok" and first.error_code is None
    assert first.params_summary == {"path": "src/Secret.java"}
    assert first.truncated is False and first.result_count == 1 and first.bytes_out > 0
    assert events[1].status == "error" and events[1].error_code == "PATH_OUTSIDE_ROOT"
    assert events[2].tool == "search_code" and events[2].result_count <= 1
    summary_query = events[2].params_summary["query"]
    assert len(summary_query) <= 83 and summary_query.endswith("...")

    lines = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3
    assert lines[0]["params_summary"] == {"path": "src/Secret.java"}
    raw_log = audit_file.read_text(encoding="utf-8")
    assert marker not in raw_log
    assert "../outside.txt" in raw_log  # 参数摘要记录路径但不记录文件内容
    assert summarize_params("read_file", {"path": "a", "start": 1, "extra": "ignored"}) == {"path": "a", "start": 1}
    assert summarize_params("read_file", {"path": "x" * 300})["path"].endswith("...")
    assert summarize_params("read_file", "not-a-dict") == {"_arguments_type": "str"}


def test_in_process_gateway_whitelist_budget_and_response_cap(tmp_path):
    tools = _make_tools(FIXTURE_REPO, tmp_path)
    gateway = InProcessToolGateway(tools, max_calls=2)
    assert gateway.allowed_tools == DEFAULT_REVIEWER_TOOLS

    denied = gateway.call("git_diff", {"base": "HEAD", "head": "HEAD"})
    assert _err(denied)["code"] == "TOOL_NOT_ALLOWED"
    assert gateway.call_count == 0
    assert tools.audit.last().error_code == "TOOL_NOT_ALLOWED"
    assert gateway.call_log[-1].ok is False

    read = gateway.call("read_file", {"path": ORDER_SERVICE, "start": 1, "end": 2})
    assert _ok(read)["line_count"] == 2
    ast = gateway.call("query_ast", {"file_path": ORDER_SERVICE, "symbol": "OrderService"})
    assert _ok(ast)["total"] >= 1
    third = gateway.call("search_code", {"query": "order", "k": 1})
    assert _err(third)["code"] == "CALL_BUDGET_EXCEEDED"
    assert gateway.call_count == 2
    assert len(gateway.call_log) == 4
    assert gateway.call_log[0].error_code == "TOOL_NOT_ALLOWED"
    assert gateway.call_log[1].ok is True and gateway.call_log[2].ok is True
    assert gateway.call_log[3].error_code == "CALL_BUDGET_EXCEEDED"

    custom = InProcessToolGateway(tools, allowed_tools=("git_diff",), max_calls=5)
    git_result = custom.call("git_diff", {"base": "HEAD", "head": "HEAD"})
    assert _ok(git_result)["changed_files"] == []

    capped = InProcessToolGateway(tools, allowed_tools=("read_file",), max_response_bytes=200)
    too_large = capped.call("read_file", {"path": ORDER_SERVICE})
    assert _err(too_large)["code"] == "RESPONSE_TOO_LARGE"
    assert capped.call_log[-1].error_code == "RESPONSE_TOO_LARGE"

    with pytest.raises(ValueError):
        InProcessToolGateway(tools, allowed_tools=("nope",))
    with pytest.raises(ValueError):
        InProcessToolGateway(tools, max_calls=0)
    with pytest.raises(ValueError):
        InProcessToolGateway(tools, max_response_bytes=0)


# --------------------------------------------------------------------- CLI


def test_cli_mcp_help_and_missing_repo(tmp_path):
    runner = CliRunner()
    help_result = runner.invoke(app, ["mcp", "--help"])
    assert help_result.exit_code == 0
    assert "只读 MCP 工具服务" in help_result.stdout
    assert "--repo-root" in help_result.stdout
    assert "--audit-log" in help_result.stdout
    missing = runner.invoke(app, ["mcp", "--repo-root", str(tmp_path / "missing")])
    assert missing.exit_code == 2
    assert "仓库目录不存在" in missing.output
