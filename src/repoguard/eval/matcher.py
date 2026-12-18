"""Finding 归一化、去重与一对一贪心匹配（docs/eval-rubric.md v0.1）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ..ingest.guards import canonical_repo_path
from ..models import RULE_CATALOG, SEVERITIES, SEVERITY_RANK, severity_rank
from .dataset import Case, Label

MATCH_WINDOW = 2


@dataclass(frozen=True)
class NormalizedFinding:
    index: int
    raw: Any
    rule_id: str
    severity: str
    file_path: str
    raw_file_path: str
    line_start: int
    line_end: int
    confidence: float
    source: str
    status: str
    evidence: str
    fingerprint: str
    invalid_reason: str | None

    @property
    def valid_position(self) -> bool:
        return self.invalid_reason is None

    def priority_key(self) -> tuple[Any, ...]:
        return (
            -self.confidence,
            -severity_rank(self.severity),
            self.file_path,
            self.line_start,
            self.line_end,
            self.fingerprint,
            self.index,
        )

    def to_outcome_dict(self, outcome: str, matched_label_id: str | None = None) -> dict[str, Any]:
        return {
            "finding_index": self.index,
            "fingerprint": self.fingerprint,
            "rule_id": self.rule_id or None,
            "severity": self.severity or None,
            "file_path": self.file_path or None,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "confidence": self.confidence,
            "source": self.source,
            "status": self.status,
            "outcome": outcome,
            "invalid_reason": self.invalid_reason,
            "matched_label_id": matched_label_id,
        }


@dataclass(frozen=True)
class Prediction:
    """供规则基线/回放使用的候选预测（T1-5 规则引擎输出该结构）。"""

    rule_id: str
    file_path: str
    line_start: int
    line_end: int
    evidence: str = ""
    title: str = ""
    suggestion: str = ""
    severity: str | None = None
    confidence: float = 1.0
    source: str = "rule"
    status: str = "open"
    fingerprint: str | None = None

    def to_finding(self) -> dict[str, Any]:
        rule_id = self.rule_id
        spec = RULE_CATALOG.get(rule_id)
        severity = self.severity or (spec.severity if spec else "HIGH")
        finding: dict[str, Any] = {
            "rule_id": rule_id,
            "category": spec.category if spec else "transaction",
            "severity": severity,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "title": self.title or f"{rule_id} finding",
            "evidence": self.evidence or f"{rule_id} candidate at {self.file_path}:{self.line_start}-{self.line_end}",
            "evidence_refs": [
                {
                    "file_path": self.file_path,
                    "line_start": self.line_start,
                    "line_end": self.line_end,
                    "quote": self.evidence or rule_id,
                }
            ],
            "suggestion": self.suggestion or f"Fix {rule_id} issue at {self.file_path}:{self.line_start}.",
            "confidence": self.confidence,
            "source": self.source,
            "status": self.status,
        }
        if self.fingerprint:
            finding["fingerprint"] = self.fingerprint
        return finding


@dataclass
class CaseMatchResult:
    case: Case
    raw_predictions: list[Any]
    findings: list[dict[str, Any]]
    dedup_dropped: list[dict[str, Any]]
    labels: list[dict[str, Any]]
    matches: list[dict[str, Any]]
    tp: int
    fp: int
    fn: int
    invalid_predictions: int
    triggered_negative: bool
    failed: bool = False
    error: str | None = None
    latency_ms: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def case_id(self) -> str:
        return self.case.id

    @property
    def deduped_count(self) -> int:
        return len(self.findings)

    @property
    def raw_prediction_count(self) -> int:
        return len(self.raw_predictions)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _compute_fingerprint(
    raw: Any,
    *,
    rule_id: str,
    file_path: str,
    line_start: Any,
    line_end: Any,
    evidence: Any,
) -> str:
    if isinstance(raw, Mapping):
        explicit = raw.get("fingerprint")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        if (
            rule_id
            and isinstance(file_path, str)
            and _is_int(line_start)
            and _is_int(line_end)
        ):
            norm_evidence = _normalize_whitespace(evidence)[:256] if isinstance(evidence, str) else ""
            base = f"{rule_id}|{file_path}|{line_start}-{line_end}|{norm_evidence}"
        else:
            base = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    else:
        base = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(base.encode("utf-8")).hexdigest()


def normalize_finding(raw: Any, index: int, case: Case) -> NormalizedFinding:
    """把任意 finding 归一化并标注合法性；违规 finding 不丢弃，只打 invalid_reason。"""
    if not isinstance(raw, Mapping):
        return NormalizedFinding(
            index=index,
            raw=raw,
            rule_id="",
            severity="",
            file_path="",
            raw_file_path="",
            line_start=0,
            line_end=0,
            confidence=0.0,
            source="",
            status="",
            evidence="",
            fingerprint=_compute_fingerprint(
                raw, rule_id="", file_path="", line_start=None, line_end=None, evidence=""
            ),
            invalid_reason="schema_invalid",
        )

    raw_rule = raw.get("rule_id")
    raw_severity = raw.get("severity")
    raw_path = raw.get("file_path")
    raw_start = raw.get("line_start")
    raw_end = raw.get("line_end")
    raw_conf = raw.get("confidence")
    raw_evidence = raw.get("evidence")
    raw_source = raw.get("source")
    raw_status = raw.get("status")

    rule_id = raw_rule if isinstance(raw_rule, str) else ""
    severity = raw_severity if isinstance(raw_severity, str) else ""
    raw_file_path = raw_path if isinstance(raw_path, str) else ""
    line_start = raw_start if _is_int(raw_start) else 0
    line_end = raw_end if _is_int(raw_end) else 0
    confidence = float(raw_conf) if _is_number(raw_conf) else 0.0
    evidence = raw_evidence if isinstance(raw_evidence, str) else ""
    source = raw_source if isinstance(raw_source, str) else "rule"
    status = raw_status if isinstance(raw_status, str) else "open"
    fingerprint = _compute_fingerprint(
        raw,
        rule_id=rule_id,
        file_path=raw_file_path,
        line_start=raw_start,
        line_end=raw_end,
        evidence=raw_evidence,
    )

    canonical_path: str | None = None
    if raw_file_path:
        try:
            canonical_path = canonical_repo_path(raw_file_path)
        except ValueError:
            canonical_path = None

    schema_reason: str | None = None
    if not raw_rule or raw_rule not in RULE_CATALOG:
        schema_reason = "schema_invalid"
    elif not isinstance(raw_severity, str) or raw_severity not in SEVERITIES:
        schema_reason = "schema_invalid"
    elif not isinstance(raw_path, str) or not raw_path:
        schema_reason = "schema_invalid"
    elif not _is_int(raw_start) or not _is_int(raw_end):
        schema_reason = "schema_invalid"
    elif not _is_number(raw_conf) or not (0.0 <= float(raw_conf) <= 1.0):
        schema_reason = "schema_invalid"
    elif raw_status is not None and raw_status != "open":
        schema_reason = "schema_invalid"

    invalid_reason = schema_reason
    if invalid_reason is None:
        if canonical_path is None:
            invalid_reason = "invalid_path"
        else:
            diff_file = case.diff.head_file(canonical_path)
            if diff_file is None:
                invalid_reason = "file_not_in_diff"
            elif line_start < 1 or line_end < line_start:
                invalid_reason = "line_range_invalid"
            elif line_start > diff_file.max_new_line or line_end > diff_file.max_new_line:
                invalid_reason = "line_out_of_bounds"
            else:
                added = diff_file.added_lines_set
                if not any(line in added for line in range(line_start, line_end + 1)):
                    invalid_reason = "no_added_line"

    return NormalizedFinding(
        index=index,
        raw=raw,
        rule_id=rule_id,
        severity=severity,
        file_path=canonical_path if canonical_path is not None else raw_file_path,
        raw_file_path=raw_file_path,
        line_start=line_start,
        line_end=line_end,
        confidence=confidence,
        source=source,
        status=status,
        evidence=evidence,
        fingerprint=fingerprint,
        invalid_reason=invalid_reason,
    )


def _dropped_record(finding: NormalizedFinding, reason: str, kept: NormalizedFinding) -> dict[str, Any]:
    return {
        "finding_index": finding.index,
        "fingerprint": finding.fingerprint,
        "rule_id": finding.rule_id or None,
        "severity": finding.severity or None,
        "file_path": finding.file_path or None,
        "line_start": finding.line_start,
        "line_end": finding.line_end,
        "confidence": finding.confidence,
        "reason": reason,
        "kept_finding_index": kept.index,
        "kept_fingerprint": kept.fingerprint,
    }


def dedupe_findings(
    findings: Sequence[NormalizedFinding],
) -> tuple[list[NormalizedFinding], list[dict[str, Any]]]:
    """去重：先按 fingerprint，再对位置合法 finding 按 (file, rule) 区间精确相交贪心保留。"""
    ordered = sorted(findings, key=lambda item: item.priority_key())
    dropped: list[dict[str, Any]] = []

    by_fingerprint: dict[str, NormalizedFinding] = {}
    after_fingerprint: list[NormalizedFinding] = []
    for finding in ordered:
        kept = by_fingerprint.get(finding.fingerprint)
        if kept is not None:
            dropped.append(_dropped_record(finding, "duplicate_fingerprint", kept))
            continue
        by_fingerprint[finding.fingerprint] = finding
        after_fingerprint.append(finding)

    kept_findings: list[NormalizedFinding] = []
    kept_by_file_rule: dict[tuple[str, str], list[NormalizedFinding]] = {}
    for finding in after_fingerprint:
        overlap_with: NormalizedFinding | None = None
        if finding.valid_position:
            key = (finding.file_path, finding.rule_id)
            for existing in kept_by_file_rule.get(key, []):
                if finding.line_start <= existing.line_end and existing.line_start <= finding.line_end:
                    overlap_with = existing
                    break
        if overlap_with is not None:
            dropped.append(_dropped_record(finding, "overlapping_same_rule", overlap_with))
            continue
        kept_findings.append(finding)
        if finding.valid_position:
            kept_by_file_rule.setdefault((finding.file_path, finding.rule_id), []).append(finding)

    kept_findings.sort(key=lambda item: item.index)
    dropped.sort(key=lambda item: (item["finding_index"], item["reason"]))
    return kept_findings, dropped


def _expanded_interval(finding: NormalizedFinding) -> tuple[int, int]:
    return finding.line_start - MATCH_WINDOW, finding.line_end + MATCH_WINDOW


def _overlap_lines(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start) + 1)


def match_case(
    case: Case,
    raw_findings: Sequence[Any] | None,
    *,
    failed: bool = False,
    error: str | None = None,
    latency_ms: float | None = None,
) -> CaseMatchResult:
    raw_list = list(raw_findings or [])
    if failed:
        raw_list = []

    normalized = [normalize_finding(raw, idx, case) for idx, raw in enumerate(raw_list)]
    deduped, dropped = dedupe_findings(normalized)

    label_records: dict[str, dict[str, Any]] = {}
    unmatched_labels: list[Label] = []
    for label in case.labels:
        label_records[label.label_id] = {
            "label_id": label.label_id,
            "rule_id": label.rule_id,
            "severity": label.severity,
            "file_path": label.file_path,
            "line_start": label.line_start,
            "line_end": label.line_end,
            "evidence": label.evidence,
            "source": label.source,
            "outcome": "FN",
            "matched_finding_fingerprint": None,
        }
        unmatched_labels.append(label)

    findings_by_index: dict[int, dict[str, Any]] = {}
    for finding in deduped:
        findings_by_index[finding.index] = finding.to_outcome_dict("FP")

    valid_findings = [finding for finding in deduped if finding.valid_position]
    valid_findings.sort(key=lambda item: item.priority_key())

    matches: list[dict[str, Any]] = []
    matched_label_ids: set[str] = set()
    for finding in valid_findings:
        if not unmatched_labels:
            break
        expanded_start, expanded_end = _expanded_interval(finding)
        best_label: Label | None = None
        best_overlap = 0
        best_key: tuple[Any, ...] | None = None
        for label in unmatched_labels:
            if label.label_id in matched_label_ids:
                continue
            if label.rule_id != finding.rule_id:
                continue
            default_severity = RULE_CATALOG[label.rule_id].severity
            if not (
                finding.severity == label.severity == default_severity
            ):
                continue
            overlap = _overlap_lines(
                expanded_start, expanded_end, label.line_start, label.line_end
            )
            if overlap <= 0:
                continue
            candidate_key = (
                -overlap,
                abs(finding.line_start - label.line_start),
                label.line_start,
                label.label_id,
            )
            if best_key is None or candidate_key < best_key:
                best_label = label
                best_overlap = overlap
                best_key = candidate_key
        if best_label is None:
            continue
        matched_label_ids.add(best_label.label_id)
        unmatched_labels = [label for label in unmatched_labels if label.label_id != best_label.label_id]
        label_records[best_label.label_id]["outcome"] = "TP"
        label_records[best_label.label_id]["matched_finding_fingerprint"] = finding.fingerprint
        findings_by_index[finding.index] = finding.to_outcome_dict("TP", best_label.label_id)
        matches.append(
            {
                "finding_index": finding.index,
                "fingerprint": finding.fingerprint,
                "label_id": best_label.label_id,
                "overlap_lines": best_overlap,
                "finding_line_start": finding.line_start,
                "finding_line_end": finding.line_end,
                "label_line_start": best_label.line_start,
                "label_line_end": best_label.line_end,
            }
        )

    findings_out = [findings_by_index[finding.index] for finding in deduped]
    label_out = [label_records[label.label_id] for label in case.labels]
    tp = len(matches)
    fn = len(case.labels) - tp
    invalid_predictions = sum(1 for finding in deduped if finding.invalid_reason is not None)
    fp = len(deduped) - tp
    triggered_negative = case.kind == "negative" and len(deduped) > 0

    return CaseMatchResult(
        case=case,
        raw_predictions=raw_list,
        findings=findings_out,
        dedup_dropped=dropped,
        labels=label_out,
        matches=matches,
        tp=tp,
        fp=fp,
        fn=fn,
        invalid_predictions=invalid_predictions,
        triggered_negative=triggered_negative,
        failed=failed,
        error=error,
        latency_ms=latency_ms,
    )
