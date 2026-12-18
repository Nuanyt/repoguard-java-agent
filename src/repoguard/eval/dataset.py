"""评测数据集加载与校验（T1-2，口径来源：docs/eval-rubric.md v0.1）。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..ingest.diff_parser import DiffError, ParsedDiff, parse_unified_diff
from ..ingest.guards import canonical_repo_path
from ..models import RULE_CATALOG

SPLITS: tuple[str, ...] = ("dev", "val", "test")
KINDS: tuple[str, ...] = ("positive", "negative")

POSITIVE_SOURCES: tuple[str, ...] = ("bugfix-revert", "real-pr", "synthetic")
NEGATIVE_SOURCES: tuple[str, ...] = ("real-negative", "hard-negative", "synthetic-negative")
REAL_POSITIVE_SOURCES: frozenset[str] = frozenset({"bugfix-revert", "real-pr"})
REAL_NEGATIVE_SOURCES: frozenset[str] = frozenset({"real-negative", "hard-negative"})
SYNTHETIC_SOURCES: frozenset[str] = frozenset({"synthetic", "synthetic-negative"})

CASE_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "repo_url",
        "pr",
        "base_sha",
        "head_sha",
        "diff_path",
        "diff_hash",
        "split",
        "kind",
        "source",
        "tags",
        "annotation_version",
        "annotator",
        "reviewer",
        "labels",
        "notes",
    }
)
LABEL_FIELDS: frozenset[str] = frozenset(
    {
        "rule_id",
        "severity",
        "file_path",
        "line_start",
        "line_end",
        "evidence",
        "source",
    }
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_DIFF_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class DatasetError(ValueError):
    """数据集格式、一致性或 diff 校验错误。"""


@dataclass(frozen=True)
class Label:
    label_id: str
    rule_id: str
    severity: str
    file_path: str
    line_start: int
    line_end: int
    evidence: str
    source: str

    def canonical_record(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "evidence": self.evidence,
            "source": self.source,
        }


@dataclass(frozen=True)
class Case:
    id: str
    repo_url: str
    pr: int | None
    base_sha: str
    head_sha: str
    diff_path: str
    diff_hash: str
    split: str
    kind: str
    source: str
    tags: tuple[str, ...]
    annotation_version: str
    annotator: str
    reviewer: str
    labels: tuple[Label, ...]
    notes: str
    diff: ParsedDiff

    @property
    def is_synthetic(self) -> bool:
        return self.source in SYNTHETIC_SOURCES

    def added_lines_for(self, path: str) -> frozenset[int]:
        return self.diff.added_lines_for(path)

    def canonical_record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "repo_url": self.repo_url,
            "pr": self.pr,
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "diff_path": self.diff_path,
            "diff_hash": self.diff_hash,
            "split": self.split,
            "kind": self.kind,
            "source": self.source,
            "tags": list(self.tags),
            "annotation_version": self.annotation_version,
            "annotator": self.annotator,
            "reviewer": self.reviewer,
            "labels": [label.canonical_record() for label in self.labels],
            "notes": self.notes,
        }


@dataclass(frozen=True)
class Dataset:
    path: Path
    cases: tuple[Case, ...]
    sha256: str

    @property
    def dataset_hash(self) -> str:
        return f"sha256:{self.sha256}"

    def cases_for_split(self, split: str) -> tuple[Case, ...]:
        if split not in SPLITS:
            raise ValueError(f"unknown split: {split!r}")
        return tuple(case for case in self.cases if case.split == split)

    def canonical_manifest_bytes(self, split: str) -> bytes:
        """按 id 排序的 canonical JSON 行（每行以 ``\\n`` 结尾，UTF-8）。"""
        cases = sorted(self.cases_for_split(split), key=lambda case: case.id)
        lines = [
            json.dumps(
                case.canonical_record(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            for case in cases
        ]
        payload = "".join(f"{line}\n" for line in lines)
        return payload.encode("utf-8")

    def manifest_hash(self, split: str) -> str:
        digest = hashlib.sha256(self.canonical_manifest_bytes(split)).hexdigest()
        return f"sha256:{digest}"


def _require_exact_keys(obj: Any, expected: frozenset[str], ctx: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise DatasetError(f"{ctx}: expected a JSON object")
    keys = set(obj)
    missing = sorted(expected - keys)
    extra = sorted(keys - expected)
    if missing or extra:
        details = []
        if missing:
            details.append(f"missing {missing}")
        if extra:
            details.append(f"unexpected {extra}")
        raise DatasetError(f"{ctx}: invalid fields ({'; '.join(details)})")
    return obj


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_nonempty_str(value: Any, name: str, ctx: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(f"{ctx}: '{name}' must be a non-empty string")
    return value


def _require_str(value: Any, name: str, ctx: str) -> str:
    if not isinstance(value, str):
        raise DatasetError(f"{ctx}: '{name}' must be a string")
    return value


def _parse_label(
    raw: Any,
    *,
    index: int,
    case_id: str,
    case_source: str,
    ctx: str,
    diff: ParsedDiff,
) -> Label:
    label_ctx = f"{ctx} label #{index}"
    label = _require_exact_keys(raw, LABEL_FIELDS, label_ctx)

    rule_id = _require_nonempty_str(label["rule_id"], "rule_id", label_ctx)
    if rule_id not in RULE_CATALOG:
        raise DatasetError(f"{label_ctx}: unknown rule_id {rule_id!r}")
    spec = RULE_CATALOG[rule_id]
    severity = _require_nonempty_str(label["severity"], "severity", label_ctx)
    if severity != spec.severity:
        raise DatasetError(
            f"{label_ctx}: severity {severity!r} does not match default severity "
            f"{spec.severity!r} for {rule_id}"
        )

    raw_path = _require_nonempty_str(label["file_path"], "file_path", label_ctx)
    try:
        file_path = canonical_repo_path(raw_path)
    except ValueError as exc:
        raise DatasetError(f"{label_ctx}: invalid file_path {raw_path!r}: {exc}") from exc

    line_start = label["line_start"]
    line_end = label["line_end"]
    if not _is_int(line_start) or not _is_int(line_end):
        raise DatasetError(f"{label_ctx}: line_start and line_end must be integers")
    if line_start < 1 or line_end < line_start:
        raise DatasetError(
            f"{label_ctx}: invalid line range {line_start}-{line_end} (must satisfy 1 <= start <= end)"
        )

    evidence = _require_nonempty_str(label["evidence"], "evidence", label_ctx)
    source = _require_nonempty_str(label["source"], "source", label_ctx)
    if source == "hard-negative" or source in NEGATIVE_SOURCES:
        raise DatasetError(f"{label_ctx}: positive label cannot use negative source {source!r}")
    if source != case_source:
        raise DatasetError(
            f"{label_ctx}: label source {source!r} must equal case source {case_source!r}"
        )

    diff_file = diff.head_file(file_path)
    if diff_file is None:
        raise DatasetError(
            f"{label_ctx}: file_path {file_path!r} is not a head-side changed file in the diff"
        )
    if line_start not in diff_file.added_lines_set:
        raise DatasetError(
            f"{label_ctx}: line_start {line_start} is not an added/modified line in {file_path}"
        )
    if line_end > diff_file.max_new_line:
        raise DatasetError(
            f"{label_ctx}: line_end {line_end} is beyond the diff new-side range "
            f"(max line {diff_file.max_new_line})"
        )

    return Label(
        label_id=f"{case_id}:L{index:03d}",
        rule_id=rule_id,
        severity=severity,
        file_path=file_path,
        line_start=line_start,
        line_end=line_end,
        evidence=evidence,
        source=source,
    )


def _load_case(obj: Any, *, dataset_root: Path, line_no: int) -> Case:
    raw = _require_exact_keys(obj, CASE_FIELDS, f"line {line_no}")
    case_id = _require_nonempty_str(raw["id"], "id", f"line {line_no}")
    if not _ID_RE.fullmatch(case_id):
        raise DatasetError(f"line {line_no}: id {case_id!r} must match {_ID_RE.pattern}")
    ctx = f"case {case_id}"

    repo_url = _require_nonempty_str(raw["repo_url"], "repo_url", ctx)
    pr = raw["pr"]
    if pr is not None and (not _is_int(pr) or pr < 1):
        raise DatasetError(f"{ctx}: 'pr' must be null or a positive integer")
    base_sha = _require_nonempty_str(raw["base_sha"], "base_sha", ctx)
    head_sha = _require_nonempty_str(raw["head_sha"], "head_sha", ctx)
    if not _SHA_RE.fullmatch(base_sha):
        raise DatasetError(f"{ctx}: 'base_sha' must be 7-64 hex characters")
    if not _SHA_RE.fullmatch(head_sha):
        raise DatasetError(f"{ctx}: 'head_sha' must be 7-64 hex characters")

    raw_diff_path = _require_nonempty_str(raw["diff_path"], "diff_path", ctx)
    try:
        diff_path = canonical_repo_path(raw_diff_path)
    except ValueError as exc:
        raise DatasetError(f"{ctx}: invalid diff_path {raw_diff_path!r}: {exc}") from exc

    diff_hash = _require_nonempty_str(raw["diff_hash"], "diff_hash", ctx)
    if not _DIFF_HASH_RE.fullmatch(diff_hash):
        raise DatasetError(f"{ctx}: diff_hash must be 'sha256:' followed by 64 lowercase hex")

    split = _require_nonempty_str(raw["split"], "split", ctx)
    if split not in SPLITS:
        raise DatasetError(f"{ctx}: split must be one of {list(SPLITS)}")
    kind = _require_nonempty_str(raw["kind"], "kind", ctx)
    if kind not in KINDS:
        raise DatasetError(f"{ctx}: kind must be one of {list(KINDS)}")
    source = _require_nonempty_str(raw["source"], "source", ctx)
    allowed_sources = POSITIVE_SOURCES if kind == "positive" else NEGATIVE_SOURCES
    if source not in allowed_sources:
        raise DatasetError(
            f"{ctx}: source {source!r} is not valid for kind {kind!r}; "
            f"allowed: {list(allowed_sources)}"
        )

    tags_raw = raw["tags"]
    if not isinstance(tags_raw, list):
        raise DatasetError(f"{ctx}: 'tags' must be an array of strings")
    tags: list[str] = []
    for tag in tags_raw:
        if not isinstance(tag, str) or not tag.strip():
            raise DatasetError(f"{ctx}: every tag must be a non-empty string")
        if tag in tags:
            raise DatasetError(f"{ctx}: duplicate tag {tag!r}")
        tags.append(tag)

    annotation_version = _require_nonempty_str(raw["annotation_version"], "annotation_version", ctx)
    annotator = _require_nonempty_str(raw["annotator"], "annotator", ctx)
    reviewer = _require_nonempty_str(raw["reviewer"], "reviewer", ctx)
    notes = _require_str(raw["notes"], "notes", ctx)

    if source == "hard-negative":
        if "hard-negative" not in tags:
            raise DatasetError(f"{ctx}: hard-negative case must include tag 'hard-negative'")
        if not notes.strip():
            raise DatasetError(f"{ctx}: hard-negative case must document safety basis in notes")
    elif "hard-negative" in tags:
        raise DatasetError(f"{ctx}: tag 'hard-negative' is only valid for source 'hard-negative'")

    labels_raw = raw["labels"]
    if not isinstance(labels_raw, list):
        raise DatasetError(f"{ctx}: 'labels' must be an array")
    if kind == "positive":
        if not 1 <= len(labels_raw) <= 2:
            raise DatasetError(f"{ctx}: positive case must have 1-2 labels, got {len(labels_raw)}")
    elif labels_raw:
        raise DatasetError(f"{ctx}: negative case must have labels=[]")

    root = dataset_root.resolve()
    diff_file_path = (root / Path(*diff_path.split("/"))).resolve()
    try:
        diff_file_path.relative_to(root)
    except ValueError as exc:
        raise DatasetError(f"{ctx}: diff_path escapes the dataset directory") from exc
    if not diff_file_path.is_file():
        raise DatasetError(f"{ctx}: diff file not found: {diff_path}")
    try:
        diff_bytes = diff_file_path.read_bytes()
    except OSError as exc:
        raise DatasetError(f"{ctx}: cannot read diff file {diff_path}: {exc}") from exc
    actual_hash = f"sha256:{hashlib.sha256(diff_bytes).hexdigest()}"
    if actual_hash != diff_hash:
        raise DatasetError(
            f"{ctx}: diff_hash mismatch for {diff_path}: expected {diff_hash}, got {actual_hash}"
        )
    try:
        parsed_diff = parse_unified_diff(diff_bytes)
    except DiffError as exc:
        raise DatasetError(f"{ctx}: failed to parse {diff_path}: {exc}") from exc

    labels: list[Label] = []
    seen_label_keys: set[tuple[str, str, int, int]] = set()
    for index, raw_label in enumerate(labels_raw, start=1):
        label = _parse_label(
            raw_label,
            index=index,
            case_id=case_id,
            case_source=source,
            ctx=ctx,
            diff=parsed_diff,
        )
        key = (label.rule_id, label.file_path, label.line_start, label.line_end)
        if key in seen_label_keys:
            raise DatasetError(f"{ctx}: duplicate label at {key}")
        seen_label_keys.add(key)
        labels.append(label)

    return Case(
        id=case_id,
        repo_url=repo_url,
        pr=pr,
        base_sha=base_sha,
        head_sha=head_sha,
        diff_path=diff_path,
        diff_hash=diff_hash,
        split=split,
        kind=kind,
        source=source,
        tags=tuple(tags),
        annotation_version=annotation_version,
        annotator=annotator,
        reviewer=reviewer,
        labels=tuple(labels),
        notes=notes,
        diff=parsed_diff,
    )


def _validate_split_integrity(cases: list[Case]) -> None:
    seen_ids: set[str] = set()
    pr_splits: dict[tuple[str, int], str] = {}
    commit_splits: dict[tuple[str, str, str], str] = {}
    diff_splits: dict[str, str] = {}

    for case in cases:
        if case.id in seen_ids:
            raise DatasetError(f"duplicate case id: {case.id}")
        seen_ids.add(case.id)

        if case.pr is not None:
            pr_key = (case.repo_url, case.pr)
            previous = pr_splits.setdefault(pr_key, case.split)
            if previous != case.split:
                raise DatasetError(
                    f"same PR ({case.repo_url}#{case.pr}) appears in multiple splits: "
                    f"{previous} and {case.split} (case {case.id})"
                )

        commit_key = (case.repo_url, case.base_sha.lower(), case.head_sha.lower())
        previous = commit_splits.setdefault(commit_key, case.split)
        if previous != case.split:
            raise DatasetError(
                f"same repo/commit range appears in multiple splits: {previous} and "
                f"{case.split} (case {case.id})"
            )

        previous = diff_splits.setdefault(case.diff_hash, case.split)
        if previous != case.split:
            raise DatasetError(
                f"identical diff_hash appears in multiple splits: {previous} and "
                f"{case.split} (case {case.id})"
            )


def load_dataset(path: str | Path) -> Dataset:
    """读取 JSONL 数据集，逐条校验字段、diff 哈希、标签位置与 split 完整性。"""
    dataset_path = Path(path)
    try:
        raw_bytes = dataset_path.read_bytes()
    except OSError as exc:
        raise DatasetError(f"cannot read dataset {dataset_path}: {exc}") from exc
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DatasetError(f"dataset is not valid UTF-8: {exc}") from exc

    root = dataset_path.resolve().parent
    cases: list[Case] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"line {line_no}: invalid JSON: {exc}") from exc
        cases.append(_load_case(obj, dataset_root=root, line_no=line_no))

    _validate_split_integrity(cases)
    return Dataset(
        path=dataset_path,
        cases=tuple(cases),
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
    )
