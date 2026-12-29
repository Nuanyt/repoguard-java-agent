"""统一扫描领域模型（P1）。

本模块只描述元数据与行号状态；源码正文仅保存在内存/临时工作区，
``to_dict``/``metadata`` 永不输出行文本或密钥值。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

SCAN_SOURCES: tuple[str, ...] = (
    "ide_vscode",
    "ide_intellij",
    "local_folder",
    "github_repo",
    "diff_file",
    "git_range",
)
IDE_SOURCES: frozenset[str] = frozenset({"ide_vscode", "ide_intellij"})
TARGET_SCOPES: tuple[str, ...] = (
    "whole_file",
    "selection",
    "changed_lines",
    "folder",
    "repository",
)
SCAN_MODES: tuple[str, ...] = ("rules_fast", "agent_review", "deep_scan")
SCAN_STATUSES: tuple[str, ...] = (
    "queued",
    "preparing",
    "indexing",
    "scanning",
    "verifying",
    "completed",
    "cancelled",
    "degraded",
    "failed",
)
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"completed", "cancelled", "degraded", "failed"}
)
LINE_STATES: tuple[str, ...] = (
    "pending",
    "scanning",
    "clean",
    "candidate",
    "confirmed",
    "rejected",
    "skipped",
    "error",
)
EVENT_NAMES: tuple[str, ...] = (
    "scan_started",
    "file_started",
    "file_progress",
    "candidate_found",
    "agent_step",
    "finding_verified",
    "finding_rejected",
    "file_completed",
    "scan_completed",
    "scan_cancelled",
    "error",
)

SKIP_REASON_LABELS: dict[str, str] = {
    "unsupported": "暂不支持的文件类型（当前仅检查 .java 与 MyBatis Mapper .xml）",
    "sensitive": "疑似密钥/凭据文件，已跳过且未读取内容",
    "generated": "生成/构建产物，已跳过",
    "too_large": "文件超过单文件大小限制，已跳过",
    "too_many_files": "文件数量超过扫描上限，已跳过",
    "too_many_lines": "累计行数超过扫描上限，已跳过",
    "binary": "二进制或非 UTF-8 文本，已跳过",
    "outside_root": "符号链接/路径超出所选根目录，已拒绝",
    "not_found": "文件不存在或不可访问",
    "invalid_path": "路径非法",
    "read_error": "文件读取失败",
    "unreadable": "文件无法解码为文本",
    "parse_error": "Java 语法解析失败，当前规则无法检查该文件",
    "deep_scan_line_limit": "超过全行 LLM 深审目标行数上限，未检查（实验模式预算限制）",
    "deep_scan_block_limit": "超过全行 LLM 深审最大批次数，未检查（实验模式预算限制）",
    "deep_scan_budget_exhausted": "达到全行 LLM 深审成本/调用预算上限，已停止后续检查",
    "deep_scan_degraded": "全行 LLM 深审降级或失败后停止后续检查",
    "deep_scan_failed": "全行 LLM 深审当前批次超时/失败/输出无效，已停止后续检查",
}


class ScanError(Exception):
    """扫描领域错误（带稳定错误码与 HTTP 状态码建议）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 422,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status_code = int(status_code)
        self.details = details


class ScanCancelled(Exception):
    """扫描在文件/批次边界被用户取消。"""


class SourceFetchError(ScanError):
    """GitHub 公共仓库获取错误。"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_after(seconds: float) -> str:
    return (utc_now() + timedelta(seconds=float(seconds))).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_text(text: str) -> str:
    """统一 LF 换行；源码行号按文本行计算。"""
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def split_source_lines(text: str) -> tuple[str, ...]:
    """返回规范化的源码行（不带末尾换行产生的空行）。"""
    normalized = normalize_text(text)
    if not normalized:
        return ()
    return tuple(normalized.splitlines())


def sha256_text(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def ranges_from_lines(lines: Iterable[int]) -> list[list[int]]:
    """把行号集合压缩成 1-based 闭区间列表。"""
    ordered = sorted({int(line) for line in lines if isinstance(line, int) and line >= 1})
    if not ordered:
        return []
    ranges: list[list[int]] = []
    start = prev = ordered[0]
    for line in ordered[1:]:
        if line == prev + 1:
            prev = line
            continue
        ranges.append([start, prev])
        start = prev = line
    ranges.append([start, prev])
    return ranges


def parse_line_range(line_start: Any, line_end: Any, *, max_line: int | None = None) -> tuple[int, int]:
    """校验 1-based 闭区间行号。"""
    if isinstance(line_start, bool) or not isinstance(line_start, int):
        raise ValueError("line_start must be an integer")
    if isinstance(line_end, bool) or not isinstance(line_end, int):
        raise ValueError("line_end must be an integer")
    if line_start < 1 or line_end < line_start:
        raise ValueError("invalid line range")
    if max_line is not None:
        if line_start > max_line or line_end > max_line:
            raise ValueError("line range exceeds file length")
    return line_start, line_end


@dataclass(frozen=True)
class ScanLimits:
    max_files: int = 200
    max_file_bytes: int = 512_000
    max_total_lines: int = 50_000
    max_candidates: int = 500
    max_chunk_lines: int = 400
    source_cache_ttl_s: float = 900.0
    max_archive_bytes: int = 30 * 1024 * 1024
    max_archive_files: int = 1000
    max_archive_total_bytes: int = 100 * 1024 * 1024

    def __post_init__(self) -> None:
        for name in (
            "max_files",
            "max_file_bytes",
            "max_total_lines",
            "max_candidates",
            "max_chunk_lines",
            "max_archive_bytes",
            "max_archive_files",
            "max_archive_total_bytes",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            isinstance(self.source_cache_ttl_s, bool)
            or not isinstance(self.source_cache_ttl_s, (int, float))
            or self.source_cache_ttl_s <= 0
        ):
            raise ValueError("source_cache_ttl_s must be a positive number")


@dataclass(frozen=True)
class SnapshotFile:
    """单个文件的只读快照。``lines`` 永远不进入序列化输出。"""

    file_path: str
    lines: tuple[str, ...] = ()
    content_hash: str = ""
    is_dirty: bool = False
    language: str = "unsupported"
    supported: bool = False
    skip_reason: str | None = None
    target_lines: frozenset[int] = field(default_factory=frozenset)
    size_bytes: int = 0
    error: str | None = None

    @property
    def total_lines(self) -> int:
        return len(self.lines) if self.supported else 0

    @property
    def is_skipped(self) -> bool:
        return self.skip_reason is not None or not self.supported

    def metadata(self) -> dict[str, Any]:
        """不含源码/证据正文的安全元数据。"""
        target_count = len(self.target_lines) if self.supported else 0
        target_ranges = ranges_from_lines(self.target_lines) if self.supported else []
        return {
            "file_path": self.file_path,
            "content_hash": self.content_hash,
            "is_dirty": bool(self.is_dirty),
            "language": self.language,
            "supported": bool(self.supported),
            "skip_reason": self.skip_reason,
            "skip_reason_label": SKIP_REASON_LABELS.get(self.skip_reason or "", ""),
            "target_line_count": target_count,
            "target_ranges": target_ranges,
            "total_lines": self.total_lines,
            "size_bytes": int(self.size_bytes),
            "is_skipped": bool(self.is_skipped),
        }

    def to_rule_context(self, ast: Any | None = None) -> Any:
        from ..rules.base import FileContext

        return FileContext(
            path=self.file_path,
            lines=self.lines,
            added_lines=self.target_lines if self.supported else frozenset(),
            max_new_line=len(self.lines),
            ast=ast,
        )


@dataclass(frozen=True)
class ScanSnapshot:
    scan_id: str
    source: str
    repo: str
    project_root: str
    revision: str
    scope: str
    target_scope: str
    files: tuple[SnapshotFile, ...]
    primary_file: str = ""
    content_hash: str = ""
    is_dirty: bool = False
    created_at: str = field(default_factory=utc_now_iso)
    expires_at: str = ""
    limits: ScanLimits = field(default_factory=ScanLimits)
    warnings: tuple[str, ...] = ()
    index_cache_file: str = ""

    def file_map(self) -> dict[str, SnapshotFile]:
        return {item.file_path: item for item in self.files}

    def supported_files(self) -> tuple[SnapshotFile, ...]:
        return tuple(item for item in self.files if item.supported and not item.is_skipped)

    def skipped_files(self) -> tuple[SnapshotFile, ...]:
        return tuple(item for item in self.files if item.is_skipped)

    def manifest_hash(self) -> str:
        payload = "\n".join(
            f"{item.file_path}:{item.content_hash}:{item.skip_reason or ''}"
            for item in sorted(self.files, key=lambda entry: entry.file_path)
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_metadata(self) -> dict[str, Any]:
        supported = self.supported_files()
        skipped = self.skipped_files()
        return {
            "scan_id": self.scan_id,
            "source": self.source,
            "repo": self.repo,
            "project_root": self.project_root,
            "revision": self.revision,
            "scope": self.scope,
            "target_scope": self.target_scope,
            "primary_file": self.primary_file,
            "content_hash": self.content_hash,
            "manifest_hash": self.manifest_hash(),
            "is_dirty": bool(self.is_dirty),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "file_count": len(self.files),
            "supported_file_count": len(supported),
            "skipped_file_count": len(skipped),
            "warnings": list(self.warnings),
            "limits": {
                "max_files": self.limits.max_files,
                "max_file_bytes": self.limits.max_file_bytes,
                "max_total_lines": self.limits.max_total_lines,
                "max_candidates": self.limits.max_candidates,
            },
            "files": [item.metadata() for item in self.files],
        }


@dataclass
class LineState:
    state: str = "pending"
    reason: str = ""

    def to_dict(self) -> dict[str, str]:
        payload = {"state": self.state}
        if self.reason:
            payload["reason"] = self.reason
        return payload


@dataclass
class FileProgress:
    file_path: str
    language: str = "unsupported"
    supported: bool = True
    skip_reason: str | None = None
    content_hash: str = ""
    is_dirty: bool = False
    total_lines: int = 0
    target_lines: int = 0
    checked_lines: int = 0
    skipped_lines: int = 0
    candidate_count: int = 0
    confirmed_count: int = 0
    rejected_count: int = 0
    status: str = "pending"
    error: str | None = None
    line_states: dict[int, LineState] = field(default_factory=dict)

    def to_dict(self, *, include_line_states: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "file_path": self.file_path,
            "language": self.language,
            "supported": bool(self.supported),
            "skip_reason": self.skip_reason,
            "skip_reason_label": SKIP_REASON_LABELS.get(self.skip_reason or "", ""),
            "content_hash": self.content_hash,
            "is_dirty": bool(self.is_dirty),
            "total_lines": int(self.total_lines),
            "target_lines": int(self.target_lines),
            "checked_lines": int(self.checked_lines),
            "skipped_lines": int(self.skipped_lines),
            "candidate_count": int(self.candidate_count),
            "confirmed_count": int(self.confirmed_count),
            "rejected_count": int(self.rejected_count),
            "status": self.status,
            "error": self.error,
        }
        if include_line_states:
            payload["line_states"] = {
                str(line): state.to_dict()
                for line, state in sorted(self.line_states.items())
                if state.state != "pending"
            }
        return payload


@dataclass(frozen=True)
class ScanStats:
    total_files: int = 0
    supported_files: int = 0
    skipped_files: int = 0
    total_lines: int = 0
    target_lines: int = 0
    checked_lines: int = 0
    skipped_lines: int = 0
    candidates: int = 0
    confirmed: int = 0
    rejected: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "total_files": self.total_files,
            "supported_files": self.supported_files,
            "skipped_files": self.skipped_files,
            "total_lines": self.total_lines,
            "target_lines": self.target_lines,
            "checked_lines": self.checked_lines,
            "skipped_lines": self.skipped_lines,
            "candidates": self.candidates,
            "confirmed": self.confirmed,
            "rejected": self.rejected,
        }


def compute_stats(files: Iterable[FileProgress]) -> ScanStats:
    items = list(files)
    return ScanStats(
        total_files=len(items),
        supported_files=sum(1 for item in items if item.supported and item.skip_reason is None),
        skipped_files=sum(1 for item in items if item.skip_reason is not None or not item.supported),
        total_lines=sum(item.total_lines for item in items if item.supported),
        target_lines=sum(item.target_lines for item in items if item.supported),
        checked_lines=sum(item.checked_lines for item in items if item.supported),
        skipped_lines=sum(item.skipped_lines for item in items if item.supported),
        candidates=sum(item.candidate_count for item in items),
        confirmed=sum(item.confirmed_count for item in items),
        rejected=sum(item.rejected_count for item in items),
    )


__all__ = [
    "EVENT_NAMES",
    "IDE_SOURCES",
    "LINE_STATES",
    "SCAN_MODES",
    "SCAN_SOURCES",
    "SCAN_STATUSES",
    "SKIP_REASON_LABELS",
    "TARGET_SCOPES",
    "TERMINAL_STATUSES",
    "FileProgress",
    "LineState",
    "ScanCancelled",
    "ScanError",
    "ScanLimits",
    "ScanSnapshot",
    "ScanStats",
    "SnapshotFile",
    "SourceFetchError",
    "compute_stats",
    "iso_after",
    "normalize_text",
    "parse_line_range",
    "ranges_from_lines",
    "sha256_text",
    "split_source_lines",
    "utc_now",
    "utc_now_iso",
]
