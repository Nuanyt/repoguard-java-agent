"""T1-2：runner 与 CLI 端到端单测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from repoguard.cli import app
from repoguard.eval.dataset import load_dataset
from repoguard.eval.matcher import Prediction
from repoguard.eval.report import render_markdown
from repoguard.eval.runner import (
    RunnerError,
    load_predictions_file,
    report_to_json,
    run_rules_eval,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "eval"
CASES = FIXTURE_DIR / "cases.jsonl"
PREDICTIONS = FIXTURE_DIR / "predictions.jsonl"


def _dataset_and_predictions():
    return load_dataset(CASES), load_predictions_file(PREDICTIONS)


def test_run_rules_eval_with_fixture_predictions_hand_calculation():
    dataset, predictions = _dataset_and_predictions()
    report = run_rules_eval(
        dataset,
        "dev",
        predictions_by_case=predictions,
        run_id="run-test",
        created_at="2026-12-18T00:00:00Z",
        code_version="abc1234",
    )
    assert report["schema_version"] == "eval-report-0.1"
    assert report["run_id"] == "run-test"
    assert report["created_at"] == "2026-12-18T00:00:00Z"
    meta = report["metadata"]
    assert meta["mode"] == "rules"
    assert meta["prediction_source"] == "predictions_file"
    assert meta["code_version"] == "abc1234"
    assert meta["split"] == "dev"
    assert meta["dataset_hash"] == dataset.dataset_hash
    assert meta["split_manifest_hash"] == dataset.manifest_hash("dev")
    assert meta["rules_version"] == "v0.1"
    assert meta["model"]["name"] is None

    data = report["data_summary"]
    assert (data["case_count"], data["positive_cases"], data["negative_cases"], data["label_count"]) == (3, 2, 1, 3)
    assert data["source_counts"] == {"hard-negative": 1, "real-pr": 2}
    assert data["synthetic_cases"] == 0 and data["has_synthetic"] is False

    for scope_name in ("real_only", "with_synthetic"):
        summary = report["scopes"][scope_name]["summary"]
        assert (summary["tp"], summary["fp"], summary["fn"]) == (2, 2, 1)
        assert summary["precision"] == pytest.approx(0.5)
        assert summary["recall"] == pytest.approx(2 / 3)
        assert summary["f1"] == pytest.approx(4 / 7)
        assert summary["macro_f1"] == pytest.approx(2 / 3)
        assert summary["severe_recall"] == pytest.approx(2 / 3)
        assert summary["fp_ratio"] == pytest.approx(0.5)
        assert summary["negative_trigger_rate"] == pytest.approx(1.0)
        assert summary["hard_negative_trigger_rate"] == pytest.approx(1.0)

    targets = report["targets"]
    assert targets["target_scope"] == "real_only"
    assert targets["severe_recall"]["actual"] == pytest.approx(2 / 3)
    assert targets["severe_recall"]["met"] is False
    assert targets["f1"]["actual"] == pytest.approx(4 / 7)
    assert targets["f1"]["met"] is False
    assert targets["fp_ratio"]["actual"] == pytest.approx(0.5)
    assert targets["fp_ratio"]["met"] is False
    assert targets["p95_latency_ms"]["actual"] is not None
    assert targets["p95_latency_ms"]["met"] is True
    assert targets["avg_cost_per_case_cny"]["actual"] == 0.0
    assert targets["avg_cost_per_case_cny"]["met"] is True
    assert targets["schema_valid_rate_final"]["actual"] is None
    assert targets["schema_valid_rate_final"]["met"] is None

    diagnostics = report["diagnostics"]
    assert diagnostics["failed_case_count"] == 0
    assert diagnostics["dropped_by_verifier"] == 0
    assert diagnostics["verifier_applicable"] is False
    assert diagnostics["invalid_predictions_count"] == 0
    assert diagnostics["dedup_dropped_count"] == 1
    assert diagnostics["dedup_dropped_by_reason"] == {"overlapping_same_rule": 1}
    assert diagnostics["schema_applicable"] is False
    assert diagnostics["schema_valid_rate_final"] is None

    latency = report["latency"]
    assert len(latency["samples_ms"]) == 3
    assert latency["p50_ms"] is not None and latency["p95_ms"] is not None
    assert latency["failure_rate"] == 0.0
    assert latency["survivorship_bias_warning"] is False
    assert report["cost"]["total_cost_cny"] == 0.0
    assert report["cost"]["llm_calls"] == 0

    case_by_id = {case["case_id"]: case for case in report["cases"]}
    assert set(case_by_id) == {"c1", "c2", "c3"}
    assert (case_by_id["c1"]["tp"], case_by_id["c1"]["fp"], case_by_id["c1"]["fn"]) == (1, 1, 1)
    assert case_by_id["c1"]["raw_prediction_count"] == 3
    assert len(case_by_id["c1"]["dedup_dropped"]) == 1
    assert case_by_id["c3"]["triggered_negative"] is True
    assert case_by_id["c3"]["latency_ms"] is not None

    # 可序列化且 Markdown 渲染包含必需结构
    text = report_to_json(report)
    parsed = json.loads(text)
    assert parsed["run_id"] == "run-test"
    md = render_markdown(report)
    for needle in [
        "real-only（主口径）",
        "with-synthetic（全量口径）",
        "TX-001",
        "MB-001",
        "CA-003",
        "LK-001",
        "N/A",
        "0.5714",
        "2 / 2 / 1",
        "split_manifest_hash",
        "predictions_file",
        "Schema 最终合法率",
        "目标核对",
    ]:
        assert needle in md, needle
    target_section = md.split("### 目标核对（主口径 real-only）")[1].split("## 4.")[0]
    target_lines = [line for line in target_section.splitlines() if line.startswith("| ") and "---" not in line]
    assert len(target_lines) >= 6
    for line in target_lines:
        assert line.count("|") == 5, line


def test_run_rules_eval_with_rule_producer_and_failed_case():
    dataset, _ = _dataset_and_predictions()

    def producer(case):
        if case.id == "c1":
            return [
                Prediction(
                    rule_id="TX-001",
                    file_path="src/main/java/com/example/OrderServiceImpl.java",
                    line_start=120,
                    line_end=126,
                    evidence="missing tx",
                )
            ]
        if case.id == "c2":
            raise RuntimeError("boom")
        return []

    report = run_rules_eval(
        dataset,
        "dev",
        rule_producer=producer,
        run_id="run-producer",
        created_at="2026-12-18T00:00:00Z",
        code_version="test",
    )
    assert report["metadata"]["prediction_source"] == "rules"
    summary = report["scopes"]["real_only"]["summary"]
    assert (summary["tp"], summary["fp"], summary["fn"]) == (1, 0, 2)
    assert summary["failed_cases"] == 1
    assert report["diagnostics"]["failed_case_count"] == 1
    assert report["diagnostics"]["failed_cases"] == [{"case_id": "c2", "error": "RuntimeError: boom"}]

    latency = report["latency"]
    assert len(latency["samples_ms"]) == 2
    assert len(latency["failed_case_samples_ms"]) == 1
    assert latency["failure_rate"] == pytest.approx(1 / 3)
    assert latency["survivorship_bias_warning"] is True

    case_by_id = {case["case_id"]: case for case in report["cases"]}
    assert case_by_id["c1"]["tp"] == 1
    assert case_by_id["c1"]["findings"][0]["source"] == "rule"
    assert case_by_id["c1"]["findings"][0]["confidence"] == 1.0
    assert case_by_id["c2"]["failed"] is True
    assert case_by_id["c2"]["error"] == "RuntimeError: boom"
    assert (case_by_id["c2"]["tp"], case_by_id["c2"]["fp"], case_by_id["c2"]["fn"]) == (0, 0, 1)
    assert case_by_id["c3"]["triggered_negative"] is False


def test_rule_producer_bad_return_type_is_failed_case():
    dataset, _ = _dataset_and_predictions()
    report = run_rules_eval(
        dataset,
        "dev",
        rule_producer=lambda case: {"findings": []},
        run_id="run-bad-producer",
        created_at="2026-12-18T00:00:00Z",
        code_version="test",
    )
    assert report["diagnostics"]["failed_case_count"] == 3
    assert report["scopes"]["real_only"]["summary"]["fn"] == 3
    assert report["scopes"]["real_only"]["summary"]["tp"] == 0
    assert report["scopes"]["real_only"]["summary"]["fp"] == 0
    assert all(case["failed"] for case in report["cases"])
    assert all("rule_producer must return" in case["error"] for case in report["cases"])


def test_runner_validation_errors():
    dataset, predictions = _dataset_and_predictions()
    with pytest.raises(RunnerError, match="unknown split"):
        run_rules_eval(dataset, "train", predictions_by_case=predictions)
    with pytest.raises(RunnerError, match="contains no cases"):
        run_rules_eval(dataset, "val", predictions_by_case=predictions)
    with pytest.raises(RunnerError, match="mutually exclusive"):
        run_rules_eval(
            dataset,
            "dev",
            predictions_by_case=predictions,
            rule_producer=lambda case: [],
        )
    with pytest.raises(RunnerError, match="unknown case_id"):
        run_rules_eval(dataset, "dev", predictions_by_case={"nope": []})
    with pytest.raises(RunnerError, match="must be a list"):
        run_rules_eval(dataset, "dev", predictions_by_case={"c1": "bad"})


def test_load_predictions_file_validation(tmp_path):
    loaded = load_predictions_file(PREDICTIONS)
    assert set(loaded) == {"c1", "c2", "c3"}
    assert len(loaded["c1"]) == 3 and len(loaded["c2"]) == 1 and len(loaded["c3"]) == 1

    bad_cases = [
        ("{bad json}\n", "invalid JSON"),
        ('{"case_id": "c1"}\n', "exact keys"),
        ('{"case_id": "c1", "findings": [], "extra": 1}\n', "exact keys"),
        ('{"case_id": "c1", "findings": {}}\n', "must be an array"),
        ('{"case_id": "c1", "findings": []}\n{"case_id": "c1", "findings": []}\n', "duplicate case_id"),
        ('{"case_id": "", "findings": []}\n', "non-empty string"),
    ]
    for index, (content, match) in enumerate(bad_cases):
        path = tmp_path / f"bad-{index}.jsonl"
        path.write_text(content, encoding="utf-8")
        with pytest.raises(RunnerError, match=match):
            load_predictions_file(path)
    with pytest.raises(RunnerError, match="cannot read"):
        load_predictions_file(tmp_path / "missing.jsonl")


def test_cli_eval_with_predictions_writes_json_and_markdown(tmp_path):
    runner = CliRunner()
    out_json = tmp_path / "out" / "report.json"
    out_md = tmp_path / "out" / "report.md"
    result = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--predictions",
            str(PREDICTIONS),
            "--output",
            str(out_json),
            "--markdown-output",
            str(out_md),
        ],
    )
    assert result.exit_code == 0, result.output
    assert out_json.is_file() and out_md.is_file()
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["metadata"]["mode"] == "rules"
    assert report["metadata"]["prediction_source"] == "predictions_file"
    assert report["scopes"]["real_only"]["summary"]["tp"] == 2
    assert report["scopes"]["real_only"]["summary"]["fp"] == 2
    assert report["scopes"]["real_only"]["summary"]["fn"] == 1
    md = out_md.read_text(encoding="utf-8")
    assert "# RepoGuard 评测报告" in md
    assert "real-only（主口径）" in md
    assert "TX-001" in md


def test_cli_eval_stdout_json_and_empty_rules_mode():
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--predictions",
            str(PREDICTIONS),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["scopes"]["real_only"]["summary"]["f1"] == pytest.approx(4 / 7)

    # 无 predictions 时 rules 模式走内置 T1-5 规则引擎（prediction_source=rules）
    rules_result = runner.invoke(
        app,
        ["eval", "--dataset", str(CASES), "--split", "dev", "--mode", "rules"],
    )
    assert rules_result.exit_code == 0, rules_result.output
    rules_report = json.loads(rules_result.stdout)
    assert rules_report["metadata"]["prediction_source"] == "rules"
    rules_summary = rules_report["scopes"]["real_only"]["summary"]
    # fixture diff 不含 Java/XML 规则可触发内容，规则引擎产出 0 条预测
    assert (rules_summary["tp"], rules_summary["fp"], rules_summary["fn"]) == (0, 0, 3)
    assert rules_summary["precision"] is None
    assert rules_summary["negative_trigger_rate"] == pytest.approx(0.0)
    assert any("T1-5" in item for item in rules_report["limitations"])


def test_cli_eval_error_exit_codes(tmp_path, monkeypatch):
    runner = CliRunner()

    missing_dataset = runner.invoke(
        app, ["eval", "--dataset", str(tmp_path / "nope.jsonl"), "--split", "dev"]
    )
    assert missing_dataset.exit_code == 2
    assert "数据集文件不存在" in missing_dataset.output

    bad_split = runner.invoke(
        app, ["eval", "--dataset", str(CASES), "--split", "train", "--mode", "rules"]
    )
    assert bad_split.exit_code == 2
    assert "未知 split" in bad_split.output

    bad_mode = runner.invoke(
        app, ["eval", "--dataset", str(CASES), "--split", "dev", "--mode", "unknown"]
    )
    assert bad_mode.exit_code == 2
    assert "未知评测模式" in bad_mode.output

    bad_agent_backend = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "agent",
            "--agent-backend",
            "bogus",
        ],
    )
    assert bad_agent_backend.exit_code == 2
    assert "未知 agent 后端" in bad_agent_backend.output

    agent_predictions = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "agent",
            "--predictions",
            str(PREDICTIONS),
        ],
    )
    assert agent_predictions.exit_code == 2
    assert "--predictions 仅支持" in agent_predictions.output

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
    agent_live = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "agent",
            "--agent-backend",
            "live",
        ],
    )
    assert agent_live.exit_code == 2
    assert "live agent 后端配置错误" in agent_live.output

    missing_predictions = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--predictions",
            str(tmp_path / "missing-pred.jsonl"),
        ],
    )
    assert missing_predictions.exit_code == 2
    assert "预测文件不存在" in missing_predictions.output

    bad_dataset = tmp_path / "bad-cases.jsonl"
    bad_dataset.write_text("{bad json}\n", encoding="utf-8")
    invalid_dataset = runner.invoke(
        app, ["eval", "--dataset", str(bad_dataset), "--split", "dev", "--mode", "rules"]
    )
    assert invalid_dataset.exit_code == 1
    assert "invalid JSON" in invalid_dataset.output

    bad_predictions = tmp_path / "bad-predictions.jsonl"
    bad_predictions.write_text("{bad json}\n", encoding="utf-8")
    invalid_predictions = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(CASES),
            "--split",
            "dev",
            "--mode",
            "rules",
            "--predictions",
            str(bad_predictions),
        ],
    )
    assert invalid_predictions.exit_code == 1
    assert "invalid JSON" in invalid_predictions.output
