"""T1-2：指标计算单测（手算对照、口径过滤、零分母与 nearest-rank）。"""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

import pytest

from repoguard.eval.dataset import load_dataset
from repoguard.eval.matcher import Prediction, match_case
from repoguard.eval.metrics import (
    compute_all_scopes,
    compute_scope_metrics,
    nearest_rank,
)
from repoguard.eval.runner import load_predictions_file
from repoguard.models import RULE_ORDER

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "eval"


def _fixture_results():
    dataset = load_dataset(FIXTURE_DIR / "cases.jsonl")
    predictions = load_predictions_file(FIXTURE_DIR / "predictions.jsonl")
    cases = {case.id: case for case in dataset.cases}
    results = [match_case(cases[case_id], predictions[case_id]) for case_id in ("c1", "c2", "c3")]
    return cases, predictions, results


def test_hand_calculation_metrics_match_rubric_example():
    cases, predictions, results = _fixture_results()
    scopes = compute_all_scopes(results)
    assert set(scopes) == {"real_only", "with_synthetic"}

    for scope_name in ("real_only", "with_synthetic"):
        summary = scopes[scope_name]["summary"]
        assert (summary["tp"], summary["fp"], summary["fn"]) == (2, 2, 1)
        assert summary["precision"] == pytest.approx(0.5)
        assert summary["recall"] == pytest.approx(2 / 3)
        assert summary["f1"] == pytest.approx(4 / 7)
        assert summary["macro_f1"] == pytest.approx(2 / 3)
        assert summary["macro_f1_rule_count"] == 3
        assert summary["severe_recall"] == pytest.approx(2 / 3)
        assert (summary["severe_tp"], summary["severe_label_count"]) == (2, 3)
        assert summary["fp_ratio"] == pytest.approx(0.5)
        assert summary["negative_trigger_rate"] == pytest.approx(1.0)
        assert summary["hard_negative_trigger_rate"] == pytest.approx(1.0)
        assert (summary["negative_cases_count"], summary["negative_triggered_cases"]) == (1, 1)
        assert (summary["hard_negative_cases_count"], summary["hard_negative_triggered_cases"]) == (1, 1)
        assert summary["case_count"] == 3
        assert (summary["positive_cases"], summary["negative_cases"], summary["synthetic_cases"]) == (2, 1, 0)
        assert summary["label_count"] == 3
        assert summary["invalid_predictions"] == 0
        assert summary["dedup_dropped"] == 1
        assert summary["failed_cases"] == 0
        assert summary["schema_valid_rate"] is None

        by_rule = {row["rule_id"]: row for row in scopes[scope_name]["by_rule"]}
        assert [row["rule_id"] for row in scopes[scope_name]["by_rule"]] == list(RULE_ORDER)
        assert len(by_rule) == 12

        tx = by_rule["TX-001"]
        assert (tx["label_count"], tx["tp"], tx["fp"], tx["fn"]) == (1, 1, 0, 0)
        assert tx["precision"] == pytest.approx(1.0)
        assert tx["recall"] == pytest.approx(1.0)
        assert tx["f1"] == pytest.approx(1.0)
        assert tx["severe_recall"] == pytest.approx(1.0)
        assert tx["macro_included"] is True

        mb1 = by_rule["MB-001"]
        assert (mb1["label_count"], mb1["tp"], mb1["fp"], mb1["fn"]) == (1, 0, 0, 1)
        assert mb1["precision"] is None  # TP+FP=0 -> N/A
        assert mb1["recall"] == pytest.approx(0.0)
        assert mb1["f1"] == pytest.approx(0.0)
        assert mb1["macro_included"] is True

        mb2 = by_rule["MB-002"]
        assert (mb2["label_count"], mb2["tp"], mb2["fp"], mb2["fn"]) == (0, 0, 1, 0)
        # 无标签规则逐规则明细记 N/A（保留 FP 计数），不计入 macro
        assert mb2["precision"] is None
        assert mb2["recall"] is None
        assert mb2["f1"] is None
        assert mb2["severe_recall"] is None
        assert mb2["macro_included"] is False

        ca3 = by_rule["CA-003"]
        assert (ca3["label_count"], ca3["tp"], ca3["fp"], ca3["fn"]) == (1, 1, 0, 0)
        assert ca3["f1"] == pytest.approx(1.0)

        lk = by_rule["LK-001"]
        assert (lk["label_count"], lk["tp"], lk["fp"], lk["fn"]) == (0, 0, 1, 0)
        assert lk["f1"] is None
        assert lk["negative_fp_findings"] == 1

        for rule_id in ("TX-002", "MB-002", "CA-001", "CA-002", "CA-003", "CC-001", "CC-002", "SE-001", "MQ-001"):
            row = by_rule[rule_id]
            if row["label_count"] == 0:
                assert row["precision"] is None and row["recall"] is None and row["f1"] is None
                assert row["macro_included"] is False


def test_real_only_excludes_synthetic_while_with_synthetic_includes_all():
    cases, predictions, results = _fixture_results()
    c1 = cases["c1"]
    synthetic_label = replace(c1.labels[0], source="synthetic")
    c4 = replace(
        c1,
        id="c4",
        kind="positive",
        source="synthetic",
        tags=(),
        labels=(synthetic_label,),
    )
    c5 = replace(
        cases["c3"],
        id="c5",
        kind="negative",
        source="synthetic-negative",
        tags=(),
        labels=(),
    )
    r4 = match_case(c4, [predictions["c1"][0]])  # F1 命中 L1 -> TP
    r5 = match_case(c5, [])  # 空预测 -> 负样本未触发
    assert (r4.tp, r4.fp, r4.fn) == (1, 0, 0)
    assert (r5.tp, r5.fp, r5.fn) == (0, 0, 0)
    assert r4.case.is_synthetic and r5.case.is_synthetic

    all_results = results + [r4, r5]
    real_only = compute_scope_metrics(all_results, "real_only")["summary"]
    with_synthetic = compute_scope_metrics(all_results, "with_synthetic")["summary"]

    assert real_only["case_count"] == 3
    assert (real_only["tp"], real_only["fp"], real_only["fn"]) == (2, 2, 1)
    assert real_only["synthetic_cases"] == 0
    assert real_only["label_count"] == 3

    assert with_synthetic["case_count"] == 5
    assert (with_synthetic["tp"], with_synthetic["fp"], with_synthetic["fn"]) == (3, 2, 1)
    assert with_synthetic["synthetic_cases"] == 2
    assert with_synthetic["positive_cases"] == 3
    assert with_synthetic["negative_cases"] == 2
    assert with_synthetic["label_count"] == 4
    assert with_synthetic["precision"] == pytest.approx(3 / 5)
    assert with_synthetic["recall"] == pytest.approx(3 / 4)
    assert with_synthetic["f1"] == pytest.approx(6 / 9)
    assert with_synthetic["negative_trigger_rate"] == pytest.approx(1 / 2)
    assert with_synthetic["hard_negative_trigger_rate"] == pytest.approx(1.0)


def test_zero_denominators_are_none_not_zero():
    cases, _, _ = _fixture_results()
    empty_negative = match_case(cases["c3"], [])
    summary = compute_scope_metrics([empty_negative], "real_only")["summary"]
    assert summary["tp"] == summary["fp"] == summary["fn"] == 0
    assert summary["precision"] is None
    assert summary["recall"] is None
    assert summary["f1"] is None
    assert summary["macro_f1"] is None
    assert summary["severe_recall"] is None
    assert summary["fp_ratio"] is None
    assert summary["negative_trigger_rate"] == pytest.approx(0.0)
    assert summary["hard_negative_trigger_rate"] == pytest.approx(0.0)
    by_rule = compute_scope_metrics([empty_negative], "real_only")["by_rule"]
    assert all(row["f1"] is None and row["macro_included"] is False for row in by_rule)

    empty_scope = compute_scope_metrics([], "real_only")["summary"]
    assert empty_scope["case_count"] == 0
    assert empty_scope["precision"] is None
    assert empty_scope["recall"] is None
    assert empty_scope["f1"] is None
    assert empty_scope["macro_f1"] is None
    assert empty_scope["negative_trigger_rate"] is None
    assert empty_scope["hard_negative_trigger_rate"] is None
    assert empty_scope["fp_ratio"] is None
    with pytest.raises(ValueError):
        compute_scope_metrics([empty_negative], "unknown")


def test_severe_recall_ignores_medium_labels_and_failed_invalid_aggregation():
    cases, _, _ = _fixture_results()
    c1 = cases["c1"]
    medium_label = replace(
        c1.labels[0],
        rule_id="CA-001",
        severity="MEDIUM",
        evidence="cache issue",
    )
    medium_case = replace(c1, id="medium", labels=(medium_label,))
    medium_matched = match_case(
        medium_case,
        [
            Prediction(
                rule_id="CA-001",
                file_path=medium_label.file_path,
                line_start=medium_label.line_start,
                line_end=medium_label.line_end,
                evidence="cache issue",
            ).to_finding()
        ],
    )
    assert (medium_matched.tp, medium_matched.fp, medium_matched.fn) == (1, 0, 0)
    scope = compute_scope_metrics([medium_matched], "with_synthetic")
    summary = scope["summary"]
    assert summary["tp"] == 1
    assert summary["severe_label_count"] == 0
    assert summary["severe_recall"] is None
    assert summary["macro_f1"] == pytest.approx(1.0)
    ca1 = {row["rule_id"]: row for row in scope["by_rule"]}["CA-001"]
    assert ca1["severe_recall"] is None and ca1["f1"] == pytest.approx(1.0)

    # 失败 case + invalid_predictions + dedup_dropped 聚合
    failed_c1 = match_case(c1, [], failed=True, error="timeout")
    invalid_c2 = match_case(
        cases["c2"],
        [
            {
                "rule_id": "CA-003",
                "severity": "HIGH",
                "file_path": "src/main/java/com/example/CartService.java",
                "line_start": 10,
                "line_end": 30,  # 越界
                "confidence": 0.5,
                "source": "rule",
                "status": "open",
                "evidence": "bad",
                "fingerprint": "bad1",
            }
        ],
    )
    empty_c3 = match_case(cases["c3"], [])
    combined = compute_scope_metrics([failed_c1, invalid_c2, empty_c3], "with_synthetic")["summary"]
    assert combined["failed_cases"] == 1
    assert combined["invalid_predictions"] == 1
    assert (combined["tp"], combined["fp"], combined["fn"]) == (0, 1, 3)
    assert combined["negative_trigger_rate"] == pytest.approx(0.0)
    assert combined["dedup_dropped"] == 0


@pytest.mark.parametrize(
    "values, pct, expected",
    [
        ([], 50, None),
        ([10], 50, 10),
        ([1, 2, 3, 4, 5], 50, 3),
        ([1, 2, 3, 4, 5], 95, 5),
        ([40, 10, 30, 20], 50, 20),
        ([40, 10, 30, 20], 95, 40),
        ([1, 2, 3, 4, 5], 0, 1),
        ([1, 2, 3, 4, 5], 100, 5),
        (list(range(1, 101)), 95, 95),
    ],
)
def test_nearest_rank(values, pct, expected):
    result = nearest_rank(values, pct)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)
    if values:
        ordered = sorted(values)
        rank = max(1, math.ceil(pct / 100 * len(values)))
        assert result == ordered[rank - 1]


@pytest.mark.parametrize("pct", [-1, 101, 150])
def test_nearest_rank_rejects_invalid_percentile(pct):
    with pytest.raises(ValueError):
        nearest_rank([1, 2, 3], pct)
