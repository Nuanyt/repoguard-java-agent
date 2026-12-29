"""Reviewer（T3-3）：按文件分批、有界工具循环核实候选并输出 ReviewerOutput。

边界：
- 每批最多 5 个候选、最多 6 批；每批最多 2 轮工具调用、累计最多 4 次；
- 只能通过 Gateway 调用白名单只读工具（默认 ``read_file/query_ast/search_code/run_rule``）；
- 模型只能验证传入候选，不能新增候选或直接绕过 Verifier；
- 允许 ``{"findings": []}`` 弃权；工具/协议超预算时显式截断并尽力产出最终输出。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator, SchemaError

from ..models import RULE_CATALOG
from ..rules.base import Candidate
from ..tools.gateway import DEFAULT_REVIEWER_TOOLS, ToolGateway
from .llm import (
    BaseLLMBackend,
    LLMError,
    LLMResponse,
)
from .prompts import PromptTemplate, load_prompt_template, load_schema, wrap_untrusted_data

REVIEWER_PROMPT_NAME = "reviewer_v1.md"
REVIEWER_OUTPUT_SCHEMA_NAME = "reviewer-output.schema.json"
REVIEWER_ACTION_SCHEMA_NAME = "reviewer-action.schema.json"

DEFAULT_MAX_CANDIDATES_PER_BATCH = 5
DEFAULT_MAX_BATCHES = 6
DEFAULT_MAX_TOOL_ROUNDS = 2
DEFAULT_MAX_TOOL_CALLS_PER_BATCH = 4
DEFAULT_MAX_CONTEXT_CHARS = 12_000
MAX_ACTION_CALLS_PER_RESPONSE = 16
_ALLOWED_REVIEWER_TOOLS = frozenset(DEFAULT_REVIEWER_TOOLS)
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)


def _parse_json_object(text: str) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(text, str) or not text.strip():
        return None, "empty model response"
    candidate = text.strip()
    fenced = _JSON_FENCE_RE.match(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        parsed = json.loads(candidate)
    except (ValueError, TypeError) as exc:
        return None, f"invalid JSON: {type(exc).__name__}"
    if not isinstance(parsed, dict):
        return None, "model response must be a JSON object"
    return parsed, None


def _safe_message(message: Any, limit: int = 220) -> str:
    text = str(message or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


@dataclass(frozen=True)
class ToolCallRecord:
    batch_id: str
    round: int
    index: int
    tool: str
    arguments: dict[str, Any]
    allowed: bool
    executed: bool
    ok: bool
    error_code: str | None = None
    error_message: str = ""
    result: Any = field(default=None, repr=False, compare=False)

    def to_dict(self, *, include_result: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "batch_id": self.batch_id,
            "round": self.round,
            "index": self.index,
            "tool": self.tool,
            "arguments": self.arguments,
            "allowed": self.allowed,
            "executed": self.executed,
            "ok": self.ok,
            "error_code": self.error_code,
            "error_message": self.error_message,
        }
        if include_result:
            payload["result"] = self.result
        return payload


@dataclass(frozen=True)
class ReviewBatch:
    batch_id: str
    file_path: str
    candidates: tuple[Candidate, ...]
    verification_questions: tuple[str, ...] = ()
    context_budget_tokens: int = 4000

    @property
    def candidate_count(self) -> int:
        return len(self.candidates)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "file_path": self.file_path,
            "candidate_count": self.candidate_count,
            "verification_questions": list(self.verification_questions),
            "context_budget_tokens": self.context_budget_tokens,
        }


@dataclass(frozen=True)
class BatchPlan:
    batches: tuple[ReviewBatch, ...]
    total_candidates: int
    planned_candidates: int
    omitted_candidates: tuple[Candidate, ...]

    @property
    def truncated(self) -> bool:
        return bool(self.omitted_candidates)

    @property
    def omitted_count(self) -> int:
        return len(self.omitted_candidates)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batches": [batch.to_dict() for batch in self.batches],
            "total_candidates": self.total_candidates,
            "planned_candidates": self.planned_candidates,
            "omitted_count": self.omitted_count,
            "truncated": self.truncated,
        }


@dataclass(frozen=True)
class ReviewerBatchResult:
    batch_id: str
    file_path: str
    attempt: int
    status: str
    output: dict[str, Any] | None
    error: str = ""
    error_code: str = ""
    schema_failure: bool = False
    schema_errors: tuple[str, ...] = ()
    truncated: bool = False
    limit_reason: str = ""
    tool_rounds: int = 0
    tool_calls: tuple[ToolCallRecord, ...] = ()
    responses: tuple[LLMResponse, ...] = ()
    raw_text: str = ""

    @property
    def findings_count(self) -> int:
        if not isinstance(self.output, Mapping):
            return 0
        findings = self.output.get("findings")
        return len(findings) if isinstance(findings, list) else 0

    @property
    def tool_call_count(self) -> int:
        return sum(1 for record in self.tool_calls if record.executed)

    @property
    def token_in(self) -> int:
        return sum(response.token_in for response in self.responses)

    @property
    def llm_calls(self) -> int:
        """本批次实际模型调用次数（含失败/超时的调用尝试）。"""
        base = len(self.responses)
        if self.status == "failed" and self.error_code.upper().startswith("LLM_"):
            return base + 1
        return base

    @property
    def token_out(self) -> int:
        return sum(response.token_out for response in self.responses)

    @property
    def cost_cny(self) -> float:
        return round(sum(response.cost_cny for response in self.responses), 8)

    @property
    def latency_ms(self) -> int:
        return sum(response.latency_ms for response in self.responses)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "file_path": self.file_path,
            "attempt": self.attempt,
            "status": self.status,
            "findings_count": self.findings_count,
            "output": self.output,
            "error": self.error,
            "error_code": self.error_code,
            "schema_failure": self.schema_failure,
            "schema_errors": list(self.schema_errors),
            "truncated": self.truncated,
            "limit_reason": self.limit_reason,
            "tool_rounds": self.tool_rounds,
            "tool_calls": [record.to_dict() for record in self.tool_calls],
            "tool_call_count": self.tool_call_count,
            "llm": {
                "calls": self.llm_calls,
                "token_in": self.token_in,
                "token_out": self.token_out,
                "cost_cny": self.cost_cny,
                "latency_ms": self.latency_ms,
            },
        }


@dataclass(frozen=True)
class ReviewerRunResult:
    plan: BatchPlan
    batches: tuple[ReviewerBatchResult, ...]

    @property
    def tool_calls(self) -> tuple[ToolCallRecord, ...]:
        return tuple(record for batch in self.batches for record in batch.tool_calls)

    @property
    def responses(self) -> tuple[LLMResponse, ...]:
        return tuple(response for batch in self.batches for response in batch.responses)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan": self.plan.to_dict(),
            "unreviewed_candidates": len(self.plan.omitted_candidates),
            "batches": [batch.to_dict() for batch in self.batches],
            "tool_calls": [record.to_dict() for record in self.tool_calls],
        }


def build_review_batches(
    candidates: Sequence[Candidate],
    *,
    plan: Any | None = None,
    max_candidates_per_batch: int = DEFAULT_MAX_CANDIDATES_PER_BATCH,
    max_batches: int = DEFAULT_MAX_BATCHES,
) -> BatchPlan:
    """按文件把候选切成 ≤5 候选/批、≤6 批的计划；超出容量的候选被标记为未审查。"""
    if (
        isinstance(max_candidates_per_batch, bool)
        or not isinstance(max_candidates_per_batch, int)
        or not 1 <= max_candidates_per_batch <= DEFAULT_MAX_CANDIDATES_PER_BATCH
    ):
        raise ValueError("max_candidates_per_batch must be between 1 and 5")
    if isinstance(max_batches, bool) or not isinstance(max_batches, int) or not 1 <= max_batches <= DEFAULT_MAX_BATCHES:
        raise ValueError("max_batches must be between 1 and 6")

    candidate_list = list(candidates)
    covered: set[int] = set()
    batches: list[ReviewBatch] = []

    def add_chunks(
        file_path: str,
        indexes: Sequence[int],
        *,
        questions: Sequence[str] = (),
        budget: int = 4000,
    ) -> None:
        pending = [idx for idx in indexes if idx not in covered]
        for offset in range(0, len(pending), max_candidates_per_batch):
            if len(batches) >= max_batches:
                return
            chunk_indexes = pending[offset : offset + max_candidates_per_batch]
            chunk = tuple(candidate_list[idx] for idx in chunk_indexes)
            if not chunk:
                continue
            batches.append(
                ReviewBatch(
                    batch_id=f"b{len(batches) + 1}",
                    file_path=file_path or chunk[0].file_path,
                    candidates=chunk,
                    verification_questions=tuple(questions)[:4],
                    context_budget_tokens=budget,
                )
            )
            covered.update(chunk_indexes)

    if plan is not None and getattr(plan, "groups", None):
        # Planner 的 candidate_id 按输入候选顺序 c1..cN 编号。
        groups = sorted(plan.groups, key=lambda item: getattr(item, "priority", 0))
        for group in groups:
            indexes: list[int] = []
            for cid in getattr(group, "candidate_ids", ()):
                if isinstance(cid, str) and cid.startswith("c") and cid[1:].isdigit():
                    idx = int(cid[1:]) - 1
                    if 0 <= idx < len(candidate_list) and idx not in covered:
                        indexes.append(idx)
            add_chunks(
                getattr(group, "file_path", "") or (candidate_list[indexes[0]].file_path if indexes else ""),
                indexes,
                questions=getattr(group, "verification_questions", ()) or (),
                budget=int(getattr(group, "context_budget_tokens", 4000) or 4000),
            )
            if len(batches) >= max_batches:
                break

    # 没有 Planner 或 Planner 未覆盖到的候选，继续按文件（首次出现顺序）分批。
    if len(batches) < max_batches:
        remaining_by_file: dict[str, list[int]] = {}
        for idx, candidate in enumerate(candidate_list):
            if idx in covered:
                continue
            remaining_by_file.setdefault(candidate.file_path, []).append(idx)
        for file_path, indexes in remaining_by_file.items():
            add_chunks(file_path, indexes)
            if len(batches) >= max_batches:
                break

    omitted = tuple(
        candidate
        for idx, candidate in enumerate(candidate_list)
        if idx not in covered
    )
    planned = sum(len(batch.candidates) for batch in batches)
    return BatchPlan(
        batches=tuple(batches),
        total_candidates=len(candidate_list),
        planned_candidates=planned,
        omitted_candidates=omitted,
    )


def _fmt_json_schema_errors(errors: Sequence[Any], *, limit: int = 5) -> tuple[str, ...]:
    details: list[str] = []
    for error in sorted(errors, key=lambda item: [str(part) for part in item.absolute_path])[:limit]:
        path = "/".join(str(part) for part in error.absolute_path) or "$"
        details.append(_safe_message(f"{path}: {error.message}", 200))
    return tuple(details)


class Reviewer:
    """单/多批次 Reviewer，负责有界工具循环与 ReviewerOutput 产出。"""

    def __init__(
        self,
        backend: BaseLLMBackend,
        gateway: ToolGateway,
        *,
        prompt_template: PromptTemplate | None = None,
        output_schema: Mapping[str, Any] | None = None,
        action_schema: Mapping[str, Any] | None = None,
        allowed_tools: Sequence[str] | None = None,
        max_candidates_per_batch: int = DEFAULT_MAX_CANDIDATES_PER_BATCH,
        max_batches: int = DEFAULT_MAX_BATCHES,
        max_tool_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
        max_tool_calls_per_batch: int = DEFAULT_MAX_TOOL_CALLS_PER_BATCH,
        temperature: float = 0.0,
        max_tokens: int = 1500,
        max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
        retriever: Any | None = None,
        retrieval_budget_tokens: int = 1200,
    ) -> None:
        if (
            isinstance(retrieval_budget_tokens, bool)
            or not isinstance(retrieval_budget_tokens, int)
            or not 0 <= retrieval_budget_tokens <= 4000
        ):
            raise ValueError("retrieval_budget_tokens must be an integer between 0 and 4000")
        if (
            isinstance(max_candidates_per_batch, bool)
            or not isinstance(max_candidates_per_batch, int)
            or not 1 <= max_candidates_per_batch <= DEFAULT_MAX_CANDIDATES_PER_BATCH
        ):
            raise ValueError("max_candidates_per_batch must be between 1 and 5")
        if isinstance(max_batches, bool) or not isinstance(max_batches, int) or not 1 <= max_batches <= DEFAULT_MAX_BATCHES:
            raise ValueError("max_batches must be between 1 and 6")
        if (
            isinstance(max_tool_rounds, bool)
            or not isinstance(max_tool_rounds, int)
            or not 0 <= max_tool_rounds <= DEFAULT_MAX_TOOL_ROUNDS
        ):
            raise ValueError("max_tool_rounds must be between 0 and 2")
        if (
            isinstance(max_tool_calls_per_batch, bool)
            or not isinstance(max_tool_calls_per_batch, int)
            or not 0 <= max_tool_calls_per_batch <= DEFAULT_MAX_TOOL_CALLS_PER_BATCH
        ):
            raise ValueError("max_tool_calls_per_batch must be between 0 and 4")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or temperature != temperature:
            raise ValueError("temperature must be numeric")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        if isinstance(max_context_chars, bool) or not isinstance(max_context_chars, int) or max_context_chars < 200:
            raise ValueError("max_context_chars must be an integer >= 200")

        if allowed_tools is None:
            allowed = tuple(DEFAULT_REVIEWER_TOOLS)
        else:
            allowed = tuple(dict.fromkeys(str(name) for name in allowed_tools))
            invalid = [name for name in allowed if name not in _ALLOWED_REVIEWER_TOOLS]
            if invalid:
                raise ValueError(f"reviewer tools are not in the read-only allowlist: {invalid}")
        if not allowed:
            raise ValueError("allowed_tools must contain at least one reviewer tool")

        output_schema_dict = dict(output_schema) if output_schema is not None else load_schema(REVIEWER_OUTPUT_SCHEMA_NAME)
        action_schema_dict = dict(action_schema) if action_schema is not None else load_schema(REVIEWER_ACTION_SCHEMA_NAME)
        try:
            Draft202012Validator.check_schema(output_schema_dict)
            Draft202012Validator.check_schema(action_schema_dict)
        except SchemaError as exc:
            raise ValueError(f"invalid reviewer schema: {exc.message}") from exc

        self.backend = backend
        self.gateway = gateway
        self.prompt_template = prompt_template or load_prompt_template(REVIEWER_PROMPT_NAME)
        self.output_schema = output_schema_dict
        self.action_schema = action_schema_dict
        self._output_validator = Draft202012Validator(output_schema_dict)
        self._action_validator = Draft202012Validator(action_schema_dict)
        self.allowed_tools = allowed
        self.max_candidates_per_batch = max_candidates_per_batch
        self.max_batches = max_batches
        self.max_tool_rounds = max_tool_rounds
        self.max_tool_calls_per_batch = max_tool_calls_per_batch
        self.temperature = float(temperature)
        self.max_tokens = max_tokens
        self.max_context_chars = max_context_chars
        self.retriever = retriever
        self.retrieval_budget_tokens = int(retrieval_budget_tokens)
        self.retrieval_stats: dict[str, Any] = {
            "enabled": retriever is not None and self.retrieval_budget_tokens > 0,
            "batches": 0,
            "blocks_injected": 0,
            "tokens_used": 0,
            "truncated_batches": 0,
            "refs": [],
        }

    def _related_context_for_batch(
        self,
        candidates: Sequence[Candidate],
        *,
        context_budget_tokens: int,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if self.retriever is None or self.retrieval_budget_tokens <= 0:
            return [], {"enabled": False, "blocks_injected": 0, "tokens_used": 0, "truncated": False}
        from ..retrieval.scan_context import collect_related_context

        budget = min(self.retrieval_budget_tokens, max(300, int(context_budget_tokens) // 2))
        blocks, stats = collect_related_context(
            self.retriever,
            candidates,
            budget_tokens=budget,
            max_blocks=6,
        )
        self.retrieval_stats["batches"] = int(self.retrieval_stats.get("batches", 0)) + 1
        self.retrieval_stats["blocks_injected"] = int(self.retrieval_stats.get("blocks_injected", 0)) + int(
            stats.get("blocks_injected", 0)
        )
        self.retrieval_stats["tokens_used"] = int(self.retrieval_stats.get("tokens_used", 0)) + int(
            stats.get("tokens_used", 0)
        )
        if stats.get("truncated"):
            self.retrieval_stats["truncated_batches"] = int(self.retrieval_stats.get("truncated_batches", 0)) + 1
        refs = self.retrieval_stats.get("refs")
        if isinstance(refs, list):
            for ref in stats.get("refs", []):
                if ref not in refs and len(refs) < 40:
                    refs.append(ref)
        return blocks, stats

    @property
    def prompt_hash(self) -> str:
        return self.prompt_template.hash

    @property
    def capacity(self) -> int:
        return self.max_batches * self.max_candidates_per_batch

    def plan_batches(self, candidates: Sequence[Candidate], *, plan: Any | None = None) -> BatchPlan:
        return build_review_batches(
            candidates,
            plan=plan,
            max_candidates_per_batch=self.max_candidates_per_batch,
            max_batches=self.max_batches,
        )

    def _candidate_payload(
        self,
        candidate_id: str,
        candidate: Candidate,
    ) -> dict[str, Any]:
        spec = RULE_CATALOG.get(candidate.rule_id)
        return {
            "candidate_id": candidate_id,
            "rule_id": candidate.rule_id,
            "category": spec.category if spec is not None else "unknown",
            "severity": spec.severity if spec is not None else "LOW",
            "file_path": candidate.file_path,
            "line_start": int(candidate.line_start),
            "line_end": int(candidate.line_end),
            "title": candidate.title,
            "evidence": candidate.evidence,
            "suggestion": candidate.suggestion,
            "symbol": candidate.symbol,
            "confidence": round(float(candidate.confidence), 4),
        }

    def _context_windows(
        self,
        candidates: Sequence[Candidate],
        file_lines: Mapping[str, Sequence[str]] | None,
        *,
        budget_tokens: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        if not file_lines:
            return [], False
        max_chars = max(200, min(self.max_context_chars, max(512, budget_tokens) * 4))
        windows_by_path: dict[str, list[dict[str, Any]]] = {}
        truncated = False
        used_chars = 0
        for candidate in candidates:
            path = candidate.file_path
            if path in windows_by_path:
                continue
            lines = file_lines.get(path)
            if lines is None:
                continue
            lines_tuple = tuple(lines)
            wanted: set[int] = set()
            for item in candidates:
                if item.file_path != path:
                    continue
                start = max(1, int(item.line_start) - 20)
                end = min(len(lines_tuple), int(item.line_end) + 20)
                wanted.update(range(start, end + 1))
            rendered: list[dict[str, Any]] = []
            for line_no in sorted(wanted):
                text = lines_tuple[line_no - 1] if 1 <= line_no <= len(lines_tuple) else ""
                clipped = text[:500]
                if used_chars + len(clipped) + 1 > max_chars:
                    truncated = True
                    break
                used_chars += len(clipped) + 1
                rendered.append({"line": line_no, "text": clipped})
            if rendered:
                windows_by_path[path] = rendered
            if truncated:
                break
        windows = [
            {"file_path": path, "lines": rendered}
            for path, rendered in windows_by_path.items()
        ]
        return windows, truncated

    def _build_messages(
        self,
        batch: ReviewBatch,
        *,
        attempt: int,
        feedback: str,
        file_lines: Mapping[str, Sequence[str]] | None,
        related_context: Sequence[Mapping[str, Any]] | None = None,
        retrieval_meta: Mapping[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        candidates = [
            self._candidate_payload(f"c{index}", candidate)
            for index, candidate in enumerate(batch.candidates, start=1)
        ]
        windows, context_truncated = self._context_windows(
            batch.candidates,
            file_lines,
            budget_tokens=batch.context_budget_tokens,
        )
        payload: dict[str, Any] = {
            "batch_id": batch.batch_id,
            "attempt": attempt,
            "retry_feedback": feedback or "",
            "file_path": batch.file_path,
            "allowed_tools": list(self.allowed_tools),
            "limits": {
                "max_candidates": self.max_candidates_per_batch,
                "max_tool_rounds": self.max_tool_rounds,
                "max_tool_calls_per_batch": self.max_tool_calls_per_batch,
                "max_findings": 5,
                "context_budget_tokens": batch.context_budget_tokens,
            },
            "verification_questions": list(batch.verification_questions),
            "candidates": candidates,
            "context_windows": windows,
            "context_truncated": context_truncated,
            "related_context": list(related_context or []),
            "retrieval_meta": dict(retrieval_meta or {"enabled": False}),
        }
        if file_lines and batch.file_path in file_lines:
            payload["file_total_lines"] = len(tuple(file_lines[batch.file_path]))
        user_content = wrap_untrusted_data(payload)
        return [
            {"role": "system", "content": self.prompt_template.text},
            {"role": "user", "content": user_content},
        ]

    def _failed_result(
        self,
        batch: ReviewBatch,
        *,
        attempt: int,
        error: str,
        error_code: str,
        schema_failure: bool = False,
        schema_errors: Sequence[str] = (),
        truncated: bool = False,
        limit_reason: str = "",
        tool_rounds: int = 0,
        tool_calls: Sequence[ToolCallRecord] = (),
        responses: Sequence[LLMResponse] = (),
        raw_text: str = "",
    ) -> ReviewerBatchResult:
        return ReviewerBatchResult(
            batch_id=batch.batch_id,
            file_path=batch.file_path,
            attempt=attempt,
            status="failed",
            output=None,
            error=_safe_message(error),
            error_code=error_code,
            schema_failure=schema_failure,
            schema_errors=tuple(schema_errors),
            truncated=truncated,
            limit_reason=limit_reason,
            tool_rounds=tool_rounds,
            tool_calls=tuple(tool_calls),
            responses=tuple(responses),
            raw_text=raw_text,
        )

    def review_batch(
        self,
        candidates: Sequence[Candidate],
        *,
        batch_id: str = "b1",
        attempt: int = 1,
        feedback: str = "",
        verification_questions: Sequence[str] = (),
        context_budget_tokens: int = 4000,
        file_lines: Mapping[str, Sequence[str]] | None = None,
        file_path: str | None = None,
    ) -> ReviewerBatchResult:
        """带工具循环地审查单个批次；协议/LLM 错误返回 failed，不向外抛异常。"""
        candidate_tuple = tuple(candidates)
        if not candidate_tuple:
            raise ValueError("review_batch requires at least one candidate")
        if len(candidate_tuple) > self.max_candidates_per_batch:
            raise ValueError(f"batch has more than {self.max_candidates_per_batch} candidates")
        paths = {candidate.file_path for candidate in candidate_tuple}
        if len(paths) != 1:
            raise ValueError("a review batch must contain candidates from a single file_path")
        resolved_file_path = file_path or candidate_tuple[0].file_path
        if isinstance(context_budget_tokens, bool) or not isinstance(context_budget_tokens, int):
            raise ValueError("context_budget_tokens must be an integer")
        if not 512 <= context_budget_tokens <= 6000:
            context_budget_tokens = max(512, min(6000, context_budget_tokens))
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise ValueError("attempt must be a positive integer")

        batch = ReviewBatch(
            batch_id=batch_id,
            file_path=resolved_file_path,
            candidates=candidate_tuple,
            verification_questions=tuple(str(q) for q in verification_questions)[:4],
            context_budget_tokens=context_budget_tokens,
        )
        related_context, retrieval_meta = self._related_context_for_batch(
            batch.candidates,
            context_budget_tokens=context_budget_tokens,
        )
        messages = self._build_messages(
            batch,
            attempt=attempt,
            feedback=feedback,
            file_lines=file_lines,
            related_context=related_context,
            retrieval_meta=retrieval_meta,
        )
        responses: list[LLMResponse] = []
        tool_records: list[ToolCallRecord] = []
        tool_rounds = 0
        tool_calls_used = 0
        truncated = False
        limit_reason = ""

        def call_model() -> tuple[LLMResponse | None, ReviewerBatchResult | None]:
            try:
                response = self.backend.complete(
                    messages,
                    prompt_hash=self.prompt_hash,
                    response_format={"type": "json_object"},
                    temperature=self.temperature,
                    max_tokens=self.max_tokens,
                )
            except LLMError as exc:
                return None, self._failed_result(
                    batch,
                    attempt=attempt,
                    error=f"llm call failed: {type(exc).__name__}: {exc}",
                    error_code=exc.code,
                    truncated=truncated,
                    limit_reason=limit_reason,
                    tool_rounds=tool_rounds,
                    tool_calls=tool_records,
                    responses=responses,
                )
            except Exception as exc:  # 防御性包装，避免 Reviewer 崩溃中断整次运行
                return None, self._failed_result(
                    batch,
                    attempt=attempt,
                    error=f"llm call failed: {type(exc).__name__}",
                    error_code="LLM_ERROR",
                    truncated=truncated,
                    limit_reason=limit_reason,
                    tool_rounds=tool_rounds,
                    tool_calls=tool_records,
                    responses=responses,
                )
            responses.append(response)
            return response, None

        while True:
            response, failure = call_model()
            if failure is not None:
                return failure
            assert response is not None
            raw_text = response.text
            parsed, parse_error = _parse_json_object(raw_text)
            if parse_error is not None or parsed is None:
                return self._failed_result(
                    batch,
                    attempt=attempt,
                    error=f"invalid_reviewer_output: {parse_error}",
                    error_code="INVALID_JSON",
                    schema_failure=True,
                    schema_errors=(parse_error or "invalid json",),
                    truncated=truncated,
                    limit_reason=limit_reason,
                    tool_rounds=tool_rounds,
                    tool_calls=tool_records,
                    responses=responses,
                    raw_text=raw_text,
                )

            has_findings = "findings" in parsed
            has_tool_calls = "tool_calls" in parsed
            if has_findings and has_tool_calls:
                return self._failed_result(
                    batch,
                    attempt=attempt,
                    error="invalid_reviewer_output: output cannot contain both findings and tool_calls",
                    error_code="AMBIGUOUS_OUTPUT",
                    schema_failure=True,
                    truncated=truncated,
                    limit_reason=limit_reason,
                    tool_rounds=tool_rounds,
                    tool_calls=tool_records,
                    responses=responses,
                    raw_text=raw_text,
                )

            if has_findings:
                extra_keys = sorted(set(parsed) - {"findings"})
                findings = parsed.get("findings")
                if extra_keys or not isinstance(findings, list):
                    detail = (
                        f"unexpected top-level fields: {extra_keys}"
                        if extra_keys
                        else "findings must be an array"
                    )
                    return self._failed_result(
                        batch,
                        attempt=attempt,
                        error=f"invalid_reviewer_output: {detail}",
                        error_code="INVALID_OUTPUT_SHAPE",
                        schema_failure=True,
                        schema_errors=(detail,),
                        truncated=truncated,
                        limit_reason=limit_reason,
                        tool_rounds=tool_rounds,
                        tool_calls=tool_records,
                        responses=responses,
                        raw_text=raw_text,
                    )
                schema_errors = _fmt_json_schema_errors(list(self._output_validator.iter_errors(parsed)))
                schema_ok = not schema_errors
                output = {"findings": findings}
                status = "empty" if (not findings and schema_ok) else "completed"
                if schema_errors and not findings:
                    status = "empty"
                return ReviewerBatchResult(
                    batch_id=batch.batch_id,
                    file_path=batch.file_path,
                    attempt=attempt,
                    status=status,
                    output=output,
                    error="" if schema_ok else f"schema_invalid: {schema_errors[0]}",
                    error_code="" if schema_ok else "SCHEMA_INVALID",
                    schema_failure=not schema_ok,
                    schema_errors=schema_errors,
                    truncated=truncated,
                    limit_reason=limit_reason,
                    tool_rounds=tool_rounds,
                    tool_calls=tuple(tool_records),
                    responses=tuple(responses),
                    raw_text=raw_text,
                )

            if has_tool_calls:
                action_errors = _fmt_json_schema_errors(list(self._action_validator.iter_errors(parsed)))
                if action_errors:
                    return self._failed_result(
                        batch,
                        attempt=attempt,
                        error=f"invalid_tool_request: {action_errors[0]}",
                        error_code="INVALID_TOOL_REQUEST",
                        schema_failure=True,
                        schema_errors=action_errors,
                        truncated=truncated,
                        limit_reason=limit_reason,
                        tool_rounds=tool_rounds,
                        tool_calls=tool_records,
                        responses=responses,
                        raw_text=raw_text,
                    )
                calls = parsed.get("tool_calls")
                assert isinstance(calls, list)
                if tool_rounds >= self.max_tool_rounds:
                    for call in calls:
                        if not isinstance(call, Mapping):
                            continue
                        tool = str(call.get("tool", ""))
                        args = call.get("arguments")
                        tool_records.append(
                            ToolCallRecord(
                                batch_id=batch.batch_id,
                                round=tool_rounds + 1,
                                index=len(tool_records),
                                tool=tool,
                                arguments=dict(args) if isinstance(args, Mapping) else {},
                                allowed=tool in self.allowed_tools,
                                executed=False,
                                ok=False,
                                error_code="TOOL_ROUND_BUDGET_EXCEEDED",
                                error_message="tool round budget exhausted; call not executed",
                            )
                        )
                    return self._failed_result(
                        batch,
                        attempt=attempt,
                        error="tool round budget exhausted before final ReviewerOutput",
                        error_code="TOOL_ROUND_BUDGET_EXHAUSTED",
                        truncated=True,
                        limit_reason=limit_reason or "tool_round_budget_exhausted",
                        tool_rounds=tool_rounds,
                        tool_calls=tool_records,
                        responses=responses,
                        raw_text=raw_text,
                    )

                tool_rounds += 1
                messages.append({"role": "assistant", "content": raw_text})
                tool_results: list[dict[str, Any]] = []
                for call in calls:
                    if not isinstance(call, Mapping):
                        continue
                    tool = str(call.get("tool", ""))
                    raw_args = call.get("arguments")
                    arguments = dict(raw_args) if isinstance(raw_args, Mapping) else {}
                    record_round = tool_rounds
                    allowed = tool in self.allowed_tools and tool in _ALLOWED_REVIEWER_TOOLS
                    if not allowed:
                        record = ToolCallRecord(
                            batch_id=batch.batch_id,
                            round=record_round,
                            index=len(tool_records),
                            tool=tool,
                            arguments=arguments,
                            allowed=False,
                            executed=False,
                            ok=False,
                            error_code="TOOL_NOT_ALLOWED",
                            error_message="tool is not in reviewer allowlist; not executed",
                        )
                        tool_records.append(record)
                        tool_results.append(
                            {
                                "tool": tool,
                                "allowed": False,
                                "executed": False,
                                "ok": False,
                                "error": {
                                    "code": "TOOL_NOT_ALLOWED",
                                    "message": "tool is not in reviewer allowlist",
                                },
                            }
                        )
                        continue

                    if tool_calls_used >= self.max_tool_calls_per_batch:
                        truncated = True
                        limit_reason = limit_reason or "tool_call_budget_exceeded"
                        record = ToolCallRecord(
                            batch_id=batch.batch_id,
                            round=record_round,
                            index=len(tool_records),
                            tool=tool,
                            arguments=arguments,
                            allowed=True,
                            executed=False,
                            ok=False,
                            error_code="TOOL_CALL_BUDGET_EXCEEDED",
                            error_message="per-batch tool call budget exceeded; call skipped",
                        )
                        tool_records.append(record)
                        tool_results.append(
                            {
                                "tool": tool,
                                "allowed": True,
                                "executed": False,
                                "ok": False,
                                "error": {
                                    "code": "TOOL_CALL_BUDGET_EXCEEDED",
                                    "message": "per-batch tool call budget exceeded; call skipped",
                                },
                            }
                        )
                        continue

                    tool_calls_used += 1
                    try:
                        payload = self.gateway.call(tool, arguments)
                    except Exception as exc:  # 工具网关异常同样结构化返回
                        payload = {
                            "ok": False,
                            "tool": tool,
                            "error": {
                                "code": "TOOL_EXECUTION_ERROR",
                                "message": f"{type(exc).__name__}: {_safe_message(exc, 120)}",
                            },
                        }
                    ok = bool(isinstance(payload, Mapping) and payload.get("ok"))
                    error_block: Mapping[str, Any] = {}
                    if isinstance(payload, Mapping) and isinstance(payload.get("error"), Mapping):
                        error_block = payload.get("error") or {}
                    error_code = None if ok else str(error_block.get("code") or "TOOL_ERROR")
                    error_message = "" if ok else _safe_message(error_block.get("message", ""), 200)
                    if not ok and error_code in {"CALL_BUDGET_EXCEEDED"}:
                        truncated = True
                        limit_reason = limit_reason or "gateway_call_budget_exceeded"
                    result_value = payload.get("result") if isinstance(payload, Mapping) and ok else None
                    tool_records.append(
                        ToolCallRecord(
                            batch_id=batch.batch_id,
                            round=record_round,
                            index=len(tool_records),
                            tool=tool,
                            arguments=arguments,
                            allowed=True,
                            executed=True,
                            ok=ok,
                            error_code=error_code,
                            error_message=error_message,
                            result=result_value,
                        )
                    )
                    tool_entry: dict[str, Any] = {
                        "tool": tool,
                        "allowed": True,
                        "executed": True,
                        "ok": ok,
                    }
                    if ok:
                        tool_entry["result"] = result_value
                    else:
                        tool_entry["error"] = {
                            "code": error_code,
                            "message": error_message,
                        }
                    tool_results.append(tool_entry)

                notice = ""
                if truncated:
                    notice = (
                        f"工具调用预算已触及（{limit_reason}）；未执行的调用已被跳过。"
                        "请不要再请求工具，基于已有证据直接输出 ReviewerOutput（可弃权）。"
                    )
                elif tool_rounds >= self.max_tool_rounds:
                    notice = (
                        "本批工具调用轮次已用尽；请不要再请求工具，基于已有证据直接输出 ReviewerOutput（可弃权）。"
                    )
                tool_payload: dict[str, Any] = {
                    "batch_id": batch.batch_id,
                    "tool_round": tool_rounds,
                    "tool_calls_used": tool_calls_used,
                    "max_tool_calls_per_batch": self.max_tool_calls_per_batch,
                    "tool_results": tool_results,
                }
                if notice:
                    tool_payload["budget_notice"] = notice
                tool_payload["truncated"] = truncated
                messages.append(
                    {
                        "role": "user",
                        "content": wrap_untrusted_data(tool_payload),
                    }
                )
                continue

            return self._failed_result(
                batch,
                attempt=attempt,
                error="invalid_reviewer_output: expected findings or tool_calls",
                error_code="INVALID_OUTPUT_SHAPE",
                schema_failure=True,
                schema_errors=("expected findings or tool_calls",),
                truncated=truncated,
                limit_reason=limit_reason,
                tool_rounds=tool_rounds,
                tool_calls=tool_records,
                responses=responses,
                raw_text=raw_text,
            )

    def review_all(
        self,
        candidates: Sequence[Candidate],
        *,
        plan: Any | None = None,
        file_lines: Mapping[str, Sequence[str]] | None = None,
    ) -> ReviewerRunResult:
        batch_plan = self.plan_batches(candidates, plan=plan)
        results = tuple(
            self.review_batch(
                batch.candidates,
                batch_id=batch.batch_id,
                verification_questions=batch.verification_questions,
                context_budget_tokens=batch.context_budget_tokens,
                file_lines=file_lines,
                file_path=batch.file_path,
            )
            for batch in batch_plan.batches
        )
        return ReviewerRunResult(plan=batch_plan, batches=results)
