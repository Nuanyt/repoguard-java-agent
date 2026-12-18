"""按 token 预算打包上下文并保留引用坐标与截断信息（T2-3）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

try:  # tiktoken 已锁定依赖；加载失败时退回确定性的字符估算。
    import tiktoken

    _ENCODER: Any | None = tiktoken.get_encoding("cl100k_base")
    _ENCODER_ERROR: str | None = None
except Exception as exc:  # pragma: no cover - 仅在依赖/编码不可用时触发
    _ENCODER = None
    _ENCODER_ERROR = f"{type(exc).__name__}: {exc}"

DEFAULT_TOKEN_BUDGET = 6000


class TokenCounter:
    """token 计数；默认使用 tiktoken cl100k_base，支持注入自定义计数器用于测试。"""

    def __init__(self, tokenizer: Callable[[str], int] | None = None) -> None:
        self._tokenizer = tokenizer

    @property
    def name(self) -> str:
        if self._tokenizer is not None:
            return "custom"
        return "tiktoken:cl100k_base" if _ENCODER is not None else "chars_div_4_fallback"

    def count(self, text: str) -> int:
        if not text:
            return 0
        if self._tokenizer is not None:
            value = int(self._tokenizer(text))
            return max(0, value)
        if _ENCODER is not None:
            try:
                return len(_ENCODER.encode(text, disallowed_special=()))
            except Exception:
                pass
        return max(1, (len(text) + 3) // 4)


@dataclass(frozen=True)
class ContextBlock:
    """待打包的上下文块；``ref`` 为 ``path:line_start-line_end``。"""

    kind: str
    path: str
    line_start: int
    line_end: int
    text: str
    reason: str = ""
    source: str = "structured"  # diff / structured / bm25 / config
    priority: int = 10
    truncated: bool = False
    score: float | None = None

    def __post_init__(self) -> None:
        if self.line_start < 1:
            raise ValueError("line_start must be >= 1")
        if self.line_end < self.line_start:
            raise ValueError("line_end must be >= line_start")

    @property
    def ref(self) -> str:
        return f"{self.path}:{self.line_start}-{self.line_end}"

    @property
    def line_count(self) -> int:
        return self.line_end - self.line_start + 1

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": self.kind,
            "path": self.path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "ref": self.ref,
            "reason": self.reason,
            "source": self.source,
            "priority": self.priority,
            "truncated": self.truncated,
        }
        if self.score is not None:
            data["score"] = round(self.score, 6)
        if include_text:
            data["text"] = self.text
        return data


@dataclass(frozen=True)
class PackedBlock:
    kind: str
    path: str
    line_start: int
    line_end: int
    text: str
    reason: str
    source: str
    priority: int
    tokens: int
    truncated: bool
    score: float | None = None

    @property
    def ref(self) -> str:
        return f"{self.path}:{self.line_start}-{self.line_end}"

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "kind": self.kind,
            "path": self.path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "ref": self.ref,
            "reason": self.reason,
            "source": self.source,
            "priority": self.priority,
            "tokens": self.tokens,
            "truncated": self.truncated,
        }
        if self.score is not None:
            data["score"] = round(self.score, 6)
        if include_text:
            data["text"] = self.text
        return data


@dataclass(frozen=True)
class PackedContext:
    blocks: tuple[PackedBlock, ...]
    budget_tokens: int
    used_tokens: int
    truncated: bool
    omitted_count: int
    truncated_block_count: int
    token_counter: str = ""

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(block.ref for block in self.blocks)

    def has_kind(self, kind: str) -> bool:
        return any(block.kind == kind for block in self.blocks)

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        return {
            "budget_tokens": self.budget_tokens,
            "used_tokens": self.used_tokens,
            "truncated": self.truncated,
            "omitted_count": self.omitted_count,
            "truncated_block_count": self.truncated_block_count,
            "token_counter": self.token_counter,
            "refs": list(self.refs),
            "blocks": [block.to_dict(include_text=include_text) for block in self.blocks],
        }


def _render_payload(block: ContextBlock, text: str) -> str:
    return f"[{block.kind}] {block.ref}\n{text}"


class ContextPacker:
    """按优先级和 token 预算打包上下文；超限时按行截断并标记 ``truncated``。"""

    def __init__(
        self,
        *,
        budget_tokens: int = DEFAULT_TOKEN_BUDGET,
        max_blocks: int = 32,
        counter: TokenCounter | None = None,
    ) -> None:
        if isinstance(budget_tokens, bool) or not isinstance(budget_tokens, int) or budget_tokens < 1:
            raise ValueError("budget_tokens must be a positive integer")
        if isinstance(max_blocks, bool) or not isinstance(max_blocks, int) or max_blocks < 1:
            raise ValueError("max_blocks must be a positive integer")
        self.budget_tokens = budget_tokens
        self.max_blocks = max_blocks
        self.counter = counter or TokenCounter()

    def pack(self, blocks: Iterable[ContextBlock]) -> PackedContext:
        ordered: list[tuple[int, ContextBlock]] = []
        for position, block in enumerate(blocks):
            if not block.text.strip():
                continue
            ordered.append((position, block))
        ordered.sort(key=lambda item: (item[1].priority, item[0]))

        packed: list[PackedBlock] = []
        used = 0
        omitted = 0
        truncated_block_count = 0
        any_truncated = False
        budget = self.budget_tokens

        for _, block in ordered:
            if len(packed) >= self.max_blocks:
                omitted += 1
                any_truncated = True
                continue
            full_tokens = self.counter.count(_render_payload(block, block.text))
            if used + full_tokens <= budget:
                used += full_tokens
                packed.append(
                    PackedBlock(
                        kind=block.kind,
                        path=block.path,
                        line_start=block.line_start,
                        line_end=block.line_end,
                        text=block.text,
                        reason=block.reason,
                        source=block.source,
                        priority=block.priority,
                        tokens=full_tokens,
                        truncated=block.truncated,
                        score=block.score,
                    )
                )
                if block.truncated:
                    any_truncated = True
                    truncated_block_count += 1
                continue

            remaining = budget - used
            if remaining <= 0:
                omitted += 1
                any_truncated = True
                continue

            # 按行前缀截断，保证最终坐标与文本行数一致，且不超出剩余预算。
            source_lines = block.text.split("\n")
            kept_lines: list[str] = []
            best_tokens = 0
            for line in source_lines:
                candidate_text = "\n".join(kept_lines + [line])
                candidate_tokens = self.counter.count(_render_payload(block, candidate_text))
                if candidate_tokens > remaining:
                    break
                kept_lines.append(line)
                best_tokens = candidate_tokens
            if kept_lines:
                used += best_tokens
                new_end = min(block.line_end, block.line_start + len(kept_lines) - 1)
                packed.append(
                    PackedBlock(
                        kind=block.kind,
                        path=block.path,
                        line_start=block.line_start,
                        line_end=new_end,
                        text="\n".join(kept_lines),
                        reason=block.reason,
                        source=block.source,
                        priority=block.priority,
                        tokens=best_tokens,
                        truncated=True,
                        score=block.score,
                    )
                )
                any_truncated = True
                truncated_block_count += 1
            else:
                omitted += 1
                any_truncated = True

        return PackedContext(
            blocks=tuple(packed),
            budget_tokens=budget,
            used_tokens=used,
            truncated=any_truncated,
            omitted_count=omitted,
            truncated_block_count=truncated_block_count,
            token_counter=self.counter.name,
        )
