"""T3-6 端到端编排：规则候选 → Planner → Reviewer/Verifier → Reporter。

在既有 T3-1~T3-5 组件之上只做轻量编排与指标合并，不改变各组件契约：
- 规则在 ParsedDiff 的 head 重构上产出候选；
- Planner 失败/降级会显式并入最终报告的 degraded 字段；
- Reviewer/Verifier 的指标与 Planner 的 LLM 用量合并进 report.metrics；
- Reporter 输出严格符合 report.schema.json 的报告；
- 提供 ``eval_stats`` 供 agent 模式评测聚合 Schema/丢弃/降级/超时诊断。
"""

from __future__ import annotations

import copy
import hashlib
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..ingest.diff_parser import ParsedDiff
from ..ingest.guards import canonical_repo_path
from ..models import RULE_CATALOG
from ..rules.base import Candidate
from ..rules.engine import run_rules
from .planner import Planner, PlannerResult
from .reporter import Reporter, write_report_files
from .reviewer import Reviewer
from .verifier import FileSnapshot, ReviewPipeline, ReviewRunResult

_REPO_ROOT_SAFE_ERROR = "refusing to materialize path outside workspace: {path}"


def composite_prompt_hash(planner_prompt_hash: str, reviewer_prompt_hash: str) -> str:
    """把 Planner 与 Reviewer 的 Prompt hash 合成为报告中的单一可追溯 hash。"""
    payload = f"planner:{planner_prompt_hash}\nreviewer:{reviewer_prompt_hash}".encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def materialize_workspace(parsed_diff: ParsedDiff, root: str | Path) -> Path:
    """把 diff 的 head 侧重构文本写入隔离目录，供只读工具/索引使用（不执行任何代码）。"""
    workspace = Path(root).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    workspace_resolved = workspace.resolve()
    snapshot = FileSnapshot.from_parsed_diff(parsed_diff)
    for raw_path, lines in sorted(snapshot.files.items()):
        path = canonical_repo_path(raw_path)
        target = (workspace_resolved / path).resolve()
        if workspace_resolved not in target.parents:
            raise ValueError(_REPO_ROOT_SAFE_ERROR.format(path=raw_path))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return workspace_resolved


def _usage_snapshot(backend: Any) -> dict[str, Any]:
    if backend is None or not hasattr(backend, "usage_summary"):
        return {"llm_calls": 0, "token_in": 0, "token_out": 0, "cost_cny": 0.0, "schema_failures": 0}
    try:
        usage = backend.usage_summary()
    except Exception:  # 防御性兜底：统计失败不影响主流程
        return {"llm_calls": 0, "token_in": 0, "token_out": 0, "cost_cny": 0.0, "schema_failures": 0}
    return {
        "llm_calls": int(usage.llm_calls),
        "token_in": int(usage.token_in),
        "token_out": int(usage.token_out),
        "cost_cny": float(usage.cost_cny),
        "schema_failures": int(usage.schema_failures),
    }


def _usage_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "llm_calls": max(0, int(after["llm_calls"]) - int(before["llm_calls"])),
        "token_in": max(0, int(after["token_in"]) - int(before["token_in"])),
        "token_out": max(0, int(after["token_out"]) - int(before["token_out"])),
        "cost_cny": round(max(0.0, float(after["cost_cny"]) - float(before["cost_cny"])), 8),
        "schema_failures": max(0, int(after["schema_failures"]) - int(before["schema_failures"])),
    }


def _planner_failure_reason(reason: str) -> str:
    lowered = (reason or "").lower()
    if "timeout" in lowered:
        return "transport_timeout"
    if lowered.startswith("invalid_planner_output") or "schema" in lowered:
        return "schema_or_parse"
    if lowered.startswith("llm_error"):
        return "transport_error"
    return "planner_error"


@dataclass(frozen=True)
class AgentReviewResult:
    report: dict[str, Any]
    markdown: str
    run_result: ReviewRunResult
    plan_result: PlannerResult
    candidates: tuple[Candidate, ...]
    snapshot: FileSnapshot
    planner_prompt_hash: str
    reviewer_prompt_hash: str
    prompt_hash: str
    reporter_audit: dict[str, Any]

    def eval_stats(self) -> dict[str, Any]:
        run = self.run_result
        plan = self.plan_result
        report = self.report
        metrics = report["metrics"]

        tasks = 0
        first_legal = 0
        final_legal = 0
        retry_legal = 0
        finally_illegal = 0
        failure_reasons: Counter[str] = Counter()

        planner_attempted = plan.candidate_count > 0 and not plan.reason.startswith(
            "planner_capacity_exceeded"
        )
        if planner_attempted:
            tasks += 1
            if plan.source == "llm":
                first_legal += 1
                final_legal += 1
            else:
                finally_illegal += 1
                failure_reasons[_planner_failure_reason(plan.reason)] += 1

        for outcome in run.batches:
            attempts = outcome.batch_results
            if not attempts:
                continue
            tasks += 1
            first = attempts[0]
            first_ok = first.output is not None and not first.schema_failure
            if first_ok:
                first_legal += 1
            final_ok = any(
                result.output is not None and not result.schema_failure for result in attempts
            )
            if final_ok:
                final_legal += 1
                if not first_ok:
                    retry_legal += 1
            else:
                finally_illegal += 1
                last = attempts[-1]
                if last.schema_failure:
                    reason = "schema_or_parse"
                elif last.error_code.upper().startswith("LLM_TIMEOUT"):
                    reason = "transport_timeout"
                elif last.error_code.upper().startswith("LLM_"):
                    reason = "transport_error"
                else:
                    reason = (last.error_code or "reviewer_failed").lower()
                failure_reasons[reason] += 1

        dropped_reasons: Counter[str] = Counter()
        dropped_details: list[dict[str, Any]] = []
        for item in run.dropped:
            for code in item.reason_codes:
                dropped_reasons[code] += 1
            dropped_details.append(item.to_dict())

        degrade_reason = report.get("degrade_reason") or ""
        timeout_reasons: list[str] = []
        lowered_reason = degrade_reason.lower()
        if "budget" in lowered_reason:
            timeout_reasons.append("budget_exhausted")
        if "timeout" in lowered_reason or "timed out" in lowered_reason:
            timeout_reasons.append("llm_timeout")
        if "truncated" in lowered_reason:
            timeout_reasons.append("tool_budget_truncated")
        if "failed" in lowered_reason:
            timeout_reasons.append("batch_or_planner_failed")
        if plan.degraded and plan.reason:
            lowered_plan = plan.reason.lower()
            if "timeout" in lowered_plan:
                timeout_reasons.append("planner_timeout")
            elif lowered_plan.startswith("llm_error") or lowered_plan.startswith("planner_error"):
                timeout_reasons.append("planner_error")
        if any(item.truncated for item in run.batches) and "tool_budget_truncated" not in timeout_reasons:
            timeout_reasons.append("tool_budget_truncated")
        timeout_reasons = list(dict.fromkeys(timeout_reasons))

        first_rate = (first_legal / tasks) if tasks else None
        final_rate = (final_legal / tasks) if tasks else None
        return {
            "case_id": None,
            "report_run_id": report.get("run_id"),
            "findings_count": len(report.get("findings", [])),
            "status": report.get("status"),
            "degraded": bool(report.get("degraded")),
            "degrade_reason": report.get("degrade_reason"),
            "candidate_count": len(self.candidates),
            "planned_candidate_count": run.planned_candidate_count,
            "reviewed_candidate_count": run.reviewed_candidate_count,
            "unreviewed_candidate_count": run.unreviewed_candidate_count,
            "used_fallback": bool(run.used_fallback),
            "dropped_by_verifier": len(run.dropped),
            "dropped_reasons": dict(sorted(dropped_reasons.items())),
            "dropped_details": dropped_details,
            "planner": {
                "source": plan.source,
                "degraded": bool(plan.degraded),
                "reason": plan.reason,
                "candidate_count": plan.candidate_count,
                "planned_candidate_count": plan.planned_candidate_count,
                "omitted_candidate_ids": list(plan.omitted_candidate_ids),
                "prompt_hash": self.planner_prompt_hash,
            },
            "structured": {
                "tasks": tasks,
                "first_pass_legal": first_legal,
                "final_legal": final_legal,
                "retry_legal": retry_legal,
                "finally_illegal": finally_illegal,
                "first_pass_rate": first_rate,
                "final_legal_rate": final_rate,
                "failure_reasons": dict(sorted(failure_reasons.items())),
            },
            "llm": {
                "calls": int(metrics["llm_calls"]),
                "token_in": int(metrics["token_in"]),
                "token_out": int(metrics["token_out"]),
                "cost_cny": float(metrics["cost_cny"]),
            },
            "latency_ms": int(metrics["latency_ms"]),
            "model": copy.deepcopy(report["model"]),
            "prompt_hash": report["prompt_hash"],
            "timeout_or_budget": bool(timeout_reasons),
            "timeout_or_budget_reasons": timeout_reasons,
            "reporter_audit": copy.deepcopy(self.reporter_audit),
        }

    def write(self, output_dir: str | Path) -> tuple[Path, Path]:
        """写出 report.json 与 report.md 到指定目录。"""
        return write_report_files(self.report, output_dir)

    def to_dict(self) -> dict[str, Any]:
        return {
            "report": copy.deepcopy(self.report),
            "markdown": self.markdown,
            "run_result": self.run_result.to_dict(),
            "plan_result": self.plan_result.to_dict(),
            "candidates": [candidate.to_prediction().to_finding() for candidate in self.candidates],
            "planner_prompt_hash": self.planner_prompt_hash,
            "reviewer_prompt_hash": self.reviewer_prompt_hash,
            "prompt_hash": self.prompt_hash,
            "stats": self.eval_stats(),
        }


class ReviewAgent:
    """端到端确定性编排器；真实 LLM 或离线 stub 均通过注入的 backend 驱动。"""

    def __init__(
        self,
        planner: Planner,
        pipeline: ReviewPipeline,
        reporter: Reporter | None = None,
    ) -> None:
        self.planner = planner
        self.pipeline = pipeline
        self.reporter = reporter or Reporter()

    def _planner_usage(
        self,
        before: Mapping[str, Any],
        plan_result: PlannerResult,
    ) -> dict[str, Any]:
        backend = getattr(self.planner, "backend", None)
        if backend is not None and hasattr(backend, "usage_summary"):
            return _usage_delta(before, _usage_snapshot(backend))
        response = plan_result.llm_response
        if response is None:
            return {"llm_calls": 0, "token_in": 0, "token_out": 0, "cost_cny": 0.0, "schema_failures": 0}
        return {
            "llm_calls": 1,
            "token_in": int(response.token_in),
            "token_out": int(response.token_out),
            "cost_cny": float(response.cost_cny),
            "schema_failures": 0,
        }

    def review(
        self,
        parsed_diff: ParsedDiff,
        *,
        repo: str,
        base_sha: str,
        head_sha: str,
        candidates: Sequence[Candidate] | None = None,
        run_id: str | None = None,
        created_at: str | None = None,
        max_findings: int | None = None,
    ) -> AgentReviewResult:
        started = time.perf_counter()
        candidate_list = list(candidates) if candidates is not None else run_rules(parsed_diff)
        snapshot = FileSnapshot.from_parsed_diff(parsed_diff)
        planner_backend = getattr(self.planner, "backend", None)
        usage_before_plan = _usage_snapshot(planner_backend)
        plan_result = self.planner.plan(candidate_list)
        planner_usage = self._planner_usage(usage_before_plan, plan_result)
        run_result = self.pipeline.review(candidate_list, plan=plan_result, files=snapshot)
        elapsed_ms = max(run_result.metrics.get("latency_ms", 0), int((time.perf_counter() - started) * 1000.0))

        metrics = dict(run_result.metrics)
        metrics["llm_calls"] = int(metrics.get("llm_calls", 0)) + int(planner_usage["llm_calls"])
        metrics["token_in"] = int(metrics.get("token_in", 0)) + int(planner_usage["token_in"])
        metrics["token_out"] = int(metrics.get("token_out", 0)) + int(planner_usage["token_out"])
        metrics["cost_cny"] = round(
            float(metrics.get("cost_cny", 0.0)) + float(planner_usage["cost_cny"]), 8
        )
        metrics["schema_failures"] = int(metrics.get("schema_failures", 0)) + int(
            planner_usage["schema_failures"]
        )
        metrics["latency_ms"] = int(elapsed_ms)

        reasons: list[str] = []
        if plan_result.degraded and plan_result.reason:
            reasons.append(f"planner_degraded: {plan_result.reason}")
        if run_result.degraded and run_result.degrade_reason:
            reasons.append(run_result.degrade_reason)
        effective_degraded = bool(plan_result.degraded or run_result.degraded)
        if run_result.status == "failed":
            effective_status = "failed"
            if not effective_degraded:
                effective_degraded = True
                reasons.append("run_failed: reviewer pipeline returned failed status")
        else:
            effective_status = "degraded" if effective_degraded else "completed"
        effective_reason = "; ".join(reasons)[:1200] if effective_degraded else None

        model = dict(run_result.model)
        if plan_result.llm_response is not None:
            if not model.get("name") or model.get("name") == "unknown":
                model["name"] = plan_result.llm_response.model or model.get("name")
            if not model.get("provider") or model.get("provider") == "unknown":
                model["provider"] = plan_result.llm_response.provider or model.get("provider")
        reviewer_prompt_hash = str(run_result.prompt_hash or self.pipeline.reviewer.prompt_hash)
        planner_prompt_hash = str(plan_result.prompt_hash or self.planner.prompt_hash)
        prompt_hash = composite_prompt_hash(planner_prompt_hash, reviewer_prompt_hash)
        merged_run = replace(
            run_result,
            status=effective_status,
            degraded=effective_degraded,
            degrade_reason=effective_reason,
            metrics=metrics,
            model=model,
            prompt_hash=prompt_hash,
        )

        report = self.reporter.build_report(
            merged_run,
            repo=repo,
            base_sha=base_sha,
            head_sha=head_sha,
            run_id=run_id,
            created_at=created_at,
            max_findings=max_findings,
        )
        markdown = self.reporter.render_markdown(report)
        return AgentReviewResult(
            report=report,
            markdown=markdown,
            run_result=merged_run,
            plan_result=plan_result,
            candidates=tuple(candidate_list),
            snapshot=snapshot,
            planner_prompt_hash=planner_prompt_hash,
            reviewer_prompt_hash=reviewer_prompt_hash,
            prompt_hash=prompt_hash,
            reporter_audit=self.reporter.last_audit,
        )


def run_agent_review(
    parsed_diff: ParsedDiff,
    *,
    backend: Any,
    repo: str,
    base_sha: str,
    head_sha: str,
    candidates: Sequence[Candidate] | None = None,
    allowed_rules: Sequence[str] | None = None,
    max_findings: int | None = None,
    run_id: str | None = None,
    created_at: str | None = None,
) -> AgentReviewResult:
    """在隔离临时 workspace 中执行一次完整审查（CLI/API 共用入口）。

    不会读取调用方指定的任意服务器路径；只把 ``parsed_diff`` 的 head 侧重构文本
    写入临时目录供只读工具索引/检索，结束后清理。
    """
    from ..tools import InProcessToolGateway, RepoGuardTools

    candidate_list = list(candidates) if candidates is not None else run_rules(parsed_diff)
    if allowed_rules is not None:
        allowed = tuple(allowed_rules)
        unknown = [rule_id for rule_id in allowed if rule_id not in RULE_CATALOG]
        if unknown:
            raise ValueError(f"unknown rule id(s): {unknown}")
        allowed_set = set(allowed)
        candidate_list = [item for item in candidate_list if item.rule_id in allowed_set]

    with tempfile.TemporaryDirectory(prefix="repoguard-review-") as temp_dir:
        root = Path(temp_dir)
        workspace = materialize_workspace(parsed_diff, root / "workspace")
        tools = RepoGuardTools(workspace, cache_dir=root / "cache")
        gateway = InProcessToolGateway(tools)
        retriever = None
        try:
            from ..retrieval.scan_context import build_hybrid_retriever, retrieval_context_enabled

            if retrieval_context_enabled():
                retriever = build_hybrid_retriever(tools.index)
        except Exception:  # noqa: BLE001 - 检索初始化失败降级为无检索上下文
            retriever = None
        planner = Planner(backend)
        reviewer = Reviewer(backend, gateway, retriever=retriever)
        pipeline = ReviewPipeline(reviewer)
        agent = ReviewAgent(planner, pipeline)
        return agent.review(
            parsed_diff,
            repo=repo,
            base_sha=base_sha,
            head_sha=head_sha,
            candidates=candidate_list,
            run_id=run_id,
            created_at=created_at,
            max_findings=max_findings,
        )


__all__ = [
    "AgentReviewResult",
    "ReviewAgent",
    "composite_prompt_hash",
    "materialize_workspace",
    "run_agent_review",
]
