"""评测指标计算（docs/eval-rubric.md §6-§8 v0.1）。"""

from __future__ import annotations

import math
from typing import Any, Sequence

from ..models import RULE_CATALOG, RULE_ORDER, SEVERE_SEVERITIES
from .dataset import REAL_NEGATIVE_SOURCES, REAL_POSITIVE_SOURCES, Case
from .matcher import CaseMatchResult

SCOPES: tuple[str, ...] = ("real_only", "with_synthetic")


def case_in_scope(case: Case, scope: str) -> bool:
    if scope == "with_synthetic":
        return True
    if scope == "real_only":
        if case.kind == "positive":
            return case.source in REAL_POSITIVE_SOURCES
        return case.source in REAL_NEGATIVE_SOURCES
    raise ValueError(f"unknown scope: {scope!r}")


def safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def f1_value(tp: int, fp: int, fn: int) -> float | None:
    denominator = 2 * tp + fp + fn
    if denominator == 0:
        return None
    return (2 * tp) / denominator


def nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    """nearest-rank 百分位数：x[ceil(p/100 * N)]（1-based）。空序列返回 None。"""
    if not values:
        return None
    if not (0 <= percentile <= 100):
        raise ValueError("percentile must be within [0, 100]")
    ordered = sorted(float(value) for value in values)
    rank = int(math.ceil((percentile / 100.0) * len(ordered)))
    rank = min(max(rank, 1), len(ordered))
    return ordered[rank - 1]


def compute_scope_metrics(
    results: Sequence[CaseMatchResult],
    scope: str,
) -> dict[str, Any]:
    """计算指定口径下的 micro/macro 指标与逐规则明细。"""
    selected = [result for result in results if case_in_scope(result.case, scope)]

    tp = sum(result.tp for result in selected)
    fp = sum(result.fp for result in selected)
    fn = sum(result.fn for result in selected)
    precision = safe_div(tp, tp + fp)
    recall = safe_div(tp, tp + fn)
    micro_f1 = f1_value(tp, fp, fn)

    by_rule: dict[str, dict[str, Any]] = {}
    for rule_id in RULE_ORDER:
        spec = RULE_CATALOG[rule_id]
        by_rule[rule_id] = {
            "rule_id": rule_id,
            "category": spec.category,
            "default_severity": spec.severity,
            "label_count": 0,
            "tp": 0,
            "fp": 0,
            "fn": 0,
            "precision": None,
            "recall": None,
            "f1": None,
            "severe_label_count": 0,
            "severe_tp": 0,
            "severe_recall": None,
            "macro_included": False,
            "negative_fp_findings": 0,
        }

    severe_label_count = 0
    severe_tp = 0
    invalid_predictions = 0
    dedup_dropped = 0
    failed_cases = 0
    positive_cases = 0
    negative_cases = 0
    negative_triggered = 0
    hard_negative_cases = 0
    hard_negative_triggered = 0
    synthetic_cases = 0

    for result in selected:
        case = result.case
        if case.kind == "positive":
            positive_cases += 1
        else:
            negative_cases += 1
            if result.triggered_negative:
                negative_triggered += 1
            if case.source == "hard-negative" or "hard-negative" in case.tags:
                hard_negative_cases += 1
                if result.triggered_negative:
                    hard_negative_triggered += 1
        if case.is_synthetic:
            synthetic_cases += 1
        invalid_predictions += result.invalid_predictions
        dedup_dropped += len(result.dedup_dropped)
        if result.failed:
            failed_cases += 1

        for finding in result.findings:
            rule_id = finding.get("rule_id")
            if rule_id in by_rule and finding.get("outcome") == "FP":
                row = by_rule[rule_id]
                row["fp"] += 1
                if case.kind == "negative":
                    row["negative_fp_findings"] += 1

        for label in result.labels:
            rule_id = label["rule_id"]
            row = by_rule[rule_id]
            row["label_count"] += 1
            severe = label["severity"] in SEVERE_SEVERITIES
            if severe:
                row["severe_label_count"] += 1
                severe_label_count += 1
            if label["outcome"] == "TP":
                row["tp"] += 1
                if severe:
                    row["severe_tp"] += 1
                    severe_tp += 1
            else:
                row["fn"] += 1

    for rule_id in RULE_ORDER:
        row = by_rule[rule_id]
        if row["label_count"] == 0:
            # 无标签规则在逐规则明细中记 N/A，不参与 macro F1；但仍保留 FP 计数。
            row["precision"] = None
            row["recall"] = None
            row["f1"] = None
            row["severe_recall"] = None
        else:
            row["precision"] = safe_div(row["tp"], row["tp"] + row["fp"])
            row["recall"] = safe_div(row["tp"], row["tp"] + row["fn"])
            row["f1"] = f1_value(row["tp"], row["fp"], row["fn"])
            row["severe_recall"] = safe_div(row["severe_tp"], row["severe_label_count"])
        row["macro_included"] = row["label_count"] >= 1

    macro_scores = [
        by_rule[rule_id]["f1"]
        for rule_id in RULE_ORDER
        if by_rule[rule_id]["macro_included"] and by_rule[rule_id]["f1"] is not None
    ]
    macro_f1 = sum(macro_scores) / len(macro_scores) if macro_scores else None

    fp_ratio = safe_div(fp, tp + fp)
    negative_trigger_rate = safe_div(negative_triggered, negative_cases)
    hard_negative_trigger_rate = safe_div(hard_negative_triggered, hard_negative_cases)
    severe_recall = safe_div(severe_tp, severe_label_count)

    summary: dict[str, Any] = {
        "scope": scope,
        "case_count": len(selected),
        "positive_cases": positive_cases,
        "negative_cases": negative_cases,
        "synthetic_cases": synthetic_cases,
        "failed_cases": failed_cases,
        "label_count": tp + fn,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": micro_f1,
        "macro_f1": macro_f1,
        "macro_f1_rule_count": len(macro_scores),
        "severe_label_count": severe_label_count,
        "severe_tp": severe_tp,
        "severe_recall": severe_recall,
        "fp_ratio": fp_ratio,
        "negative_cases_count": negative_cases,
        "negative_triggered_cases": negative_triggered,
        "negative_trigger_rate": negative_trigger_rate,
        "hard_negative_cases_count": hard_negative_cases,
        "hard_negative_triggered_cases": hard_negative_triggered,
        "hard_negative_trigger_rate": hard_negative_trigger_rate,
        "invalid_predictions": invalid_predictions,
        "dedup_dropped": dedup_dropped,
        "schema_valid_rate": None,
    }
    return {
        "summary": summary,
        "by_rule": [by_rule[rule_id] for rule_id in RULE_ORDER],
    }


def compute_all_scopes(results: Sequence[CaseMatchResult]) -> dict[str, dict[str, Any]]:
    return {scope: compute_scope_metrics(results, scope) for scope in SCOPES}
