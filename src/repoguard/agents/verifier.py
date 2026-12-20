"""Evidence Verifier 与降级编排（T3-4）。

Verifier 做确定性校验，不信任模型输出：
- Schema、规则枚举/类别/严重级矩阵、POSIX 相对路径与允许文件集合；
- 主区间行号合法、落在 head 文件总行数内且与新增/修改行相交；
- evidence_refs 行号合法，quote 去空白归一化后必须是所引用行区间真实文本的子串；
- confidence 阈值（默认 0.65）与可执行修复建议；
- 可选候选作用域检查，防止 Reviewer 凭空新增候选之外的问题。

ReviewPipeline 负责每批失败重试 1 次；重试仍失败记录原因并丢弃；
整批失败/预算耗尽时降级为规则候选（source=fallback）并输出完整 degraded 字段。
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from jsonschema import Draft202012Validator, SchemaError

from ..ingest.diff_parser import ParsedDiff
from ..ingest.guards import canonical_repo_path
from ..models import RULE_CATALOG
from ..rules.base import Candidate
from .llm import LLMResponse
from .prompts import load_schema
from .reviewer import (
    Reviewer,
    ReviewerBatchResult,
    ReviewBatch,
    ToolCallRecord,
)

FINDING_SCHEMA_NAME = "finding.schema.json"
REVIEWER_OUTPUT_SCHEMA_NAME = "reviewer-output.schema.json"
DEFAULT_MIN_CONFIDENCE = 0.65
CANDIDATE_SCOPE_WINDOW = 2
_MAX_FINDINGS_PER_BATCH = 5
_GENERIC_SUGGESTIONS = frozenset(
    {
        "建议修复",
        "建议修复。",
        "修复",
        "修复问题",
        "修复该问题",
        "请修复",
        "检查并修复",
        "fix",
        "fix it",
        "fix this",
        "todo",
        "should fix",
    }
)


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    path: str = ""

    def to_dict(self) -> dict[str, str]:
        payload = {"code": self.code, "message": self.message}
        if self.path:
            payload["path"] = self.path
        return payload


@dataclass(frozen=True)
class DroppedFinding:
    index: int
    raw: Any
    rule_id: str
    file_path: str
    line_start: int
    line_end: int
    reasons: tuple[ValidationIssue, ...]
    attempt: int = 1

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(issue.code for issue in self.reasons))

    @property
    def reason(self) -> str:
        return "; ".join(f"{issue.code}: {issue.message}" for issue in self.reasons)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "rule_id": self.rule_id or None,
            "file_path": self.file_path or None,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "reasons": [issue.to_dict() for issue in self.reasons],
            "reason_codes": list(self.reason_codes),
            "attempt": self.attempt,
        }


@dataclass(frozen=True)
class FindingVerification:
    index: int
    valid: bool
    finding: dict[str, Any] | None
    issues: tuple[ValidationIssue, ...]

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(issue.code for issue in self.issues))

    def to_dropped(self, raw: Any, *, attempt: int = 1) -> DroppedFinding:
        rule_id, file_path, line_start, line_end = _raw_location(raw)
        return DroppedFinding(
            index=self.index,
            raw=raw,
            rule_id=rule_id,
            file_path=file_path,
            line_start=line_start,
            line_end=line_end,
            reasons=self.issues,
            attempt=attempt,
        )


@dataclass(frozen=True)
class VerificationResult:
    accepted: tuple[dict[str, Any], ...]
    dropped: tuple[DroppedFinding, ...]
    batch_errors: tuple[ValidationIssue, ...]
    raw_count: int = 0

    @property
    def ok(self) -> bool:
        return not self.batch_errors and not self.dropped

    @property
    def has_accepted(self) -> bool:
        return bool(self.accepted)

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted_count": len(self.accepted),
            "dropped_count": len(self.dropped),
            "dropped": [item.to_dict() for item in self.dropped],
            "batch_errors": [issue.to_dict() for issue in self.batch_errors],
        }


def _coerce_lines(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        normalized = value.replace("\r\n", "\n").replace("\r", "\n")
        return tuple(normalized.split("\n"))
    if isinstance(value, (list, tuple)):
        lines: list[str] = []
        for item in value:
            lines.append("" if item is None else str(item).replace("\r\n", "\n").replace("\r", "\n"))
        return tuple(lines)
    return tuple(str(value).splitlines())


def _coerce_added(value: Any) -> frozenset[int]:
    if value is None:
        return frozenset()
    result: set[int] = set()
    try:
        iterable = iter(value)
    except TypeError:
        return frozenset()
    for item in iterable:
        if isinstance(item, bool) or not isinstance(item, int):
            continue
        if item >= 1:
            result.add(item)
    return frozenset(result)


@dataclass(frozen=True)
class FileSnapshot:
    """head 侧文件文本与新增行集合，供 Verifier 做确定性证据校验。"""

    files: Mapping[str, tuple[str, ...]]
    added_lines: Mapping[str, frozenset[int]] = field(default_factory=dict)

    def lines_for(self, path: str) -> tuple[str, ...] | None:
        return self.files.get(path)

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(sorted(self.files))

    @classmethod
    def empty(cls) -> "FileSnapshot":
        return cls(files={}, added_lines={})

    @classmethod
    def from_files(
        cls,
        files: Mapping[str, Any],
        added_lines: Mapping[str, Iterable[int]] | None = None,
    ) -> "FileSnapshot":
        normalized_files: dict[str, tuple[str, ...]] = {}
        for raw_path, raw_lines in files.items():
            try:
                path = canonical_repo_path(raw_path)
            except (ValueError, TypeError):
                continue
            normalized_files[path] = _coerce_lines(raw_lines)
        normalized_added: dict[str, frozenset[int]] = {}
        if added_lines:
            for raw_path, lines in added_lines.items():
                try:
                    path = canonical_repo_path(raw_path)
                except (ValueError, TypeError):
                    continue
                normalized_added[path] = _coerce_added(lines)
        return cls(files=normalized_files, added_lines=normalized_added)

    @classmethod
    def from_rule_context(cls, context: Any) -> "FileSnapshot":
        files: dict[str, tuple[str, ...]] = {}
        added: dict[str, frozenset[int]] = {}
        for item in getattr(context, "files", ()):
            try:
                path = canonical_repo_path(getattr(item, "path"))
            except (ValueError, TypeError):
                continue
            files[path] = _coerce_lines(getattr(item, "lines", ()))
            added[path] = _coerce_added(getattr(item, "added_lines", ()))
        return cls(files=files, added_lines=added)

    @classmethod
    def from_parsed_diff(cls, parsed_diff: ParsedDiff) -> "FileSnapshot":
        files: dict[str, tuple[str, ...]] = {}
        added: dict[str, frozenset[int]] = {}
        for diff_file in parsed_diff.files:
            if diff_file.new_path is None:
                continue
            path = diff_file.new_path
            max_line = max(0, int(diff_file.max_new_line))
            lines: list[str] = [""] * max_line
            for hunk in diff_file.hunks:
                for diff_line in hunk.lines:
                    if (
                        diff_line.new_line is not None
                        and 1 <= diff_line.new_line <= max_line
                    ):
                        lines[diff_line.new_line - 1] = diff_line.content
            files[path] = tuple(lines) if lines else (
                ("" ,) if max_line == 0 else ()
            )
            added[path] = diff_file.added_lines_set
        return cls(files=files, added_lines=added)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files": {path: len(lines) for path, lines in sorted(self.files.items())},
            "added_lines": {
                path: sorted(lines) for path, lines in sorted(self.added_lines.items())
            },
        }


def coerce_file_snapshot(
    source: Any,
    added_lines: Mapping[str, Iterable[int]] | None = None,
) -> FileSnapshot:
    """把 FileSnapshot / RuleContext / ParsedDiff / 文件行映射统一转成 FileSnapshot。"""
    if isinstance(source, FileSnapshot):
        if added_lines is None:
            return source
        return FileSnapshot.from_files(dict(source.files), added_lines)
    if source is None:
        if added_lines:
            return FileSnapshot.from_files({}, added_lines)
        return FileSnapshot.empty()
    if isinstance(source, ParsedDiff):
        return FileSnapshot.from_parsed_diff(source)
    # RuleContext 的特征是 files 为 FileContext 序列，而不是普通行映射。
    files_attr = getattr(source, "files", None)
    if isinstance(files_attr, (list, tuple)) and files_attr and hasattr(files_attr[0], "path"):
        return FileSnapshot.from_rule_context(source)
    if isinstance(source, Mapping):
        return FileSnapshot.from_files(source, added_lines)
    if hasattr(source, "head_paths") and hasattr(source, "files"):
        return FileSnapshot.from_parsed_diff(source)  # type: ignore[arg-type]
    return FileSnapshot.empty()


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _raw_location(raw: Any) -> tuple[str, str, int, int]:
    if not isinstance(raw, Mapping):
        return "", "", 0, 0
    rule_id = raw.get("rule_id") if isinstance(raw.get("rule_id"), str) else ""
    file_path = raw.get("file_path") if isinstance(raw.get("file_path"), str) else ""
    raw_start = raw.get("line_start")
    raw_end = raw.get("line_end")
    line_start = raw_start if isinstance(raw_start, int) and not isinstance(raw_start, bool) else 0
    line_end = raw_end if isinstance(raw_end, int) and not isinstance(raw_end, bool) else 0
    return rule_id, file_path, line_start, line_end


def _is_actionable_suggestion(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if len(stripped) < 3:
        return False
    normalized = stripped.rstrip("。.!！?？ ").casefold()
    return normalized not in _GENERIC_SUGGESTIONS


def _classify_schema_error(error: Any) -> ValidationIssue:
    path_parts = [str(part) for part in error.absolute_path]
    path_text = "/".join(path_parts) or "$"
    last = path_parts[-1] if path_parts else ""
    keyword = str(getattr(error, "validator", "") or "")
    message = str(getattr(error, "message", "") or "")

    if keyword in {"minItems", "required"} and "evidence_refs" in (path_text + " " + message):
        code = "evidence_refs_missing"
    elif "evidence_refs" in path_parts and last == "quote" and keyword in {"minLength", "type"}:
        code = "evidence_ref_quote_empty" if keyword == "minLength" else "schema_invalid"
    elif last == "rule_id" and keyword == "enum":
        code = "unknown_rule"
    elif last in {"category", "severity"} and keyword in {"enum", "const"}:
        code = "rule_mismatch"
    elif last == "source" and keyword == "enum":
        code = "invalid_source"
    elif last == "status" and keyword in {"const", "enum"}:
        code = "status_not_open"
    elif last == "confidence" and keyword in {"minimum", "maximum", "type"}:
        code = "confidence_out_of_range"
    elif "file_path" in path_parts and keyword in {"pattern", "type", "minLength", "maxLength"}:
        code = "invalid_path"
    elif last in {"line_start", "line_end"} and keyword in {"type", "minimum"}:
        code = "line_range_invalid"
    elif last == "suggestion" and keyword == "minLength":
        code = "suggestion_not_actionable"
    else:
        code = "schema_invalid"
    return ValidationIssue(
        code=code,
        message=f"{path_text}: {message}"[:260],
        path=path_text,
    )


class EvidenceVerifier:
    """确定性证据校验器；只接受有真实 head 侧证据的 finding。"""

    def __init__(
        self,
        *,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        finding_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
    ) -> None:
        if (
            isinstance(min_confidence, bool)
            or not isinstance(min_confidence, (int, float))
            or min_confidence != min_confidence
            or not 0.0 <= float(min_confidence) <= 1.0
        ):
            raise ValueError("min_confidence must be between 0 and 1")
        finding_schema_dict = dict(finding_schema) if finding_schema is not None else load_schema(FINDING_SCHEMA_NAME)
        output_schema_dict = dict(output_schema) if output_schema is not None else load_schema(REVIEWER_OUTPUT_SCHEMA_NAME)
        try:
            Draft202012Validator.check_schema(finding_schema_dict)
            Draft202012Validator.check_schema(output_schema_dict)
        except SchemaError as exc:
            raise ValueError(f"invalid verifier schema: {exc.message}") from exc
        self.min_confidence = float(min_confidence)
        self.finding_schema = finding_schema_dict
        self.output_schema = output_schema_dict
        self._finding_validator = Draft202012Validator(finding_schema_dict)
        self._output_validator = Draft202012Validator(output_schema_dict)

    def _schema_issues(self, finding: Mapping[str, Any]) -> tuple[ValidationIssue, ...]:
        errors = list(self._finding_validator.iter_errors(dict(finding)))
        if not errors:
            return ()
        errors.sort(key=lambda item: [str(part) for part in item.absolute_path])
        issues: list[ValidationIssue] = []
        seen: set[tuple[str, str, str]] = set()
        for error in errors[:8]:
            issue = _classify_schema_error(error)
            key = (issue.code, issue.path, issue.message)
            if key in seen:
                continue
            seen.add(key)
            issues.append(issue)
        return tuple(issues)

    def _candidate_scope_ok(
        self,
        finding: Mapping[str, Any],
        *,
        rule_id: str,
        canonical_path: str,
        line_start: int,
        line_end: int,
        candidates: Sequence[Candidate],
    ) -> bool:
        for candidate in candidates:
            if candidate.rule_id != rule_id:
                continue
            try:
                candidate_path = canonical_repo_path(candidate.file_path)
            except (ValueError, TypeError):
                continue
            if candidate_path != canonical_path:
                continue
            start = int(candidate.line_start) - CANDIDATE_SCOPE_WINDOW
            end = int(candidate.line_end) + CANDIDATE_SCOPE_WINDOW
            if line_start <= end and start <= line_end:
                return True
        return False

    def _verify_one(
        self,
        snapshot: FileSnapshot,
        raw: Any,
        *,
        index: int,
        min_confidence: float,
        candidates: Sequence[Candidate] | None,
        attempt: int,
    ) -> FindingVerification:
        if not isinstance(raw, Mapping):
            return FindingVerification(
                index=index,
                valid=False,
                finding=None,
                issues=(
                    ValidationIssue("schema_invalid", "$: finding must be a JSON object", "$"),
                ),
            )

        schema_issues = self._schema_issues(raw)
        if schema_issues:
            return FindingVerification(index=index, valid=False, finding=None, issues=schema_issues)

        finding: dict[str, Any] = copy.deepcopy(dict(raw))
        issues: list[ValidationIssue] = []

        rule_id = finding["rule_id"]
        spec = RULE_CATALOG.get(rule_id)
        if spec is None:
            issues.append(
                ValidationIssue("unknown_rule", f"unknown rule_id: {rule_id!r}", "rule_id")
            )
        else:
            if finding["category"] != spec.category:
                issues.append(
                    ValidationIssue(
                        "rule_mismatch",
                        f"category {finding['category']!r} does not match {rule_id} ({spec.category})",
                        "category",
                    )
                )
            if finding["severity"] != spec.severity:
                issues.append(
                    ValidationIssue(
                        "rule_mismatch",
                        f"severity {finding['severity']!r} does not match {rule_id} ({spec.severity})",
                        "severity",
                    )
                )

        if not _is_actionable_suggestion(finding.get("suggestion")):
            issues.append(
                ValidationIssue(
                    "suggestion_not_actionable",
                    "suggestion must be concrete and actionable, not generic text",
                    "suggestion",
                )
            )

        confidence = float(finding["confidence"])
        if confidence < min_confidence:
            issues.append(
                ValidationIssue(
                    "confidence_too_low",
                    f"confidence {confidence:.4f} is below threshold {min_confidence:.4f}",
                    "confidence",
                )
            )

        path: str | None = None
        try:
            path = canonical_repo_path(finding["file_path"])
        except (ValueError, TypeError) as exc:
            issues.append(ValidationIssue("invalid_path", f"invalid file_path: {exc}", "file_path"))

        if path is None:
            return FindingVerification(index=index, valid=False, finding=None, issues=tuple(issues))

        # 规范路径，避免 ./ 等写法在 acceptance 中留下歧义。
        finding["file_path"] = path
        if path not in snapshot.files:
            issues.append(
                ValidationIssue(
                    "file_not_allowed",
                    f"file is not in the allowed review file set: {path}",
                    "file_path",
                )
            )
            lines: tuple[str, ...] | None = None
        else:
            lines = snapshot.files[path]

        line_start = int(finding["line_start"])
        line_end = int(finding["line_end"])
        if line_end < line_start:
            issues.append(
                ValidationIssue(
                    "line_range_invalid",
                    f"line_end ({line_end}) must be >= line_start ({line_start})",
                    "line_end",
                )
            )
        if lines is not None and (
            line_start > len(lines) or line_end > len(lines)
        ):
            issues.append(
                ValidationIssue(
                    "line_out_of_bounds",
                    f"line range {line_start}-{line_end} exceeds file line count {len(lines)}",
                    "line_end",
                )
            )
        if line_end >= line_start and lines is not None:
            added = snapshot.added_lines.get(path, frozenset())
            if not any(line in added for line in range(line_start, line_end + 1)):
                issues.append(
                    ValidationIssue(
                        "not_on_added_line",
                        f"primary range {line_start}-{line_end} does not intersect added/modified lines",
                        "line_start",
                    )
                )

        if candidates is not None and not self._candidate_scope_ok(
            finding,
            rule_id=rule_id,
            canonical_path=path,
            line_start=line_start,
            line_end=line_end,
            candidates=candidates,
        ):
            issues.append(
                ValidationIssue(
                    "out_of_candidate_scope",
                    "finding does not correspond to any input candidate (rule/file/range)",
                    "rule_id",
                )
            )

        evidence_refs = finding.get("evidence_refs")
        if not isinstance(evidence_refs, list) or not evidence_refs:
            issues.append(
                ValidationIssue(
                    "evidence_refs_missing",
                    "at least one evidence_ref is required",
                    "evidence_refs",
                )
            )
        else:
            for ref_index, ref in enumerate(evidence_refs):
                ref_prefix = f"evidence_refs[{ref_index}]"
                if not isinstance(ref, Mapping):
                    issues.append(
                        ValidationIssue(
                            "schema_invalid",
                            f"{ref_prefix}: evidence_ref must be an object",
                            ref_prefix,
                        )
                    )
                    continue
                ref_path_raw = ref.get("file_path")
                ref_path: str | None = None
                if not isinstance(ref_path_raw, str):
                    issues.append(
                        ValidationIssue("invalid_path", f"{ref_prefix}.file_path must be a string", f"{ref_prefix}.file_path")
                    )
                else:
                    try:
                        ref_path = canonical_repo_path(ref_path_raw)
                    except (ValueError, TypeError) as exc:
                        issues.append(
                            ValidationIssue(
                                "invalid_path",
                                f"{ref_prefix}.file_path: {exc}",
                                f"{ref_prefix}.file_path",
                            )
                        )
                if ref_path is not None:
                    finding["evidence_refs"][ref_index]["file_path"] = ref_path
                    if ref_path not in snapshot.files:
                        issues.append(
                            ValidationIssue(
                                "evidence_ref_file_not_allowed",
                                f"{ref_prefix}.file_path is not in allowed file set: {ref_path}",
                                f"{ref_prefix}.file_path",
                            )
                        )
                        continue
                    ref_lines = snapshot.files[ref_path]
                    raw_ref_start = ref.get("line_start")
                    raw_ref_end = ref.get("line_end")
                    ref_start = raw_ref_start if isinstance(raw_ref_start, int) and not isinstance(raw_ref_start, bool) else 0
                    ref_end = raw_ref_end if isinstance(raw_ref_end, int) and not isinstance(raw_ref_end, bool) else 0
                    range_ok = True
                    if ref_start < 1 or ref_end < ref_start:
                        issues.append(
                            ValidationIssue(
                                "evidence_ref_range_invalid",
                                f"{ref_prefix} line range {ref_start}-{ref_end} is invalid",
                                f"{ref_prefix}.line_start",
                            )
                        )
                        range_ok = False
                    if ref_start > len(ref_lines) or ref_end > len(ref_lines):
                        issues.append(
                            ValidationIssue(
                                "evidence_ref_out_of_bounds",
                                f"{ref_prefix} line range {ref_start}-{ref_end} exceeds file line count {len(ref_lines)}",
                                f"{ref_prefix}.line_end",
                            )
                        )
                        range_ok = False
                    quote = ref.get("quote")
                    if not isinstance(quote, str) or not _normalize_whitespace(quote):
                        issues.append(
                            ValidationIssue(
                                "evidence_ref_quote_empty",
                                f"{ref_prefix}.quote must be non-empty text",
                                f"{ref_prefix}.quote",
                            )
                        )
                        continue
                    if range_ok:
                        segment = "\n".join(ref_lines[ref_start - 1 : ref_end])
                        if _normalize_whitespace(quote) not in _normalize_whitespace(segment):
                            issues.append(
                                ValidationIssue(
                                    "evidence_quote_mismatch",
                                    f"{ref_prefix}.quote does not occur in {ref_path}:{ref_start}-{ref_end}",
                                    f"{ref_prefix}.quote",
                                )
                            )

        if issues:
            return FindingVerification(index=index, valid=False, finding=None, issues=tuple(issues))
        return FindingVerification(index=index, valid=True, finding=finding, issues=())

    def verify_finding(
        self,
        finding: Any,
        *,
        files: FileSnapshot | Mapping[str, Any],
        added_lines: Mapping[str, Iterable[int]] | None = None,
        min_confidence: float | None = None,
        candidates: Sequence[Candidate] | None = None,
        index: int = 0,
        attempt: int = 1,
    ) -> FindingVerification:
        snapshot = coerce_file_snapshot(files, added_lines)
        threshold = self.min_confidence if min_confidence is None else float(min_confidence)
        if threshold != threshold or not 0.0 <= threshold <= 1.0:
            raise ValueError("min_confidence must be between 0 and 1")
        return self._verify_one(
            snapshot,
            finding,
            index=index,
            min_confidence=threshold,
            candidates=candidates,
            attempt=attempt,
        )

    def verify_output(
        self,
        output: Any,
        *,
        files: FileSnapshot | Mapping[str, Any],
        added_lines: Mapping[str, Iterable[int]] | None = None,
        min_confidence: float | None = None,
        candidates: Sequence[Candidate] | None = None,
        attempt: int = 1,
    ) -> VerificationResult:
        snapshot = coerce_file_snapshot(files, added_lines)
        threshold = self.min_confidence if min_confidence is None else float(min_confidence)
        if threshold != threshold or not 0.0 <= threshold <= 1.0:
            raise ValueError("min_confidence must be between 0 and 1")

        if not isinstance(output, Mapping):
            return VerificationResult(
                accepted=(),
                dropped=(),
                batch_errors=(
                    ValidationIssue("schema_invalid", "$: ReviewerOutput must be a JSON object", "$"),
                ),
            )
        # 顶层错误路径为空或 ["findings"]；items 错误路径以 ["findings", idx, ...] 开头，由逐条校验处理。
        top_errors: list[ValidationIssue] = []
        for error in self._output_validator.iter_errors(dict(output)):
            path_parts = list(error.absolute_path)
            if len(path_parts) >= 2 and str(path_parts[0]) == "findings":
                continue
            path_text = "/".join(str(part) for part in path_parts) or "$"
            code = "schema_invalid"
            if path_parts and str(path_parts[-1]) == "findings":
                message = str(error.message)
                if "too many items" in message or getattr(error, "validator", "") == "maxItems":
                    code = "too_many_findings"
            top_errors.append(
                ValidationIssue(
                    code=code,
                    message=f"{path_text}: {error.message}"[:260],
                    path=path_text,
                )
            )
        if top_errors:
            return VerificationResult(
                accepted=(),
                dropped=(),
                batch_errors=tuple(top_errors),
                raw_count=0,
            )
        findings = output.get("findings")
        if not isinstance(findings, list):
            return VerificationResult(
                accepted=(),
                dropped=(),
                batch_errors=(
                    ValidationIssue("schema_invalid", "findings must be an array", "findings"),
                ),
            )
        if len(findings) > _MAX_FINDINGS_PER_BATCH:
            return VerificationResult(
                accepted=(),
                dropped=(),
                batch_errors=(
                    ValidationIssue(
                        "too_many_findings",
                        f"findings has {len(findings)} items; max is {_MAX_FINDINGS_PER_BATCH}",
                        "findings",
                    ),
                ),
                raw_count=len(findings),
            )

        accepted: list[dict[str, Any]] = []
        dropped: list[DroppedFinding] = []
        for idx, raw in enumerate(findings):
            verdict = self._verify_one(
                snapshot,
                raw,
                index=idx,
                min_confidence=threshold,
                candidates=candidates,
                attempt=attempt,
            )
            if verdict.valid and verdict.finding is not None:
                accepted.append(verdict.finding)
            else:
                dropped.append(verdict.to_dropped(raw, attempt=attempt))
        return VerificationResult(
            accepted=tuple(accepted),
            dropped=tuple(dropped),
            batch_errors=(),
            raw_count=len(findings),
        )


def _fallback_evidence(
    snapshot: FileSnapshot,
    path: str,
    line_start: int,
    line_end: int,
    fallback_text: str,
) -> tuple[int, str]:
    lines = snapshot.files.get(path)
    if not lines:
        text = _normalize_whitespace(fallback_text)
        return max(1, line_start), (text[:200] or "rule candidate evidence")
    start = max(1, min(len(lines), line_start))
    end = max(start, min(len(lines), line_end))
    chosen_line: int | None = None
    for line_no in range(start, end + 1):
        if lines[line_no - 1].strip():
            chosen_line = line_no
            break
    if chosen_line is None:
        # 候选主区间可能位于空行边界；就近寻找真实非空行作为引用证据。
        for distance in range(1, len(lines) + 1):
            candidates = (start - distance, start + distance)
            for line_no in candidates:
                if 1 <= line_no <= len(lines) and lines[line_no - 1].strip():
                    chosen_line = line_no
                    break
            if chosen_line is not None:
                break
    if chosen_line is None:
        return start, _normalize_whitespace(fallback_text)[:200] or "rule candidate evidence"
    quote = lines[chosen_line - 1].strip()[:300]
    if not quote:
        quote = _normalize_whitespace(fallback_text)[:200] or "rule candidate evidence"
    return chosen_line, quote


def build_rule_fallback_findings(
    candidates: Sequence[Candidate],
    *,
    files: FileSnapshot | Mapping[str, Any] | Any | None = None,
    added_lines: Mapping[str, Iterable[int]] | None = None,
) -> tuple[dict[str, Any], ...]:
    """把确定性规则候选转换为合法 finding（source=fallback，confidence 取规则置信度）。"""
    snapshot = coerce_file_snapshot(files, added_lines)
    findings: list[dict[str, Any]] = []
    for candidate in candidates:
        spec = RULE_CATALOG.get(candidate.rule_id)
        if spec is None:
            continue
        try:
            path = canonical_repo_path(candidate.file_path)
        except (ValueError, TypeError):
            continue
        line_start = max(1, int(candidate.line_start))
        line_end = max(line_start, int(candidate.line_end))
        lines = snapshot.files.get(path)
        if lines:
            line_start = min(line_start, len(lines)) if lines else line_start
            line_end = min(max(line_end, line_start), len(lines)) if lines else line_end
        try:
            confidence = float(candidate.confidence)
        except (TypeError, ValueError):
            confidence = 1.0
        if confidence != confidence:
            confidence = 1.0
        confidence = max(0.0, min(1.0, confidence))
        quote_line, quote = _fallback_evidence(
            snapshot,
            path,
            line_start,
            line_end,
            candidate.evidence or f"{candidate.rule_id} rule candidate at {path}:{line_start}-{line_end}",
        )
        evidence_text = candidate.evidence.strip() or (
            f"{candidate.rule_id} 规则在 {path}:{line_start}-{line_end} 命中候选，等待人工复核。"
        )
        title = candidate.title.strip() or f"{candidate.rule_id} 规则候选"
        suggestion = candidate.suggestion.strip()
        if not _is_actionable_suggestion(suggestion):
            suggestion = (
                f"请结合 {candidate.rule_id} 规则证据复核 {path}:{line_start}-{line_end}，"
                "按规则说明修改实现并补充回归测试。"
            )
        findings.append(
            {
                "rule_id": candidate.rule_id,
                "category": spec.category,
                "severity": spec.severity,
                "file_path": path,
                "line_start": line_start,
                "line_end": line_end,
                "title": title,
                "evidence": evidence_text,
                "evidence_refs": [
                    {
                        "file_path": path,
                        "line_start": quote_line,
                        "line_end": quote_line,
                        "quote": quote,
                    }
                ],
                "suggestion": suggestion,
                "confidence": confidence,
                "source": "fallback",
                "status": "open",
            }
        )
    return tuple(findings)


@dataclass(frozen=True)
class ReviewBatchOutcome:
    batch_id: str
    file_path: str
    candidate_count: int
    status: str
    accepted: tuple[dict[str, Any], ...] = ()
    dropped: tuple[DroppedFinding, ...] = ()
    error: str = ""
    error_code: str = ""
    truncated: bool = False
    limit_reason: str = ""
    batch_results: tuple[ReviewerBatchResult, ...] = ()

    @property
    def failed(self) -> bool:
        return self.status == "failed"

    @property
    def attempts(self) -> int:
        return len(self.batch_results)

    @property
    def responses(self) -> tuple[LLMResponse, ...]:
        return tuple(
            response
            for result in self.batch_results
            for response in result.responses
        )

    @property
    def tool_calls(self) -> tuple[ToolCallRecord, ...]:
        return tuple(
            call
            for result in self.batch_results
            for call in result.tool_calls
        )

    @property
    def schema_failures(self) -> int:
        return sum(1 for result in self.batch_results if result.schema_failure)

    @property
    def llm_calls(self) -> int:
        return sum(result.llm_calls for result in self.batch_results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "file_path": self.file_path,
            "candidate_count": self.candidate_count,
            "status": self.status,
            "accepted_count": len(self.accepted),
            "dropped_count": len(self.dropped),
            "dropped": [item.to_dict() for item in self.dropped],
            "error": self.error,
            "error_code": self.error_code,
            "truncated": self.truncated,
            "limit_reason": self.limit_reason,
            "attempts": self.attempts,
            "schema_failures": self.schema_failures,
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "llm": {
                "calls": self.llm_calls,
                "token_in": sum(response.token_in for response in self.responses),
                "token_out": sum(response.token_out for response in self.responses),
                "cost_cny": round(sum(response.cost_cny for response in self.responses), 8),
                "latency_ms": sum(response.latency_ms for response in self.responses),
            },
        }


@dataclass(frozen=True)
class ReviewRunResult:
    status: str
    degraded: bool
    degrade_reason: str | None
    findings: tuple[dict[str, Any], ...]
    dropped: tuple[DroppedFinding, ...]
    batches: tuple[ReviewBatchOutcome, ...]
    candidate_count: int
    planned_candidate_count: int
    reviewed_candidate_count: int
    unreviewed_candidate_count: int
    used_fallback: bool
    prompt_hash: str
    model: dict[str, Any]
    metrics: dict[str, Any]

    @property
    def dropped_count(self) -> int:
        return len(self.dropped)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "degraded": self.degraded,
            "degrade_reason": self.degrade_reason,
            "findings": [copy.deepcopy(finding) for finding in self.findings],
            "dropped": [item.to_dict() for item in self.dropped],
            "batches": [batch.to_dict() for batch in self.batches],
            "metrics": copy.deepcopy(self.metrics),
            "model": copy.deepcopy(self.model),
            "prompt_hash": self.prompt_hash,
            "candidate_count": self.candidate_count,
            "planned_candidate_count": self.planned_candidate_count,
            "reviewed_candidate_count": self.reviewed_candidate_count,
            "unreviewed_candidate_count": self.unreviewed_candidate_count,
            "used_fallback": self.used_fallback,
        }


class ReviewPipeline:
    """Reviewer + Verifier 批处理编排：失败重试一次，整批失败/超预算规则降级。"""

    def __init__(
        self,
        reviewer: Reviewer,
        verifier: EvidenceVerifier | None = None,
        *,
        max_retries: int = 1,
        max_llm_calls: int | None = None,
        max_cost_cny: float | None = None,
    ) -> None:
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 2:
            raise ValueError("max_retries must be between 0 and 2")
        if max_llm_calls is not None and (
            isinstance(max_llm_calls, bool) or not isinstance(max_llm_calls, int) or max_llm_calls < 1
        ):
            raise ValueError("max_llm_calls must be a positive integer or None")
        if max_cost_cny is not None and (
            isinstance(max_cost_cny, bool)
            or not isinstance(max_cost_cny, (int, float))
            or max_cost_cny != max_cost_cny
            or max_cost_cny < 0
        ):
            raise ValueError("max_cost_cny must be a non-negative number or None")
        self.reviewer = reviewer
        self.verifier = verifier or EvidenceVerifier()
        self.max_retries = max_retries
        self.max_llm_calls = max_llm_calls
        self.max_cost_cny = float(max_cost_cny) if max_cost_cny is not None else None

    def _model_info(self, responses: Sequence[LLMResponse] = ()) -> dict[str, Any]:
        backend = getattr(self.reviewer, "backend", None)
        provider = str(getattr(backend, "provider", "unknown") or "unknown")
        name = str(getattr(backend, "model", "unknown") or "unknown")
        if responses:
            last = responses[-1]
            provider = last.provider or provider
            name = last.model or name
        return {
            "provider": provider,
            "name": name,
            "temperature": float(getattr(self.reviewer, "temperature", 0.0)),
        }

    def _metrics(
        self,
        outcomes: Sequence[ReviewBatchOutcome],
        *,
        candidate_count: int,
        dropped: Sequence[DroppedFinding],
        latency_ms: int,
    ) -> dict[str, Any]:
        responses = [response for outcome in outcomes for response in outcome.responses]
        return {
            "latency_ms": max(0, int(latency_ms)),
            "candidates": candidate_count,
            "dropped_by_verifier": len(dropped),
            "llm_calls": sum(outcome.llm_calls for outcome in outcomes),
            "token_in": sum(response.token_in for response in responses),
            "token_out": sum(response.token_out for response in responses),
            "cost_cny": round(sum(response.cost_cny for response in responses), 8),
            "schema_failures": sum(outcome.schema_failures for outcome in outcomes),
        }

    def _verification_feedback(self, verification: Any) -> str:
        parts: list[str] = []
        for dropped in verification.dropped[:5]:
            codes = ",".join(dropped.reason_codes) or "invalid"
            parts.append(f"finding[{dropped.index}]: {codes}")
        for issue in verification.batch_errors[:3]:
            parts.append(f"batch: {issue.code}")
        detail = "; ".join(parts)[:500]
        return (
            "上一次输出未通过 Evidence Verifier 校验"
            + (f"（{detail}）" if detail else "")
            + "。请仅基于真实文件与新增行重新输出严格 JSON ReviewerOutput；证据不足可输出空 findings 弃权。"
        )

    def _run_batch(self, batch: ReviewBatch, snapshot: FileSnapshot) -> ReviewBatchOutcome:
        results: list[ReviewerBatchResult] = []
        last_valid_result: ReviewerBatchResult | None = None
        last_verification: Any | None = None
        feedback = ""
        max_attempts = 1 + self.max_retries
        for attempt_number in range(1, max_attempts + 1):
            result = self.reviewer.review_batch(
                batch.candidates,
                batch_id=batch.batch_id,
                attempt=attempt_number,
                feedback=feedback,
                verification_questions=batch.verification_questions,
                context_budget_tokens=batch.context_budget_tokens,
                file_lines=snapshot.files if snapshot.files else None,
                file_path=batch.file_path,
            )
            results.append(result)
            if result.status == "failed" or result.output is None:
                feedback = (
                    f"上一次输出失败（{result.error_code or 'REVIEW_FAILED'}）："
                    f"{result.error[:180]}。请只输出严格 JSON ReviewerOutput。"
                )
                continue
            verification = self.verifier.verify_output(
                result.output,
                files=snapshot,
                min_confidence=self.verifier.min_confidence,
                candidates=batch.candidates,
                attempt=attempt_number,
            )
            last_valid_result = result
            last_verification = verification
            if not verification.batch_errors and not verification.dropped:
                return ReviewBatchOutcome(
                    batch_id=batch.batch_id,
                    file_path=batch.file_path,
                    candidate_count=len(batch.candidates),
                    status="ok",
                    accepted=verification.accepted,
                    dropped=(),
                    truncated=result.truncated,
                    limit_reason=result.limit_reason,
                    batch_results=tuple(results),
                )
            if attempt_number < max_attempts:
                feedback = self._verification_feedback(verification)

        last_result = results[-1] if results else None
        if last_valid_result is not None and last_verification is not None:
            if last_verification.batch_errors:
                batch_error = last_verification.batch_errors[0]
                return ReviewBatchOutcome(
                    batch_id=batch.batch_id,
                    file_path=batch.file_path,
                    candidate_count=len(batch.candidates),
                    status="failed",
                    accepted=(),
                    dropped=last_verification.dropped,
                    error=f"verification failed: {batch_error.code}: {batch_error.message}"[:260],
                    error_code="VERIFICATION_FAILED",
                    truncated=last_valid_result.truncated,
                    limit_reason=last_valid_result.limit_reason,
                    batch_results=tuple(results),
                )
            if last_verification.accepted:
                return ReviewBatchOutcome(
                    batch_id=batch.batch_id,
                    file_path=batch.file_path,
                    candidate_count=len(batch.candidates),
                    status="ok",
                    accepted=last_verification.accepted,
                    dropped=last_verification.dropped,
                    truncated=last_valid_result.truncated,
                    limit_reason=last_valid_result.limit_reason,
                    batch_results=tuple(results),
                )
            return ReviewBatchOutcome(
                batch_id=batch.batch_id,
                file_path=batch.file_path,
                candidate_count=len(batch.candidates),
                status="failed",
                accepted=(),
                dropped=last_verification.dropped,
                error="all reviewer findings were rejected by Evidence Verifier",
                error_code="VERIFICATION_REJECTED_ALL",
                truncated=last_valid_result.truncated,
                limit_reason=last_valid_result.limit_reason,
                batch_results=tuple(results),
            )

        error_code = last_result.error_code if last_result is not None and last_result.error_code else "REVIEW_FAILED"
        error = last_result.error if last_result is not None and last_result.error else "reviewer batch failed"
        return ReviewBatchOutcome(
            batch_id=batch.batch_id,
            file_path=batch.file_path,
            candidate_count=len(batch.candidates),
            status="failed",
            accepted=(),
            dropped=(),
            error=error,
            error_code=error_code,
            truncated=bool(last_result.truncated) if last_result is not None else False,
            limit_reason=last_result.limit_reason if last_result is not None else "",
            batch_results=tuple(results),
        )

    def review(
        self,
        candidates: Sequence[Candidate],
        *,
        plan: Any | None = None,
        files: Any | None = None,
        added_lines: Mapping[str, Iterable[int]] | None = None,
    ) -> ReviewRunResult:
        started = time.perf_counter()
        candidate_list = list(candidates)
        snapshot = coerce_file_snapshot(files, added_lines)
        batch_plan = self.reviewer.plan_batches(candidate_list, plan=plan)
        prompt_hash = str(getattr(self.reviewer, "prompt_hash", ""))

        if not candidate_list:
            elapsed = int((time.perf_counter() - started) * 1000.0)
            metrics = self._metrics((), candidate_count=0, dropped=(), latency_ms=elapsed)
            return ReviewRunResult(
                status="completed",
                degraded=False,
                degrade_reason=None,
                findings=(),
                dropped=(),
                batches=(),
                candidate_count=0,
                planned_candidate_count=0,
                reviewed_candidate_count=0,
                unreviewed_candidate_count=0,
                used_fallback=False,
                prompt_hash=prompt_hash,
                model=self._model_info(),
                metrics=metrics,
            )

        def fallback_result(
            reason: str,
            outcomes: Sequence[ReviewBatchOutcome],
            dropped: Sequence[DroppedFinding],
            *,
            reviewed_count: int,
            unreviewed_count: int,
        ) -> ReviewRunResult:
            findings = build_rule_fallback_findings(candidate_list, files=snapshot)
            elapsed = int((time.perf_counter() - started) * 1000.0)
            all_responses = [response for outcome in outcomes for response in outcome.responses]
            metrics = self._metrics(
                outcomes,
                candidate_count=len(candidate_list),
                dropped=dropped,
                latency_ms=elapsed,
            )
            return ReviewRunResult(
                status="degraded",
                degraded=True,
                degrade_reason=reason.strip() or "degraded: rule fallback applied",
                findings=findings,
                dropped=tuple(dropped),
                batches=tuple(outcomes),
                candidate_count=len(candidate_list),
                planned_candidate_count=batch_plan.planned_candidates,
                reviewed_candidate_count=reviewed_count,
                unreviewed_candidate_count=unreviewed_count,
                used_fallback=True,
                prompt_hash=prompt_hash,
                model=self._model_info(all_responses),
                metrics=metrics,
            )

        if batch_plan.truncated:
            reason = (
                f"budget_exhausted: batch capacity exceeded ({batch_plan.omitted_count} candidate(s) unreviewed); "
                "deterministic rule fallback applied"
            )
            return fallback_result(
                reason,
                (),
                (),
                reviewed_count=0,
                unreviewed_count=len(candidate_list),
            )

        outcomes: list[ReviewBatchOutcome] = []
        budget_reason: str | None = None
        reviewed_candidate_count = 0
        for batch in batch_plan.batches:
            calls_so_far = sum(outcome.llm_calls for outcome in outcomes)
            responses_so_far = [
                response for outcome in outcomes for response in outcome.responses
            ]
            if self.max_llm_calls is not None and calls_so_far >= self.max_llm_calls:
                budget_reason = (
                    f"budget_exhausted: max_llm_calls={self.max_llm_calls} reached with "
                    f"{len(batch_plan.batches) - len(outcomes)} batch(es) remaining; "
                    "deterministic rule fallback applied"
                )
                break
            if self.max_cost_cny is not None:
                cost_so_far = sum(response.cost_cny for response in responses_so_far)
                if cost_so_far >= self.max_cost_cny:
                    budget_reason = (
                        f"budget_exhausted: max_cost_cny={self.max_cost_cny:g} reached with "
                        f"{len(batch_plan.batches) - len(outcomes)} batch(es) remaining; "
                        "deterministic rule fallback applied"
                    )
                    break
            outcome = self._run_batch(batch, snapshot)
            outcomes.append(outcome)
            if not outcome.failed:
                reviewed_candidate_count += outcome.candidate_count

        dropped = tuple(item for outcome in outcomes for item in outcome.dropped)

        if budget_reason is not None:
            unreviewed = len(candidate_list) - reviewed_candidate_count
            return fallback_result(
                budget_reason,
                outcomes,
                dropped,
                reviewed_count=reviewed_candidate_count,
                unreviewed_count=unreviewed,
            )

        if outcomes and all(outcome.failed for outcome in outcomes):
            first = outcomes[0]
            reason = (
                f"all_batches_failed: {first.error_code}: {first.error}; "
                "deterministic rule fallback applied"
            )
            return fallback_result(
                reason,
                outcomes,
                dropped,
                reviewed_count=0,
                unreviewed_count=len(candidate_list),
            )

        findings = tuple(
            finding
            for outcome in outcomes
            if not outcome.failed
            for finding in outcome.accepted
        )
        failed_outcomes = [outcome for outcome in outcomes if outcome.failed]
        truncated_outcomes = [outcome for outcome in outcomes if outcome.truncated]
        unreviewed = batch_plan.omitted_count + sum(
            outcome.candidate_count for outcome in failed_outcomes
        )
        degrade_parts: list[str] = []
        if failed_outcomes:
            first = failed_outcomes[0]
            degrade_parts.append(
                f"batch_failed: {first.batch_id} {first.error_code}: {first.error}"
            )
        if truncated_outcomes:
            first_truncated = truncated_outcomes[0]
            degrade_parts.append(
                f"tool_budget_truncated: {first_truncated.batch_id} "
                f"{first_truncated.limit_reason or 'tool_budget_exceeded'}"
            )
        degraded = bool(degrade_parts)
        degrade_reason = "; ".join(degrade_parts)[:600] if degraded else None
        elapsed = int((time.perf_counter() - started) * 1000.0)
        all_responses = [response for outcome in outcomes for response in outcome.responses]
        metrics = self._metrics(
            outcomes,
            candidate_count=len(candidate_list),
            dropped=dropped,
            latency_ms=elapsed,
        )
        return ReviewRunResult(
            status="degraded" if degraded else "completed",
            degraded=degraded,
            degrade_reason=degrade_reason,
            findings=findings,
            dropped=dropped,
            batches=tuple(outcomes),
            candidate_count=len(candidate_list),
            planned_candidate_count=batch_plan.planned_candidates,
            reviewed_candidate_count=reviewed_candidate_count,
            unreviewed_candidate_count=unreviewed,
            used_fallback=False,
            prompt_hash=prompt_hash,
            model=self._model_info(all_responses),
            metrics=metrics,
        )

    run = review
