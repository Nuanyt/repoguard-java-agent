"""将仓库索引/混合检索结果接入 Reviewer 上下文（确定性、只读、受预算约束）。

不调用 LLM、不访问网络；所有块来自已构建的 RepositoryIndex / HybridRetriever，
统一按 token 预算打包，并在扫描时间线中披露注入块数、token 与截断情况。
"""

from __future__ import annotations

import os
import time
from typing import Any, Mapping, Sequence

from ..index import RepositoryIndex
from .bm25 import BM25Retriever
from .context_packer import ContextBlock, ContextPacker
from .retriever import HybridRetriever

DEFAULT_RETRIEVAL_BUDGET_TOKENS = 1200
DEFAULT_RETRIEVAL_MAX_BLOCKS = 6
_FALSE_VALUES = {"0", "false", "off", "no", "disabled", "none"}


def retrieval_context_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """扫描是否注入索引检索上下文；默认开启，可用 REPOGUARD_SCAN_RETRIEVAL_CONTEXT=0 关闭。"""
    source = os.environ if environ is None else environ
    raw = source.get("REPOGUARD_SCAN_RETRIEVAL_CONTEXT")
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in _FALSE_VALUES


def build_hybrid_retriever(index: RepositoryIndex) -> HybridRetriever:
    return HybridRetriever(index, bm25=BM25Retriever.from_index(index))


def collect_related_context(
    retriever: Any,
    candidates: Sequence[Any],
    *,
    budget_tokens: int = DEFAULT_RETRIEVAL_BUDGET_TOKENS,
    max_blocks: int = DEFAULT_RETRIEVAL_MAX_BLOCKS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """为一组候选收集索引相关上下文并打包；失败时返回空上下文而不是中断扫描。"""
    started = time.perf_counter()
    safe_budget = max(200, min(4000, int(budget_tokens)))
    safe_blocks = max(1, min(12, int(max_blocks)))
    collected: dict[str, ContextBlock] = {}
    errors = 0
    for candidate in candidates:
        try:
            result = retriever.retrieve(
                str(candidate.file_path),
                int(candidate.line_start),
                int(candidate.line_end),
                rule_id=str(getattr(candidate, "rule_id", "") or ""),
                symbol=str(getattr(candidate, "symbol", "") or ""),
                evidence=str(getattr(candidate, "evidence", "") or ""),
                k=4,
                max_snippets=8,
                max_lines_per_snippet=30,
                include_bm25=True,
                include_config=True,
            )
        except Exception:  # noqa: BLE001 - 检索失败降级为无上下文，不阻断复核
            errors += 1
            continue
        for block in getattr(result, "blocks", ()) or ():
            ref = getattr(block, "ref", "")
            if ref and ref not in collected:
                collected[ref] = block
    packed = ContextPacker(budget_tokens=safe_budget, max_blocks=safe_blocks).pack(collected.values())
    blocks: list[dict[str, Any]] = []
    for block in packed.blocks:
        entry = block.to_dict(include_text=True)
        entry["reason"] = block.reason
        blocks.append(entry)
    stats = {
        "enabled": True,
        "candidates": len(candidates),
        "blocks_collected": len(collected),
        "blocks_injected": len(blocks),
        "tokens_budget": safe_budget,
        "tokens_used": int(packed.used_tokens),
        "truncated": bool(packed.truncated),
        "omitted_count": int(packed.omitted_count),
        "errors": errors,
        "refs": list(packed.refs),
        "latency_ms": max(0, int((time.perf_counter() - started) * 1000.0)),
    }
    return blocks, stats
