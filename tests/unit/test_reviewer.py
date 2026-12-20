"""T3-3 Reviewer 单测：fixture + 假 LLM 覆盖工具循环、空结果、白名单与超预算截断。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from repoguard.agents import (
    BaseLLMBackend,
    PromptTemplate,
    RawCompletion,
    Reviewer,
    TokenPricing,
    build_review_batches,
    load_prompt_template,
    load_schema,
)
from repoguard.tools import DEFAULT_REVIEWER_TOOLS, InProcessToolGateway, RepoGuardTools

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"
STOCK_SERVICE = "src/main/java/com/repoguard/fixture/concurrency/StockDeductService.java"
REVIEWER_SCHEMA = load_schema("reviewer-output.schema.json")
REVIEWER_ACTION_SCHEMA = load_schema("reviewer-action.schema.json")


class ScriptedBackend(BaseLLMBackend):
    provider = "reviewer-fake"

    def __init__(self, outputs, **kwargs):
        self.outputs = list(outputs)
        self.calls = []
        kwargs.setdefault("model", "reviewer-small")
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
            raise AssertionError("unexpected reviewer call")
        item = self.outputs[index]
        if isinstance(item, BaseException):
            raise item
        return item


def _response(payload, *, token_in=80, token_out=40) -> RawCompletion:
    if isinstance(payload, str):
        text = payload
    else:
        text = json.dumps(payload, ensure_ascii=False)
    return RawCompletion(text, token_in=token_in, token_out=token_out)


def _candidate(
    rule_id: str = "TX-001",
    file_path: str = ORDER_SERVICE,
    line_start: int = 19,
    line_end: int = 23,
):
    from repoguard.rules.base import Candidate

    return Candidate(
        rule_id=rule_id,
        file_path=file_path,
        line_start=line_start,
        line_end=line_end,
        title=f"{rule_id} candidate",
        evidence=f"evidence for {rule_id}",
        suggestion="拆分到独立 Bean 并通过代理调用",
        symbol="OrderService.submit",
        confidence=1.0,
    )


def _valid_finding() -> dict:
    return {
        "rule_id": "TX-001",
        "category": "transaction",
        "severity": "HIGH",
        "file_path": ORDER_SERVICE,
        "line_start": 19,
        "line_end": 23,
        "title": "同类自调用绕过事务代理",
        "evidence": "submit() 直接调用本类 createOrder()，事务注解未生效。",
        "evidence_refs": [
            {
                "file_path": ORDER_SERVICE,
                "line_start": 19,
                "line_end": 23,
                "quote": "@Transactional public String submit(OrderRequest request) { createOrder(request);",
            }
        ],
        "suggestion": "将 createOrder 拆分到独立 Spring Bean 或通过自注入代理调用。",
        "confidence": 0.88,
        "source": "rule+llm",
        "status": "open",
    }


def _make_tools(tmp_path: Path) -> RepoGuardTools:
    return RepoGuardTools(FIXTURE_REPO, cache_dir=tmp_path / "cache")


def _fixture_lines() -> dict[str, tuple[str, ...]]:
    text = (FIXTURE_REPO / ORDER_SERVICE).read_text(encoding="utf-8")
    return {ORDER_SERVICE: tuple(text.split("\n"))}


def _unwrap_user_payload(message: dict) -> dict:
    content = message["content"]
    assert content.startswith("<untrusted_data>\n")
    assert content.endswith("\n</untrusted_data>")
    return json.loads(content.split("\n", 1)[1].rsplit("\n</untrusted_data>", 1)[0])


def test_reviewer_tool_loop_on_fixture_emits_strict_reviewer_output(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS, max_calls=10)
    backend = ScriptedBackend(
        [
            _response(
                {
                    "tool_calls": [
                        {
                            "tool": "read_file",
                            "arguments": {"path": ORDER_SERVICE, "start": 19, "end": 23},
                        }
                    ]
                }
            ),
            _response({"findings": [_valid_finding()]}),
        ],
        pricing=TokenPricing(0.001, 0.002),
    )
    reviewer = Reviewer(backend, gateway)
    result = reviewer.review_batch(
        [_candidate()],
        batch_id="b1",
        file_lines=_fixture_lines(),
    )

    assert result.status == "completed"
    assert result.schema_failure is False
    assert result.findings_count == 1
    assert result.tool_rounds == 1
    assert result.tool_call_count == 1
    assert len(result.tool_calls) == 1
    call_record = result.tool_calls[0]
    assert call_record.tool == "read_file"
    assert call_record.allowed is True and call_record.executed is True and call_record.ok is True
    assert call_record.result["start_line"] == 19
    assert any("@Transactional" in item["text"] for item in call_record.result["lines"])
    assert gateway.call_count == 1
    assert gateway.call_log[0].tool == "read_file"
    assert result.token_in == 160 and result.token_out == 80
    assert result.cost_cny == pytest.approx(160 / 1000 * 0.001 + 80 / 1000 * 0.002)

    # 输出严格符合 ReviewerOutput schema
    validator = Draft202012Validator(REVIEWER_SCHEMA)
    assert list(validator.iter_errors(result.output)) == []

    assert len(backend.calls) == 2
    first_call, second_call = backend.calls
    assert reviewer.prompt_template.name == "reviewer_v1"
    assert first_call["messages"][0] == {
        "role": "system",
        "content": reviewer.prompt_template.text,
    }
    payload = _unwrap_user_payload(first_call["messages"][1])
    assert payload["batch_id"] == "b1"
    assert payload["attempt"] == 1
    assert payload["allowed_tools"] == list(DEFAULT_REVIEWER_TOOLS)
    assert payload["limits"]["max_tool_rounds"] == 2
    assert payload["limits"]["max_tool_calls_per_batch"] == 4
    assert [item["candidate_id"] for item in payload["candidates"]] == ["c1"]
    assert payload["candidates"][0]["rule_id"] == "TX-001"
    assert payload["context_windows"][0]["file_path"] == ORDER_SERVICE
    assert first_call["response_format"] == {"type": "json_object"}
    assert first_call["temperature"] == 0.0

    # 工具结果被 <untrusted_data> 包裹，不冒充系统指令
    second_messages = second_call["messages"]
    assert second_messages[1] == first_call["messages"][1]
    assert second_messages[2]["role"] == "assistant"
    tool_payload = _unwrap_user_payload(second_messages[3])
    assert tool_payload["tool_round"] == 1
    assert tool_payload["tool_results"][0]["tool"] == "read_file"
    assert tool_payload["tool_results"][0]["ok"] is True
    assert any(
        "@Transactional" in line["text"]
        for line in tool_payload["tool_results"][0]["result"]["lines"]
    )
    assert result.to_dict()["findings_count"] == 1
    assert json.loads(json.dumps(result.to_dict(), ensure_ascii=False)) == result.to_dict()


def test_reviewer_empty_findings_abstains_without_tool_calls(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS)
    backend = ScriptedBackend([_response({"findings": []})])
    reviewer = Reviewer(backend, gateway)

    result = reviewer.review_batch([_candidate()], file_lines=_fixture_lines())

    assert result.status == "empty"
    assert result.output == {"findings": []}
    assert result.findings_count == 0
    assert result.tool_calls == ()
    assert result.tool_rounds == 0
    assert result.schema_failure is False
    assert len(result.responses) == 1
    assert gateway.call_count == 0
    assert list(Draft202012Validator(REVIEWER_SCHEMA).iter_errors(result.output)) == []


def test_reviewer_non_whitelist_tool_is_rejected_without_gateway_call(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS)
    backend = ScriptedBackend(
        [
            _response({"tool_calls": [{"tool": "git_diff", "arguments": {"base": "HEAD~1"}}]}),
            _response({"findings": []}),
        ]
    )
    reviewer = Reviewer(backend, gateway)

    # 动作 Schema 本身拒绝白名单外工具：批处理失败且 Gateway 完全没有被调用。
    result = reviewer.review_batch([_candidate()], file_lines=_fixture_lines())

    assert result.status == "failed"
    assert result.error_code == "INVALID_TOOL_REQUEST"
    assert result.schema_failure is True
    assert gateway.call_count == 0

    # 即使工具名在动作 Schema 枚举内，但被 Reviewer 配置排除，也必须在调用 Gateway 前拦截。
    backend2 = ScriptedBackend(
        [
            _response(
                {
                    "tool_calls": [
                        {"tool": "query_ast", "arguments": {"file_path": ORDER_SERVICE}}
                    ]
                }
            ),
            _response({"findings": []}),
        ]
    )
    gateway2 = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS)
    reviewer2 = Reviewer(backend2, gateway2, allowed_tools=("read_file",))
    result2 = reviewer2.review_batch([_candidate()], file_lines=_fixture_lines())

    assert result2.status == "empty"
    assert gateway2.call_count == 0
    assert len(result2.tool_calls) == 1
    record = result2.tool_calls[0]
    assert record.tool == "query_ast"
    assert record.allowed is False
    assert record.executed is False
    assert record.ok is False
    assert record.error_code == "TOOL_NOT_ALLOWED"
    tool_payload = _unwrap_user_payload(backend2.calls[1]["messages"][3])
    entry = tool_payload["tool_results"][0]
    assert entry["allowed"] is False and entry["executed"] is False
    assert entry["error"]["code"] == "TOOL_NOT_ALLOWED"


def test_reviewer_truncates_tool_calls_over_budget_then_returns_findings(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS, max_calls=20)
    first_calls = [
        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 1, "end": 3}},
        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 4, "end": 6}},
        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 7, "end": 9}},
    ]
    second_calls = [
        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 10, "end": 12}},
        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 13, "end": 15}},
        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 16, "end": 18}},
    ]
    backend = ScriptedBackend(
        [
            _response({"tool_calls": first_calls}),
            _response({"tool_calls": second_calls}),
            _response({"findings": []}),
        ]
    )
    reviewer = Reviewer(
        backend,
        gateway,
        max_tool_rounds=2,
        max_tool_calls_per_batch=4,
    )

    result = reviewer.review_batch([_candidate()], file_lines=_fixture_lines())

    assert result.status == "empty"
    assert result.truncated is True
    assert result.limit_reason == "tool_call_budget_exceeded"
    assert result.tool_rounds == 2
    assert result.tool_call_count == 4
    assert gateway.call_count == 4
    assert len(result.tool_calls) == 6
    executed = [record.executed for record in result.tool_calls]
    assert executed == [True, True, True, True, False, False]
    skipped = result.tool_calls[4:]
    assert all(record.allowed is True for record in skipped)
    assert all(record.error_code == "TOOL_CALL_BUDGET_EXCEEDED" for record in skipped)
    assert result.to_dict()["truncated"] is True

    third_payload = _unwrap_user_payload(backend.calls[2]["messages"][-1])
    assert third_payload["truncated"] is True
    assert third_payload["tool_calls_used"] == 4
    assert "预算" in third_payload["budget_notice"]
    skipped_entries = [entry for entry in third_payload["tool_results"] if not entry["executed"]]
    assert len(skipped_entries) == 2
    assert all(entry["error"]["code"] == "TOOL_CALL_BUDGET_EXCEEDED" for entry in skipped_entries)


def test_reviewer_tool_round_budget_exhausted_marks_truncated_failure(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS, max_calls=10)
    backend = ScriptedBackend(
        [
            _response(
                {
                    "tool_calls": [
                        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 1, "end": 2}}
                    ]
                }
            ),
            _response(
                {
                    "tool_calls": [
                        {"tool": "read_file", "arguments": {"path": ORDER_SERVICE, "start": 3, "end": 4}}
                    ]
                }
            ),
        ]
    )
    reviewer = Reviewer(backend, gateway, max_tool_rounds=1, max_tool_calls_per_batch=4)

    result = reviewer.review_batch([_candidate()], file_lines=_fixture_lines())

    assert result.status == "failed"
    assert result.truncated is True
    assert result.error_code == "TOOL_ROUND_BUDGET_EXHAUSTED"
    assert result.limit_reason == "tool_round_budget_exhausted"
    assert result.tool_rounds == 1
    assert gateway.call_count == 1
    assert len(result.tool_calls) == 2
    assert result.tool_calls[0].executed is True
    assert result.tool_calls[1].executed is False
    assert result.tool_calls[1].error_code == "TOOL_ROUND_BUDGET_EXCEEDED"
    assert len(result.responses) == 2


@pytest.mark.parametrize(
    "bad_output, expected_code",
    [
        ("not json at all", "INVALID_JSON"),
        (
            {"tool_calls": [], "findings": []},
            "AMBIGUOUS_OUTPUT",
        ),
        ({"findings": "not-a-list"}, "INVALID_OUTPUT_SHAPE"),
        ({"findings": [], "extra": "x"}, "INVALID_OUTPUT_SHAPE"),
        ({"findings": [], "tool_calls": "x"}, "AMBIGUOUS_OUTPUT"),
        ({"tool_calls": [{"tool": "read_file"}]}, "INVALID_TOOL_REQUEST"),
        ({"tool_calls": [{"tool": "git_diff", "arguments": {}}, {"tool": "x"}]}, "INVALID_TOOL_REQUEST"),
        ({"observations": []}, "INVALID_OUTPUT_SHAPE"),
    ],
)
def test_reviewer_protocol_failures_are_structured(tmp_path, bad_output, expected_code):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS)
    backend = ScriptedBackend([_response(bad_output)])
    reviewer = Reviewer(backend, gateway)

    result = reviewer.review_batch([_candidate()])

    assert result.status == "failed"
    assert result.output is None
    assert result.error_code == expected_code
    assert result.schema_failure is True
    assert gateway.call_count == 0


def test_reviewer_schema_invalid_findings_are_returned_for_verifier(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS)
    bad_finding = _valid_finding()
    bad_finding["rule_id"] = "TX-999"
    backend = ScriptedBackend([_response({"findings": [bad_finding]})])
    reviewer = Reviewer(backend, gateway)

    result = reviewer.review_batch([_candidate()])

    # 交付给 Verifier 逐条拦截并记录原因；Reviewer 同时标记 schema_failure。
    assert result.status == "completed"
    assert result.schema_failure is True
    assert result.output == {"findings": [bad_finding]}
    assert result.error_code == "SCHEMA_INVALID"
    assert result.schema_errors


def test_reviewer_batches_by_file_and_caps_capacity():
    def cand(rule_id, path, line):
        return _candidate(rule_id=rule_id, file_path=path, line_start=line, line_end=line)

    candidates = (
        [cand("TX-001", "src/A.java", i) for i in range(1, 8)]
        + [cand("MB-001", "src/B.java", i) for i in range(1, 4)]
        + [cand("SE-001", "src/C.java", i) for i in range(1, 3)]
    )
    reviewer = Reviewer(
        ScriptedBackend([]),
        gateway=object(),
        max_candidates_per_batch=5,
        max_batches=6,
    )
    plan = reviewer.plan_batches(candidates)
    assert len(plan.batches) == 4
    assert plan.total_candidates == 12
    assert plan.planned_candidates == 12
    assert plan.omitted_count == 0
    assert plan.truncated is False
    assert [len(batch.candidates) for batch in plan.batches] == [5, 2, 3, 2]
    assert [batch.file_path for batch in plan.batches] == [
        "src/A.java",
        "src/A.java",
        "src/B.java",
        "src/C.java",
    ]
    for batch in plan.batches:
        assert len({item.file_path for item in batch.candidates}) == 1
        assert batch.batch_id.startswith("b")
    assert plan.to_dict()["planned_candidates"] == 12

    overflow = [
        cand("TX-001", f"src/F{i:02d}.java", j)
        for i in range(1, 8)
        for j in range(1, 6)
    ]
    overflow_plan = build_review_batches(
        overflow, max_candidates_per_batch=5, max_batches=6
    )
    assert len(overflow_plan.batches) == 6
    assert overflow_plan.planned_candidates == 30
    assert overflow_plan.omitted_count == 5
    assert overflow_plan.truncated is True
    assert all(len(batch.candidates) <= 5 for batch in overflow_plan.batches)
    assert all(
        len({item.file_path for item in batch.candidates}) == 1
        for batch in overflow_plan.batches
    )


def test_reviewer_review_all_and_plan_group_ordering(tmp_path):
    tools = _make_tools(tmp_path)
    gateway = InProcessToolGateway(tools, allowed_tools=DEFAULT_REVIEWER_TOOLS)
    backend = ScriptedBackend(
        [_response({"findings": []}), _response({"findings": []})]
    )
    reviewer = Reviewer(backend, gateway)
    candidates = [
        _candidate(file_path=ORDER_SERVICE, line_start=19, line_end=23),
        _candidate(
            rule_id="CC-002",
            file_path=STOCK_SERVICE,
            line_start=14,
            line_end=18,
        ),
    ]
    run = reviewer.review_all(candidates, file_lines=_fixture_lines())
    assert len(run.plan.batches) == 2
    assert len(run.batches) == 2
    assert all(batch.status == "empty" for batch in run.batches)
    assert run.plan.omitted_count == 0
    assert len(run.responses) == 2
    assert run.to_dict()["unreviewed_candidates"] == 0

    # 显式按 Planner 分组顺序执行（高优先级文件先审）
    backend2 = ScriptedBackend([_response({"findings": []}) for _ in range(2)])
    reviewer2 = Reviewer(backend2, gateway)
    plan = type(
        "PlanStub",
        (),
        {
            "groups": (
                type(
                    "GroupStub",
                    (),
                    {
                        "group_id": "g1",
                        "priority": 1,
                        "file_path": STOCK_SERVICE,
                        "candidate_ids": ("c2",),
                        "verification_questions": ("库存是否先查后改？",),
                        "context_budget_tokens": 2000,
                    },
                )(),
                type(
                    "GroupStub",
                    (),
                    {
                        "group_id": "g2",
                        "priority": 2,
                        "file_path": ORDER_SERVICE,
                        "candidate_ids": ("c1",),
                        "verification_questions": ("是否存在自调用？",),
                        "context_budget_tokens": 3000,
                    },
                )(),
            )
        },
    )()
    planned = reviewer2.plan_batches(candidates, plan=plan)
    assert [batch.file_path for batch in planned.batches] == [
        STOCK_SERVICE,
        ORDER_SERVICE,
    ]
    assert [batch.verification_questions for batch in planned.batches] == [
        ("库存是否先查后改？",),
        ("是否存在自调用？",),
    ]
    assert [batch.context_budget_tokens for batch in planned.batches] == [2000, 3000]


def test_reviewer_constructor_validation_schema_and_prompt_hash():
    assert list(Draft202012Validator(REVIEWER_ACTION_SCHEMA).iter_errors(
        {"tool_calls": [{"tool": "read_file", "arguments": {}}]}
    )) == []
    assert list(Draft202012Validator(REVIEWER_ACTION_SCHEMA).iter_errors(
        {"tool_calls": [{"tool": "git_diff", "arguments": {}}]}
    ))
    prompt1 = load_prompt_template("reviewer_v1.md")
    prompt2 = load_prompt_template("reviewer_v1.md")
    assert prompt1.hash == prompt2.hash
    assert prompt1.hash.startswith("sha256:")
    backend = ScriptedBackend([])
    with pytest.raises(ValueError):
        Reviewer(backend, gateway=object(), allowed_tools=("git_diff",))
    with pytest.raises(ValueError):
        Reviewer(backend, gateway=object(), allowed_tools=())
    with pytest.raises(ValueError):
        Reviewer(backend, gateway=object(), max_tool_rounds=3)
    with pytest.raises(ValueError):
        Reviewer(backend, gateway=object(), max_tool_calls_per_batch=5)
    with pytest.raises(ValueError):
        Reviewer(backend, gateway=object(), max_candidates_per_batch=6)
    with pytest.raises(ValueError):
        Reviewer(backend, gateway=object(), max_batches=7)
    reviewer = Reviewer(backend, gateway=object(), allowed_tools=("read_file",))
    assert reviewer.allowed_tools == ("read_file",)
    assert reviewer.prompt_hash == prompt1.hash
    assert reviewer.capacity == 30
    with pytest.raises(ValueError):
        reviewer.review_batch([])
    with pytest.raises(ValueError):
        reviewer.review_batch(
            [
                _candidate(file_path="src/A.java"),
                _candidate(file_path="src/B.java"),
            ]
        )
    with pytest.raises(ValueError):
        reviewer.review_batch([_candidate() for _ in range(6)])
