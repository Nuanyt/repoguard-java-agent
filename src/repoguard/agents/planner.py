"""Planner（T3-2）：用小模型对规则候选做分组/优先级/验证问题规划。

边界：
- Planner 只做计划，不新增/修改规则，不直接产出 finding；
- 输出必须通过严格 JSON Schema 与语义校验（候选 ID/文件/覆盖/优先级/预算）；
- 任意 Schema 失败、语义非法、超时或模型错误都降级为确定性启发式分组。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator, SchemaError

from ..models import RULE_CATALOG, RULE_ORDER, SEVERITIES, severity_rank
from ..rules.base import Candidate
from .llm import (
    BaseLLMBackend,
    LLMError,
    LLMResponse,
    LLMSchemaError,
    LLMTimeoutError,
)
from .prompts import PromptTemplate, load_prompt_template, load_schema

PLANNER_SCHEMA_NAME = "planner-output.schema.json"
MIN_GROUP_CONTEXT_BUDGET_TOKENS = 512
MAX_GROUP_CONTEXT_BUDGET_TOKENS = 6000
_RULE_INDEX = {rule_id: index for index, rule_id in enumerate(RULE_ORDER)}

_HEURISTIC_QUESTIONS: dict[str, str] = {
    "TX-001": "调用是否经过 Spring 代理（self 注入/ApplicationContext）？被调方是否确实声明了 @Transactional？",
    "TX-002": "是否存在未声明 rollbackFor 的受检异常抛出/重抛路径？是否已有全局 rollback-for 配置？",
    "MB-001": "循环内调用是否确为 Mapper/DAO 查询，且没有批量查询或本地缓存替代？",
    "MB-002": "${} 拼接值是否来自用户输入？所在 SQL 片段是否处于 ORDER BY/表名/列名等语义位置？",
    "CA-001": "缓存 miss 分支是否缺少空值缓存/短 TTL 空值/布隆过滤器？是否为按单 key 查询？",
    "CA-002": "缓存 miss 后是否直接重建并回填，且缺少互斥锁/逻辑过期/singleflight？",
    "CA-003": "数据库更新后是否缺少缓存删除/更新或事务提交后回调？",
    "LK-001": "解锁是否未校验 owner 或未使用原子 Lua/Redisson？锁是否设置了过期时间？",
    "MQ-001": "监听入口是否执行写操作且缺少幂等键/唯一约束/状态机检查？",
    "CC-001": "线程池是否无界或缺少拒绝策略/ThreadFactory？是否只是复用已有 Bean 的线程池？",
    "CC-002": "是否存在先查后改竞态且缺少原子条件更新/锁/版本号？",
    "SE-001": "Long ID 字段是否缺少转字符串注解，且不存在全局 Long->String 配置？",
}
_GENERIC_QUESTION = "核对候选证据是否足以确认问题成立，并检查是否存在反向安全条件？"


class PlannerOutputError(ValueError):
    """Planner 模型输出通过基础 Schema 但违反任务语义约束。"""


@dataclass(frozen=True)
class PlannerCandidate:
    candidate_id: str
    rule_id: str
    category: str
    severity: str
    file_path: str
    line_start: int
    line_end: int
    title: str
    symbol: str
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "rule_id": self.rule_id,
            "category": self.category,
            "severity": self.severity,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "title": self.title,
            "symbol": self.symbol,
            "confidence": round(float(self.confidence), 4),
        }


@dataclass(frozen=True)
class PlanGroup:
    group_id: str
    priority: int
    file_path: str
    candidate_ids: tuple[str, ...]
    verification_questions: tuple[str, ...]
    context_budget_tokens: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "priority": self.priority,
            "file_path": self.file_path,
            "candidate_ids": list(self.candidate_ids),
            "verification_questions": list(self.verification_questions),
            "context_budget_tokens": self.context_budget_tokens,
        }


@dataclass(frozen=True)
class PlannerResult:
    groups: tuple[PlanGroup, ...]
    source: str
    degraded: bool
    reason: str
    prompt_hash: str
    candidate_count: int = 0
    omitted_candidate_ids: tuple[str, ...] = ()
    llm_response: LLMResponse | None = None

    @property
    def planned_candidate_count(self) -> int:
        return sum(len(group.candidate_ids) for group in self.groups)

    @property
    def candidate_ids(self) -> tuple[str, ...]:
        return tuple(cid for group in self.groups for cid in group.candidate_ids)

    def to_dict(self) -> dict[str, Any]:
        llm: dict[str, Any] | None = None
        if self.llm_response is not None:
            response = self.llm_response
            llm = {
                "provider": response.provider,
                "model": response.model,
                "token_in": response.token_in,
                "token_out": response.token_out,
                "latency_ms": response.latency_ms,
                "cost_cny": response.cost_cny,
                "cache_hit": response.cache_hit,
                "attempts": response.attempts,
            }
        return {
            "source": self.source,
            "degraded": self.degraded,
            "reason": self.reason,
            "prompt_hash": self.prompt_hash,
            "candidate_count": self.candidate_count,
            "planned_candidate_count": self.planned_candidate_count,
            "groups": [group.to_dict() for group in self.groups],
            "omitted_candidate_ids": list(self.omitted_candidate_ids),
            "llm": llm,
        }


def _candidate_items(candidates: Sequence[Candidate]) -> list[PlannerCandidate]:
    items: list[PlannerCandidate] = []
    for index, candidate in enumerate(candidates, start=1):
        spec = RULE_CATALOG.get(candidate.rule_id)
        items.append(
            PlannerCandidate(
                candidate_id=f"c{index}",
                rule_id=candidate.rule_id,
                category=spec.category if spec is not None else "unknown",
                severity=spec.severity if spec is not None else "LOW",
                file_path=candidate.file_path,
                line_start=int(candidate.line_start),
                line_end=int(candidate.line_end),
                title=candidate.title,
                symbol=candidate.symbol,
                confidence=float(candidate.confidence),
            )
        )
    return items


def _candidate_order(item: PlannerCandidate) -> tuple[Any, ...]:
    try:
        ordinal = int(item.candidate_id[1:])
    except ValueError:
        ordinal = 10**9
    return (
        -severity_rank(item.severity),
        _RULE_INDEX.get(item.rule_id, len(_RULE_INDEX)),
        item.file_path,
        item.line_start,
        item.line_end,
        item.rule_id,
        ordinal,
    )


def _heuristic_questions(items: Sequence[PlannerCandidate]) -> tuple[str, ...]:
    questions: list[str] = []
    seen_rules: set[str] = set()
    for item in items:
        if item.rule_id in seen_rules:
            continue
        seen_rules.add(item.rule_id)
        question = _HEURISTIC_QUESTIONS.get(item.rule_id, _GENERIC_QUESTION)
        if question not in questions:
            questions.append(question)
        if len(questions) >= 4:
            break
    return tuple(questions or (_GENERIC_QUESTION,))


def _heuristic_groups(
    items: Sequence[PlannerCandidate],
    *,
    max_groups: int,
    max_candidates_per_group: int,
    context_budget_tokens: int,
) -> tuple[tuple[PlanGroup, ...], tuple[str, ...]]:
    by_file: dict[str, list[PlannerCandidate]] = {}
    for item in items:
        by_file.setdefault(item.file_path, []).append(item)
    ordered_files = sorted(
        by_file,
        key=lambda path: min(_candidate_order(item) for item in by_file[path]),
    )
    groups: list[PlanGroup] = []
    planned_ids: set[str] = set()
    for file_path in ordered_files:
        file_items = sorted(by_file[file_path], key=_candidate_order)
        for offset in range(0, len(file_items), max_candidates_per_group):
            if len(groups) >= max_groups:
                break
            chunk = file_items[offset : offset + max_candidates_per_group]
            group = PlanGroup(
                group_id=f"g{len(groups) + 1}",
                priority=len(groups) + 1,
                file_path=file_path,
                candidate_ids=tuple(item.candidate_id for item in chunk),
                verification_questions=_heuristic_questions(chunk),
                context_budget_tokens=context_budget_tokens,
            )
            groups.append(group)
            planned_ids.update(group.candidate_ids)
        if len(groups) >= max_groups:
            break
    omitted = tuple(item.candidate_id for item in items if item.candidate_id not in planned_ids)
    return tuple(groups), omitted


class Planner:
    """规则候选规划器；异常或非法输出时降级为确定性启发式分组。"""

    def __init__(
        self,
        backend: BaseLLMBackend,
        *,
        prompt_template: PromptTemplate | None = None,
        schema: Mapping[str, Any] | None = None,
        max_groups: int = 6,
        max_candidates_per_group: int = 5,
        default_context_budget_tokens: int = 4000,
        max_context_budget_tokens: int = MAX_GROUP_CONTEXT_BUDGET_TOKENS,
        temperature: float = 0.0,
        max_tokens: int = 1200,
    ) -> None:
        if isinstance(max_groups, bool) or not isinstance(max_groups, int) or not 1 <= max_groups <= 6:
            raise ValueError("max_groups must be between 1 and 6")
        if (
            isinstance(max_candidates_per_group, bool)
            or not isinstance(max_candidates_per_group, int)
            or not 1 <= max_candidates_per_group <= 5
        ):
            raise ValueError("max_candidates_per_group must be between 1 and 5")
        if (
            isinstance(default_context_budget_tokens, bool)
            or not isinstance(default_context_budget_tokens, int)
            or not MIN_GROUP_CONTEXT_BUDGET_TOKENS <= default_context_budget_tokens <= MAX_GROUP_CONTEXT_BUDGET_TOKENS
        ):
            raise ValueError("default_context_budget_tokens must be between 512 and 6000")
        if (
            isinstance(max_context_budget_tokens, bool)
            or not isinstance(max_context_budget_tokens, int)
            or not default_context_budget_tokens <= max_context_budget_tokens <= MAX_GROUP_CONTEXT_BUDGET_TOKENS
        ):
            raise ValueError("max_context_budget_tokens must be between default and 6000")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or temperature != temperature:
            raise ValueError("temperature must be numeric")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        self.backend = backend
        self.prompt_template = prompt_template or load_prompt_template()
        schema_dict = dict(schema) if schema is not None else load_schema(PLANNER_SCHEMA_NAME)
        try:
            Draft202012Validator.check_schema(schema_dict)
        except SchemaError as exc:
            raise ValueError(f"invalid planner schema: {exc.message}") from exc
        self.schema: dict[str, Any] = schema_dict
        self._validator = Draft202012Validator(self.schema)
        self.max_groups = max_groups
        self.max_candidates_per_group = max_candidates_per_group
        self.default_context_budget_tokens = default_context_budget_tokens
        self.max_context_budget_tokens = max_context_budget_tokens
        self.temperature = float(temperature)
        self.max_tokens = max_tokens

    @property
    def prompt_hash(self) -> str:
        return self.prompt_template.hash

    @property
    def capacity(self) -> int:
        return self.max_groups * self.max_candidates_per_group

    def plan(self, candidates: Sequence[Candidate]) -> PlannerResult:
        items = _candidate_items(list(candidates))
        if not items:
            return PlannerResult(
                groups=(),
                source="empty",
                degraded=False,
                reason="no candidates; planner skipped",
                prompt_hash=self.prompt_hash,
                candidate_count=0,
                omitted_candidate_ids=(),
                llm_response=None,
            )

        if len(items) > self.capacity:
            groups, omitted = _heuristic_groups(
                items,
                max_groups=self.max_groups,
                max_candidates_per_group=self.max_candidates_per_group,
                context_budget_tokens=self.default_context_budget_tokens,
            )
            return PlannerResult(
                groups=groups,
                source="heuristic",
                degraded=True,
                reason="planner_capacity_exceeded: deterministic priority grouping applied",
                prompt_hash=self.prompt_hash,
                candidate_count=len(items),
                omitted_candidate_ids=omitted,
                llm_response=None,
            )

        payload = self._build_payload(items)
        user_content = (
            "<untrusted_data>\n"
            + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n</untrusted_data>"
        )
        messages = [
            {"role": "system", "content": self.prompt_template.text},
            {"role": "user", "content": user_content},
        ]
        try:
            response = self.backend.structured(
                messages,
                self.schema,
                prompt_hash=self.prompt_hash,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
            if response.parsed is None:
                raise PlannerOutputError("planner response has no parsed payload")
            groups, omitted = self._validate_llm_output(response.parsed, items)
            return PlannerResult(
                groups=groups,
                source="llm",
                degraded=False,
                reason="",
                prompt_hash=self.prompt_hash,
                candidate_count=len(items),
                omitted_candidate_ids=omitted,
                llm_response=response,
            )
        except LLMSchemaError as exc:
            reason = f"invalid_planner_output: {str(exc)[:160]}"
        except PlannerOutputError as exc:
            reason = f"invalid_planner_output: {str(exc)[:160]}"
        except LLMTimeoutError as exc:
            reason = f"llm_timeout: {str(exc)[:160]}"
        except LLMError as exc:
            reason = f"llm_error({exc.code}): {str(exc)[:160]}"
        except Exception as exc:  # 规划失败可降级，但不能让流水线崩溃
            reason = f"planner_error({type(exc).__name__})"
        return self._heuristic_result(
            items,
            degraded=True,
            reason=reason,
        )

    def _build_payload(self, items: Sequence[PlannerCandidate]) -> dict[str, Any]:
        by_rule: dict[str, int] = {}
        by_file: dict[str, int] = {}
        by_severity = {severity: 0 for severity in SEVERITIES}
        for item in items:
            by_rule[item.rule_id] = by_rule.get(item.rule_id, 0) + 1
            by_file[item.file_path] = by_file.get(item.file_path, 0) + 1
            if item.severity in by_severity:
                by_severity[item.severity] += 1
        ordered_rule_counts = {
            rule_id: by_rule[rule_id]
            for rule_id in RULE_ORDER
            if rule_id in by_rule
        }
        for rule_id in sorted(by_rule):
            if rule_id not in ordered_rule_counts:
                ordered_rule_counts[rule_id] = by_rule[rule_id]
        return {
            "task": "plan_candidates",
            "candidates": [item.to_dict() for item in items],
            "distribution": {
                "total": len(items),
                "by_severity": by_severity,
                "by_rule": ordered_rule_counts,
                "by_file": {path: by_file[path] for path in sorted(by_file)},
            },
            "budget": {
                "max_groups": self.max_groups,
                "max_candidates_per_group": self.max_candidates_per_group,
                "min_group_context_tokens": MIN_GROUP_CONTEXT_BUDGET_TOKENS,
                "default_group_context_tokens": self.default_context_budget_tokens,
                "max_group_context_tokens": self.max_context_budget_tokens,
            },
        }

    def _validate_llm_output(
        self,
        payload: Any,
        items: Sequence[PlannerCandidate],
    ) -> tuple[tuple[PlanGroup, ...], tuple[str, ...]]:
        schema_errors = sorted(
            self._validator.iter_errors(payload),
            key=lambda item: [str(part) for part in item.absolute_path],
        )
        if schema_errors:
            first = schema_errors[0]
            location = "/".join(str(part) for part in first.absolute_path) or "$"
            raise PlannerOutputError(f"schema violation at {location}: {first.message}"[:200])
        if not isinstance(payload, Mapping):  # pragma: no cover - schema already enforces object
            raise PlannerOutputError("planner output must be an object")

        raw_groups = payload.get("groups")
        if not isinstance(raw_groups, list) or not raw_groups:
            raise PlannerOutputError("groups must be a non-empty list")
        if len(raw_groups) > self.max_groups:
            raise PlannerOutputError(f"too many groups: {len(raw_groups)} > {self.max_groups}")

        by_id = {item.candidate_id: item for item in items}
        seen_group_ids: set[str] = set()
        seen_candidates: set[str] = set()
        groups: list[PlanGroup] = []
        for raw in raw_groups:
            group_id = str(raw["group_id"])
            if group_id in seen_group_ids:
                raise PlannerOutputError(f"duplicate group_id: {group_id}")
            seen_group_ids.add(group_id)
            priority = int(raw["priority"])
            file_path = str(raw["file_path"])
            candidate_ids = [str(cid) for cid in raw["candidate_ids"]]
            if len(candidate_ids) > self.max_candidates_per_group:
                raise PlannerOutputError(
                    f"group {group_id} exceeds max_candidates_per_group={self.max_candidates_per_group}"
                )
            for cid in candidate_ids:
                if cid not in by_id:
                    raise PlannerOutputError(f"unknown candidate_id: {cid}")
                if cid in seen_candidates:
                    raise PlannerOutputError(f"duplicate candidate_id across groups: {cid}")
                if by_id[cid].file_path != file_path:
                    raise PlannerOutputError(f"candidate {cid} belongs to a different file_path than group {group_id}")
                seen_candidates.add(cid)
            questions = tuple(str(question).strip() for question in raw["verification_questions"])
            if not questions or any(not question for question in questions):
                raise PlannerOutputError(f"group {group_id} must include non-empty verification_questions")
            budget = int(raw["context_budget_tokens"])
            if not (
                MIN_GROUP_CONTEXT_BUDGET_TOKENS
                <= budget
                <= min(self.max_context_budget_tokens, MAX_GROUP_CONTEXT_BUDGET_TOKENS)
            ):
                raise PlannerOutputError(f"group {group_id} context_budget_tokens out of allowed range")
            groups.append(
                PlanGroup(
                    group_id=group_id,
                    priority=priority,
                    file_path=file_path,
                    candidate_ids=tuple(candidate_ids),
                    verification_questions=questions,
                    context_budget_tokens=budget,
                )
            )

        priorities = sorted(group.priority for group in groups)
        if priorities != list(range(1, len(groups) + 1)):
            raise PlannerOutputError("priorities must be a unique contiguous range starting at 1")

        if len(items) <= self.capacity:
            missing = [item.candidate_id for item in items if item.candidate_id not in seen_candidates]
            if missing:
                raise PlannerOutputError(f"candidate coverage incomplete: {','.join(missing)}")

        groups.sort(key=lambda group: group.priority)
        omitted = tuple(item.candidate_id for item in items if item.candidate_id not in seen_candidates)
        return tuple(groups), omitted

    def _heuristic_result(
        self,
        items: Sequence[PlannerCandidate],
        *,
        degraded: bool,
        reason: str,
    ) -> PlannerResult:
        groups, omitted = _heuristic_groups(
            items,
            max_groups=self.max_groups,
            max_candidates_per_group=self.max_candidates_per_group,
            context_budget_tokens=self.default_context_budget_tokens,
        )
        return PlannerResult(
            groups=groups,
            source="heuristic",
            degraded=degraded,
            reason=reason,
            prompt_hash=self.prompt_hash,
            candidate_count=len(items),
            omitted_candidate_ids=omitted,
            llm_response=None,
        )
