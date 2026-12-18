"""可选向量检索接口（T2-3）。

当前版本**未启用**向量检索：先保留最小 Protocol / 禁用实现，待 val 上
BM25 对照记录与 embedding 评估证明有增益后再接入，避免为简历堆砌技术名词。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from .bm25 import SearchHit


class VectorBackend(Protocol):
    """可选向量检索后端协议；实现者需返回与 BM25 相同形状的 ``SearchHit``。"""

    @property
    def enabled(self) -> bool: ...

    def search(self, query: str, k: int = 5, **filters: Any) -> Sequence[SearchHit]: ...


@dataclass(frozen=True)
class DisabledVectorRetriever:
    reason: str = (
        "vector retrieval is intentionally disabled in MVP: "
        "BM25 baseline must show a validation gain before adding an embedding backend"
    )

    @property
    def enabled(self) -> bool:
        return False

    def search(self, query: str, k: int = 5, **filters: Any) -> list[SearchHit]:
        return []


def vector_retrieval_status() -> dict[str, Any]:
    return {
        "enabled": False,
        "implemented": False,
        "interface": "repoguard.retrieval.vector.VectorBackend",
        "decision": "disabled_pending_val_evaluation",
        "reason": DisabledVectorRetriever().reason,
    }
