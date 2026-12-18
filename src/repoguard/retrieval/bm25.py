"""BM25 检索与索引分块（T2-3）。

只检索已索引文件；配置块由已脱敏的 ``ConfigEntry`` 生成，不回读原始敏感行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from rank_bm25 import BM25Plus

from ..index.models import FILE_KIND_CONFIG, FILE_KIND_MYBATIS_XML
from ..index.repository import RepositoryIndex

_RAW_TOKEN_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*|[\u4e00-\u9fff]+|[0-9]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_SPLIT_IDENT_RE = re.compile(r"[_$]+")

DEFAULT_CHUNK_LINES = 35
DEFAULT_CHUNK_OVERLAP = 8


@dataclass(frozen=True)
class TextChunk:
    chunk_id: str
    kind: str
    path: str
    line_start: int
    line_end: int
    text: str
    symbol: str = ""

    @property
    def ref(self) -> str:
        return f"{self.path}:{self.line_start}-{self.line_end}"

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "chunk_id": self.chunk_id,
            "kind": self.kind,
            "path": self.path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "ref": self.ref,
            "symbol": self.symbol,
        }
        if include_text:
            data["text"] = self.text
        return data


@dataclass(frozen=True)
class SearchHit:
    chunk: TextChunk
    score: float
    rank: int

    @property
    def ref(self) -> str:
        return self.chunk.ref

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        data = self.chunk.to_dict(include_text=include_text)
        data["score"] = round(self.score, 6)
        data["rank"] = self.rank
        return data


def tokenize(text: str) -> list[str]:
    """面向 Java/SQL/配置的轻量 tokenizer：保留标识符并按驼峰/下划线拆子词。"""
    tokens: list[str] = []
    for raw in _RAW_TOKEN_RE.findall(text or ""):
        if raw[0].isdigit():
            tokens.append(raw)
            continue
        lower = raw.lower()
        if lower not in {"$"}:
            tokens.append(lower)
        for piece in _SPLIT_IDENT_RE.split(raw):
            if not piece:
                continue
            for part in _CAMEL_RE.findall(piece):
                token = part.lower()
                if token and token != lower:
                    tokens.append(token)
    return tokens


def _window_ranges(start: int, end: int, max_lines: int, overlap: int) -> list[tuple[int, int]]:
    if end < start:
        return []
    if end - start + 1 <= max_lines:
        return [(start, end)]
    step = max(1, max_lines - overlap)
    ranges: list[tuple[int, int]] = []
    cursor = start
    while cursor <= end:
        window_end = min(end, cursor + max_lines - 1)
        ranges.append((cursor, window_end))
        if window_end >= end:
            break
        cursor += step
    return ranges


class _ChunkBuilder:
    def __init__(
        self,
        index: RepositoryIndex,
        max_chunk_lines: int,
        overlap: int,
    ) -> None:
        self.index = index
        self.max_chunk_lines = max_chunk_lines
        self.overlap = overlap
        self.chunks: list[TextChunk] = []
        self._seen: set[tuple[str, int, int, str]] = set()

    def add(
        self,
        kind: str,
        path: str,
        line_start: int,
        line_end: int,
        text: str,
        symbol: str = "",
    ) -> None:
        if not text.strip():
            return
        key = (path, line_start, line_end, kind)
        if key in self._seen:
            return
        self._seen.add(key)
        self.chunks.append(
            TextChunk(
                chunk_id=f"{path}:{line_start}-{line_end}:{kind}",
                kind=kind,
                path=path,
                line_start=line_start,
                line_end=line_end,
                text=text,
                symbol=symbol,
            )
        )

    def add_file_range(self, kind: str, path: str, start: int, end: int, symbol: str = "") -> None:
        if end < start:
            return
        for win_start, win_end in _window_ranges(
            start, end, self.max_chunk_lines, self.overlap
        ):
            try:
                text = self.index.slice_lines(path, win_start, win_end)
            except (OSError, ValueError):
                return
            self.add(kind, path, win_start, win_end, text, symbol)


def build_chunks(
    index: RepositoryIndex,
    *,
    max_chunk_lines: int = DEFAULT_CHUNK_LINES,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> tuple[TextChunk, ...]:
    """将索引文件切分为带坐标的确定性检索块。"""
    if max_chunk_lines < 5:
        raise ValueError("max_chunk_lines must be >= 5")
    if not 0 <= overlap < max_chunk_lines:
        raise ValueError("overlap must be in [0, max_chunk_lines)")
    builder = _ChunkBuilder(index, max_chunk_lines, overlap)

    for entry in index.files.values():
        path = entry.path
        if entry.kind == FILE_KIND_CONFIG:
            for config_entry in entry.config_entries:
                # 只使用索引中的已脱敏配置值，不读取原始配置文件行。
                builder.add(
                    "config",
                    path,
                    config_entry.line_start,
                    config_entry.line_end,
                    f"{config_entry.key} = {config_entry.value}",
                    symbol=config_entry.key,
                )
            continue

        if entry.kind == FILE_KIND_MYBATIS_XML and entry.mybatis is not None:
            namespace = entry.mybatis.namespace
            statements = sorted(entry.mybatis.statements, key=lambda item: (item.line_start, item.id))
            covered: list[tuple[int, int]] = []
            for statement in statements:
                builder.add_file_range(
                    "xml_statement",
                    path,
                    statement.line_start,
                    statement.line_end,
                    symbol=statement.qualified_id,
                )
                covered.append((statement.line_start, statement.line_end))
            cursor = 1
            total_lines = entry.line_count
            for start, end in covered + [(total_lines + 1, total_lines + 1)]:
                if start > cursor:
                    builder.add_file_range("xml", path, cursor, start - 1, symbol=namespace)
                cursor = max(cursor, end + 1)
            continue

        java = entry.java
        if java is not None and not java.has_error and java.types:
            for type_info in java.types:
                methods = sorted(
                    (item for item in java.methods if item.owner == type_info.name),
                    key=lambda item: (item.line_start, item.line_end, item.name),
                )
                ranges: list[tuple[int, int, str, str]] = []
                for method in methods:
                    ranges.append(
                        (
                            method.line_start,
                            method.line_end,
                            "method",
                            f"{method.owner}.{method.name}",
                        )
                    )
                # 类型声明/字段等未被方法覆盖的行也保留为 type 块。
                covered_ranges = sorted((start, end) for start, end, _, _ in ranges)
                cursor = type_info.line_start
                for start, end in covered_ranges:
                    if start > cursor:
                        ranges.append((cursor, start - 1, "type", type_info.name))
                    cursor = max(cursor, end + 1)
                if cursor <= type_info.line_end:
                    ranges.append((cursor, type_info.line_end, "type", type_info.name))
                for start, end, kind, symbol in sorted(ranges, key=lambda item: (item[0], item[1])):
                    builder.add_file_range(kind, path, start, end, symbol=symbol)
            continue

        # 解析失败或没有类型定义的回退：按窗口切分整个文件。
        builder.add_file_range("java" if entry.kind == "java" else entry.kind, path, 1, entry.line_count)

    builder.chunks.sort(key=lambda item: (item.path, item.line_start, item.line_end, item.kind))
    return tuple(builder.chunks)


class BM25Retriever:
    """可带 metadata 过滤的 BM25 检索器（BM25Plus，避免极小语料负分）。"""

    def __init__(self, chunks: Sequence[TextChunk]) -> None:
        self.chunks: tuple[TextChunk, ...] = tuple(chunks)
        self._tokenized: tuple[tuple[str, ...], ...] = tuple(
            tuple(tokenize(chunk.text)) for chunk in self.chunks
        )

    @classmethod
    def from_index(
        cls,
        index: RepositoryIndex,
        *,
        max_chunk_lines: int = DEFAULT_CHUNK_LINES,
        overlap: int = DEFAULT_CHUNK_OVERLAP,
    ) -> "BM25Retriever":
        return cls(build_chunks(index, max_chunk_lines=max_chunk_lines, overlap=overlap))

    def metadata_filter(
        self,
        *,
        kind: str | Iterable[str] | None = None,
        path: str | None = None,
        path_prefix: str | None = None,
        symbol: str | None = None,
        include_config: bool = True,
    ) -> list[int]:
        kinds: set[str] | None = None
        if isinstance(kind, str):
            kinds = {kind}
        elif kind is not None:
            kinds = set(kind)
        selected: list[int] = []
        for index, chunk in enumerate(self.chunks):
            if kinds is not None and chunk.kind not in kinds:
                continue
            if path is not None and chunk.path != path:
                continue
            if path_prefix is not None and not chunk.path.startswith(path_prefix):
                continue
            if symbol is not None and chunk.symbol != symbol:
                continue
            if not include_config and chunk.kind == "config":
                continue
            selected.append(index)
        return selected

    def _rank(
        self,
        query: str,
        *,
        kind: str | Iterable[str] | None = None,
        path: str | None = None,
        path_prefix: str | None = None,
        symbol: str | None = None,
        include_config: bool = True,
    ) -> list[tuple[float, int]]:
        query_tokens = tokenize(query)
        if not query_tokens or not self.chunks:
            return []
        selected = self.metadata_filter(
            kind=kind,
            path=path,
            path_prefix=path_prefix,
            symbol=symbol,
            include_config=include_config,
        )
        if not selected:
            return []
        docs = [self._tokenized[index] for index in selected]
        if not any(docs):
            return []
        bm25 = BM25Plus(docs)
        scores = bm25.get_scores(query_tokens)
        ranked = [
            (float(score), chunk_index)
            for score, chunk_index in zip(scores, selected)
            if float(score) > 0.0
        ]
        ranked.sort(
            key=lambda item: (
                -item[0],
                self.chunks[item[1]].path,
                self.chunks[item[1]].line_start,
                self.chunks[item[1]].line_end,
                self.chunks[item[1]].kind,
            )
        )
        return ranked

    def search(
        self,
        query: str,
        k: int = 5,
        *,
        kind: str | Iterable[str] | None = None,
        path: str | None = None,
        path_prefix: str | None = None,
        symbol: str | None = None,
        include_config: bool = True,
    ) -> list[SearchHit]:
        if not isinstance(k, int) or isinstance(k, bool) or k < 1:
            raise ValueError("k must be a positive integer")
        ranked = self._rank(
            query,
            kind=kind,
            path=path,
            path_prefix=path_prefix,
            symbol=symbol,
            include_config=include_config,
        )
        return [
            SearchHit(chunk=self.chunks[chunk_index], score=score, rank=rank)
            for rank, (score, chunk_index) in enumerate(ranked[:k], start=1)
        ]

    def search_with_total(
        self,
        query: str,
        k: int = 5,
        *,
        kind: str | Iterable[str] | None = None,
        path: str | None = None,
        path_prefix: str | None = None,
        symbol: str | None = None,
        include_config: bool = True,
    ) -> tuple[list[SearchHit], int]:
        """一次排序同时返回 top-k 与过滤后命中总数。"""
        if not isinstance(k, int) or isinstance(k, bool) or k < 1:
            raise ValueError("k must be a positive integer")
        ranked = self._rank(
            query,
            kind=kind,
            path=path,
            path_prefix=path_prefix,
            symbol=symbol,
            include_config=include_config,
        )
        hits = [
            SearchHit(chunk=self.chunks[chunk_index], score=score, rank=rank)
            for rank, (score, chunk_index) in enumerate(ranked[:k], start=1)
        ]
        return hits, len(ranked)

    def count_matches(
        self,
        query: str,
        *,
        kind: str | Iterable[str] | None = None,
        path: str | None = None,
        path_prefix: str | None = None,
        symbol: str | None = None,
        include_config: bool = True,
    ) -> int:
        """返回过滤后得分大于 0 的命中总数（不截断）。"""
        return len(
            self._rank(
                query,
                kind=kind,
                path=path,
                path_prefix=path_prefix,
                symbol=symbol,
                include_config=include_config,
            )
        )
