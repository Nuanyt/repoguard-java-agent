"""Live 评测对比模块与 CLI 的离线契约测试（不访问真实网络/模型）。"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from repoguard.agents import OfflineStubBackend
from repoguard.cli import app
from repoguard.eval.live_compare import (
    build_live_comparison,
    classify_model_tier,
    comparison_to_json,
    render_live_comparison_markdown,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "eval"
CASES = FIXTURE_DIR / "cases.jsonl"


def _report(
    *,
    mode: str,
    prediction_source: str,
    f1: float,
    fp: int,
    llm_calls: int,
    degraded_runs: int = 0,
    schema_applied: bool = False,
) -> dict:
    diagnostics = {
        "failed_case_count": 0,
        "failed_cases": [],
        "schema_applicable": schema_applied,
        "degraded_runs": degraded_runs,
        "degraded_reason_categories": {"llm_error": degraded_runs} if degraded_runs else {},
        "degraded_reasons": {"planner_degraded: 429": degraded_runs} if degraded_runs else {},
        "planner_degraded_runs": degraded_runs,
        "used_fallback_runs": degraded_runs,
        "dropped_by_verifier": 0,
    }
    if schema_applied:
        diagnostics.update(
            {
                "schema_valid_rate_first": 0.5,
                "schema_valid_rate_final": 1.0,
                "structured_tasks": 4,
                "structured_first_pass_legal": 2,
                "structured_final_legal": 4,
                "structured_finally_illegal": 0,
                "schema_failure_reasons": {"INVALID_JSON": 2},
                "harness_failed_cases": 0,
                "timeout_or_budget_runs": 0,
            }
        )
    return {
        "schema_version": "eval-report-0.1",
        "run_id": f"run-{mode}",
        "created_at": "2026-12-29T02:00:00Z",
        "metadata": {
            "mode": mode,
            "prediction_source": prediction_source,
            "dataset_path": "eval/cases_v1.jsonl",
            "split": "val",
            "model": {"provider": "openai-compatible", "name": "demo-flash"},
        },
        "data_summary": {"case_count": 2, "positive_cases": 1, "negative_cases": 1},
        "scopes": {
            "with_synthetic": {
                "summary": {
                    "tp": 1,
                    "fp": fp,
                    "fn": 0,
                    "precision": round(1 / (1 + fp), 4),
                    "recall": 1.0,
                    "f1": f1,
                    "severe_recall": 1.0,
                    "fp_ratio": round(fp / (1 + fp), 4),
                    "negative_trigger_rate": 0.0,
                    "failed_cases": 0,
                    "positive_cases": 1,
                    "negative_cases": 1,
                }
            }
        },
        "latency": {"p50_ms": 10.0, "p95_ms": 20.0 if mode == "rules" else 2500.0, "wall_ms": 30.0},
        "cost": {
            "total_cost_cny": 0.0 if mode == "rules" else 0.0123,
            "avg_cost_per_case_cny": 0.0 if mode == "rules" else 0.00615,
            "llm_calls": llm_calls,
            "token_in": 0 if mode == "rules" else 1200,
            "token_out": 0 if mode == "rules" else 300,
        },
        "diagnostics": diagnostics,
    }


def test_classify_model_tier_covers_free_paid_local_and_offline():
    assert classify_model_tier("glm-4.7-flash", "https://open.bigmodel.cn/api/paas/v4", "openai-compatible") == "free_api"
    assert classify_model_tier("deepseek-chat", "https://api.deepseek.com/v1", "openai-compatible") == "paid_api"
    assert classify_model_tier("qwen2.5-coder:7b", "http://127.0.0.1:11434/v1", "openai-compatible") == "local"
    assert classify_model_tier("deterministic-offline-stub", None, "offline-stub") == "offline_stub"
    assert classify_model_tier("", None, None) == "unknown"


def test_build_live_comparison_exposes_delta_degrade_schema_and_limitations():
    rules = _report(mode="rules", prediction_source="rules", f1=1.0, fp=0, llm_calls=0)
    live = _report(
        mode="agent",
        prediction_source="agent_live",
        f1=0.6667,
        fp=1,
        llm_calls=6,
        degraded_runs=1,
        schema_applied=True,
    )
    comparison = build_live_comparison(
        rules_report=rules,
        agent_report=live,
        model={
            "provider": "openai-compatible",
            "name": "glm-4.7-flash",
            "tier": "free_api",
            "base_url_host": "open.bigmodel.cn",
            "api_key_configured": True,
        },
        dataset_label="eval/cases_v1.jsonl",
    )
    assert comparison["sample_count"] == 2
    assert comparison["delta"]["f1_delta"] == round(0.6667 - 1.0, 6)
    assert comparison["delta"]["fp_delta"] == 1
    assert comparison["delta"]["llm_calls_delta"] == 6
    assert comparison["agent_live"]["degraded_runs"] == 1
    assert comparison["agent_live"]["schema_valid_rate_final"] == 1.0
    assert any("降级" in note for note in comparison["verdict_notes"])
    assert comparison["reports"]["rules"]["run_id"] == "run-rules"
    markdown = render_live_comparison_markdown(comparison)
    assert "glm-4.7-flash" in markdown
    assert "降级" in markdown
    assert "INVALID_JSON" in markdown
    assert "24 条" in markdown  # 明确小样本局限
    parsed = json.loads(comparison_to_json(comparison))
    assert parsed["model"]["tier"] == "free_api"


def test_cli_eval_compare_writes_reports_without_network(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "repoguard.cli.create_llm_backend_from_env",
        lambda env=None: OfflineStubBackend(),
    )
    output_dir = tmp_path / "live-compare"
    result = CliRunner().invoke(
        app,
        [
            "eval-compare",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--limit",
            "1",
            "--output-dir",
            str(output_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    for name in ("comparison.json", "comparison.md", "rules-report.json", "agent-live-report.json"):
        assert (output_dir / name).is_file(), name
    data = json.loads((output_dir / "comparison.json").read_text(encoding="utf-8"))
    assert data["sample_count"] == 1
    assert data["reports"]["rules"]["metadata"]["mode"] == "rules"
    assert data["reports"]["agent_live"]["metadata"]["prediction_source"] == "agent_live"


def test_cli_eval_compare_rejects_bad_arguments(tmp_path):
    runner = CliRunner()
    bad_split = runner.invoke(
        app, ["eval-compare", "--dataset", str(CASES), "--split", "train"]
    )
    assert bad_split.exit_code == 2
    bad_limit = runner.invoke(
        app, ["eval-compare", "--dataset", str(CASES), "--split", "dev", "--limit", "0"]
    )
    assert bad_limit.exit_code == 2
    missing = runner.invoke(
        app, ["eval-compare", "--dataset", str(tmp_path / "nope.jsonl"), "--split", "dev"]
    )
    assert missing.exit_code == 2
