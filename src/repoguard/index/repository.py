"""仓库 AST 索引与按文件 hash 的增量缓存（T2-1）。

默认缓存目录为 ``<repo>/.repoguard/index/``，缓存文件为 ``index.json``。
重复建立索引时只重新解析 hash 发生变化的文件；删除的文件会从缓存中移除。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Iterator

from ..ingest.guards import GENERATED_DIR_SEGMENTS, canonical_repo_path, skip_reason_for_path
from .config import is_application_config_name, parse_config_text
from .java_ast import JavaAst, parse_java
from .models import (
    FILE_KIND_CONFIG,
    FILE_KIND_JAVA,
    FILE_KIND_MYBATIS_XML,
    INDEX_SCHEMA_VERSION,
    IndexBuildStats,
    IndexedFile,
    SqlAnnotation,
)
from .xml import extract_sql_placeholders, looks_like_mybatis_xml, parse_mybatis_xml

CACHE_DIR_NAME = ".repoguard"
CACHE_SUBDIR = "index"
CACHE_FILENAME = "index.json"
MAX_INDEX_FILE_BYTES = 4_000_000
_SQL_ANNOTATIONS = frozenset({"Select", "Insert", "Update", "Delete"})
_SKIP_DIR_NAMES = frozenset(
    {segment.lower() for segment in GENERATED_DIR_SEGMENTS}
    | {".git", ".hg", ".svn", ".repoguard", ".idea"}
)


class IndexBuildError(RuntimeError):
    """索引构建失败（仓库不存在、缓存不可写等）。"""


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalized_text_sha256(data: bytes) -> str:
    """按 LF 规范化文本计算缓存键，使 CRLF/LF 文件与扫描快照哈希一致，便于跨工具复用缓存。"""
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _discover_files(root: Path) -> list[tuple[str, Path]]:
    discovered: list[tuple[str, Path]] = []
    root_resolved = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name.lower() not in _SKIP_DIR_NAMES
            and not (Path(dirpath) / name).is_symlink()
        )
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            if full.is_symlink():
                continue
            try:
                rel = full.relative_to(root).as_posix()
                canonical = canonical_repo_path(rel)
            except ValueError:
                continue
            if skip_reason_for_path(canonical) is not None:
                continue
            suffix = full.suffix.lower()
            is_candidate = (
                suffix == ".java"
                or suffix == ".xml"
                or is_application_config_name(filename)
            )
            if not is_candidate:
                continue
            try:
                if not full.resolve().is_relative_to(root_resolved):
                    continue
            except OSError:
                continue
            discovered.append((canonical, full))
    discovered.sort(key=lambda item: item[0])
    return discovered


def _extract_sql_annotations(
    ast: JavaAst, lines: tuple[str, ...]
) -> tuple[SqlAnnotation, ...]:
    records: list[SqlAnnotation] = []
    annotations: list[tuple[str, str, Any]] = []
    for type_info in ast.types:
        for ann in type_info.annotations:
            annotations.append((type_info.name, "", ann))
    for method in ast.methods:
        for ann in method.annotations:
            annotations.append((method.owner, method.name, ann))
    for field in ast.fields:
        for ann in field.annotations:
            annotations.append((field.owner, "", ann))
    for owner_type, owner_method, ann in annotations:
        if ann.simple_name not in _SQL_ANNOTATIONS:
            continue
        placeholders = extract_sql_placeholders(
            lines, ann.line_start, ann.line_end, strip_line_comments=True
        )
        records.append(
            SqlAnnotation(
                annotation=ann.simple_name,
                owner_type=owner_type,
                owner_method=owner_method,
                sql=ann.arguments,
                line_start=ann.line_start,
                line_end=ann.line_end,
                placeholders=placeholders,
            )
        )
    records.sort(key=lambda item: (item.line_start, item.line_end, item.owner_type, item.owner_method))
    return tuple(records)


def _index_java(path: str, text: str, digest: str, size: int) -> IndexedFile:
    normalized = _normalize_text(text)
    lines = tuple(normalized.split("\n"))
    ast = parse_java(normalized, path=path)
    sql_annotations = _extract_sql_annotations(ast, lines)
    errors = tuple(
        f"{item.node_type}@{item.line_start}: {item.message}" for item in ast.errors
    )
    return IndexedFile(
        path=path,
        kind=FILE_KIND_JAVA,
        sha256=digest,
        size=size,
        line_count=max(1, len(lines)),
        java=ast,
        sql_annotations=sql_annotations,
        errors=errors,
    )


def _index_mybatis_xml(path: str, text: str, digest: str, size: int) -> IndexedFile:
    normalized = _normalize_text(text)
    lines = normalized.split("\n")
    mybatis = parse_mybatis_xml(normalized, path=path)
    errors = tuple(f"{path}: {item}" for item in mybatis.errors)
    return IndexedFile(
        path=path,
        kind=FILE_KIND_MYBATIS_XML,
        sha256=digest,
        size=size,
        line_count=max(1, len(lines)),
        mybatis=mybatis,
        errors=errors,
    )


def _index_config(path: str, text: str, digest: str, size: int) -> IndexedFile:
    normalized = _normalize_text(text)
    lines = normalized.split("\n")
    suffix = path.rsplit(".", 1)[-1].lower()
    entries, errors = parse_config_text(normalized, suffix)
    return IndexedFile(
        path=path,
        kind=FILE_KIND_CONFIG,
        sha256=digest,
        size=size,
        line_count=max(1, len(lines)),
        config_entries=entries,
        errors=tuple(f"{path}: {item}" for item in errors),
    )


def _load_cache(cache_file: Path) -> dict[str, IndexedFile]:
    try:
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    if payload.get("schema_version") != INDEX_SCHEMA_VERSION:
        return {}
    raw_files = payload.get("files")
    if not isinstance(raw_files, dict):
        return {}
    entries: dict[str, IndexedFile] = {}
    for raw_path, raw_entry in raw_files.items():
        if not isinstance(raw_path, str) or not isinstance(raw_entry, dict):
            continue
        try:
            canonical = canonical_repo_path(raw_path)
            entry = IndexedFile.from_dict(raw_entry)
        except (ValueError, TypeError, KeyError):
            continue
        if entry.path != canonical or entry.kind not in {
            FILE_KIND_JAVA,
            FILE_KIND_MYBATIS_XML,
            FILE_KIND_CONFIG,
        }:
            continue
        entries[canonical] = entry
    return entries


def _write_cache(cache_file: Path, files: dict[str, IndexedFile]) -> None:
    payload = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "files": {path: files[path].to_dict() for path in sorted(files)},
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = cache_file.with_name(f"{cache_file.name}.{os.getpid()}.tmp")
    try:
        temp_file.write_text(text + "\n", encoding="utf-8", newline="\n")
        os.replace(temp_file, cache_file)
    finally:
        if temp_file.exists():
            try:
                temp_file.unlink()
            except OSError:
                pass


class RepositoryIndex:
    """内存中的仓库索引视图，支持安全读取源码片段。"""

    def __init__(
        self,
        root: Path,
        files: dict[str, IndexedFile],
        stats: IndexBuildStats,
        cache_dir: Path | None = None,
    ) -> None:
        self.root = root.resolve()
        self.files: dict[str, IndexedFile] = dict(sorted(files.items()))
        self.stats = stats
        self.cache_dir = cache_dir

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(self.files)

    @property
    def java_files(self) -> tuple[IndexedFile, ...]:
        return tuple(item for item in self.files.values() if item.kind == FILE_KIND_JAVA)

    @property
    def xml_files(self) -> tuple[IndexedFile, ...]:
        return tuple(item for item in self.files.values() if item.kind == FILE_KIND_MYBATIS_XML)

    @property
    def mapper_xml_files(self) -> tuple[IndexedFile, ...]:
        return self.xml_files

    @property
    def config_files(self) -> tuple[IndexedFile, ...]:
        return tuple(item for item in self.files.values() if item.kind == FILE_KIND_CONFIG)

    def file(self, path: str) -> IndexedFile | None:
        try:
            canonical = canonical_repo_path(path)
        except ValueError:
            return None
        return self.files.get(canonical)

    def _safe_path(self, path: str) -> tuple[str, Path]:
        canonical = canonical_repo_path(path)
        candidate = (self.root / Path(*canonical.split("/"))).resolve()
        if not candidate.is_relative_to(self.root):
            raise ValueError(f"path escapes repository root: {path!r}")
        return canonical, candidate

    def read_text(self, path: str) -> str:
        _, candidate = self._safe_path(path)
        return _normalize_text(candidate.read_text(encoding="utf-8", errors="replace"))

    def lines(self, path: str) -> tuple[str, ...]:
        return tuple(self.read_text(path).split("\n"))

    def slice_lines(self, path: str, line_start: int, line_end: int) -> str:
        lines = self.lines(path)
        if line_start < 1:
            line_start = 1
        if line_end > len(lines):
            line_end = len(lines)
        if line_start > line_end:
            return ""
        return "\n".join(lines[line_start - 1 : line_end])

    def iter_types(self) -> Iterator[tuple[IndexedFile, Any]]:
        for entry in self.java_files:
            if entry.java is None:
                continue
            for type_info in entry.java.types:
                yield entry, type_info

    def find_types(self, name: str) -> tuple[tuple[IndexedFile, Any], ...]:
        return tuple(
            (entry, type_info)
            for entry in self.java_files
            if entry.java is not None
            for type_info in entry.java.types
            if type_info.name == name
        )

    def summary(self) -> dict[str, Any]:
        errors_by_file = {
            path: list(entry.errors)
            for path, entry in self.files.items()
            if entry.errors
        }
        return {
            "schema_version": INDEX_SCHEMA_VERSION,
            "root": str(self.root),
            "stats": self.stats.to_dict(),
            "counts": {
                "files": len(self.files),
                FILE_KIND_JAVA: len(self.java_files),
                FILE_KIND_MYBATIS_XML: len(self.xml_files),
                FILE_KIND_CONFIG: len(self.config_files),
            },
            "paths": list(self.paths),
            "errors": errors_by_file,
        }

    def to_dict(self, *, include_files: bool = True) -> dict[str, Any]:
        payload = self.summary()
        if include_files:
            payload["files"] = {path: self.files[path].to_dict() for path in sorted(self.files)}
        return payload


def build_index(
    repo_root: str | Path,
    *,
    cache_dir: str | Path | None = None,
    force_rebuild: bool = False,
) -> RepositoryIndex:
    """建立/增量更新仓库索引，并把缓存写入 ``.repoguard/index/index.json``。"""
    started = time.perf_counter()
    root = Path(repo_root).expanduser()
    if not root.is_dir():
        raise IndexBuildError(f"repository root is not a directory: {root}")
    root = root.resolve()
    cache_root = Path(cache_dir).expanduser() if cache_dir is not None else (
        root / CACHE_DIR_NAME / CACHE_SUBDIR
    )
    cache_file = cache_root / CACHE_FILENAME

    previous = {} if force_rebuild else _load_cache(cache_file)
    files: dict[str, IndexedFile] = {}
    reused_paths: list[str] = []
    rebuilt_paths: list[str] = []

    for path, full_path in _discover_files(root):
        try:
            data = full_path.read_bytes()
        except OSError:
            continue
        if len(data) > MAX_INDEX_FILE_BYTES:
            continue
        digest = _normalized_text_sha256(data)
        cached = previous.get(path)
        suffix = full_path.suffix.lower()

        if suffix == ".java":
            if cached is not None and cached.kind == FILE_KIND_JAVA and cached.sha256 == digest:
                files[path] = cached
                reused_paths.append(path)
                continue
            text = data.decode("utf-8", errors="replace")
            entry = _index_java(path, text, digest, len(data))
            files[path] = entry
            rebuilt_paths.append(path)
            continue

        if is_application_config_name(full_path.name):
            if cached is not None and cached.kind == FILE_KIND_CONFIG and cached.sha256 == digest:
                files[path] = cached
                reused_paths.append(path)
                continue
            text = data.decode("utf-8", errors="replace")
            entry = _index_config(path, text, digest, len(data))
            files[path] = entry
            rebuilt_paths.append(path)
            continue

        # XML：只有 MyBatis Mapper 文件进入索引。
        if cached is not None and cached.kind == FILE_KIND_MYBATIS_XML and cached.sha256 == digest:
            files[path] = cached
            reused_paths.append(path)
            continue
        text = data.decode("utf-8", errors="replace")
        if not looks_like_mybatis_xml(text):
            continue
        entry = _index_mybatis_xml(path, text, digest, len(data))
        files[path] = entry
        rebuilt_paths.append(path)

    removed_paths = sorted(set(previous) - set(files))
    failed_files = sum(1 for entry in files.values() if entry.has_errors)
    try:
        _write_cache(cache_file, files)
    except OSError as exc:
        raise IndexBuildError(f"failed to write index cache {cache_file}: {exc}") from exc

    elapsed_ms = (time.perf_counter() - started) * 1000.0
    stats = IndexBuildStats(
        total_files=len(files),
        reused_files=len(reused_paths),
        rebuilt_files=len(rebuilt_paths),
        removed_files=len(removed_paths),
        failed_files=failed_files,
        elapsed_ms=elapsed_ms,
        reused_paths=tuple(sorted(reused_paths)),
        rebuilt_paths=tuple(sorted(rebuilt_paths)),
        removed_paths=tuple(removed_paths),
        cache_file=str(cache_file),
    )
    return RepositoryIndex(root, files, stats, cache_dir=cache_root)
