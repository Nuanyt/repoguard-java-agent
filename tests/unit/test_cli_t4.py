"""T4-1 CLI：五个子命令、review 输出约定、错误码与离线可运行性。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from typer.testing import CliRunner

from repoguard.agents import load_schema
from repoguard.cli import app

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = ROOT / "eval" / "diffs" / "d-pos-01.diff"
FIXTURE_EVAL = ROOT / "tests" / "fixtures" / "eval"
REPORT_VALIDATOR = Draft202012Validator(
    load_schema("report.schema.json"), format_checker=FormatChecker()
)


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


def _git_review_repo(tmp_path: Path) -> tuple[Path, str, str]:
    if shutil.which("git") is None:
        pytest.skip("git executable is not available")
    repo = tmp_path / "git-repo"
    repo.mkdir()
    (repo / "README.md").write_text("# fixture\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "RepoGuard Test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")

    target = repo / "src/main/java/com/repoguard/shop/order/OrderServiceImpl.java"
    target.parent.mkdir(parents=True, exist_ok=True)
    added_lines = [
        line[1:]
        for line in SAMPLE_DIFF.read_text(encoding="utf-8").splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    target.write_text("\n".join(added_lines) + "\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add order service")
    head = _git(repo, "rev-parse", "HEAD")
    return repo, base, head


def _assert_report_schema(report: dict) -> None:
    errors = sorted(REPORT_VALIDATOR.iter_errors(report), key=lambda item: list(item.absolute_path))
    assert not errors, [error.message for error in errors]


def test_cli_help_lists_five_subcommands_and_each_help_works():
    runner = CliRunner()
    root_help = runner.invoke(app, ["--help"])
    assert root_help.exit_code == 0, root_help.output
    for command in ("review", "eval", "index", "serve", "mcp"):
        assert command in root_help.output
        sub_help = runner.invoke(app, [command, "--help"])
        assert sub_help.exit_code == 0, f"{command}: {sub_help.output}"


def test_cli_review_diff_file_writes_schema_valid_json_and_markdown(tmp_path):
    runner = CliRunner()
    out_dir = tmp_path / "review-out"
    result = runner.invoke(
        app,
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--repo-dir",
            str(ROOT / "fixtures" / "java-fixture-repo"),
            "--repo-name",
            "demo/service",
            "--base-sha",
            "base1234",
            "--head-sha",
            "head5678",
            "--format",
            "md,json",
            "--output",
            str(out_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    assert json_path.is_file() and md_path.is_file()
    report = json.loads(json_path.read_text(encoding="utf-8"))
    _assert_report_schema(report)
    assert report["status"] == "completed"
    assert report["degraded"] is False
    assert report["repo"] == "demo/service"
    assert report["base_sha"] == "base1234"
    assert report["head_sha"] == "head5678"
    assert report["model"]["provider"] == "offline-stub"
    assert report["model"]["name"] == "deterministic-offline-stub"
    assert [item["rule_id"] for item in report["findings"]] == ["TX-001"]
    assert report["findings"][0]["severity"] == "HIGH"

    markdown = md_path.read_text(encoding="utf-8")
    assert "# RepoGuard 审查报告" in markdown
    assert "TX-001" in markdown
    assert "offline-stub / deterministic-offline-stub" in markdown
    assert result.stdout.strip() == ""
    assert "written to" in result.output


def test_cli_review_stdout_json_is_pure_and_single_md_prints_markdown(tmp_path):
    runner = CliRunner()
    json_result = runner.invoke(
        app,
        ["review", "--diff-file", str(SAMPLE_DIFF), "--format", "json"],
    )
    assert json_result.exit_code == 0, json_result.output
    report = json.loads(json_result.stdout)
    _assert_report_schema(report)
    assert report["status"] == "completed"
    assert report["findings"][0]["rule_id"] == "TX-001"

    md_result = runner.invoke(
        app,
        ["review", "--diff-file", str(SAMPLE_DIFF), "--format", "md"],
    )
    assert md_result.exit_code == 0, md_result.output
    assert md_result.stdout.startswith("# RepoGuard 审查报告")

    alias_result = runner.invoke(
        app,
        ["review", "--diff-file", str(SAMPLE_DIFF), "--format", "markdown"],
    )
    assert alias_result.exit_code == 0, alias_result.output
    assert alias_result.stdout.startswith("# RepoGuard 审查报告")

    multi_without_output = runner.invoke(
        app,
        ["review", "--diff-file", str(SAMPLE_DIFF), "--format", "md,json"],
    )
    assert multi_without_output.exit_code == 2
    assert "--output" in multi_without_output.output


def test_cli_review_format_output_and_option_errors_exit_2(tmp_path):
    runner = CliRunner()
    cases = [
        ["review", "--diff-file", str(SAMPLE_DIFF), "--format", "xml"],
        ["review", "--diff-file", str(SAMPLE_DIFF), "--format", ""],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--repo",
            str(tmp_path),
        ],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--format",
            "json",
            "--output",
            str(tmp_path / "report.md"),
        ],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--rules",
            "NO-SUCH-RULE",
        ],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--fail-on",
            "SEVERE",
        ],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--agent-backend",
            "cloud",
        ],
        [
            "review",
            "--diff-file",
            str(tmp_path / "missing.diff"),
        ],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--format",
            "md,json",
            "--output",
            str(tmp_path / "not-a-directory.json"),
        ],
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--max-findings",
            "0",
        ],
    ]
    for args in cases:
        result = runner.invoke(app, args)
        assert result.exit_code == 2, (args, result.exit_code, result.output)
        assert "error:" in result.output


def test_cli_review_processing_failure_exits_1(tmp_path):
    runner = CliRunner()
    bad_diff = tmp_path / "bad.diff"
    bad_diff.write_text("this is not a unified diff\n", encoding="utf-8")
    result = runner.invoke(app, ["review", "--diff-file", str(bad_diff), "--format", "json"])
    assert result.exit_code == 1, result.output
    assert "error:" in result.output
    assert result.stdout == ""


def test_cli_review_live_backend_without_config_exits_2(monkeypatch):
    for key in (
        "REPOGUARD_LLM_PROVIDER",
        "LLM_PROVIDER",
        "REPOGUARD_LLM_MODEL",
        "LLM_MODEL_ID",
        "REPOGUARD_LLM_API_KEY",
        "LLM_API_KEY",
        "REPOGUARD_LLM_BASE_URL",
        "LLM_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "review",
            "--diff-file",
            str(SAMPLE_DIFF),
            "--agent-backend",
            "live",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "live agent 后端配置错误" in result.output


def test_cli_review_git_mode_rules_filter_and_fail_on_gate(tmp_path):
    repo, base, head = _git_review_repo(tmp_path)
    runner = CliRunner()
    base_args = [
        "review",
        "--repo",
        str(repo),
        "--base",
        base,
        "--head",
        head,
        "--format",
        "json",
    ]

    default_result = runner.invoke(app, base_args)
    assert default_result.exit_code == 0, default_result.output
    report = json.loads(default_result.stdout)
    _assert_report_schema(report)
    assert report["base_sha"] == base
    assert report["head_sha"] == head
    assert report["repo"] == repo.name
    assert [item["rule_id"] for item in report["findings"]] == ["TX-001"]

    gate_result = runner.invoke(
        app,
        [*base_args, "--rules", "TX-001", "--fail-on", "HIGH"],
    )
    assert gate_result.exit_code == 3, gate_result.output
    gated_report = json.loads(gate_result.stdout)
    assert [item["rule_id"] for item in gated_report["findings"]] == ["TX-001"]
    assert "error:" in gate_result.output

    below_gate = runner.invoke(
        app,
        [*base_args, "--rules", "TX-001", "--fail-on", "CRITICAL"],
    )
    assert below_gate.exit_code == 0, below_gate.output

    filtered = runner.invoke(
        app,
        [*base_args, "--rules", "MB-001", "--fail-on", "HIGH"],
    )
    assert filtered.exit_code == 0, filtered.output
    filtered_report = json.loads(filtered.stdout)
    _assert_report_schema(filtered_report)
    assert filtered_report["status"] == "completed"
    assert filtered_report["findings"] == []


def test_cli_eval_explicit_format_and_index_changed_only(tmp_path):
    runner = CliRunner()
    out_dir = tmp_path / "eval-out"
    result = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(FIXTURE_EVAL / "cases.jsonl"),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--predictions",
            str(FIXTURE_EVAL / "predictions.jsonl"),
            "--format",
            "md,json",
            "--output",
            str(out_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    assert report["metadata"]["mode"] == "rules"
    assert report["metadata"]["prediction_source"] == "predictions_file"
    markdown = (out_dir / "report.md").read_text(encoding="utf-8")
    assert "# RepoGuard 评测报告" in markdown
    assert "real-only（主口径）" in markdown

    json_stdout = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(FIXTURE_EVAL / "cases.jsonl"),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--predictions",
            str(FIXTURE_EVAL / "predictions.jsonl"),
            "--format",
            "json",
        ],
    )
    assert json_stdout.exit_code == 0, json_stdout.output
    assert json.loads(json_stdout.stdout)["metadata"]["mode"] == "rules"

    conflict = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(FIXTURE_EVAL / "cases.jsonl"),
            "--split",
            "dev",
            "--format",
            "json",
            "--markdown-output",
            str(tmp_path / "out.md"),
        ],
    )
    assert conflict.exit_code == 2
    assert "--markdown-output" in conflict.output

    index_repo = tmp_path / "index-repo"
    java_file = index_repo / "src/main/java/demo/OrderService.java"
    java_file.parent.mkdir(parents=True)
    java_file.write_text("public class OrderService {}\n", encoding="utf-8")
    cache_dir = tmp_path / "index-cache"

    first = runner.invoke(
        app,
        ["index", "--repo", str(index_repo), "--cache-dir", str(cache_dir), "--changed-only"],
    )
    assert first.exit_code == 0, first.output
    assert "rebuilt" in first.output
    assert "OrderService.java" in first.output

    second = runner.invoke(
        app,
        ["index", "--repo", str(index_repo), "--cache-dir", str(cache_dir), "--changed-only"],
    )
    assert second.exit_code == 0, second.output
    assert second.output.strip() == "no changes"

    as_json = runner.invoke(
        app,
        [
            "index",
            "--repo",
            str(index_repo),
            "--cache-dir",
            str(cache_dir),
            "--changed-only",
            "--json",
        ],
    )
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.stdout)
    assert payload == {"rebuilt_paths": [], "removed_paths": []}


def test_cli_serve_validates_bind_port_log_level_and_env(monkeypatch, tmp_path):
    runner = CliRunner()
    for key in (
        "REPOGUARD_API_KEY",
        "REPOGUARD_API_HOST",
        "REPOGUARD_MAX_DIFF_BYTES",
        "REPOGUARD_MAX_FILES",
        "REPOGUARD_REVIEW_TIMEOUT_S",
        "REPOGUARD_MAX_STORED_REVIEWS",
        "REPOGUARD_DB_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("REPOGUARD_DB_PATH", str(tmp_path / "serve.db"))

    exposed = runner.invoke(app, ["serve", "--host", "0.0.0.0"])
    assert exposed.exit_code == 2, exposed.output
    assert "REPOGUARD_API_KEY" in exposed.output

    for bad_args in (
        ["serve", "--port", "0"],
        ["serve", "--port", "70000"],
        ["serve", "--log-level", "verbose"],
        ["serve", "--host", ""],
    ):
        result = runner.invoke(app, bad_args)
        assert result.exit_code == 2, (bad_args, result.output)

    monkeypatch.setenv("REPOGUARD_MAX_DIFF_BYTES", "not-a-number")
    invalid_env = runner.invoke(app, ["serve", "--host", "127.0.0.1"])
    assert invalid_env.exit_code == 2, invalid_env.output
    assert "REPOGUARD_MAX_DIFF_BYTES" in invalid_env.output
    monkeypatch.delenv("REPOGUARD_MAX_DIFF_BYTES", raising=False)

    import uvicorn

    calls: list[dict] = []

    def fake_run(application, **kwargs):
        calls.append({"app": application, **kwargs})

    monkeypatch.setattr(uvicorn, "run", fake_run)
    ok = runner.invoke(app, ["serve", "--host", "127.0.0.1", "--port", "8123", "--log-level", "WARNING"])
    assert ok.exit_code == 0, ok.output
    assert len(calls) == 1
    assert calls[0]["host"] == "127.0.0.1"
    assert calls[0]["port"] == 8123
    assert calls[0]["log_level"] == "warning"
    assert type(calls[0]["app"]).__name__ == "FastAPI"
    assert calls[0]["app"].state.store.backend == "sqlite"
    assert (tmp_path / "serve.db").is_file()

    monkeypatch.setenv("REPOGUARD_API_KEY", "super-secret-key")
    remote_ok = runner.invoke(app, ["serve", "--host", "0.0.0.0", "--port", "8124"])
    assert remote_ok.exit_code == 0, remote_ok.output
    assert len(calls) == 2
    assert calls[1]["host"] == "0.0.0.0"
    assert "super-secret-key" not in remote_ok.output

    # 未传 --host 时读取 REPOGUARD_API_HOST；非 localhost 仍要求 API Key。
    monkeypatch.delenv("REPOGUARD_API_KEY", raising=False)
    monkeypatch.setenv("REPOGUARD_API_HOST", "0.0.0.0")
    env_exposed = runner.invoke(app, ["serve"])
    assert env_exposed.exit_code == 2, env_exposed.output
    monkeypatch.setenv("REPOGUARD_API_KEY", "env-secret")
    env_ok = runner.invoke(app, ["serve", "--port", "8125"])
    assert env_ok.exit_code == 0, env_ok.output
    assert len(calls) == 3
    assert calls[2]["host"] == "0.0.0.0"
    assert calls[2]["port"] == 8125
    assert "env-secret" not in env_ok.output
