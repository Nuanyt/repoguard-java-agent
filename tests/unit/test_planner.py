"""T3-2 Planner 测试：正常/非法输出/超时三路径与启发式降级。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from repoguard.agents import (
    BaseLLMBackend,
    LLMTimeoutError,
    Planner,
    PromptTemplate,
    RawCompletion,
    TokenPricing,
    load_prompt_template,
    load_schema,
)
from repoguard.models import RULE_CATALOG
from repoguard.rules.base import Candidate

ROOT = Path(__file__).resolve().parents[2]
PROMPT_HASH = load_prompt_template().hash


class PlannerBackend(BaseLLMBackend):
    provider = "planner-fake"

    def __init__(self, outputs, **kwargs):
        self.outputs = list(outputs)
        self.calls = []
        kwargs.setdefault("model", "planner-small")
        kwargs.setdefault("sleep", lambda _: None)
        super().__init__(**kwargs)

    def _invoke_provider(self, messages, *, response_format, temperature, max_tokens, timeout):
        index = len(self.calls)
        self.calls.append(
            {
                "messages": messages,
                "response_format": response_format,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "timeout": timeout,
            }
        )
        if index >= len(self.outputs):
            raise AssertionError("unexpected planner call")
        item = self.outputs[index]
        if isinstance(item, BaseException):
            raise item
        return item


def _candidate(
    rule_id: str,
    file_path: str,
    line_start: int,
    line_end: int | None = None,
    title: str | None = None,
    symbol: str = "Demo.method",
) -> Candidate:
    spec = RULE_CATALOG[rule_id]
    return Candidate(
        rule_id=rule_id,
        file_path=file_path,
        line_start=line_start,
        line_end=line_end or line_start,
        title=title or f"{rule_id} candidate",
        evidence=f"evidence for {rule_id} in {file_path}",
        suggestion="fix the issue",
        symbol=symbol,
        confidence=1.0,
    )


def _plan(payload) -> RawCompletion:
    return RawCompletion(json.dumps(payload, ensure_ascii=False), token_in=120, token_out=60)


def _valid_groups_payload():
    return {
        "plan_version": "1",
        "groups": [
            {
                "group_id": "g1",
                "priority": 2,
                "file_path": "src/B.java",
                "candidate_ids": ["c3"],
                "verification_questions": ["Long ID 字段是否缺少转字符串配置？"],
                "context_budget_tokens": 2000,
            },
            {
                "group_id": "g2",
                "priority": 1,
                "file_path": "src/A.java",
                "candidate_ids": ["c1", "c2"],
                "verification_questions": [
                    "调用是否经过 Spring 代理？",
                    "循环内是否缺少批量查询？",
                ],
                "context_budget_tokens": 4000,
            },
        ],
    }


def _sample_candidates():
    return [
        _candidate("TX-001", "src/A.java", 10, 12),
        _candidate("MB-001", "src/A.java", 20, 25),
        _candidate("SE-001", "src/B.java", 5, 5),
    ]


def test_planner_normal_llm_path_groups_prioritizes_and_never_outputs_findings():
    backend = PlannerBackend([_plan(_valid_groups_payload())], pricing=TokenPricing(0.001, 0.002))
    planner = Planner(backend)
    result = planner.plan(_sample_candidates())

    assert result.source == "llm"
    assert result.degraded is False
    assert result.reason == ""
    assert result.prompt_hash == PROMPT_HASH == planner.prompt_hash
    assert [group.priority for group in result.groups] == [1, 2]
    assert result.groups[0].group_id == "g2"
    assert result.groups[0].file_path == "src/A.java"
    assert result.groups[0].candidate_ids == ("c1", "c2")
    assert result.groups[0].context_budget_tokens == 4000
    assert result.groups[1].candidate_ids == ("c3",)
    assert result.candidate_count == 3 and result.planned_candidate_count == 3
    assert result.omitted_candidate_ids == ()
    assert result.llm_response is not None
    assert result.llm_response.token_in == 120 and result.llm_response.token_out == 60
    assert result.llm_response.cost_cny == pytest.approx(120 / 1000 * 0.001 + 60 / 1000 * 0.002)

    assert len(backend.calls) == 1
    call = backend.calls[0]
    assert call["messages"][0] == {"role": "system", "content": planner.prompt_template.text}
    user_content = call["messages"][1]["content"]
    assert user_content.startswith("<untrusted_data>\n") and user_content.endswith("\n</untrusted_data>")
    payload = json.loads(user_content.split("\n", 1)[1].rsplit("\n</untrusted_data>", 1)[0])
    assert [item["candidate_id"] for item in payload["candidates"]] == ["c1", "c2", "c3"]
    assert payload["distribution"]["total"] == 3
    assert payload["distribution"]["by_severity"] == {
        "CRITICAL": 0,
        "HIGH": 2,
        "MEDIUM": 1,
        "LOW": 0,
    }
    assert payload["distribution"]["by_rule"] == {"TX-001": 1, "MB-001": 1, "SE-001": 1}
    assert payload["distribution"]["by_file"] == {"src/A.java": 2, "src/B.java": 1}
    assert payload["budget"]["max_groups"] == 6
    assert payload["budget"]["max_candidates_per_group"] == 5
    assert payload["budget"]["default_group_context_tokens"] == 4000
    assert call["response_format"] == {"type": "json_object"}
    assert call["temperature"] == 0.0
    assert call["max_tokens"] == 1200

    payload_out = result.to_dict()
    assert "findings" not in payload_out
    assert all("rule_id" not in group and "findings" not in group for group in payload_out["groups"])
    assert set(payload_out["groups"][0]).issubset(
        {"group_id", "priority", "file_path", "candidate_ids", "verification_questions", "context_budget_tokens"}
    )
    assert payload_out["llm"]["token_in"] == 120
    assert json.loads(json.dumps(payload_out, ensure_ascii=False)) == payload_out


@pytest.mark.parametrize(
    "bad_model_output, reason_fragment",
    [
        (RawCompletion("not json", 1, 1), "invalid_planner_output"),
        (
            _plan(
                {
                    **_valid_groups_payload(),
                    "findings": [{"rule_id": "TX-001", "file_path": "src/A.java"}],
                }
            ),
            "invalid_planner_output",
        ),
        (
            _plan(
                {
                    "plan_version": "1",
                    "groups": [
                        {
                            "group_id": "g1",
                            "priority": 1,
                            "file_path": "src/A.java",
                            "candidate_ids": ["c9"],
                            "verification_questions": ["检查未知候选"],
                            "context_budget_tokens": 4000,
                        }
                    ],
                }
            ),
            "unknown candidate_id",
        ),
        (
            _plan(
                {
                    "plan_version": "1",
                    "groups": [
                        {
                            "group_id": "g1",
                            "priority": 1,
                            "file_path": "src/Wrong.java",
                            "candidate_ids": ["c1"],
                            "verification_questions": ["检查文件归属"],
                            "context_budget_tokens": 4000,
                        }
                    ],
                }
            ),
            "different file_path",
        ),
        (
            _plan(
                {
                    "plan_version": "1",
                    "groups": [
                        {
                            "group_id": "g1",
                            "priority": 1,
                            "file_path": "src/A.java",
                            "candidate_ids": ["c1"],
                            "verification_questions": ["检查候选覆盖"],
                            "context_budget_tokens": 4000,
                        }
                    ],
                }
            ),
            "coverage incomplete",
        ),
        (
            _plan(
                {
                    "plan_version": "1",
                    "groups": [
                        {
                            "group_id": "g1",
                            "priority": 1,
                            "file_path": "src/A.java",
                            "candidate_ids": ["c1", "c2"],
                            "verification_questions": ["检查优先级重复"],
                            "context_budget_tokens": 4000,
                        },
                        {
                            "group_id": "g2",
                            "priority": 1,
                            "file_path": "src/B.java",
                            "candidate_ids": ["c3"],
                            "verification_questions": ["检查优先级重复"],
                            "context_budget_tokens": 4000,
                        },
                    ],
                }
            ),
            "priorities",
        ),
        (
            _plan(
                {
                    "plan_version": "1",
                    "groups": [
                        {
                            "group_id": "g1",
                            "priority": 1,
                            "file_path": "src/A.java",
                            "candidate_ids": ["c1", "c2"],
                            "verification_questions": ["预算超出上限"],
                            "context_budget_tokens": 7000,
                        }
                    ],
                }
            ),
            "invalid_planner_output",
        ),
        (
            _plan(
                {
                    "plan_version": "1",
                    "groups": [
                        {
                            "group_id": "g1",
                            "priority": 1,
                            "file_path": "src/A.java",
                            "candidate_ids": ["c1", "c2"],
                            "verification_questions": ["检查额外字段"],
                            "context_budget_tokens": 4000,
                            "rule_id": "TX-001",
                        }
                    ],
                }
            ),
            "invalid_planner_output",
        ),
    ],
)
def test_planner_invalid_output_uses_heuristic_fallback(bad_model_output, reason_fragment):
    backend = PlannerBackend([bad_model_output])
    planner = Planner(backend)
    candidates = _sample_candidates()
    result = planner.plan(candidates)

    assert result.source == "heuristic"
    assert result.degraded is True
    assert reason_fragment in result.reason
    assert len(backend.calls) == 1
    assert len(result.groups) == 2
    assert [group.priority for group in result.groups] == [1, 2]
    assert result.groups[0].file_path == "src/A.java"
    assert result.groups[0].candidate_ids == ("c1", "c2")
    assert result.groups[1].file_path == "src/B.java"
    assert result.groups[1].candidate_ids == ("c3",)
    assert result.omitted_candidate_ids == ()
    assert result.planned_candidate_count == 3
    assert all(group.verification_questions for group in result.groups)
    assert all(len(group.candidate_ids) <= 5 for group in result.groups)
    assert all(group.context_budget_tokens == 4000 for group in result.groups)
    assert result.prompt_hash == PROMPT_HASH
    assert result.llm_response is None
    payload_out = result.to_dict()
    assert "findings" not in payload_out
    assert set(result.candidate_ids) == {"c1", "c2", "c3"}
    assert json.loads(json.dumps(payload_out, ensure_ascii=False)) == payload_out


def test_planner_timeout_uses_heuristic_fallback():
    backend = PlannerBackend([LLMTimeoutError("planner request timed out after 0.1s")], max_retries=0)
    planner = Planner(backend)
    result = planner.plan(_sample_candidates())

    assert result.source == "heuristic"
    assert result.degraded is True
    assert "llm_timeout" in result.reason
    assert len(backend.calls) == 1
    assert len(backend.records) == 1 and backend.records[0].status == "error"
    assert backend.records[0].error_code == "LLM_TIMEOUT"
    assert result.groups[0].candidate_ids == ("c1", "c2")
    assert result.groups[1].candidate_ids == ("c3",)
    assert result.planned_candidate_count == 3
    assert "findings" not in result.to_dict()


def test_planner_provider_failure_also_degrades_cleanly():
    backend = PlannerBackend([RuntimeError("provider exploded")], max_retries=0)
    result = Planner(backend).plan(_sample_candidates())
    assert result.source == "heuristic" and result.degraded is True
    assert "llm_error" in result.reason
    assert result.planned_candidate_count == 3


def test_planner_skips_llm_for_empty_and_over_capacity_inputs():
    empty_backend = PlannerBackend([])
    empty_result = Planner(empty_backend).plan([])
    assert empty_result.source == "empty"
    assert empty_result.degraded is False
    assert empty_result.groups == ()
    assert empty_result.candidate_count == 0
    assert empty_backend.calls == []

    many = [_candidate("TX-001", f"src/A{i:02d}.java", 1) for i in range(1, 32)]
    capacity_backend = PlannerBackend([])
    capacity_result = Planner(capacity_backend).plan(many)
    assert capacity_result.source == "heuristic"
    assert capacity_result.degraded is True
    assert "capacity" in capacity_result.reason
    assert capacity_backend.calls == []
    assert len(capacity_result.groups) == 6
    assert all(len(group.candidate_ids) <= 5 for group in capacity_result.groups)
    # 启发式按文件分组：31 个文件各 1 个候选，最多 6 组只能覆盖前 6 个文件。
    assert capacity_result.planned_candidate_count == 6
    assert [group.file_path for group in capacity_result.groups] == [
        f"src/A{i:02d}.java" for i in range(1, 7)
    ]
    assert capacity_result.omitted_candidate_ids == tuple(f"c{i}" for i in range(7, 32))


def test_heuristic_grouping_is_deterministic_and_priority_sorted():
    # 6 个 HIGH 文件 + 1 个 MEDIUM 文件；强制走启发式，验证只保留前 6 组并记录遗漏。
    candidates = [
        _candidate("SE-001", "src/G.java", 1),
        _candidate("TX-001", "src/F.java", 1),
        _candidate("MB-001", "src/E.java", 1),
        _candidate("CA-003", "src/D.java", 1),
        _candidate("LK-001", "src/C.java", 1),
        _candidate("MQ-001", "src/B.java", 1),
        _candidate("CC-001", "src/A.java", 1),
    ]
    backend = PlannerBackend([LLMTimeoutError("timed out")], max_retries=0)
    planner = Planner(backend)
    result = planner.plan(candidates)

    assert result.source == "heuristic" and result.degraded is True
    assert len(result.groups) == 6
    assert [group.priority for group in result.groups] == [1, 2, 3, 4, 5, 6]
    assert [group.group_id for group in result.groups] == ["g1", "g2", "g3", "g4", "g5", "g6"]
    # HIGH 优先，同级别按规则定义顺序（TX-001 → MB-001 → CA-003 → LK-001 → MQ-001 → CC-001）；
    # MEDIUM SE-001 被容量截断。
    assert [group.file_path for group in result.groups] == [
        "src/F.java",
        "src/E.java",
        "src/D.java",
        "src/C.java",
        "src/B.java",
        "src/A.java",
    ]
    assert result.omitted_candidate_ids == ("c1",)
    assert result.candidate_ids == ("c2", "c3", "c4", "c5", "c6", "c7")

    # 同一文件超过每组 5 个候选时拆组，且每个候选只出现一次。
    from_same_file = [_candidate("TX-001", "src/H.java", line) for line in range(1, 8)]
    split_result = Planner(PlannerBackend([LLMTimeoutError("t")], max_retries=0)).plan(from_same_file)
    assert [group.candidate_ids for group in split_result.groups] == [
        ("c1", "c2", "c3", "c4", "c5"),
        ("c6", "c7"),
    ]
    assert split_result.omitted_candidate_ids == ()


def test_planner_output_schema_is_strict():
    schema = load_schema("planner-output.schema.json")
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    valid = _valid_groups_payload()
    assert list(validator.iter_errors(valid)) == []

    def mutated(**changes):
        payload = json.loads(json.dumps(valid))
        payload.update(changes)
        return payload

    invalid_payloads = [
        mutated(findings=[{"rule_id": "TX-001"}]),
        mutated(plan_version="2"),
        mutated(groups=valid["groups"] * 4),  # 8 groups > 6
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "rule_id": "TX-001",
                }
            ]
        ),
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "priority": 0,
                }
            ]
        ),
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "verification_questions": [],
                }
            ]
        ),
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "context_budget_tokens": 100,
                }
            ]
        ),
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "candidate_ids": [],
                }
            ]
        ),
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "file_path": "../escape.java",
                }
            ]
        ),
        mutated(
            groups=[
                {
                    **valid["groups"][0],
                    "group_id": "group-1",
                }
            ]
        ),
    ]
    for payload in invalid_payloads:
        assert list(validator.iter_errors(payload)), payload


def test_planner_constructor_validates_configuration():
    backend = PlannerBackend([])
    with pytest.raises(ValueError):
        Planner(backend, max_groups=0)
    with pytest.raises(ValueError):
        Planner(backend, max_groups=7)
    with pytest.raises(ValueError):
        Planner(backend, max_candidates_per_group=0)
    with pytest.raises(ValueError):
        Planner(backend, max_candidates_per_group=6)
    with pytest.raises(ValueError):
        Planner(backend, default_context_budget_tokens=100)
    with pytest.raises(ValueError):
        Planner(backend, default_context_budget_tokens=5000, max_context_budget_tokens=4000)
    with pytest.raises(ValueError):
        Planner(backend, max_context_budget_tokens=7000)
    with pytest.raises(ValueError):
        Planner(backend, max_tokens=0)
    custom_template = PromptTemplate(name="planner_test", version="v1", text="test", hash=PROMPT_HASH)
    planner = Planner(backend, prompt_template=custom_template, max_groups=2, default_context_budget_tokens=600)
    assert planner.prompt_hash == PROMPT_HASH
    result = planner.plan(_sample_candidates())
    # 没有可调用输出时模型失败降级；2 组仍覆盖 2 个文件。
    assert result.source == "heuristic"
    assert [group.context_budget_tokens for group in result.groups] == [600, 600]
