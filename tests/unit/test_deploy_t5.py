"""T5-7 部署与 CI 静态检查，以及 live eval 预算上限测试（离线）。"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from repoguard.cli import app
from repoguard.eval.dataset import load_dataset
from repoguard.eval.runner import RunnerError, run_agent_eval

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker-compose.yml"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
LIVE_EVAL_WORKFLOW = ROOT / ".github" / "workflows" / "live-eval.yml"
DEPLOYMENT_DOC = ROOT / "docs" / "deployment.md"
FIXTURE_CASES = Path(__file__).resolve().parents[1] / "fixtures" / "eval" / "cases.jsonl"


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path
    return data


def _on_block(workflow: dict) -> dict:
    # PyYAML (YAML 1.1) parses a bare `on` key as boolean True.
    block = workflow.get("on", workflow.get(True))
    assert isinstance(block, dict), "workflow must declare an on block"
    return block


def _job_step_runs(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in job.get("steps", []))


def test_compose_defines_hardened_app_and_optional_worker():
    text = COMPOSE.read_text(encoding="utf-8")
    data = _load_yaml(COMPOSE)
    assert data["name"] == "repoguard"

    services = data["services"]
    assert set(services) == {"app", "worker"}
    volume_names = data["volumes"]
    assert "repoguard-data" in volume_names

    app = services["app"]
    assert app["build"] == {"context": ".", "dockerfile": "Dockerfile"}
    assert app["env_file"] == [".env"]
    assert app["read_only"] is True
    assert app["tmpfs"] == ["/tmp"]
    assert app["cap_drop"] == ["ALL"]
    assert app["security_opt"] == ["no-new-privileges:true"]
    assert app["restart"] == "unless-stopped"
    assert app["environment"]["REPOGUARD_API_HOST"] == "0.0.0.0"
    assert app["environment"]["REPOGUARD_DB_PATH"] == "/app/.repoguard/repoguard.db"
    assert app["volumes"] == ["repoguard-data:/app/.repoguard"]
    # 默认仅绑定回环地址，避免把 API 直接暴露到公网。
    ports = app["ports"]
    assert ports == ["${REPOGUARD_BIND_ADDR:-127.0.0.1}:${REPOGUARD_HOST_PORT:-8000}:8000"]
    healthcheck = app["healthcheck"]
    assert "/health" in " ".join(healthcheck["test"])
    assert healthcheck["interval"] == "30s"

    worker = services["worker"]
    assert worker["profiles"] == ["github"]
    assert worker["command"] == ["repoguard", "worker"]
    assert worker["depends_on"] == {"app": {"condition": "service_healthy"}}
    assert "repoguard-data:/app/.repoguard" in worker["volumes"]
    assert "./.secrets:/run/secrets:ro" in worker["volumes"]
    assert "ports" not in worker
    assert worker["environment"]["REPOGUARD_DB_PATH"] == "/app/.repoguard/repoguard.db"

    # compose 不得内联任何密钥值，也不得把密钥目录打进构建上下文。
    assert "REPOGUARD_API_KEY:" not in text
    assert "REPOGUARD_LLM_API_KEY:" not in text
    assert "sk-" not in text
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert ".secrets" in dockerignore.splitlines() or ".secrets/" in dockerignore.splitlines()


def test_ci_workflow_runs_lint_tests_and_deterministic_rules_eval_on_pr():
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    data = _load_yaml(CI_WORKFLOW)
    triggers = _on_block(data)
    assert "pull_request" in triggers
    assert triggers["push"]["branches"] == ["main"]
    assert "workflow_dispatch" in triggers
    assert "pull_request_target" not in triggers
    assert data["permissions"] == {"contents": "read"}
    assert "${{ secrets." not in text
    assert "REPOGUARD_LLM_API_KEY" not in text

    jobs = data["jobs"]
    assert {"lint", "test", "rules-eval"} <= set(jobs)
    for job in jobs.values():
        assert job["runs-on"] == "ubuntu-latest"

    lint_runs = _job_step_runs(jobs["lint"])
    assert "python -m ruff check src tests" in lint_runs
    assert "compileall" in lint_runs

    test_job = jobs["test"]
    test_runs = _job_step_runs(test_job)
    assert "python -m pytest" in test_runs
    assert "--cov-fail-under=70" in test_runs
    assert any(step.get("uses") == "actions/upload-artifact@v4" for step in test_job["steps"])

    rules_job = jobs["rules-eval"]
    rules_runs = _job_step_runs(rules_job)
    assert "eval/cases_v1.jsonl" in rules_runs
    assert "--mode rules" in rules_runs
    assert "--split dev" in rules_runs
    assert "--split val" in rules_runs
    assert "--split test" not in rules_runs
    assert "--agent-backend live" not in rules_runs
    assert any(step.get("uses") == "actions/upload-artifact@v4" for step in rules_job["steps"])


def test_live_eval_workflow_cannot_run_on_fork_prs_and_has_budget_cap():
    text = LIVE_EVAL_WORKFLOW.read_text(encoding="utf-8")
    data = _load_yaml(LIVE_EVAL_WORKFLOW)
    triggers = _on_block(data)
    assert set(triggers) == {"workflow_dispatch", "schedule"}
    for forbidden in ("pull_request", "pull_request_target", "push", "workflow_run"):
        assert forbidden not in triggers
    assert triggers["schedule"]
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["split"]["default"] == "val"
    assert float(inputs["max_cost_cny"]["default"]) > 0
    assert data["permissions"] == {"contents": "read"}

    job = data["jobs"]["live-eval"]
    assert "github.repository == 'Nuanyt/repoguard-java-agent'" in job["if"]
    assert job["environment"] == "live-eval"
    assert job["timeout-minutes"] <= 30

    env = job["env"]
    assert env["REPOGUARD_LLM_API_KEY"] == "${{ secrets.REPOGUARD_LLM_API_KEY }}"
    assert "EVAL_MAX_COST_CNY" in env
    assert "LIVE_EVAL_MAX_COST_CNY" in env["EVAL_MAX_COST_CNY"]

    runs = _job_step_runs(job)
    assert "--mode agent" in runs
    assert "--agent-backend live" in runs
    assert "--max-cost-cny" in runs
    assert "eval/cases_v1.jsonl" in runs
    assert '--split "$EVAL_SPLIT"' in runs
    assert any(step.get("uses") == "actions/upload-artifact@v4" for step in job["steps"])

    # 工作流不得内联真实 key，也不得 echo 密钥值。
    assert "sk-" not in text
    assert "echo ${REPOGUARD_LLM_API_KEY" not in text
    assert 'echo "$REPOGUARD_LLM_API_KEY"' not in text


def test_deployment_doc_and_readme_cover_compose_tunnel_vps_and_ci():
    doc = DEPLOYMENT_DOC.read_text(encoding="utf-8")
    for needle in (
        "docker compose config",
        "docker compose up -d --build",
        "--profile github",
        "docker compose --profile github up -d --build",
        "sqlite3",
        "backup(",
        "cloudflared",
        "ngrok",
        "/webhooks/github",
        "Caddy",
        "Let's Encrypt",
        "VPS",
        "ci.yml",
        "live-eval.yml",
        "--max-cost-cny",
        "fork",
        "workflow_dispatch",
        "schedule",
    ):
        assert needle in doc, needle

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in (
        "docker compose up -d --build",
        "docker compose --profile github up -d --build",
        "docs/deployment.md",
        ".github/workflows/ci.yml",
        ".github/workflows/live-eval.yml",
        "--max-cost-cny",
    ):
        assert needle in readme, needle


def _fixture_dataset():
    return load_dataset(FIXTURE_CASES)


def _fake_outcome(cost: float):
    return {"report": {"findings": []}, "stats": {"llm": {"cost_cny": cost, "calls": 1, "token_in": 10, "token_out": 5}}}


def test_run_agent_eval_budget_cap_skips_remaining_cases_and_reports_honestly():
    dataset = _fixture_dataset()
    dev_cases = dataset.cases_for_split("dev")
    assert len(dev_cases) == 3
    calls: list[str] = []
    costs = {"c1": 0.4, "c2": 0.7, "c3": 0.1}

    def agent_runner(case):
        calls.append(case.id)
        return _fake_outcome(costs[case.id])

    report = run_agent_eval(
        dataset,
        "dev",
        agent_runner=agent_runner,
        run_id="run-budget",
        created_at="2026-12-21T00:00:00Z",
        code_version="abc1234",
        max_cost_cny=1.0,
    )
    # c1 后累计 0.4 < 1.0 继续；c2 后累计 1.1 >= 1.0，c3 被跳过且不调用 runner。
    assert calls == ["c1", "c2"]
    by_id = {item["case_id"]: item for item in report["cases"]}
    assert by_id["c1"]["failed"] is False
    assert by_id["c2"]["failed"] is False
    assert by_id["c3"]["failed"] is True
    assert "eval budget cap exceeded" in by_id["c3"]["error"]
    assert "max_cost_cny=1" in by_id["c3"]["error"]
    assert by_id["c3"]["agent_stats"]["harness_failed"] is True

    assert report["cost"]["total_cost_cny"] == pytest.approx(1.1)
    note = report["cost"]["note"]
    assert "max_cost_cny=1" in note
    assert "跳过 1 个 case" in note
    assert "1.1" in note


def test_run_agent_eval_zero_budget_skips_every_case_without_calling_runner():
    dataset = _fixture_dataset()
    calls: list[str] = []

    def agent_runner(case):
        calls.append(case.id)
        return _fake_outcome(0.0)

    report = run_agent_eval(
        dataset,
        "dev",
        agent_runner=agent_runner,
        run_id="run-budget-zero",
        created_at="2026-12-21T00:00:00Z",
        code_version="abc1234",
        max_cost_cny=0,
    )
    assert calls == []
    assert all(case["failed"] is True for case in report["cases"])
    assert all("eval budget cap exceeded" in case["error"] for case in report["cases"])
    assert report["cost"]["total_cost_cny"] == 0.0
    assert "跳过 3 个 case" in report["cost"]["note"]


def test_run_agent_eval_budget_ignores_malformed_cost_values():
    dataset = _fixture_dataset()

    def agent_runner(case):
        if case.id == "c1":
            return {"report": {"findings": []}, "stats": {"llm": {"cost_cny": "not-a-number"}}}
        if case.id == "c2":
            return {"report": {"findings": []}, "stats": {"llm": {"cost_cny": -5}}}
        return _fake_outcome(0.25)

    report = run_agent_eval(
        dataset,
        "dev",
        agent_runner=agent_runner,
        run_id="run-budget-bad-cost",
        created_at="2026-12-21T00:00:00Z",
        code_version="abc1234",
        max_cost_cny=1.0,
    )
    assert all(case["failed"] is False for case in report["cases"])
    assert report["cost"]["total_cost_cny"] == pytest.approx(0.25)
    assert "跳过 0 个 case" in report["cost"]["note"]


@pytest.mark.parametrize("bad_cap", [-0.01, math.nan, math.inf, True, "1.0"])
def test_run_agent_eval_rejects_invalid_budget_cap(bad_cap):
    dataset = _fixture_dataset()
    with pytest.raises(RunnerError):
        run_agent_eval(
            dataset,
            "dev",
            agent_runner=lambda case: _fake_outcome(0.0),
            max_cost_cny=bad_cap,  # type: ignore[arg-type]
        )


def test_cli_eval_max_cost_cny_validation_and_zero_budget_run(tmp_path):
    runner = CliRunner()
    rules_cap = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(FIXTURE_CASES),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--max-cost-cny",
            "1",
        ],
    )
    assert rules_cap.exit_code == 2
    assert "--max-cost-cny 仅支持 --mode agent" in rules_cap.output

    negative_cap = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(FIXTURE_CASES),
            "--split",
            "dev",
            "--mode",
            "agent",
            "--agent-backend",
            "offline",
            "--max-cost-cny",
            "-1",
        ],
    )
    assert negative_cap.exit_code == 2
    assert "--max-cost-cny 必须为有限非负数" in negative_cap.output

    output = tmp_path / "budget-report.json"
    zero_budget = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(FIXTURE_CASES),
            "--split",
            "dev",
            "--mode",
            "agent",
            "--agent-backend",
            "offline",
            "--max-cost-cny",
            "0",
            "--output",
            str(output),
        ],
    )
    assert zero_budget.exit_code == 0, zero_budget.output
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["metadata"]["mode"] == "agent"
    assert len(report["cases"]) == 3
    assert all(case["failed"] is True for case in report["cases"])
    assert "max_cost_cny=0" in report["cost"]["note"]
    assert "跳过 3 个 case" in report["cost"]["note"]
