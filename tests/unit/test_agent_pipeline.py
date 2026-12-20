"""T3-6 端到端编排、离线 stub、agent 评测聚合与 CLI 联调测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from typer.testing import CliRunner

from repoguard.agents import (
    LLMTimeoutError,
    OfflineStubBackend,
    Planner,
    RawCompletion,
    ReviewAgent,
    ReviewPipeline,
    Reviewer,
    composite_prompt_hash,
    load_schema,
    materialize_workspace,
)
from repoguard.agents.offline import _extract_untrusted_payload
from repoguard.cli import app
from repoguard.eval.dataset import Dataset, load_dataset
from repoguard.eval.runner import run_agent_eval
from repoguard.tools import InProcessToolGateway, RepoGuardTools

ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = ROOT / "eval" / "cases.jsonl"
REPORT_SCHEMA = load_schema("report.schema.json")
REPORT_VALIDATOR = Draft202012Validator(REPORT_SCHEMA, format_checker=FormatChecker())


def _load_cases(*case_ids: str):
    dataset = load_dataset(DATASET_PATH)
    by_id = {case.id: case for case in dataset.cases}
    return dataset, [by_id[case_id] for case_id in case_ids]


def _review_case(case, tmp_path: Path, backend, *, max_findings: int | None = None):
    workspace = materialize_workspace(case.diff, tmp_path / f"workspace-{case.id}")
    tools = RepoGuardTools(workspace, cache_dir=tmp_path / f"cache-{case.id}")
    gateway = InProcessToolGateway(tools)
    planner = Planner(backend)
    reviewer = Reviewer(backend, gateway)
    pipeline = ReviewPipeline(reviewer)
    agent = ReviewAgent(planner, pipeline)
    result = agent.review(
        case.diff,
        repo=case.repo_url,
        base_sha=case.base_sha,
        head_sha=case.head_sha,
        max_findings=max_findings,
    )
    return result, gateway


def _assert_report_schema(report: dict) -> None:
    errors = sorted(REPORT_VALIDATOR.iter_errors(report), key=lambda error: list(error.absolute_path))
    assert not errors, [error.message for error in errors]


def test_offline_agent_pipeline_on_dev_case_produces_schema_valid_report(tmp_path):
    _, [case] = _load_cases("d-pos-10")
    result, _ = _review_case(case, tmp_path, OfflineStubBackend())
    report = result.report
    _assert_report_schema(report)

    assert report["status"] == "completed"
    assert report["degraded"] is False
    assert report["degrade_reason"] is None
    assert report["model"]["provider"] == "offline-stub"
    assert report["model"]["name"] == "deterministic-offline-stub"
    assert report["prompt_hash"] == composite_prompt_hash(
        result.planner_prompt_hash, result.reviewer_prompt_hash
    )
    assert result.planner_prompt_hash != result.reviewer_prompt_hash
    assert len(report["findings"]) == 2
    assert report["summary"]["counts_by_severity"]["MEDIUM"] + report["summary"]["counts_by_severity"]["HIGH"] >= 2
    assert len(report["summary"]["top_findings"]) <= 3
    assert report["metrics"]["candidates"] == 2
    assert report["metrics"]["dropped_by_verifier"] == 0
    assert report["metrics"]["llm_calls"] >= 2
    assert report["metrics"]["cost_cny"] == 0.0
    assert report["metrics"]["token_in"] == 0 and report["metrics"]["token_out"] == 0

    stats = result.eval_stats()
    assert stats["case_id"] is None
    assert stats["candidate_count"] == 2
    assert stats["planner"]["source"] == "llm"
    assert stats["structured"]["tasks"] == 2
    assert stats["structured"]["first_pass_legal"] == 2
    assert stats["structured"]["final_legal"] == 2
    assert stats["structured"]["final_legal_rate"] == 1.0
    assert stats["timeout_or_budget"] is False
    assert stats["reporter_audit"]["input_finding_count"] == 2

    json_path, md_path = result.write(tmp_path / "out")
    written = json.loads(json_path.read_text(encoding="utf-8"))
    assert written == report
    markdown = md_path.read_text(encoding="utf-8")
    for needle in [
        "# RepoGuard 审查报告",
        "## 摘要",
        "### Top 3 优先处理",
        "## 审查发现",
        "- 位置:",
        "- 级别:",
        "- 置信度:",
        "- 证据:",
        "- 证据引用:",
        "- 建议:",
        "offline-stub / deterministic-offline-stub",
    ]:
        assert needle in markdown, needle


def test_reviewer_tool_call_runs_against_materialized_workspace(tmp_path):
    _, [case] = _load_cases("d-pos-10")

    class ToolFirstBackend(OfflineStubBackend):
        def __init__(self):
            self.tool_requested = False
            super().__init__()

        def _invoke_provider(self, messages, *, response_format, temperature, max_tokens, timeout):
            system_text = "\n".join(
                str(message.get("content", "")) for message in messages if message.get("role") == "system"
            )
            user_messages = [message for message in messages if message.get("role") == "user"]
            payload = (
                _extract_untrusted_payload(str(user_messages[0].get("content", "")))
                if user_messages
                else {}
            )
            is_planner = "审查规划器" in system_text or payload.get("task") == "plan_candidates"
            if not is_planner and len(user_messages) == 1 and not self.tool_requested:
                self.tool_requested = True
                candidate = payload["candidates"][0]
                action = {
                    "tool_calls": [
                        {
                            "tool": "read_file",
                            "arguments": {
                                "path": candidate["file_path"],
                                "start": 1,
                                "end": 3,
                            },
                        }
                    ]
                }
                return RawCompletion(json.dumps(action, ensure_ascii=False), token_in=0, token_out=0)
            return super()._invoke_provider(
                messages,
                response_format=response_format,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
            )

    backend = ToolFirstBackend()
    result, gateway = _review_case(case, tmp_path, backend)
    _assert_report_schema(result.report)
    assert result.report["status"] == "completed"
    assert len(result.report["findings"]) == 2
    assert result.report["metrics"]["llm_calls"] == 3
    assert gateway.call_count == 1
    assert gateway.call_log[0].tool == "read_file"
    assert gateway.call_log[0].ok is True
    workspace = tmp_path / "workspace-d-pos-10"
    assert (workspace / case.labels[0].file_path).is_file()


def test_agent_report_degrades_on_planner_and_reviewer_timeouts(tmp_path):
    _, [case] = _load_cases("d-pos-10")

    class TimeoutBackend(OfflineStubBackend):
        def __init__(self):
            super().__init__(provider="timeout-fake", model="fail-small", max_retries=0)

        def _invoke_provider(self, messages, *, response_format, temperature, max_tokens, timeout):
            raise LLMTimeoutError("provider call timed out after 1s")

    result, _ = _review_case(case, tmp_path, TimeoutBackend())
    report = result.report
    _assert_report_schema(report)

    assert report["status"] == "degraded"
    assert report["degraded"] is True
    assert report["degrade_reason"] is not None
    assert "planner_degraded" in report["degrade_reason"]
    assert "timeout" in report["degrade_reason"]
    assert "all_batches_failed" in report["degrade_reason"]
    assert len(report["findings"]) == 2
    assert all(item["source"] == "fallback" for item in report["findings"])

    stats = result.eval_stats()
    assert stats["planner"]["source"] == "heuristic"
    assert stats["planner"]["degraded"] is True
    assert stats["used_fallback"] is True
    assert stats["structured"]["tasks"] == 2
    assert stats["structured"]["first_pass_legal"] == 0
    assert stats["structured"]["final_legal"] == 0
    assert stats["structured"]["finally_illegal"] == 2
    assert stats["structured"]["first_pass_rate"] == 0.0
    assert stats["structured"]["final_legal_rate"] == 0.0
    assert stats["structured"]["failure_reasons"] == {"transport_timeout": 2}
    assert stats["timeout_or_budget"] is True
    assert "llm_timeout" in stats["timeout_or_budget_reasons"]
    assert "planner_timeout" in stats["timeout_or_budget_reasons"]
    assert "降级/截断提示" in result.markdown
    assert "timeout" in result.markdown


def test_verifier_dropped_finding_is_excluded_from_report_and_disclosed_in_eval(tmp_path):
    dataset, [case] = _load_cases("d-pos-10")
    tiny_dataset = Dataset(path=dataset.path, cases=(case,), sha256=dataset.sha256)

    class FabricatingBackend(OfflineStubBackend):
        def _reviewer_output(self, payload):
            output = super()._reviewer_output(payload)
            if output["findings"]:
                output["findings"][0]["evidence_refs"][0]["quote"] = "完全不存在于源码中的伪造证据"
            return output

    def agent_runner(item):
        result, _ = _review_case(item, tmp_path, FabricatingBackend())
        return result

    report = run_agent_eval(
        tiny_dataset,
        "dev",
        agent_runner=agent_runner,
        run_id="run-agent-drop",
        created_at="2026-12-20T00:00:00Z",
        code_version="abc1234",
        prediction_source="agent_offline_stub",
    )
    diagnostics = report["diagnostics"]
    assert diagnostics["verifier_applicable"] is True
    assert diagnostics["dropped_by_verifier"] >= 1
    assert diagnostics["dropped_by_verifier_reasons"].get("evidence_quote_mismatch", 0) >= 1
    assert diagnostics["dropped_by_verifier_typical"]
    assert report["failure_analysis"]["verifier_dropped_typical"]
    assert diagnostics["schema_valid_rate_first"] == 1.0
    assert diagnostics["schema_valid_rate_final"] == 1.0

    case_report = report["cases"][0]
    assert case_report["case_id"] == "d-pos-10"
    assert case_report["agent_stats"]["dropped_by_verifier"] >= 1
    assert case_report["agent_stats"]["dropped_reasons"].get("evidence_quote_mismatch", 0) >= 1
    assert all(
        "完全不存在于源码中的伪造证据" not in ref["quote"]
        for finding in case_report["findings"]
        for ref in finding.get("evidence_refs", [])
    )

    markdown = __import__("repoguard.eval.report", fromlist=["render_markdown"]).render_markdown(report)
    assert "dropped_by_verifier" in markdown
    assert "evidence_quote_mismatch" in markdown
    assert "典型 verifier dropped case" in markdown


def test_run_agent_eval_records_case_failure_and_continues(tmp_path):
    dataset, cases = _load_cases("d-pos-10", "d-neg-01")
    tiny_dataset = Dataset(path=dataset.path, cases=tuple(cases), sha256=dataset.sha256)

    def agent_runner(case):
        if case.id == "d-pos-10":
            raise RuntimeError("boom")
        result, _ = _review_case(case, tmp_path, OfflineStubBackend())
        return result

    report = run_agent_eval(
        tiny_dataset,
        "dev",
        agent_runner=agent_runner,
        run_id="run-agent-fail",
        created_at="2026-12-20T00:00:00Z",
        code_version="abc1234",
        prediction_source="agent_offline_stub",
    )
    assert report["metadata"]["mode"] == "agent"
    assert report["metadata"]["prediction_source"] == "agent_offline_stub"
    assert report["diagnostics"]["failed_case_count"] == 1
    assert report["diagnostics"]["harness_failed_cases"] == 1
    assert report["diagnostics"]["failed_cases"] == [
        {"case_id": "d-pos-10", "error": "RuntimeError: boom"}
    ]
    assert report["scopes"]["with_synthetic"]["summary"]["fn"] == 2
    assert report["scopes"]["with_synthetic"]["summary"]["failed_cases"] == 1
    by_id = {item["case_id"]: item for item in report["cases"]}
    assert by_id["d-pos-10"]["failed"] is True
    assert by_id["d-pos-10"]["findings"] == []
    assert by_id["d-pos-10"]["agent_stats"]["harness_failed"] is True
    assert by_id["d-neg-01"]["failed"] is False
    assert by_id["d-neg-01"]["agent_stats"]["structured"]["tasks"] == 0
    assert report["metadata"]["model"]["name"] == "deterministic-offline-stub"
    assert isinstance(report["cost"]["total_cost_cny"], float)


def test_cli_eval_agent_offline_on_val_writes_reports(tmp_path):
    out_json = tmp_path / "agent" / "report.json"
    out_md = tmp_path / "agent" / "report.md"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "eval",
            "--dataset",
            str(DATASET_PATH),
            "--split",
            "val",
            "--mode",
            "agent",
            "--agent-backend",
            "offline",
            "--output",
            str(out_json),
            "--markdown-output",
            str(out_md),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["metadata"]["mode"] == "agent"
    assert report["metadata"]["prediction_source"] == "agent_offline_stub"
    assert report["metadata"]["model"]["provider"] == "offline-stub"
    assert report["metadata"]["model"]["name"] == "deterministic-offline-stub"
    assert report["diagnostics"]["failed_case_count"] == 0
    assert report["diagnostics"]["verifier_applicable"] is True
    assert report["diagnostics"]["schema_applicable"] is True
    assert report["diagnostics"]["schema_valid_rate_first"] == 1.0
    assert report["diagnostics"]["schema_valid_rate_final"] == 1.0
    assert report["diagnostics"]["structured_tasks"] > 0
    assert report["cost"]["total_cost_cny"] == 0.0
    assert report["cost"]["llm_calls"] > 0
    assert report["targets"]["schema_valid_rate_final"]["met"] is True
    assert report["targets"]["schema_valid_rate_final"]["actual"] == 1.0
    assert all(case["case_id"].startswith("v-") for case in report["cases"])
    assert all("agent_stats" in case for case in report["cases"])
    assert report["scopes"]["with_synthetic"]["summary"]["f1"] == 1.0
    markdown = out_md.read_text(encoding="utf-8")
    assert "agent 模式" in markdown
    assert "离线确定性 stub" in markdown
    assert "Schema 合法率（首次/最终）" in markdown
    assert "dropped_by_verifier" in markdown
    assert "典型 verifier dropped case" in markdown
