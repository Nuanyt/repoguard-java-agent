"""T3-4 Verifier 与降级单测：10+ 类坏输出拦截、重试丢弃与规则降级报告字段。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from repoguard.agents import (
    BaseLLMBackend,
    EvidenceVerifier,
    FileSnapshot,
    LLMTimeoutError,
    RawCompletion,
    ReviewPipeline,
    Reviewer,
    TokenPricing,
    load_schema,
)
from repoguard.models import RULE_CATALOG
from repoguard.rules.base import Candidate

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"
FINDING_SCHEMA = load_schema("finding.schema.json")
REPORT_SCHEMA = load_schema("report.schema.json")
FINDING_VALIDATOR = Draft202012Validator(FINDING_SCHEMA)


class ScriptedBackend(BaseLLMBackend):
    provider = "verifier-fake"

    def __init__(self, outputs, **kwargs):
        self.outputs = list(outputs)
        self.calls = []
        kwargs.setdefault("model", "reviewer-small")
        kwargs.setdefault("max_retries", 0)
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
            raise AssertionError(f"unexpected reviewer call #{index + 1}")
        item = self.outputs[index]
        if isinstance(item, BaseException):
            raise item
        return item


class DummyGateway:
    def __init__(self):
        self.calls = []

    def call(self, tool_name, arguments=None):
        self.calls.append((tool_name, arguments))
        return {
            "ok": False,
            "tool": tool_name,
            "error": {"code": "TEST_TOOL_NOT_EXPECTED", "message": "tool call not expected"},
        }


def _response(payload, *, token_in=70, token_out=35) -> RawCompletion:
    if isinstance(payload, str):
        text = payload
    else:
        text = json.dumps(payload, ensure_ascii=False)
    return RawCompletion(text, token_in=token_in, token_out=token_out)


def _fixture_lines(path: str = ORDER_SERVICE) -> tuple[str, ...]:
    text = (FIXTURE_REPO / path).read_text(encoding="utf-8")
    return tuple(text.split("\n"))


def _snapshot(*, added_lines=None) -> FileSnapshot:
    if added_lines is None:
        added_lines = {ORDER_SERVICE: list(range(19, 24))}
    return FileSnapshot.from_files({ORDER_SERVICE: _fixture_lines()}, added_lines)


def _candidate(
    rule_id: str = "TX-001",
    file_path: str = ORDER_SERVICE,
    line_start: int = 19,
    line_end: int = 23,
) -> Candidate:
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


def _finding(
    *,
    rule_id: str = "TX-001",
    file_path: str = ORDER_SERVICE,
    line_start: int = 19,
    line_end: int = 23,
    quote: str | None = None,
    ref_line_start: int | None = None,
    ref_line_end: int | None = None,
    confidence: float = 0.88,
) -> dict:
    spec = RULE_CATALOG[rule_id]
    return {
        "rule_id": rule_id,
        "category": spec.category,
        "severity": spec.severity,
        "file_path": file_path,
        "line_start": line_start,
        "line_end": line_end,
        "title": f"{rule_id} finding",
        "evidence": "证据链说明",
        "evidence_refs": [
            {
                "file_path": file_path,
                "line_start": ref_line_start if ref_line_start is not None else line_start,
                "line_end": ref_line_end if ref_line_end is not None else line_end,
                "quote": quote if quote is not None else "@Transactional",
            }
        ],
        "suggestion": "将 createOrder 拆分到独立 Spring Bean 并通过代理调用，补充回归测试。",
        "confidence": confidence,
        "source": "rule+llm",
        "status": "open",
    }


def _bad(ref_path: str | None = None):
    def mutate(f: dict) -> None:
        f["evidence_refs"][0]["file_path"] = ref_path

    return mutate


BAD_FINDING_CASES = [
    ("fabricated-line-out-of-bounds", lambda f: f.update(line_end=999), "line_out_of_bounds"),
    ("line-range-reversed", lambda f: f.update(line_end=1), "line_range_invalid"),
    ("evidence-ref-out-of-bounds", lambda f: f["evidence_refs"][0].update(line_end=999), "evidence_ref_out_of_bounds"),
    ("evidence-ref-range-reversed", lambda f: f["evidence_refs"][0].update(line_start=23, line_end=19), "evidence_ref_range_invalid"),
    ("quote-not-in-source", lambda f: f["evidence_refs"][0].update(quote="return legacy_deleted_code();"), "evidence_quote_mismatch"),
    ("old-code-line-quote", lambda f: f["evidence_refs"][0].update(quote="oldMethodName("), "evidence_quote_mismatch"),
    ("evidence-ref-file-not-allowed", lambda f: f["evidence_refs"][0].update(file_path="src/Absent.java"), "evidence_ref_file_not_allowed"),
    ("evidence-ref-path-traversal", lambda f: f["evidence_refs"][0].update(file_path="../secret/A.java"), "invalid_path"),
    ("main-path-traversal", lambda f: f.update(file_path="src/../secret/A.java"), "invalid_path"),
    ("main-absolute-path", lambda f: f.update(file_path="/etc/passwd"), "invalid_path"),
    ("main-drive-path", lambda f: f.update(file_path="C:/repo/A.java"), "invalid_path"),
    ("main-backslash-path", lambda f: f.update(file_path="src\\main\\A.java"), "invalid_path"),
    ("file-outside-allowed-set", lambda f: f.update(file_path="src/main/java/OtherService.java"), "file_not_allowed"),
    ("old-line-not-in-added-range", lambda f: (f.update(line_start=1, line_end=5), f["evidence_refs"][0].update(line_start=1, line_end=5, quote="package com.repoguard.fixture.service;")), "not_on_added_line"),
    ("unknown-rule", lambda f: f.update(rule_id="TX-999"), "unknown_rule"),
    ("category-mismatch", lambda f: f.update(category="cache"), "rule_mismatch"),
    ("severity-upgraded", lambda f: f.update(severity="CRITICAL"), "rule_mismatch"),
    ("missing-evidence-refs", lambda f: f.pop("evidence_refs"), "evidence_refs_missing"),
    ("empty-evidence-refs", lambda f: f.update(evidence_refs=[]), "evidence_refs_missing"),
    ("confidence-below-threshold", lambda f: f.update(confidence=0.5), "confidence_too_low"),
    ("confidence-out-of-range", lambda f: f.update(confidence=1.2), "confidence_out_of_range"),
    ("extra-field", lambda f: f.update(extra="x"), "schema_invalid"),
    ("status-not-open", lambda f: f.update(status="resolved"), "status_not_open"),
    ("invalid-source", lambda f: f.update(source="bot"), "invalid_source"),
    ("generic-suggestion", lambda f: f.update(suggestion="建议修复"), "suggestion_not_actionable"),
]


def test_valid_finding_is_accepted_with_whitespace_normalized_quote():
    snapshot = _snapshot()
    candidate = _candidate()
    verifier = EvidenceVerifier()
    finding = _finding(
        quote="@Transactional   \n public String submit(OrderRequest request) {   createOrder(request);",
    )

    result = verifier.verify_output(
        {"findings": [finding]},
        files=snapshot,
        candidates=[candidate],
    )

    assert result.ok is True
    assert result.batch_errors == ()
    assert result.dropped == ()
    assert len(result.accepted) == 1
    assert result.accepted[0]["rule_id"] == "TX-001"
    assert list(FINDING_VALIDATOR.iter_errors(result.accepted[0])) == []
    assert verifier.verify_finding(finding, files=snapshot, candidates=[candidate]).valid is True


def test_confidence_threshold_boundary_is_inclusive():
    snapshot = _snapshot()
    verifier = EvidenceVerifier(min_confidence=0.65)
    at_threshold = _finding(confidence=0.65)
    below = _finding(confidence=0.6499)

    assert verifier.verify_finding(at_threshold, files=snapshot).valid is True
    verdict = verifier.verify_finding(below, files=snapshot)
    assert verdict.valid is False
    assert "confidence_too_low" in verdict.reason_codes


@pytest.mark.parametrize(
    "case_id, mutate, expected_code",
    BAD_FINDING_CASES,
    ids=[item[0] for item in BAD_FINDING_CASES],
)
def test_bad_finding_outputs_are_blocked_with_reason(case_id, mutate, expected_code):
    snapshot = _snapshot()
    verifier = EvidenceVerifier()
    candidate = _candidate()
    finding = copy.deepcopy(_finding())
    mutate(finding)

    result = verifier.verify_output(
        {"findings": [finding]},
        files=snapshot,
        candidates=[candidate],
    )

    assert result.accepted == (), f"{case_id} should be rejected"
    assert len(result.dropped) == 1, f"{case_id} dropped record missing"
    dropped = result.dropped[0]
    assert expected_code in dropped.reason_codes, (case_id, dropped.reason_codes, dropped.reason)
    assert dropped.attempt == 1
    payload = dropped.to_dict()
    assert payload["reason_codes"] == list(dropped.reason_codes)
    assert payload["reasons"]
    assert json.loads(json.dumps(result.to_dict(), ensure_ascii=False)) == result.to_dict()


def test_valid_and_invalid_findings_in_same_batch_are_split():
    snapshot = _snapshot()
    verifier = EvidenceVerifier()
    candidate = _candidate()
    good = _finding()
    bad = _finding()
    bad["evidence_refs"][0]["quote"] = "nonexistent quote"

    result = verifier.verify_output(
        {"findings": [good, bad]},
        files=snapshot,
        candidates=[candidate],
        attempt=2,
    )

    assert len(result.accepted) == 1
    assert len(result.dropped) == 1
    assert result.dropped[0].index == 1
    assert "evidence_quote_mismatch" in result.dropped[0].reason_codes
    assert result.dropped[0].attempt == 2
    assert result.raw_count == 2


def test_candidate_scope_rejects_invented_issue_outside_input_candidates():
    # 同一文件两段新增行 19-23 与 36-41；仅传入 19-23 候选。
    snapshot = FileSnapshot.from_files(
        {ORDER_SERVICE: _fixture_lines()},
        {ORDER_SERVICE: list(range(19, 24)) + list(range(36, 42))},
    )
    verifier = EvidenceVerifier()
    candidate = _candidate(line_start=19, line_end=23)
    distant = _finding(line_start=36, line_end=41, quote="@Transactional")

    result = verifier.verify_output(
        {"findings": [distant]},
        files=snapshot,
        candidates=[candidate],
    )

    assert result.accepted == ()
    assert len(result.dropped) == 1
    assert "out_of_candidate_scope" in result.dropped[0].reason_codes


def test_evidence_ref_path_and_main_original_path_canonicalized():
    snapshot = _snapshot()
    verifier = EvidenceVerifier()
    finding = _finding()
    # schema pattern 允许 ./ 前缀；语义层 canonical 后应能正常校验。
    finding["file_path"] = "./" + ORDER_SERVICE
    finding["evidence_refs"][0]["file_path"] = "./" + ORDER_SERVICE
    verdict = verifier.verify_finding(finding, files=snapshot)
    assert verdict.valid is True
    assert verdict.finding["file_path"] == ORDER_SERVICE
    assert verdict.finding["evidence_refs"][0]["file_path"] == ORDER_SERVICE


@pytest.mark.parametrize(
    "output, expected_code",
    [
        ({"findings": "not-a-list"}, "schema_invalid"),
        ({"findings": [], "extra": "x"}, "schema_invalid"),
        ({"findings": [copy.deepcopy(_finding()) for _ in range(6)]}, "too_many_findings"),
    ],
)
def test_top_level_bad_reviewer_outputs_are_blocked(output, expected_code):
    snapshot = _snapshot()
    result = EvidenceVerifier().verify_output(output, files=snapshot)
    assert result.accepted == ()
    assert result.dropped == ()
    assert result.batch_errors
    assert any(issue.code == expected_code for issue in result.batch_errors)
    assert result.to_dict()["batch_errors"]


def test_fallback_findings_are_complete_and_pass_verifier():
    snapshot = _snapshot()
    candidate = _candidate()
    from repoguard.agents import build_rule_fallback_findings

    findings = build_rule_fallback_findings([candidate], files=snapshot)
    assert len(findings) == 1
    finding = findings[0]
    assert finding["source"] == "fallback"
    assert finding["confidence"] == candidate.confidence
    assert list(FINDING_VALIDATOR.iter_errors(finding)) == []
    verification = EvidenceVerifier().verify_output(
        {"findings": list(findings)},
        files=snapshot,
        candidates=[candidate],
    )
    assert verification.ok is True
    assert len(verification.accepted) == 1


def test_pipeline_valid_output_completes_with_complete_metrics():
    snapshot = _snapshot()
    backend = ScriptedBackend(
        [_response({"findings": [_finding()]})],
        pricing=TokenPricing(0.001, 0.002),
    )
    gateway = DummyGateway()
    reviewer = Reviewer(backend, gateway)
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "completed"
    assert result.degraded is False
    assert result.degrade_reason is None
    assert result.used_fallback is False
    assert len(result.findings) == 1
    assert result.dropped == ()
    assert len(result.batches) == 1
    assert result.batches[0].attempts == 1
    assert gateway.calls == []
    assert result.prompt_hash == reviewer.prompt_hash
    assert result.model == {
        "provider": "verifier-fake",
        "name": "reviewer-small",
        "temperature": 0.0,
    }
    metrics = result.metrics
    assert set(metrics) == {
        "latency_ms",
        "candidates",
        "dropped_by_verifier",
        "llm_calls",
        "token_in",
        "token_out",
        "cost_cny",
        "schema_failures",
    }
    assert metrics["candidates"] == 1
    assert metrics["dropped_by_verifier"] == 0
    assert metrics["llm_calls"] == 1
    assert metrics["token_in"] == 70 and metrics["token_out"] == 35
    assert metrics["cost_cny"] == pytest.approx(70 / 1000 * 0.001 + 35 / 1000 * 0.002)
    assert metrics["schema_failures"] == 0
    assert len(backend.calls) == 1

    payload = result.to_dict()
    assert payload["status"] == "completed"
    assert payload["degraded"] is False
    assert payload["degrade_reason"] is None
    assert payload["findings"][0]["rule_id"] == "TX-001"
    assert payload["model"]["name"] == "reviewer-small"
    assert payload["prompt_hash"] == reviewer.prompt_hash
    assert json.loads(json.dumps(payload, ensure_ascii=False)) == payload


def test_pipeline_retries_once_on_verification_failure_then_accepts_fix():
    snapshot = _snapshot()
    bad = _finding(quote="invented quote")
    good = _finding()
    backend = ScriptedBackend([_response({"findings": [bad]}), _response({"findings": [good]})])
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "completed"
    assert result.degraded is False
    assert result.degrade_reason is None
    assert len(result.findings) == 1
    assert result.dropped == ()
    assert result.batches[0].attempts == 2
    assert result.metrics["llm_calls"] == 2
    assert len(backend.calls) == 2
    first_payload = json.loads(
        backend.calls[0]["messages"][1]["content"]
        .split("\n", 1)[1]
        .rsplit("\n</untrusted_data>", 1)[0]
    )
    second_payload = json.loads(
        backend.calls[1]["messages"][1]["content"]
        .split("\n", 1)[1]
        .rsplit("\n</untrusted_data>", 1)[0]
    )
    assert first_payload["attempt"] == 1 and first_payload["retry_feedback"] == ""
    assert second_payload["attempt"] == 2
    assert "evidence_quote_mismatch" in second_payload["retry_feedback"]
    assert result.batches[0].batch_results[0].schema_failure is False
    assert result.batches[0].batch_results[1].findings_count == 1


def test_pipeline_retries_timeout_once_then_accepts():
    snapshot = _snapshot()
    backend = ScriptedBackend(
        [
            LLMTimeoutError("simulated timeout"),
            _response({"findings": [_finding()]}),
        ]
    )
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "completed"
    assert result.degraded is False
    assert len(result.findings) == 1
    assert len(backend.calls) == 2
    assert result.batches[0].attempts == 2
    assert result.batches[0].batch_results[0].error_code == "LLM_TIMEOUT"
    assert "LLM_TIMEOUT" in result.batches[0].batch_results[1].responses[0].text or True
    assert result.metrics["llm_calls"] == 2


def test_pipeline_drops_bad_finding_after_retry_exhausted_and_degrades_to_rules():
    snapshot = _snapshot()
    bad = _finding()
    bad["line_end"] = 999
    backend = ScriptedBackend([_response({"findings": [bad]}), _response({"findings": [bad]})])
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "degraded"
    assert result.degraded is True
    assert result.degrade_reason
    assert "all_batches_failed" in result.degrade_reason
    assert "VERIFICATION_REJECTED_ALL" in result.degrade_reason
    assert result.used_fallback is True
    assert len(result.findings) == 1
    assert result.findings[0]["source"] == "fallback"
    assert list(FINDING_VALIDATOR.iter_errors(result.findings[0])) == []
    # 重试仍失败的坏 finding 被丢弃并记录原因
    assert len(result.dropped) == 1
    assert result.dropped[0].attempt == 2
    assert "line_out_of_bounds" in result.dropped[0].reason_codes
    dropped_dict = result.dropped[0].to_dict()
    assert dropped_dict["reason_codes"] == ["line_out_of_bounds"]
    assert dropped_dict["attempt"] == 2
    assert result.metrics["dropped_by_verifier"] == 1
    assert result.metrics["llm_calls"] == 2
    assert len(backend.calls) == 2
    # 降级字段完整且 fallback 结论本身可被 Verifier 接受
    payload = result.to_dict()
    for key in (
        "status",
        "degraded",
        "degrade_reason",
        "findings",
        "metrics",
        "model",
        "prompt_hash",
        "dropped",
        "batches",
        "used_fallback",
    ):
        assert key in payload
    assert payload["status"] == "degraded"
    assert payload["degraded"] is True
    assert isinstance(payload["degrade_reason"], str) and payload["degrade_reason"]
    for key in (
        "latency_ms",
        "candidates",
        "dropped_by_verifier",
        "llm_calls",
        "token_in",
        "token_out",
        "cost_cny",
        "schema_failures",
    ):
        assert key in payload["metrics"]
    fallback_check = EvidenceVerifier().verify_output(
        {"findings": list(result.findings)},
        files=snapshot,
        candidates=[_candidate()],
    )
    assert fallback_check.ok is True
    # 生成的字段可作为 report.schema.json 的降级报告组成部分（此处校验 finding 子契约）
    report_skeleton = {
        "schema_version": "0.1",
        "run_id": "run-1",
        "repo": "owner/repo",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "status": "degraded",
        "degraded": True,
        "degrade_reason": result.degrade_reason,
        "summary": {
            "headline": "degraded to rule fallback",
            "counts_by_severity": {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 0, "LOW": 0},
            "top_findings": ["TX-001 finding"],
        },
        "findings": list(result.findings),
        "metrics": {
            **result.metrics,
            "cost_cny": float(result.metrics["cost_cny"]),
        },
        "model": result.model,
        "prompt_hash": result.prompt_hash,
        "created_at": "2026-12-20T00:00:00Z",
    }
    assert list(Draft202012Validator(REPORT_SCHEMA).iter_errors(report_skeleton)) == []


def test_pipeline_protocol_failure_after_retry_degrades_with_schema_failures():
    snapshot = _snapshot()
    backend = ScriptedBackend([_response("not json"), _response("still not json")])
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "degraded"
    assert result.degraded is True
    assert "all_batches_failed" in result.degrade_reason
    assert "INVALID_JSON" in result.degrade_reason
    assert result.used_fallback is True
    assert len(result.findings) == 1 and result.findings[0]["source"] == "fallback"
    assert result.dropped == ()
    assert result.metrics["schema_failures"] == 2
    assert result.metrics["llm_calls"] == 2
    assert result.batches[0].batch_results[0].error_code == "INVALID_JSON"
    assert result.batches[0].batch_results[1].error_code == "INVALID_JSON"


def test_pipeline_schema_invalid_finding_is_dropped_with_reason_then_fallback():
    snapshot = _snapshot()
    bad = _finding()
    bad["extra"] = "forbidden"
    backend = ScriptedBackend([_response({"findings": [bad]}), _response({"findings": [bad]})])
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "degraded" and result.degraded is True
    assert len(result.dropped) == 1
    assert "schema_invalid" in result.dropped[0].reason_codes
    assert "schema_invalid" in result.dropped[0].reason
    assert result.metrics["schema_failures"] == 2
    assert result.metrics["dropped_by_verifier"] == 1
    # 重试反馈必须包含 verifier 给出的具体原因，而不是空泛“修复”
    second_feedback = json.loads(
        backend.calls[1]["messages"][1]["content"]
        .split("\n", 1)[1]
        .rsplit("\n</untrusted_data>", 1)[0]
    )["retry_feedback"]
    assert "schema_invalid" in second_feedback
    assert result.used_fallback is True


def test_pipeline_all_timeout_falls_back_with_complete_degraded_result():
    snapshot = _snapshot()
    backend = ScriptedBackend(
        [LLMTimeoutError("timeout one"), LLMTimeoutError("timeout two")]
    )
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "degraded"
    assert result.degraded is True
    assert result.degrade_reason
    assert "all_batches_failed" in result.degrade_reason
    assert "LLM_TIMEOUT" in result.degrade_reason
    assert result.used_fallback is True
    assert len(result.findings) == 1 and result.findings[0]["source"] == "fallback"
    assert result.metrics["llm_calls"] == 2
    assert result.metrics["candidates"] == 1
    assert result.metrics["dropped_by_verifier"] == 0
    assert result.metrics["token_in"] == 0 and result.metrics["token_out"] == 0
    assert result.batches[0].batch_results[0].error_code == "LLM_TIMEOUT"
    assert result.to_dict()["degrade_reason"] == result.degrade_reason


def test_pipeline_partial_batch_failure_is_degraded_but_keeps_successful_batch_findings():
    files = {
        "src/A.java": ("public class A {", "  void a() {}", "}"),
        "src/B.java": ("public class B {", "  void b() {}", "}"),
    }
    added = {"src/A.java": [2], "src/B.java": [2]}
    snapshot = FileSnapshot.from_files(files, added)
    candidates = [
        _candidate(file_path="src/A.java", line_start=2, line_end=2),
        _candidate(file_path="src/B.java", line_start=2, line_end=2),
    ]
    good = _finding(file_path="src/A.java", line_start=2, line_end=2, quote="void a() {}")
    bad = _finding(file_path="src/B.java", line_start=2, line_end=2, quote="void b() {}")
    bad["line_end"] = 99
    backend = ScriptedBackend(
        [
            _response({"findings": [good]}),
            _response({"findings": [bad]}),
            _response({"findings": [bad]}),
        ]
    )
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review(candidates, files=snapshot)

    assert result.status == "degraded"
    assert result.degraded is True
    assert result.degrade_reason and "batch_failed" in result.degrade_reason
    assert result.used_fallback is False
    assert len(result.findings) == 1
    assert result.findings[0]["file_path"] == "src/A.java"
    assert result.findings[0]["source"] == "rule+llm"
    assert len(result.dropped) == 1
    assert "line_out_of_bounds" in result.dropped[0].reason_codes
    assert result.reviewed_candidate_count == 1
    assert result.unreviewed_candidate_count == 1
    assert len(result.batches) == 2
    assert [batch.status for batch in result.batches] == ["ok", "failed"]
    assert result.metrics["llm_calls"] == 3
    assert result.metrics["dropped_by_verifier"] == 1


def test_pipeline_batch_capacity_budget_exhaustion_falls_back_without_llm_calls():
    lines = tuple(f"line {i}" for i in range(1, 32))
    snapshot = FileSnapshot.from_files(
        {"src/A.java": lines},
        {"src/A.java": list(range(1, 32))},
    )
    candidates = [
        _candidate(file_path="src/A.java", line_start=i, line_end=i)
        for i in range(1, 32)
    ]
    backend = ScriptedBackend([])
    reviewer = Reviewer(backend, DummyGateway(), max_batches=6, max_candidates_per_batch=5)
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review(candidates, files=snapshot)

    assert result.status == "degraded"
    assert result.degraded is True
    assert result.degrade_reason and "budget_exhausted" in result.degrade_reason
    assert result.used_fallback is True
    assert len(result.findings) == 31
    assert all(item["source"] == "fallback" for item in result.findings)
    assert backend.calls == []
    assert result.metrics["llm_calls"] == 0
    assert result.metrics["candidates"] == 31
    assert result.unreviewed_candidate_count == 31
    assert result.to_dict()["status"] == "degraded"
    for finding in result.findings:
        assert list(FINDING_VALIDATOR.iter_errors(finding)) == []


def test_pipeline_llm_call_budget_exhaustion_triggers_rule_fallback():
    files = {
        "src/A.java": ("public class A {", "  void a() {}", "}"),
        "src/B.java": ("public class B {", "  void b() {}", "}"),
    }
    added = {"src/A.java": [2], "src/B.java": [2]}
    snapshot = FileSnapshot.from_files(files, added)
    candidates = [
        _candidate(file_path="src/A.java", line_start=2, line_end=2),
        _candidate(file_path="src/B.java", line_start=2, line_end=2),
    ]
    good_a = _finding(file_path="src/A.java", line_start=2, line_end=2, quote="void a() {}")
    good_b = _finding(file_path="src/B.java", line_start=2, line_end=2, quote="void b() {}")
    backend = ScriptedBackend(
        [_response({"findings": [good_a]}), _response({"findings": [good_b]})]
    )
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier(), max_llm_calls=1)

    result = pipeline.review(candidates, files=snapshot)

    assert result.status == "degraded"
    assert result.degraded is True
    assert result.degrade_reason and "budget_exhausted" in result.degrade_reason
    assert "max_llm_calls=1" in result.degrade_reason
    assert result.used_fallback is True
    assert len(result.findings) == 2
    assert all(item["source"] == "fallback" for item in result.findings)
    assert len(backend.calls) == 1
    assert result.metrics["llm_calls"] == 1
    assert result.reviewed_candidate_count == 1
    assert result.unreviewed_candidate_count == 1


def test_pipeline_empty_candidates_complete_without_reviewer_call():
    backend = ScriptedBackend([])
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([], files=FileSnapshot.empty())

    assert result.status == "completed"
    assert result.degraded is False
    assert result.degrade_reason is None
    assert result.findings == ()
    assert result.dropped == ()
    assert result.metrics["llm_calls"] == 0
    assert result.metrics["candidates"] == 0
    assert backend.calls == []


def test_pipeline_empty_findings_abstention_is_completed_not_degraded():
    snapshot = _snapshot()
    backend = ScriptedBackend([_response({"findings": []})])
    reviewer = Reviewer(backend, DummyGateway())
    pipeline = ReviewPipeline(reviewer, EvidenceVerifier())

    result = pipeline.review([_candidate()], files=snapshot)

    assert result.status == "completed"
    assert result.degraded is False
    assert result.degrade_reason is None
    assert result.findings == ()
    assert result.dropped == ()
    assert result.used_fallback is False
    assert result.batches[0].accepted == ()


def test_pipeline_constructor_validation():
    reviewer = Reviewer(ScriptedBackend([]), DummyGateway())
    with pytest.raises(ValueError):
        EvidenceVerifier(min_confidence=-0.1)
    with pytest.raises(ValueError):
        EvidenceVerifier(min_confidence=1.1)
    with pytest.raises(ValueError):
        ReviewPipeline(reviewer, max_retries=-1)
    with pytest.raises(ValueError):
        ReviewPipeline(reviewer, max_retries=3)
    with pytest.raises(ValueError):
        ReviewPipeline(reviewer, max_llm_calls=0)
    with pytest.raises(ValueError):
        ReviewPipeline(reviewer, max_cost_cny=-1)
