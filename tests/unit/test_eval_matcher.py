"""T1-2：Finding 归一化、去重与匹配单测（含手算对照）。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from repoguard.eval.dataset import load_dataset
from repoguard.eval.matcher import (
    Prediction,
    dedupe_findings,
    match_case,
    normalize_finding,
)
from repoguard.eval.runner import load_predictions_file
from repoguard.models import RULE_CATALOG

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "eval"
PATH = "src/A.java"


def _fixture():
    dataset = load_dataset(FIXTURE_DIR / "cases.jsonl")
    predictions = load_predictions_file(FIXTURE_DIR / "predictions.jsonl")
    return {case.id: case for case in dataset.cases}, predictions


def _insertion_diff(path: str, new_start: int, count: int) -> str:
    lines = [
        f"diff --git a/{path} b/{path}",
        f"--- a/{path}",
        f"+++ b/{path}",
        f"@@ -1,0 +{new_start},{count} @@",
    ]
    lines.extend(f"+    // added line {number}" for number in range(new_start, new_start + count))
    return "\n".join(lines) + "\n"


def _write_custom_case(
    tmp_path: Path,
    *,
    diff_text: str,
    labels: list[dict] | None = None,
    case_id: str = "x",
    kind: str = "positive",
    source: str = "real-pr",
    tags: list[str] | None = None,
):
    root = tmp_path / case_id
    diffs_dir = root / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)
    (diffs_dir / "d.diff").write_text(diff_text, encoding="utf-8", newline="\n")
    record = {
        "id": case_id,
        "repo_url": "https://github.com/example/demo",
        "pr": 1,
        "base_sha": "1111111",
        "head_sha": "2222222",
        "diff_path": "diffs/d.diff",
        "diff_hash": "sha256:" + hashlib.sha256(diff_text.encode("utf-8")).hexdigest(),
        "split": "dev",
        "kind": kind,
        "source": source,
        "tags": tags if tags is not None else (["hard-negative"] if source == "hard-negative" else []),
        "annotation_version": "test",
        "annotator": "test",
        "reviewer": "test",
        "labels": labels or [],
        "notes": "safety basis" if source == "hard-negative" else "",
    }
    (root / "cases.jsonl").write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    return load_dataset(root / "cases.jsonl").cases[0]


def _label_dict(
    rule_id: str,
    line_start: int,
    line_end: int,
    *,
    file_path: str = PATH,
    source: str = "real-pr",
    evidence: str = "evidence",
) -> dict:
    return {
        "rule_id": rule_id,
        "severity": RULE_CATALOG[rule_id].severity,
        "file_path": file_path,
        "line_start": line_start,
        "line_end": line_end,
        "evidence": evidence,
        "source": source,
    }


def _finding(
    rule_id: str,
    line_start: int,
    line_end: int,
    *,
    file_path: str = PATH,
    severity: str | None = None,
    confidence: float = 0.5,
    evidence: str = "finding evidence",
    fingerprint: str | None = None,
    source: str = "rule+llm",
    status: str = "open",
) -> dict:
    spec = RULE_CATALOG.get(rule_id)
    payload = {
        "rule_id": rule_id,
        "category": spec.category if spec else "transaction",
        "severity": severity or (spec.severity if spec else "HIGH"),
        "file_path": file_path,
        "line_start": line_start,
        "line_end": line_end,
        "title": "title",
        "evidence": evidence,
        "evidence_refs": [
            {"file_path": file_path, "line_start": line_start, "line_end": line_end, "quote": "q"}
        ],
        "suggestion": "fix it",
        "confidence": confidence,
        "source": source,
        "status": status,
    }
    if fingerprint is not None:
        payload["fingerprint"] = fingerprint
    return payload


def test_hand_calculation_fixture_cases():
    cases, predictions = _fixture()

    c1 = match_case(cases["c1"], predictions["c1"])
    assert (c1.tp, c1.fp, c1.fn) == (1, 1, 1)
    assert c1.invalid_predictions == 0
    assert len(c1.dedup_dropped) == 1
    dropped = c1.dedup_dropped[0]
    assert dropped["fingerprint"] == "f2"
    assert dropped["reason"] == "overlapping_same_rule"
    assert dropped["kept_fingerprint"] == "f1"
    assert [(f["fingerprint"], f["outcome"], f["matched_label_id"]) for f in c1.findings] == [
        ("f1", "TP", "c1:L001"),
        ("f3", "FP", None),
    ]
    assert [(label["label_id"], label["outcome"]) for label in c1.labels] == [
        ("c1:L001", "TP"),
        ("c1:L002", "FN"),
    ]
    assert c1.triggered_negative is False
    assert c1.matches == [
        {
            "finding_index": 0,
            "fingerprint": "f1",
            "label_id": "c1:L001",
            "overlap_lines": 5,
            "finding_line_start": 124,
            "finding_line_end": 128,
            "label_line_start": 120,
            "label_line_end": 126,
        }
    ]

    c2 = match_case(cases["c2"], predictions["c2"])
    assert (c2.tp, c2.fp, c2.fn) == (1, 0, 0)
    assert c2.matches[0]["finding_line_start"] == 61
    assert c2.matches[0]["finding_line_end"] == 62
    assert c2.matches[0]["label_id"] == "c2:L001"
    # 扩展区间 [59,64] 与 label [55,60] 重叠 59、60 两行（证明 ±2 生效）
    assert c2.matches[0]["overlap_lines"] == 2
    assert c2.triggered_negative is False

    c3 = match_case(cases["c3"], predictions["c3"])
    assert (c3.tp, c3.fp, c3.fn) == (0, 1, 0)
    assert c3.triggered_negative is True
    assert c3.findings[0]["outcome"] == "FP"
    assert c3.findings[0]["fingerprint"] == "f5"

    totals = [c1, c2, c3]
    assert sum(r.tp for r in totals) == 2
    assert sum(r.fp for r in totals) == 2
    assert sum(r.fn for r in totals) == 1
    assert sum(len(r.dedup_dropped) for r in totals) == 1


def test_match_window_plus_minus_2_matches_and_plus_minus_3_misses(tmp_path):
    diff = _insertion_diff(PATH, 10, 21)  # 新增行 10..30
    labels = [_label_dict("TX-001", 15, 15)]
    case = _write_custom_case(tmp_path, diff_text=diff, labels=labels)

    within_low = match_case(case, [_finding("TX-001", 13, 13)])
    assert (within_low.tp, within_low.fp, within_low.fn) == (1, 0, 0)
    assert within_low.matches[0]["overlap_lines"] == 1

    within_high = match_case(case, [_finding("TX-001", 17, 17)])
    assert (within_high.tp, within_high.fp, within_high.fn) == (1, 0, 0)

    # 距离 3 行：扩展区间 [10,14] 与 [15,15] 不相交 -> FP + FN
    too_low = match_case(case, [_finding("TX-001", 12, 12)])
    assert (too_low.tp, too_low.fp, too_low.fn) == (0, 1, 1)
    assert too_low.findings[0]["invalid_reason"] is None

    too_high = match_case(case, [_finding("TX-001", 18, 18)])
    assert (too_high.tp, too_high.fp, too_high.fn) == (0, 1, 1)


def test_fingerprint_dedupe_keeps_highest_priority_and_normalizes_whitespace(tmp_path):
    diff = _insertion_diff(PATH, 10, 21)
    case = _write_custom_case(
        tmp_path, diff_text=diff, kind="negative", source="hard-negative", tags=["hard-negative"]
    )

    low = _finding("TX-001", 10, 10, confidence=0.4, fingerprint="same")
    high = _finding("TX-001", 15, 15, confidence=0.9, fingerprint="same")
    result = match_case(case, [low, high])
    assert result.fp == 1 and result.tp == 0 and result.fn == 0
    assert [f["finding_index"] for f in result.findings] == [1]
    assert len(result.dedup_dropped) == 1
    assert result.dedup_dropped[0]["reason"] == "duplicate_fingerprint"
    assert result.dedup_dropped[0]["finding_index"] == 0
    assert result.dedup_dropped[0]["kept_finding_index"] == 1

    first = _finding("TX-001", 20, 20, evidence="a   b\nc")
    second = _finding("TX-001", 20, 20, evidence=" a b   c ")
    n1 = normalize_finding(first, 0, case)
    n2 = normalize_finding(second, 1, case)
    assert n1.fingerprint == n2.fingerprint
    deduped, dropped = dedupe_findings([n2, n1])
    assert len(deduped) == 1 and len(dropped) == 1
    assert deduped[0].fingerprint == n1.fingerprint


def test_structural_dedupe_priority_tiebreak_and_rule_isolation(tmp_path):
    diff = _insertion_diff(PATH, 10, 31)  # 新增行 10..40
    case = _write_custom_case(
        tmp_path, diff_text=diff, kind="negative", source="hard-negative", tags=["hard-negative"]
    )

    findings = [
        _finding("TX-001", 10, 20, confidence=0.6, fingerprint="A"),
        _finding("TX-001", 20, 25, confidence=0.8, fingerprint="B"),
        _finding("TX-001", 10, 20, confidence=0.7, fingerprint="C"),
        _finding("TX-001", 26, 27, confidence=0.5, fingerprint="D"),
        _finding("CA-001", 10, 25, confidence=0.5, fingerprint="E"),
    ]
    result = match_case(case, findings)
    kept = [(f["fingerprint"], f["rule_id"]) for f in result.findings]
    assert kept == [("B", "TX-001"), ("D", "TX-001"), ("E", "CA-001")]
    assert result.fp == 3
    assert [(d["fingerprint"], d["reason"], d["kept_fingerprint"]) for d in result.dedup_dropped] == [
        ("A", "overlapping_same_rule", "B"),
        ("C", "overlapping_same_rule", "B"),
    ]

    # 完全相同坐标与置信度时按 fingerprint 字典序升序保留
    tie_findings = [
        _finding("TX-001", 10, 12, confidence=0.8, fingerprint="z"),
        _finding("TX-001", 10, 12, confidence=0.8, fingerprint="a"),
    ]
    tie_result = match_case(case, tie_findings)
    assert [f["fingerprint"] for f in tie_result.findings] == ["a"]
    assert tie_result.dedup_dropped[0]["fingerprint"] == "z"


def test_severity_or_rule_mismatch_is_fp_without_invalid(tmp_path):
    cases, _ = _fixture()
    c1 = cases["c1"]
    finding_wrong_severity = _finding("TX-001", 120, 126, file_path=c1.labels[0].file_path, severity="MEDIUM")
    finding_wrong_rule = _finding("MB-002", 140, 140, file_path=c1.labels[0].file_path)
    result = match_case(c1, [finding_wrong_severity, finding_wrong_rule])
    assert (result.tp, result.fp, result.fn) == (0, 2, 2)
    assert result.invalid_predictions == 0
    assert all(f["invalid_reason"] is None for f in result.findings)
    assert [label["outcome"] for label in result.labels] == ["FN", "FN"]


def test_invalid_predictions_counted_as_fp_and_invalid_predictions():
    cases, _ = _fixture()
    c1 = cases["c1"]
    path = c1.labels[0].file_path
    raws = [
        _finding("TX-001", 120, 120, file_path="../evil.java", fingerprint="i1"),
        _finding("TX-001", 120, 120, file_path="src/Other.java", fingerprint="i2"),
        _finding("TX-001", 126, 120, file_path=path, fingerprint="i3"),
        _finding("TX-001", 140, 142, file_path=path, fingerprint="i4"),
        _finding("TX-001", 127, 129, file_path=path, fingerprint="i5"),
        _finding("XX-001", 120, 120, file_path=path, fingerprint="i6"),
        _finding("TX-001", 120, 120, file_path=path, fingerprint="i7", status="resolved"),
        "not-a-dict",
    ]
    result = match_case(c1, raws)
    assert (result.tp, result.fp, result.fn) == (0, 8, 2)
    assert result.invalid_predictions == 8
    assert result.dedup_dropped == []
    reasons = {f["fingerprint"]: f["invalid_reason"] for f in result.findings[:-1]}
    assert reasons == {
        "i1": "invalid_path",
        "i2": "file_not_in_diff",
        "i3": "line_range_invalid",
        "i4": "line_out_of_bounds",
        "i5": "no_added_line",
        "i6": "schema_invalid",
        "i7": "schema_invalid",
    }
    assert result.findings[-1]["invalid_reason"] == "schema_invalid"


def test_one_finding_picks_label_with_most_overlap_one_to_one(tmp_path):
    diff = _insertion_diff(PATH, 1, 20)
    labels = [_label_dict("TX-001", 5, 7), _label_dict("TX-001", 8, 12)]
    case = _write_custom_case(tmp_path, diff_text=diff, labels=labels)
    result = match_case(case, [_finding("TX-001", 8, 12, confidence=0.9)])
    assert (result.tp, result.fp, result.fn) == (1, 0, 1)
    assert result.matches[0]["label_id"] == "x:L002"
    assert result.matches[0]["overlap_lines"] == 5
    assert [(label["label_id"], label["outcome"]) for label in result.labels] == [
        ("x:L001", "FN"),
        ("x:L002", "TP"),
    ]

    # 两个 finding 竞争同一 label：高置信度先匹配，另一个 FP
    single_label_case = _write_custom_case(
        tmp_path,
        diff_text=diff,
        labels=[_label_dict("TX-001", 10, 12)],
        case_id="y",
    )
    result2 = match_case(
        single_label_case,
        [
            _finding("TX-001", 10, 10, confidence=0.4, fingerprint="low"),
            _finding("TX-001", 12, 12, confidence=0.9, fingerprint="high"),
        ],
    )
    assert (result2.tp, result2.fp, result2.fn) == (1, 1, 0)
    assert [(f["fingerprint"], f["outcome"]) for f in result2.findings] == [
        ("low", "FP"),
        ("high", "TP"),
    ]


def test_label_tiebreak_uses_distance_then_line_start(tmp_path):
    diff = _insertion_diff(PATH, 1, 20)
    labels = [_label_dict("TX-001", 10, 12), _label_dict("TX-001", 14, 16)]
    case = _write_custom_case(tmp_path, diff_text=diff, labels=labels)
    # 扩展区间 [10,16]：与两个标签各重叠 3 行；|start 距离| 均为 2；取 label.line_start 更小者
    result = match_case(case, [_finding("TX-001", 12, 14)])
    assert result.matches[0]["label_id"] == "x:L001"
    assert result.matches[0]["overlap_lines"] == 3
    assert result.fn == 1

    diff2 = _insertion_diff("src/B.java", 1, 20)
    labels2 = [
        _label_dict("TX-001", 10, 12, file_path="src/B.java"),
        _label_dict("TX-001", 13, 15, file_path="src/B.java"),
    ]
    case2 = _write_custom_case(tmp_path, diff_text=diff2, labels=labels2, case_id="z")
    # 扩展区间 [10,15] 与两者各重叠 3 行；距离 2 vs 1，应选 L2
    result2 = match_case(case2, [_finding("TX-001", 12, 13, file_path="src/B.java")])
    assert result2.matches[0]["label_id"] == "z:L002"


def test_prediction_dataclass_builds_rule_finding(tmp_path):
    diff = _insertion_diff(PATH, 10, 10)
    case = _write_custom_case(
        tmp_path, diff_text=diff, labels=[_label_dict("TX-001", 12, 12)]
    )
    prediction = Prediction(
        rule_id="TX-001",
        file_path=PATH,
        line_start=12,
        line_end=12,
        evidence="missing transaction",
    )
    finding = prediction.to_finding()
    assert finding["category"] == "transaction"
    assert finding["severity"] == "HIGH"
    assert finding["source"] == "rule"
    assert finding["confidence"] == 1.0
    assert finding["status"] == "open"
    assert len(finding["evidence_refs"]) == 1
    result = match_case(case, [finding])
    assert (result.tp, result.fp, result.fn) == (1, 0, 0)


def test_failed_case_and_negative_trigger_with_invalid_finding(tmp_path):
    cases, predictions = _fixture()
    failed = match_case(cases["c1"], predictions["c1"], failed=True, error="boom")
    assert failed.failed is True and failed.error == "boom"
    assert failed.raw_predictions == [] and failed.findings == []
    assert (failed.tp, failed.fp, failed.fn) == (0, 0, 2)

    failed_negative = match_case(cases["c3"], predictions["c3"], failed=True, error="boom")
    assert (failed_negative.tp, failed_negative.fp, failed_negative.fn) == (0, 0, 0)
    assert failed_negative.triggered_negative is False

    diff = _insertion_diff(PATH, 10, 5)
    negative = _write_custom_case(
        tmp_path,
        diff_text=diff,
        case_id="neg",
        kind="negative",
        source="hard-negative",
        tags=["hard-negative"],
    )
    result = match_case(negative, [_finding("TX-001", 10, 10, file_path="../bad.java", fingerprint="bad")])
    assert (result.tp, result.fp, result.fn) == (0, 1, 0)
    assert result.invalid_predictions == 1
    assert result.triggered_negative is True
    assert result.findings[0]["invalid_reason"] == "invalid_path"
