"""本地/IDE/GitHub 共用的文件分类、文本解码与快照构建辅助。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from ...index.xml import looks_like_mybatis_xml
from ..models import (
    SKIP_REASON_LABELS,
    ScanError,
    ScanLimits,
    SnapshotFile,
    normalize_text,
    parse_line_range,
    sha256_text,
    split_source_lines,
)

SUPPORTED_EXTENSIONS: tuple[str, ...] = (".java", ".xml")


@dataclass(frozen=True)
class PreparedFile:
    file: SnapshotFile
    consumed_lines: int = 0


def language_for_path(path: str, text: str | None = None) -> tuple[str, bool, str | None]:
    """返回 (language, supported, skip_reason)。仅 Java 与 MyBatis Mapper XML 受支持。"""
    lowered = path.lower()
    if lowered.endswith(".java"):
        return "java", True, None
    if lowered.endswith(".xml"):
        if text is not None and looks_like_mybatis_xml(text):
            return "mybatis_xml", True, None
        return "xml_unsupported", False, "unsupported"
    return "unsupported", False, "unsupported"


def skipped_file(
    file_path: str,
    reason: str,
    *,
    language: str = "unsupported",
    size_bytes: int = 0,
    is_dirty: bool = False,
    content_hash: str = "",
    error: str | None = None,
) -> SnapshotFile:
    return SnapshotFile(
        file_path=file_path,
        lines=(),
        content_hash=content_hash,
        is_dirty=is_dirty,
        language=language,
        supported=False,
        skip_reason=reason,
        target_lines=frozenset(),
        size_bytes=size_bytes,
        error=error or SKIP_REASON_LABELS.get(reason),
    )


def build_snapshot_file_from_text(
    file_path: str,
    text: str,
    *,
    is_dirty: bool = False,
    selection: tuple[int, int] | None = None,
    target_mode: str = "whole_file",
    limits: ScanLimits,
    size_bytes: int | None = None,
) -> PreparedFile:
    """从已读取文本构建单个文件快照；拒绝二进制/NUL、超限与不支持类型。"""
    raw_bytes = text.encode("utf-8", errors="surrogatepass") if size_bytes is None else None
    actual_size = int(size_bytes if size_bytes is not None else len(raw_bytes or b""))
    normalized = normalize_text(text)
    if "\x00" in normalized:
        return PreparedFile(
            skipped_file(
                file_path,
                "binary",
                size_bytes=actual_size,
                is_dirty=is_dirty,
            )
        )
    if actual_size > limits.max_file_bytes:
        return PreparedFile(
            skipped_file(
                file_path,
                "too_large",
                is_dirty=is_dirty,
                size_bytes=actual_size,
            )
        )
    language, supported, reason = language_for_path(file_path, normalized)
    if not supported:
        return PreparedFile(
            skipped_file(
                file_path,
                reason or "unsupported",
                language=language,
                size_bytes=actual_size,
                is_dirty=is_dirty,
            )
        )
    lines = split_source_lines(normalized)
    line_count = len(lines)
    if line_count > limits.max_total_lines:
        return PreparedFile(
            skipped_file(
                file_path,
                "too_many_lines",
                language=language,
                size_bytes=actual_size,
                is_dirty=is_dirty,
            )
        )
    try:
        if selection is not None:
            start, end = parse_line_range(selection[0], selection[1], max_line=max(1, line_count))
            if line_count == 0 or end > line_count:
                raise ValueError("line range exceeds file length")
            target_lines = frozenset(range(start, end + 1))
        elif target_mode == "whole_file" or target_mode in ("folder", "repository", "changed_lines"):
            target_lines = frozenset(range(1, line_count + 1))
        else:
            raise ValueError(f"unsupported target mode: {target_mode}")
    except ValueError as exc:
        raise ScanError("INVALID_LINE_RANGE", "选区行号超出当前文件范围") from exc
    content_hash = sha256_text(normalized)
    return PreparedFile(
        SnapshotFile(
            file_path=file_path,
            lines=lines,
            content_hash=content_hash,
            is_dirty=bool(is_dirty),
            language=language,
            supported=True,
            skip_reason=None,
            target_lines=target_lines,
            size_bytes=actual_size,
        ),
        consumed_lines=line_count,
    )


def classify_relative_path(rel_path: str) -> tuple[str, str | None]:
    """按 ingest 守卫判断生成/敏感路径；返回 (相对路径, 跳过原因)。"""
    from ...ingest.guards import canonical_repo_path, skip_reason_for_path

    try:
        canonical = canonical_repo_path(rel_path)
    except (ValueError, TypeError) as exc:
        raise ScanError("INVALID_PATH", "文件路径非法") from exc
    return canonical, skip_reason_for_path(canonical)


def read_text_file_limited(path: Path, max_bytes: int) -> tuple[bytes, bool]:
    """有界读取文件字节；返回 (bytes, too_large)。"""
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        return data[: max_bytes + 1], True
    return data, False


def decode_utf8(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def make_empty_summary(files: Sequence[SnapshotFile]) -> dict[str, int]:
    supported = sum(1 for item in files if item.supported)
    return {
        "total_files": len(files),
        "supported_files": supported,
        "skipped_files": len(files) - supported,
    }


__all__ = [
    "SUPPORTED_EXTENSIONS",
    "PreparedFile",
    "build_snapshot_file_from_text",
    "classify_relative_path",
    "decode_utf8",
    "language_for_path",
    "make_empty_summary",
    "read_text_file_limited",
    "skipped_file",
]
