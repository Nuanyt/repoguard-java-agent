"""本地文件/文件夹扫描源：路径校验、发现、跳过统计与只读快照。"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from ...ingest.guards import GENERATED_DIR_SEGMENTS
from ..models import (
    ScanError,
    ScanLimits,
    SnapshotFile,
    normalize_text,
    split_source_lines,
)
from .common import (
    build_snapshot_file_from_text,
    classify_relative_path,
    decode_utf8,
    read_text_file_limited,
    skipped_file,
)

_SILENT_SKIP_DIRS = frozenset({".git", ".repoguard", ".hg", ".svn"})
_MAX_DISCOVERED_ENTRIES = 5000


@dataclass(frozen=True)
class LocalSource:
    project_root: str
    repo: str
    revision: str
    files: tuple[SnapshotFile, ...]
    primary_file: str = ""
    content_hash: str = ""
    is_dirty: bool = False
    warnings: tuple[str, ...] = ()
    is_directory: bool = False


def _validate_raw_path(raw_path: str) -> Path:
    if not isinstance(raw_path, str):
        raise ScanError("INVALID_LOCAL_PATH", "本地路径必须为字符串")
    cleaned = raw_path.strip()
    if not cleaned:
        raise ScanError("INVALID_LOCAL_PATH", "本地路径不能为空")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ScanError("INVALID_LOCAL_PATH", "本地路径包含非法控制字符")
    try:
        path = Path(cleaned).expanduser()
    except (OSError, ValueError) as exc:
        raise ScanError("INVALID_LOCAL_PATH", "本地路径格式非法") from exc
    try:
        if path.is_symlink():
            raise ScanError("SYMLINK_NOT_ALLOWED", "不允许通过符号链接作为扫描根路径")
        if not path.exists():
            raise ScanError("LOCAL_PATH_NOT_FOUND", "本地路径不存在或不可访问", status_code=404)
    except OSError as exc:
        raise ScanError("LOCAL_PATH_NOT_FOUND", "本地路径不存在或不可访问", status_code=404) from exc
    return path


def _read_local_file(
    full_path: Path,
    rel_path: str,
    *,
    limits: ScanLimits,
    selection: tuple[int, int] | None,
    target_mode: str,
    is_dirty: bool = False,
    dirty_hash: str = "",
) -> SnapshotFile:
    try:
        canonical, path_skip = classify_relative_path(rel_path)
    except ScanError:
        return skipped_file(rel_path, "invalid_path")
    if path_skip is not None:
        return skipped_file(canonical, path_skip)
    lowered = canonical.lower()
    if not (lowered.endswith(".java") or lowered.endswith(".xml")):
        return skipped_file(canonical, "unsupported", language="unsupported")
    try:
        stat = full_path.stat()
    except OSError:
        return skipped_file(canonical, "not_found")
    if stat.st_size > limits.max_file_bytes:
        return skipped_file(canonical, "too_large", size_bytes=int(stat.st_size))
    try:
        data, too_large = read_text_file_limited(full_path, limits.max_file_bytes)
    except OSError:
        return skipped_file(canonical, "read_error", size_bytes=int(stat.st_size))
    if too_large:
        return skipped_file(canonical, "too_large", size_bytes=len(data))
    text = decode_utf8(data)
    if text is None:
        return skipped_file(canonical, "binary", size_bytes=len(data))
    try:
        prepared = build_snapshot_file_from_text(
            canonical,
            text,
            is_dirty=is_dirty or bool(dirty_hash),
            selection=selection,
            target_mode=target_mode,
            limits=limits,
            size_bytes=len(data),
        )
    except ScanError:
        raise
    return prepared.file


def _load_single_file(
    path: Path,
    *,
    limits: ScanLimits,
    selection: tuple[int, int] | None,
    repo_label: str | None,
) -> LocalSource:
    parent = path.parent if str(path.parent) not in ("", ".") else Path.cwd()
    parent_name = parent.name or "local"
    file_path = path.name
    target_mode = "whole_file" if selection is not None else "whole_file"
    try:
        file = _read_local_file(
            path,
            file_path,
            limits=replace(limits, max_total_lines=max(limits.max_total_lines, 1)),
            selection=selection,
            target_mode=target_mode,
        )
    except ScanError:
        raise
    return LocalSource(
        project_root=parent_name,
        repo=(repo_label.strip() if repo_label and repo_label.strip() else parent_name),
        revision="working-tree",
        files=(file,),
        primary_file=file.file_path,
        content_hash=file.content_hash,
        is_dirty=False,
    )


def _relative_posix(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _load_directory(
    root: Path,
    *,
    limits: ScanLimits,
    repo_label: str | None,
) -> LocalSource:
    try:
        root_resolved = root.resolve(strict=True)
    except OSError as exc:
        raise ScanError("LOCAL_PATH_NOT_FOUND", "本地目录不存在或不可访问", status_code=404) from exc
    files: list[SnapshotFile] = []
    warnings: list[str] = []
    supported_count = 0
    consumed_lines = 0
    discovered = 0
    walk_errors = 0

    def onerror(_error: OSError) -> None:
        nonlocal walk_errors
        walk_errors += 1

    for current, dirnames, filenames in os.walk(root_resolved, topdown=True, followlinks=False, onerror=onerror):
        current_path = Path(current)
        dirnames.sort()
        filenames.sort()
        kept_dirs: list[str] = []
        for dirname in dirnames:
            rel_dir = _relative_posix(root_resolved, current_path / dirname)
            full_dir = current_path / dirname
            if rel_dir.startswith(".git/") or rel_dir in _SILENT_SKIP_DIRS:
                continue
            if full_dir.is_symlink():
                files.append(skipped_file(rel_dir + "/", "outside_root", language="directory"))
                continue
            if not full_dir.resolve(strict=False).is_relative_to(root_resolved):
                files.append(skipped_file(rel_dir + "/", "outside_root", language="directory"))
                continue
            if dirname.lower() in GENERATED_DIR_SEGMENTS:
                files.append(skipped_file(rel_dir + "/", "generated", language="directory"))
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in filenames:
            discovered += 1
            if discovered > _MAX_DISCOVERED_ENTRIES:
                warnings.append("discovered_entry_limit_reached")
                break
            full_path = current_path / filename
            rel_path = _relative_posix(root_resolved, full_path)
            try:
                canonical, path_skip = classify_relative_path(rel_path)
            except ScanError:
                files.append(skipped_file(rel_path, "invalid_path"))
                continue
            if full_path.is_symlink():
                files.append(skipped_file(canonical, "outside_root"))
                continue
            try:
                resolved = full_path.resolve(strict=False)
            except OSError:
                files.append(skipped_file(canonical, "read_error"))
                continue
            if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
                files.append(skipped_file(canonical, "outside_root"))
                continue
            if path_skip is not None:
                try:
                    size = int(full_path.stat().st_size)
                except OSError:
                    size = 0
                files.append(skipped_file(canonical, path_skip, size_bytes=size))
                continue
            lowered = canonical.lower()
            if not (lowered.endswith(".java") or lowered.endswith(".xml")):
                try:
                    size = int(full_path.stat().st_size)
                except OSError:
                    size = 0
                files.append(skipped_file(canonical, "unsupported", size_bytes=size))
                continue
            if supported_count >= limits.max_files:
                files.append(skipped_file(canonical, "too_many_files"))
                continue
            try:
                stat = full_path.stat()
            except OSError:
                files.append(skipped_file(canonical, "read_error"))
                continue
            if stat.st_size > limits.max_file_bytes:
                files.append(skipped_file(canonical, "too_large", size_bytes=int(stat.st_size)))
                continue
            try:
                data, too_large = read_text_file_limited(full_path, limits.max_file_bytes)
            except OSError:
                files.append(skipped_file(canonical, "read_error", size_bytes=int(stat.st_size)))
                continue
            if too_large:
                files.append(skipped_file(canonical, "too_large", size_bytes=len(data)))
                continue
            text = decode_utf8(data)
            if text is None:
                files.append(skipped_file(canonical, "binary", size_bytes=len(data)))
                continue
            line_count = len(split_source_lines(normalize_text(text)))
            if consumed_lines + line_count > limits.max_total_lines:
                files.append(skipped_file(canonical, "too_many_lines", size_bytes=len(data)))
                continue
            prepared = build_snapshot_file_from_text(
                canonical,
                text,
                target_mode="folder",
                limits=limits,
                size_bytes=len(data),
            )
            files.append(prepared.file)
            if prepared.file.supported:
                supported_count += 1
                consumed_lines += prepared.consumed_lines
        if discovered > _MAX_DISCOVERED_ENTRIES:
            break
    if walk_errors:
        warnings.append(f"unreadable_directories={walk_errors}")
    repo_name = root_resolved.name or "local"
    ordered = tuple(sorted(files, key=lambda item: item.file_path))
    primary = next((item.file_path for item in ordered if item.supported and not item.is_skipped), "")
    primary_hash = next((item.content_hash for item in ordered if item.file_path == primary), "")
    return LocalSource(
        project_root=repo_name,
        repo=(repo_label.strip() if repo_label and repo_label.strip() else repo_name),
        revision="working-tree",
        files=ordered,
        primary_file=primary,
        content_hash=primary_hash,
        is_dirty=False,
        warnings=tuple(warnings),
        is_directory=True,
    )


def load_local_source(
    raw_path: str,
    *,
    limits: ScanLimits | None = None,
    selection: tuple[int, int] | None = None,
    repo_label: str | None = None,
) -> LocalSource:
    """加载本地单文件或目录快照；仅读取受支持文件，敏感/生成文件不读取内容。"""
    resolved_limits = limits or ScanLimits()
    path = _validate_raw_path(raw_path)
    if path.is_file():
        return _load_single_file(
            path,
            limits=resolved_limits,
            selection=selection,
            repo_label=repo_label,
        )
    if path.is_dir():
        if selection is not None:
            raise ScanError("INVALID_LINE_RANGE", "文件夹扫描不支持选区行号范围")
        return _load_directory(path, limits=resolved_limits, repo_label=repo_label)
    raise ScanError("INVALID_LOCAL_PATH", "本地路径必须是普通文件或目录")


__all__ = ["LocalSource", "load_local_source"]
