"""统一扫描执行器：规则快扫与可选 Agent 复核、逐行状态与安全事件。"""

from __future__ import annotations

import copy
import hashlib
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..agents.orchestrator import composite_prompt_hash
from ..agents.planner import Planner, PlannerResult
from ..agents.prompts import load_prompt_template
from ..agents.reporter import Reporter
from ..agents.reviewer import Reviewer, ReviewerBatchResult
from ..agents.verifier import (
    DroppedFinding,
    EvidenceVerifier,
    FileSnapshot,
    ReviewPipeline,
    ReviewRunResult,
    build_rule_fallback_findings,
)
from ..index.java_ast import parse_java
from ..ingest.guards import canonical_repo_path
from ..models import RULE_CATALOG
from ..rules.base import Candidate, FileContext, RuleContext
from ..rules.engine import run_rules_on_context
from .models import (
    SCAN_MODES,
    FileProgress,
    LineState,
    ScanError,
    ScanSnapshot,
    ScanStats,
    compute_stats,
)

_RULES_PROMPT_HASH = "sha256:" + hashlib.sha256(b"repoguard-scan-rules-v1").hexdigest()
_DEFAULT_FINDINGS = 20


@dataclass
class ScanRunResult:
    report: dict[str, Any]
    run_result: ReviewRunResult
    candidates: tuple[Candidate, ...]
    dropped: tuple[DroppedFinding, ...]
    progress: tuple[FileProgress, ...]
    stats: ScanStats
    mode: str
    backend_kind: str
    llm_called: bool
    model: dict[str, Any]
    prompt_hash: str
    timeline: tuple[dict[str, Any], ...]
    reporter_audit: dict[str, Any]
    warnings: tuple[str, ...] = ()

    def stats_dict(self) -> dict[str, Any]:
        payload = self.stats.to_dict()
        payload["mode"] = self.mode
        payload["backend_kind"] = self.backend_kind
        payload["llm_called"] = bool(self.llm_called)
        payload["model"] = copy.deepcopy(self.model)
        payload["prompt_hash"] = self.prompt_hash
        return payload


class _CancellableReviewer:
    """在 Reviewer 每个批次/重试边界检查取消，并转发批次摘要事件。"""

    def __init__(
        self,
        inner: Reviewer,
        *,
        cancel_check: Callable[[], None] | None,
        on_event: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._inner = inner
        self._cancel_check = cancel_check
        self._on_event = on_event

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def backend(self) -> Any:
        return self._inner.backend

    @property
    def prompt_hash(self) -> str:
        return self._inner.prompt_hash

    @property
    def temperature(self) -> float:
        return self._inner.temperature

    def plan_batches(self, candidates: Sequence[Candidate], *, plan: Any | None = None) -> Any:
        return self._inner.plan_batches(candidates, plan=plan)

    def review_batch(self, candidates: Sequence[Candidate], **kwargs: Any) -> ReviewerBatchResult:
        if self._cancel_check is not None:
            self._cancel_check()
        if self._on_event is not None:
            self._on_event(
                "agent_step",
                {
                    "step": "reviewer_batch",
                    "status": "started",
                    "batch_id": str(kwargs.get("batch_id", "")),
                    "file_path": str(kwargs.get("file_path") or (candidates[0].file_path if candidates else "")),
                    "candidate_count": len(candidates),
                    "attempt": int(kwargs.get("attempt", 1)),
                },
            )
        result = self._inner.review_batch(candidates, **kwargs)
        if self._on_event is not None:
            tool_names: list[str] = []
            for record in result.tool_calls:
                tool_names.append(record.tool)
                self._on_event(
                    "agent_step",
                    {
                        "step": "tool_call",
                        "status": "ok" if record.ok else "failed",
                        "batch_id": result.batch_id,
                        "round": record.round,
                        "index": record.index,
                        "tool": record.tool,
                        "allowed": bool(record.allowed),
                        "executed": bool(record.executed),
                        "ok": bool(record.ok),
                        "error_code": record.error_code or "",
                    },
                )
            self._on_event(
                "agent_step",
                {
                    "step": "reviewer_batch",
                    "status": "completed" if result.status != "failed" else "failed",
                    "batch_id": result.batch_id,
                    "file_path": result.file_path,
                    "attempt": result.attempt,
                    "candidate_count": len(candidates),
                    "findings_count": result.findings_count,
                    "tool_calls": len(result.tool_calls),
                    "tool_names": tool_names,
                    "truncated": bool(result.truncated),
                    "limit_reason": result.limit_reason,
                    "error_code": result.error_code or "",
                    "schema_failure": bool(result.schema_failure),
                    "llm_calls": int(result.llm_calls),
                    "token_in": int(result.token_in),
                    "token_out": int(result.token_out),
                    "cost_cny": round(float(result.cost_cny), 8),
                },
            )
        return result


def _usage_snapshot(backend: Any) -> dict[str, float | int]:
    if backend is None or not hasattr(backend, "usage_summary"):
        return {"llm_calls": 0, "token_in": 0, "token_out": 0, "cost_cny": 0.0, "schema_failures": 0}
    try:
        usage = backend.usage_summary()
    except Exception:  # noqa: BLE001 - 统计失败不影响扫描主流程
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


def _backend_model(backend: Any) -> dict[str, Any]:
    provider = str(getattr(backend, "provider", "") or "offline-stub")
    name = str(getattr(backend, "model", "") or "deterministic-offline-stub")
    temperature = getattr(backend, "temperature", 0.0)
    try:
        temp_value = float(temperature)
    except (TypeError, ValueError):
        temp_value = 0.0
    if temp_value != temp_value:
        temp_value = 0.0
    return {"provider": provider, "name": name, "temperature": temp_value}


def _backend_kind(backend: Any) -> str:
    if backend is None:
        return "offline_stub"
    provider = str(getattr(backend, "provider", "") or "").lower()
    if provider == "offline-stub" or "offline" in provider:
        return "offline_stub"
    return "live"


def _base_metrics(candidates: int, dropped: int, latency_ms: int) -> dict[str, Any]:
    return {
        "latency_ms": max(0, int(latency_ms)),
        "candidates": int(candidates),
        "dropped_by_verifier": int(dropped),
        "llm_calls": 0,
        "token_in": 0,
        "token_out": 0,
        "cost_cny": 0.0,
        "schema_failures": 0,
    }


def _mark_range(progress: FileProgress, start: int, end: int, state: str, reason: str = "") -> None:
    if not progress.supported or progress.total_lines <= 0:
        return
    lo = max(1, min(progress.total_lines, int(start)))
    hi = max(lo, min(progress.total_lines, int(end)))
    for line_no in range(lo, hi + 1):
        progress.line_states[line_no] = LineState(state=state, reason=reason)


def _candidate_key(candidate: Candidate) -> tuple[str, str, int, int]:
    return (candidate.rule_id, candidate.file_path, int(candidate.line_start), int(candidate.line_end))


def _matching_keys(
    keys: Sequence[tuple[str, str, int, int]],
    *,
    rule_id: str,
    file_path: str,
    line_start: int,
    line_end: int,
) -> set[tuple[str, str, int, int]]:
    matched: set[tuple[str, str, int, int]] = set()
    for key in keys:
        c_rule, c_path, c_start, c_end = key
        if c_rule != rule_id or c_path != file_path:
            continue
        if line_start <= c_end + 2 and c_start - 2 <= line_end:
            matched.add(key)
    return matched


def _file_progress_payload(progress: FileProgress) -> dict[str, Any]:
    return progress.to_dict(include_line_states=False)


def _safe_event(emit: Callable[[str, Mapping[str, Any]], None] | None, event: str, data: Mapping[str, Any]) -> None:
    if emit is not None:
        emit(event, data)


def _timeline_append(
    timeline: list[dict[str, Any]],
    emit: Callable[[str, Mapping[str, Any]], None] | None,
    payload: dict[str, Any],
) -> None:
    safe = dict(payload)
    timeline.append(safe)
    _safe_event(emit, "agent_step", safe)


def _materialize_snapshot(snapshot: ScanSnapshot, root: Path) -> Path:
    workspace = root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    workspace_resolved = workspace.resolve()
    for item in snapshot.supported_files():
        try:
            rel_path = canonical_repo_path(item.file_path)
        except (ValueError, TypeError):
            continue
        target = (workspace_resolved / rel_path).resolve()
        if workspace_resolved not in target.parents:
            raise ValueError("scan workspace path escaped root")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(item.lines), encoding="utf-8", newline="\n")
    return workspace_resolved


def _fallback_agent_result(
    candidates: Sequence[Candidate],
    *,
    files: FileSnapshot,
    reason: str,
    model: Mapping[str, Any],
    prompt_hash: str,
    reviewed_count: int = 0,
) -> ReviewRunResult:
    findings = build_rule_fallback_findings(candidates, files=files)
    started = time.perf_counter()
    metrics = _base_metrics(len(candidates), 0, int((time.perf_counter() - started) * 1000.0))
    return ReviewRunResult(
        status="degraded",
        degraded=True,
        degrade_reason=reason,
        findings=findings,
        dropped=(),
        batches=(),
        candidate_count=len(candidates),
        planned_candidate_count=len(candidates),
        reviewed_candidate_count=reviewed_count,
        unreviewed_candidate_count=max(0, len(candidates) - reviewed_count),
        used_fallback=True,
        prompt_hash=prompt_hash,
        model=dict(model),
        metrics=metrics,
    )


def _rules_fast_result(
    candidates: Sequence[Candidate],
    *,
    files: FileSnapshot,
    verifier: EvidenceVerifier,
    emit: Callable[[str, Mapping[str, Any]], None] | None,
    timeline: list[dict[str, Any]],
    latency_ms: int,
    max_candidates_omitted: int,
) -> tuple[list[dict[str, Any]], list[DroppedFinding], ReviewRunResult]:
    raw_findings = build_rule_fallback_findings(candidates, files=files)
    accepted: list[dict[str, Any]] = []
    dropped: list[DroppedFinding] = []
    candidate_list = list(candidates)
    for index, raw in enumerate(raw_findings):
        finding = copy.deepcopy(dict(raw))
        if finding.get("source") == "fallback":
            finding["source"] = "rule"
        verdict = verifier.verify_finding(
            finding,
            files=files,
            candidates=candidate_list,
            index=index,
            attempt=1,
        )
        if verdict.valid and verdict.finding is not None:
            accepted.append(verdict.finding)
            _safe_event(
                emit,
                "finding_verified",
                {
                    "rule_id": verdict.finding["rule_id"],
                    "file_path": verdict.finding["file_path"],
                    "line_start": verdict.finding["line_start"],
                    "line_end": verdict.finding["line_end"],
                    "severity": verdict.finding["severity"],
                    "title": verdict.finding["title"],
                    "confidence": verdict.finding["confidence"],
                    "source": verdict.finding["source"],
                },
            )
        else:
            item = verdict.to_dropped(raw, attempt=1)
            dropped.append(item)
            _safe_event(
                emit,
                "finding_rejected",
                {
                    "rule_id": item.rule_id,
                    "file_path": item.file_path,
                    "line_start": item.line_start,
                    "line_end": item.line_end,
                    "reason_codes": list(item.reason_codes),
                },
            )
    _timeline_append(
        timeline,
        emit,
        {
            "step": "rules",
            "status": "completed",
            "candidate_count": len(candidate_list),
            "message": "仅规则扫描/未调用 LLM",
        },
    )
    _timeline_append(
        timeline,
        emit,
        {
            "step": "verifier",
            "status": "completed",
            "accepted_count": len(accepted),
            "dropped_count": len(dropped),
            "reason_codes": [code for item in dropped for code in item.reason_codes],
        },
    )
    degraded = max_candidates_omitted > 0
    reason = (
        f"scan_candidate_limit: max_candidates exceeded, {max_candidates_omitted} candidate(s) omitted"
        if degraded
        else None
    )
    model = {"provider": "rules", "name": "deterministic-rules-engine", "temperature": 0.0}
    run_result = ReviewRunResult(
        status="degraded" if degraded else "completed",
        degraded=degraded,
        degrade_reason=reason,
        findings=tuple(accepted),
        dropped=tuple(dropped),
        batches=(),
        candidate_count=len(candidate_list),
        planned_candidate_count=len(candidate_list),
        reviewed_candidate_count=len(candidate_list),
        unreviewed_candidate_count=0,
        used_fallback=False,
        prompt_hash=_RULES_PROMPT_HASH,
        model=model,
        metrics=_base_metrics(len(candidate_list), len(dropped), latency_ms),
    )
    return accepted, dropped, run_result


def scan_snapshot(
    snapshot: ScanSnapshot,
    *,
    allowed_rules: Sequence[str] | None = None,
    mode: str = "rules_fast",
    max_findings: int = _DEFAULT_FINDINGS,
    backend: Any | None = None,
    emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    cancel_check: Callable[[], None] | None = None,
    max_llm_calls: int | None = None,
    max_cost_cny: float | None = None,
) -> ScanRunResult:
    """扫描只读快照：规则快扫或 Agent 复核，返回安全报告与逐行进度。"""
    if mode not in SCAN_MODES:
        raise ScanError("INVALID_SCAN_MODE", "不支持的扫描模式")
    if isinstance(max_findings, bool) or not isinstance(max_findings, int) or max_findings < 1:
        raise ScanError("INVALID_MAX_FINDINGS", "max_findings 必须是正整数")
    started = time.perf_counter()
    timeline: list[dict[str, Any]] = []
    warnings: list[str] = list(snapshot.warnings)
    progress_list: list[FileProgress] = []
    progress_map: dict[str, FileProgress] = {}

    _safe_event(
        emit,
        "scan_started",
        {
            "scan_id": snapshot.scan_id,
            "source": snapshot.source,
            "mode": mode,
            "repo": snapshot.repo,
            "project_root": snapshot.project_root,
            "revision": snapshot.revision,
            "target_scope": snapshot.target_scope,
            "primary_file": snapshot.primary_file,
            "content_hash": snapshot.content_hash,
            "manifest_hash": snapshot.manifest_hash(),
            "is_dirty": bool(snapshot.is_dirty),
            "file_count": len(snapshot.files),
            "supported_file_count": len(snapshot.supported_files()),
            "skipped_file_count": len(snapshot.skipped_files()),
            "allowed_rules": list(allowed_rules) if allowed_rules is not None else None,
        },
    )
    if cancel_check is not None:
        cancel_check()

    # 初始化逐行进度与跳过文件摘要。
    for item in snapshot.files:
        if not item.supported or item.is_skipped:
            progress = FileProgress(
                file_path=item.file_path,
                language=item.language,
                supported=False,
                skip_reason=item.skip_reason or "unsupported",
                content_hash=item.content_hash,
                is_dirty=bool(item.is_dirty),
                total_lines=0,
                target_lines=0,
                checked_lines=0,
                skipped_lines=0,
                status="skipped",
                error=item.error,
            )
            progress_list.append(progress)
            progress_map[item.file_path] = progress
            _safe_event(emit, "file_completed", _file_progress_payload(progress))
            continue
        progress = FileProgress(
            file_path=item.file_path,
            language=item.language,
            supported=True,
            skip_reason=None,
            content_hash=item.content_hash,
            is_dirty=bool(item.is_dirty),
            total_lines=len(item.lines),
            target_lines=len(item.target_lines),
            checked_lines=0,
            skipped_lines=0,
            candidate_count=0,
            confirmed_count=0,
            rejected_count=0,
            status="pending",
        )
        progress_list.append(progress)
        progress_map[item.file_path] = progress

    # 创建规则上下文：实际解析成功的 Java 文件与受支持 Mapper XML。
    contexts: list[FileContext] = []
    for item in snapshot.supported_files():
        if cancel_check is not None:
            cancel_check()
        progress = progress_map[item.file_path]
        progress.status = "scanning"
        _safe_event(
            emit,
            "file_started",
            {
                "file_path": item.file_path,
                "language": item.language,
                "total_lines": len(item.lines),
                "target_lines": len(item.target_lines),
                "is_dirty": bool(item.is_dirty),
                "content_hash": item.content_hash,
            },
        )
        if item.file_path.lower().endswith(".java"):
            try:
                ast = parse_java("\n".join(item.lines), path=item.file_path)
            except Exception:  # noqa: BLE001 - 解析失败按跳过处理，不泄漏源码
                ast = None
            if ast is None or ast.has_error:
                progress.status = "skipped"
                progress.supported = False
                progress.skip_reason = "parse_error"
                progress.checked_lines = 0
                progress.skipped_lines = len(item.target_lines)
                progress.error = "Java 语法解析失败，当前规则无法检查该文件"
                for line_no in item.target_lines:
                    progress.line_states[line_no] = LineState(
                        state="skipped", reason="parse_error"
                    )
                _safe_event(emit, "file_completed", _file_progress_payload(progress))
                continue
            contexts.append(item.to_rule_context(ast))
        else:
            contexts.append(item.to_rule_context(None))

    if cancel_check is not None:
        cancel_check()

    rule_context = RuleContext(files=tuple(contexts))
    all_candidates = run_rules_on_context(rule_context, allowed_rules=allowed_rules)
    max_candidates = snapshot.limits.max_candidates
    kept_candidates = all_candidates[:max_candidates]
    candidate_limit_omitted = max(0, len(all_candidates) - len(kept_candidates))
    if candidate_limit_omitted:
        warnings.append(f"candidate_limit_omitted={candidate_limit_omitted}")

    supported_by_path = {item.file_path: item for item in snapshot.supported_files()}
    file_snapshot = FileSnapshot(
        files={item.file_path: item.lines for item in snapshot.supported_files()},
        added_lines={item.file_path: item.target_lines for item in snapshot.supported_files()},
    )
    candidate_keys_by_file: dict[str, list[tuple[str, str, int, int]]] = {}
    for candidate in kept_candidates:
        progress = progress_map.get(candidate.file_path)
        if progress is None or not progress.supported:
            continue
        key = _candidate_key(candidate)
        candidate_keys_by_file.setdefault(candidate.file_path, []).append(key)
        progress.candidate_count = len(candidate_keys_by_file[candidate.file_path])
        _mark_range(progress, candidate.line_start, candidate.line_end, "candidate")
        spec = RULE_CATALOG.get(candidate.rule_id)
        _safe_event(
            emit,
            "candidate_found",
            {
                "rule_id": candidate.rule_id,
                "file_path": candidate.file_path,
                "line_start": int(candidate.line_start),
                "line_end": int(candidate.line_end),
                "title": candidate.title,
                "severity": spec.severity if spec is not None else "LOW",
                "category": spec.category if spec is not None else "",
                "confidence": float(candidate.confidence),
            },
        )
    for file_path, progress in progress_map.items():
        if progress.supported and file_path in candidate_keys_by_file:
            _safe_event(emit, "file_progress", _file_progress_payload(progress))

    if cancel_check is not None:
        cancel_check()

    verifier = EvidenceVerifier()
    accepted: list[dict[str, Any]] = []
    dropped_list: list[DroppedFinding] = []
    reporter_audit: dict[str, Any] = {}
    run_result: ReviewRunResult

    if mode == "rules_fast":
        accepted, dropped_list, run_result = _rules_fast_result(
            kept_candidates,
            files=file_snapshot,
            verifier=verifier,
            emit=emit,
            timeline=timeline,
            latency_ms=int((time.perf_counter() - started) * 1000.0),
            max_candidates_omitted=candidate_limit_omitted,
        )
        backend_kind = "rules"
        model = dict(run_result.model)
        prompt_hash = run_result.prompt_hash
        llm_called = False
        reporter = Reporter(max_findings=max_findings)
        report = reporter.build_report(
            run_result,
            repo=snapshot.repo,
            base_sha=snapshot.revision or "working-tree",
            head_sha=snapshot.manifest_hash() or snapshot.content_hash or "working-tree",
            created_at=snapshot.created_at or None,
        )
        reporter_audit = reporter.last_audit
        _timeline_append(
            timeline,
            emit,
            {
                "step": "reporter",
                "status": "degraded" if report["degraded"] else "completed",
                "input_finding_count": int(reporter_audit.get("input_finding_count", 0)),
                "dedup_dropped_count": int(reporter_audit.get("dedup_dropped_count", 0)),
                "omitted_by_max_findings": int(reporter_audit.get("omitted_by_max_findings", 0)),
                "truncated": bool(reporter_audit.get("truncated", False)),
                "final_finding_count": len(report["findings"]),
            },
        )
    else:
        backend_kind = _backend_kind(backend)
        planner_prompt_hash = load_prompt_template("planner_v1.md").hash
        reviewer_prompt_hash = load_prompt_template("reviewer_v1.md").hash
        if not kept_candidates:
            # 无候选时不调用任何 LLM/工具。
            model = _backend_model(backend)
            prompt_hash = composite_prompt_hash(planner_prompt_hash, reviewer_prompt_hash)
            run_result = ReviewRunResult(
                status="completed",
                degraded=False,
                degrade_reason=None,
                findings=(),
                dropped=(),
                batches=(),
                candidate_count=0,
                planned_candidate_count=0,
                reviewed_candidate_count=0,
                unreviewed_candidate_count=0,
                used_fallback=False,
                prompt_hash=prompt_hash,
                model=model,
                metrics=_base_metrics(0, 0, int((time.perf_counter() - started) * 1000.0)),
            )
            _timeline_append(
                timeline,
                emit,
                {
                    "step": "planner",
                    "status": "skipped",
                    "message": "无候选；未调用 LLM",
                    "candidate_count": 0,
                },
            )
            _timeline_append(
                timeline,
                emit,
                {
                    "step": "reviewer_batch",
                    "status": "skipped",
                    "message": "无候选；仅规则扫描/未调用 LLM",
                },
            )
            _timeline_append(
                timeline,
                emit,
                {
                    "step": "verifier",
                    "status": "completed",
                    "accepted_count": 0,
                    "dropped_count": 0,
                    "reason_codes": [],
                },
            )
            llm_called = False
            reporter = Reporter(max_findings=max_findings)
            report = reporter.build_report(
                run_result,
                repo=snapshot.repo,
                base_sha=snapshot.revision or "working-tree",
                head_sha=snapshot.manifest_hash() or snapshot.content_hash or "working-tree",
                created_at=snapshot.created_at or None,
            )
            reporter_audit = reporter.last_audit
            _timeline_append(
                timeline,
                emit,
                {
                    "step": "reporter",
                    "status": "completed",
                    "input_finding_count": 0,
                    "dedup_dropped_count": 0,
                    "omitted_by_max_findings": 0,
                    "truncated": False,
                    "final_finding_count": len(report["findings"]),
                },
            )
        else:
            if backend is None:
                raise ScanError(
                    "LLM_NOT_CONFIGURED",
                    "Agent 复核需要可用的 LLM 后端或离线 stub",
                    status_code=503,
                )
            from ..tools import InProcessToolGateway, RepoGuardTools

            model = _backend_model(backend)
            with tempfile.TemporaryDirectory(prefix="repoguard-scan-") as temp_dir:
                root = Path(temp_dir)
                workspace = _materialize_snapshot(snapshot, root)
                tools = RepoGuardTools(workspace, cache_dir=root / "cache")
                gateway = InProcessToolGateway(tools)
                planner = Planner(backend)
                usage_before_plan = _usage_snapshot(backend)
                if cancel_check is not None:
                    cancel_check()
                _timeline_append(
                    timeline,
                    emit,
                    {
                        "step": "planner",
                        "status": "started",
                        "candidate_count": len(kept_candidates),
                    },
                )
                plan_result: PlannerResult = planner.plan(kept_candidates)
                planner_usage = _usage_delta(usage_before_plan, _usage_snapshot(backend))
                if not planner_usage["llm_calls"] and plan_result.llm_response is not None:
                    response = plan_result.llm_response
                    planner_usage = {
                        "llm_calls": 1,
                        "token_in": int(response.token_in),
                        "token_out": int(response.token_out),
                        "cost_cny": float(response.cost_cny),
                        "schema_failures": 0,
                    }
                _timeline_append(
                    timeline,
                    emit,
                    {
                        "step": "planner",
                        "status": "degraded" if plan_result.degraded else "completed",
                        "source": plan_result.source,
                        "degraded": bool(plan_result.degraded),
                        "reason": plan_result.reason,
                        "candidate_count": plan_result.candidate_count,
                        "planned_candidate_count": plan_result.planned_candidate_count,
                        "omitted_count": len(plan_result.omitted_candidate_ids),
                        "groups": [
                            {
                                "group_id": group.group_id,
                                "priority": group.priority,
                                "file_path": group.file_path,
                                "candidate_count": len(group.candidate_ids),
                                "context_budget_tokens": group.context_budget_tokens,
                            }
                            for group in plan_result.groups
                        ],
                        "llm": {
                            "calls": int(planner_usage["llm_calls"]),
                            "token_in": int(planner_usage["token_in"]),
                            "token_out": int(planner_usage["token_out"]),
                            "cost_cny": float(planner_usage["cost_cny"]),
                        },
                    },
                )
                if cancel_check is not None:
                    cancel_check()

                inner_reviewer = Reviewer(backend, gateway)
                reviewer_prompt_hash = inner_reviewer.prompt_hash
                planner_prompt_hash = planner.prompt_hash

                reviewer_budget: float | None = None
                if max_cost_cny is not None:
                    reviewer_budget = max(0.0, float(max_cost_cny) - float(planner_usage["cost_cny"]))
                remaining_calls: int | None = None
                if max_llm_calls is not None:
                    remaining_calls = int(max_llm_calls) - int(planner_usage["llm_calls"])

                if max_llm_calls is not None and remaining_calls is not None and remaining_calls <= 0:
                    reason = (
                        f"budget_exhausted: max_llm_calls={max_llm_calls} reached before reviewer; "
                        "deterministic rule fallback applied"
                    )
                    run_result = _fallback_agent_result(
                        kept_candidates,
                        files=file_snapshot,
                        reason=reason,
                        model=_backend_model(backend),
                        prompt_hash=composite_prompt_hash(planner_prompt_hash, reviewer_prompt_hash),
                    )
                    _timeline_append(
                        timeline,
                        emit,
                        {
                            "step": "reviewer_batch",
                            "status": "skipped",
                            "message": "预算已用尽；规则降级",
                            "reason": reason,
                        },
                    )
                else:
                    def _record_agent_event(_event: str, _data: Mapping[str, Any]) -> None:
                        timeline.append(dict(_data))
                        _safe_event(emit, _event, _data)

                    wrapped_reviewer = _CancellableReviewer(
                        inner_reviewer,
                        cancel_check=cancel_check,
                        on_event=_record_agent_event,
                    )
                    pipeline = ReviewPipeline(
                        wrapped_reviewer,
                        verifier=verifier,
                        max_llm_calls=remaining_calls if remaining_calls is not None and remaining_calls > 0 else None,
                        max_cost_cny=reviewer_budget,
                    )
                    run_result = pipeline.review(
                        kept_candidates,
                        plan=plan_result,
                        files=file_snapshot,
                    )
                if cancel_check is not None:
                    cancel_check()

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
            metrics["latency_ms"] = max(
                int(metrics.get("latency_ms", 0)),
                int((time.perf_counter() - started) * 1000.0),
            )
            reasons: list[str] = []
            if plan_result.degraded and plan_result.reason:
                reasons.append(f"planner_degraded: {plan_result.reason}")
            if run_result.degraded and run_result.degrade_reason:
                reasons.append(run_result.degrade_reason)
            if candidate_limit_omitted:
                reasons.append(
                    f"scan_candidate_limit: max_candidates exceeded, {candidate_limit_omitted} candidate(s) omitted"
                )
            effective_degraded = bool(plan_result.degraded or run_result.degraded or candidate_limit_omitted)
            if run_result.status == "failed":
                effective_status = "failed"
                if not effective_degraded:
                    effective_degraded = True
                    reasons.append("run_failed: reviewer pipeline returned failed status")
            else:
                effective_status = "degraded" if effective_degraded else "completed"
            effective_reason = "; ".join(reasons)[:1200] if effective_degraded else None
            merged_model = dict(run_result.model)
            if plan_result.llm_response is not None:
                if not merged_model.get("name") or merged_model.get("name") == "unknown":
                    merged_model["name"] = plan_result.llm_response.model or merged_model.get("name")
                if not merged_model.get("provider") or merged_model.get("provider") == "unknown":
                    merged_model["provider"] = plan_result.llm_response.provider or merged_model.get("provider")
            prompt_hash = composite_prompt_hash(planner_prompt_hash, reviewer_prompt_hash)
            merged_run = replace(
                run_result,
                status=effective_status,
                degraded=effective_degraded,
                degrade_reason=effective_reason,
                metrics=metrics,
                model=merged_model,
                prompt_hash=prompt_hash,
            )
            llm_called = bool(
                int(metrics.get("llm_calls", 0)) > 0 or plan_result.source == "llm"
            )
            accepted = list(merged_run.findings)
            dropped_list = list(merged_run.dropped)

            dropped_codes: Counter[str] = Counter()
            for item in dropped_list:
                for code in item.reason_codes:
                    dropped_codes[code] += 1
                _safe_event(
                    emit,
                    "finding_rejected",
                    {
                        "rule_id": item.rule_id,
                        "file_path": item.file_path,
                        "line_start": item.line_start,
                        "line_end": item.line_end,
                        "reason_codes": list(item.reason_codes),
                    },
                )
            for finding in accepted:
                _safe_event(
                    emit,
                    "finding_verified",
                    {
                        "rule_id": finding["rule_id"],
                        "file_path": finding["file_path"],
                        "line_start": finding["line_start"],
                        "line_end": finding["line_end"],
                        "severity": finding["severity"],
                        "title": finding["title"],
                        "confidence": finding["confidence"],
                        "source": finding["source"],
                    },
                )
            _timeline_append(
                timeline,
                emit,
                {
                    "step": "verifier",
                    "status": "completed",
                    "accepted_count": len(accepted),
                    "dropped_count": len(dropped_list),
                    "reason_codes": sorted(dropped_codes),
                    "reason_counts": dict(sorted(dropped_codes.items())),
                },
            )
            reporter = Reporter(max_findings=max_findings)
            report = reporter.build_report(
                merged_run,
                repo=snapshot.repo,
                base_sha=snapshot.revision or "working-tree",
                head_sha=snapshot.manifest_hash() or snapshot.content_hash or "working-tree",
                created_at=snapshot.created_at or None,
            )
            reporter_audit = reporter.last_audit
            run_result = merged_run
            model = merged_model
            _timeline_append(
                timeline,
                emit,
                {
                    "step": "reporter",
                    "status": "degraded" if report["degraded"] else "completed",
                    "input_finding_count": int(reporter_audit.get("input_finding_count", 0)),
                    "dedup_dropped_count": int(reporter_audit.get("dedup_dropped_count", 0)),
                    "omitted_by_max_findings": int(reporter_audit.get("omitted_by_max_findings", 0)),
                    "truncated": bool(reporter_audit.get("truncated", False)),
                    "final_finding_count": len(report["findings"]),
                },
            )

    if cancel_check is not None:
        cancel_check()

    # 逐行终态回填：确认/拒绝/干净（仅目标行），并统计每文件候选结果。
    accepted_keys_by_file: dict[str, set[tuple[str, str, int, int]]] = {}
    dropped_keys_by_file: dict[str, set[tuple[str, str, int, int]]] = {}
    for finding in accepted:
        file_path = str(finding["file_path"])
        keys = candidate_keys_by_file.get(file_path, [])
        matched = _matching_keys(
            keys,
            rule_id=str(finding["rule_id"]),
            file_path=file_path,
            line_start=int(finding["line_start"]),
            line_end=int(finding["line_end"]),
        )
        if matched:
            accepted_keys_by_file.setdefault(file_path, set()).update(matched)
        progress = progress_map.get(file_path)
        if progress is not None and progress.supported:
            _mark_range(
                progress,
                int(finding["line_start"]),
                int(finding["line_end"]),
                "confirmed",
                str(finding["rule_id"]),
            )
    for item in dropped_list:
        file_path = item.file_path
        keys = candidate_keys_by_file.get(file_path, [])
        matched = _matching_keys(
            keys,
            rule_id=item.rule_id,
            file_path=file_path,
            line_start=item.line_start,
            line_end=item.line_end,
        )
        if matched:
            dropped_keys_by_file.setdefault(file_path, set()).update(matched)
        progress = progress_map.get(file_path)
        if progress is not None and progress.supported:
            _mark_range(
                progress,
                item.line_start,
                item.line_end,
                "rejected",
                "verifier:" + ",".join(item.reason_codes),
            )

    for file_path, progress in progress_map.items():
        if not progress.supported:
            progress.status = progress.status or "skipped"
            continue
        item = supported_by_path.get(file_path)
        if item is None:
            continue
        all_keys = set(candidate_keys_by_file.get(file_path, []))
        confirmed_keys = accepted_keys_by_file.get(file_path, set()) & all_keys
        dropped_keys = dropped_keys_by_file.get(file_path, set()) & all_keys
        unresolved_keys = all_keys - confirmed_keys - dropped_keys
        for candidate in kept_candidates:
            if candidate.file_path != file_path:
                continue
            key = _candidate_key(candidate)
            if key in unresolved_keys:
                _mark_range(
                    progress,
                    candidate.line_start,
                    candidate.line_end,
                    "rejected",
                    "not_confirmed",
                )
        progress.confirmed_count = len(confirmed_keys)
        progress.rejected_count = len(dropped_keys) + len(unresolved_keys)
        progress.candidate_count = len(all_keys)
        target_set = set(item.target_lines)
        for line_no in sorted(target_set):
            state = progress.line_states.get(line_no)
            if state is None or state.state in ("pending", "scanning"):
                progress.line_states[line_no] = LineState(state="clean")
            elif state.state == "candidate":
                progress.line_states[line_no] = LineState(state="rejected", reason="not_confirmed")
        progress.checked_lines = len(target_set)
        progress.skipped_lines = 0
        progress.status = "completed"
        _safe_event(emit, "file_progress", _file_progress_payload(progress))
        _safe_event(emit, "file_completed", _file_progress_payload(progress))

    # 按文件路径稳定排序进度。
    progress_list.sort(key=lambda entry: entry.file_path)
    stats = compute_stats(progress_list)
    return ScanRunResult(
        report=report,
        run_result=run_result,
        candidates=tuple(kept_candidates),
        dropped=tuple(dropped_list),
        progress=tuple(progress_list),
        stats=stats,
        mode=mode,
        backend_kind=backend_kind,
        llm_called=llm_called,
        model=dict(model),
        prompt_hash=prompt_hash,
        timeline=tuple(timeline),
        reporter_audit=reporter_audit,
        warnings=tuple(warnings),
    )


__all__ = ["ScanRunResult", "scan_snapshot"]
