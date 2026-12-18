"""T2-3 检索与上下文打包。"""

from .bm25 import BM25Retriever, DEFAULT_CHUNK_LINES, DEFAULT_CHUNK_OVERLAP, SearchHit, TextChunk, build_chunks, tokenize
from .context_packer import (
    DEFAULT_TOKEN_BUDGET,
    ContextBlock,
    ContextPacker,
    PackedBlock,
    PackedContext,
    TokenCounter,
)
from .retriever import HybridRetriever, RetrievalResult
from .vector import DisabledVectorRetriever, VectorBackend, vector_retrieval_status

__all__ = [
    "BM25Retriever",
    "DEFAULT_CHUNK_LINES",
    "DEFAULT_CHUNK_OVERLAP",
    "DEFAULT_TOKEN_BUDGET",
    "ContextBlock",
    "ContextPacker",
    "DisabledVectorRetriever",
    "HybridRetriever",
    "PackedBlock",
    "PackedContext",
    "RetrievalResult",
    "SearchHit",
    "TextChunk",
    "TokenCounter",
    "VectorBackend",
    "build_chunks",
    "tokenize",
    "vector_retrieval_status",
]
