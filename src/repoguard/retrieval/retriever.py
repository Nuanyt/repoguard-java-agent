"""混合检索：结构化一跳扩展 + BM25 + metadata 过滤（T2-3）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..index import (
    RelationGraph,
    RepositoryIndex,
    build_relations,
    retrieve_related_context,
)
from ..index.models import FILE_KIND_CONFIG, FILE_KIND_JAVA, FILE_KIND_MYBATIS_XML
from ..models import RULE_CATALOG
from .bm25 import BM25Retriever, SearchHit
from .context_packer import ContextBlock, ContextPacker, PackedContext

_BLOCK_PRIORITY = {
    "anchor": 0,
    "annotation": 10,
    "call": 10,
    "config": 10,
    "field": 10,
    "method": 10,
    "xml_statement": 10,
    "type": 20,
    "xml": 20,
}
_BM25_PRIORITY = 30


@dataclass(frozen=True)
class RetrievalResult:
    blocks: tuple[ContextBlock, ...]
    query: str
    structured_count: int
    bm25_count: int
    bm25_total_matches: int
    missing: tuple[Any, ...] = ()

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(block.ref for block in self.blocks)

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        return {
            "query": self.query,
            "structured_count": self.structured_count,
            "bm25_count": self.bm25_count,
            "bm25_total_matches": self.bm25_total_matches,
            "refs": list(self.refs),
            "blocks": [block.to_dict(include_text=include_text) for block in self.blocks],
            "missing": [
                item.to_dict() if hasattr(item, "to_dict") else item for item in self.missing
            ],
        }


def _overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start <= b_end and b_start <= a_end


def _anchor_terms(
    index: RepositoryIndex,
    path: str,
    line_start: int,
    line_end: int,
    *,
    rule_id: str = "",
    symbol: str = "",
    evidence: str = "",
) -> list[str]:
    """由规则线索 + 锚点符号/注解/SQL/XML/配置片段构造查询词（不读取敏感配置原文）。"""
    parts: list[str] = []
    if rule_id:
        parts.append(rule_id)
        spec = RULE_CATALOG.get(rule_id)
        if spec is not None:
            parts.append(spec.category)
    if symbol:
        parts.append(symbol)
    if evidence:
        parts.append(evidence[:500])

    entry = index.file(path)
    if entry is None:
        return parts

    if entry.kind == FILE_KIND_JAVA and entry.java is not None and not entry.java.has_error:
        java = entry.java
        for type_info in java.types:
            if _overlaps(line_start, line_end, type_info.line_start, type_info.line_end):
                parts.extend([type_info.name, type_info.kind])
                for ann in type_info.annotations:
                    parts.append(ann.simple_name)
        for field in java.fields:
            if _overlaps(line_start, line_end, field.line_start, field.line_end):
                parts.extend([field.name, field.type_name])
                for ann in field.annotations:
                    parts.append(ann.simple_name)
        for method in java.methods:
            if method.owner and _overlaps(line_start, line_end, method.line_start, method.line_end):
                parts.extend([method.name, method.owner, method.return_type])
                for annotation in method.annotations:
                    parts.append(annotation.simple_name)
                for thrown in method.throws:
                    parts.append(thrown)
        for call in java.calls:
            if _overlaps(line_start, line_end, call.line_start, call.line_end):
                parts.extend([call.name, call.receiver])
        for loop in java.loops:
            if _overlaps(line_start, line_end, loop.line_start, loop.line_end):
                parts.extend([loop.kind, loop.header])
        for sql_ann in entry.sql_annotations:
            if _overlaps(line_start, line_end, sql_ann.line_start, sql_ann.line_end):
                parts.extend([sql_ann.annotation, sql_ann.sql])
                parts.extend(placeholder.text for placeholder in sql_ann.placeholders)
        try:
            anchor_text = index.slice_lines(path, line_start, line_end)
            if anchor_text:
                parts.append(anchor_text[:400])
        except (OSError, ValueError):
            pass
    elif entry.kind == FILE_KIND_MYBATIS_XML and entry.mybatis is not None:
        parts.append(entry.mybatis.namespace)
        for statement in entry.mybatis.statements:
            if _overlaps(line_start, line_end, statement.line_start, statement.line_end):
                parts.extend([statement.id, statement.tag, statement.sql, entry.mybatis.namespace])
                parts.extend(placeholder.text for placeholder in statement.placeholders)
        try:
            anchor_text = index.slice_lines(path, line_start, line_end)
            if anchor_text:
                parts.append(anchor_text[:400])
        except (OSError, ValueError):
            pass
    elif entry.kind == FILE_KIND_CONFIG:
        # 配置锚点只使用已脱敏的 ConfigEntry，不回读原始敏感行。
        for config_entry in entry.config_entries:
            if _overlaps(line_start, line_end, config_entry.line_start, config_entry.line_end):
                parts.extend([config_entry.key, config_entry.category, config_entry.value])
    return parts


def _snippet_priority(kind: str) -> int:
    return _BLOCK_PRIORITY.get(kind, 20)


class HybridRetriever:
    """结构化扩展 + BM25 的确定性检索器；不调用 LLM，不访问网络。"""

    def __init__(
        self,
        index: RepositoryIndex,
        graph: RelationGraph | None = None,
        *,
        bm25: BM25Retriever | None = None,
        max_chunk_lines: int = 35,
        overlap: int = 8,
    ) -> None:
        self.index = index
        self.graph = graph if graph is not None else build_relations(index)
        self.bm25 = bm25 if bm25 is not None else BM25Retriever.from_index(
            index, max_chunk_lines=max_chunk_lines, overlap=overlap
        )

    def structured_blocks(
        self,
        path: str,
        line_start: int,
        line_end: int,
        *,
        rule_id: str = "",
        symbol: str = "",
        max_snippets: int = 24,
        max_lines_per_snippet: int = 40,
        include_config: bool = True,
    ) -> tuple[list[ContextBlock], tuple[Any, ...]]:
        related = retrieve_related_context(
            self.index,
            self.graph,
            path=path,
            line_start=line_start,
            line_end=line_end,
            rule_id=rule_id,
            symbol=symbol,
            max_snippets=max_snippets,
            max_lines_per_snippet=max_lines_per_snippet,
            include_config=include_config,
        )
        blocks = [
            ContextBlock(
                kind=snippet.kind,
                path=snippet.path,
                line_start=snippet.line_start,
                line_end=snippet.line_end,
                text=snippet.text,
                reason=snippet.reason,
                source="structured",
                priority=_snippet_priority(snippet.kind),
                truncated=snippet.truncated,
            )
            for snippet in related.snippets
        ]
        return blocks, tuple(related.missing)

    def retrieve(
        self,
        path: str,
        line_start: int,
        line_end: int,
        *,
        rule_id: str = "",
        symbol: str = "",
        evidence: str = "",
        k: int = 6,
        max_snippets: int = 24,
        max_lines_per_snippet: int = 40,
        include_bm25: bool = True,
        include_config: bool = True,
        bm25_kind: str | None = None,
        bm25_path: str | None = None,
        bm25_path_prefix: str | None = None,
    ) -> RetrievalResult:
        structured, missing = self.structured_blocks(
            path,
            line_start,
            line_end,
            rule_id=rule_id,
            symbol=symbol,
            max_snippets=max_snippets,
            max_lines_per_snippet=max_lines_per_snippet,
            include_config=include_config,
        )
        query = " ".join(
            _anchor_terms(
                self.index,
                path,
                line_start,
                line_end,
                rule_id=rule_id,
                symbol=symbol,
                evidence=evidence,
            )
        )
        blocks = list(structured)
        if not include_bm25:
            return RetrievalResult(
                blocks=tuple(blocks),
                query=query,
                structured_count=len(structured),
                bm25_count=0,
                bm25_total_matches=0,
                missing=missing,
            )

        hits: Sequence[SearchHit] = []
        total_matches = 0
        if k > 0 and query.strip():
            total_matches = self.bm25.count_matches(
                query,
                kind=bm25_kind,
                path=bm25_path,
                path_prefix=bm25_path_prefix,
                include_config=include_config,
            )
            if total_matches:
                hits = self.bm25.search(
                    query,
                    k=k,
                    kind=bm25_kind,
                    path=bm25_path,
                    path_prefix=bm25_path_prefix,
                    include_config=include_config,
                )

        added_bm25 = 0
        existing = {(block.path, block.line_start, block.line_end) for block in blocks}
        for hit in hits:
            chunk = hit.chunk
            key = (chunk.path, chunk.line_start, chunk.line_end)
            if key in existing:
                continue
            # 跳过被已有结构化片段完全覆盖的 BM25 结果，减少重复 token。
            if any(
                block.path == chunk.path
                and block.line_start <= chunk.line_start
                and block.line_end >= chunk.line_end
                for block in blocks
            ):
                continue
            existing.add(key)
            blocks.append(
                ContextBlock(
                    kind=chunk.kind,
                    path=chunk.path,
                    line_start=chunk.line_start,
                    line_end=chunk.line_end,
                    text=chunk.text,
                    reason=f"BM25 hit rank={hit.rank} score={hit.score:.4f}"
                    + (f" symbol={chunk.symbol}" if chunk.symbol else ""),
                    source="bm25",
                    priority=_BM25_PRIORITY,
                    score=hit.score,
                )
            )
            added_bm25 += 1

        return RetrievalResult(
            blocks=tuple(blocks),
            query=query,
            structured_count=len(structured),
            bm25_count=added_bm25,
            bm25_total_matches=total_matches,
            missing=missing,
        )

    def pack(
        self,
        result: RetrievalResult,
        *,
        budget_tokens: int = 6000,
        max_blocks: int = 32,
        counter: Any | None = None,
    ) -> PackedContext:
        packer = ContextPacker(budget_tokens=budget_tokens, max_blocks=max_blocks, counter=counter)
        return packer.pack(result.blocks)

    def retrieve_and_pack(
        self,
        path: str,
        line_start: int,
        line_end: int,
        *,
        budget_tokens: int = 6000,
        max_blocks: int = 32,
        counter: Any | None = None,
        **retrieve_kwargs: Any,
    ) -> tuple[RetrievalResult, PackedContext]:
        result = self.retrieve(path, line_start, line_end, **retrieve_kwargs)
        packed = self.pack(
            result,
            budget_tokens=budget_tokens,
            max_blocks=max_blocks,
            counter=counter,
        )
        return result, packed
