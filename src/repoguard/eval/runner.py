"""rules / agent 模式评测 runner（T1-2 / T3-6）。

- rules 模式通过 ``rule_producer`` 或 predictions 回放接入；
- agent 模式通过注入的 ``agent_runner`` 驱动 Planner→Reviewer/Verifier→Reporter，
  对最终报告中的 findings 评分并聚合 Schema/降级/Verifier 丢弃/成本诊断。
"""

from __future__ import annotations

import json
import math
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .dataset import SPLITS, Case, Dataset
from .matcher import Prediction, match_case
from .report import build_eval_report


class RunnerError(ValueError):
    """runner 参数、预测文件或输入状态错误。"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def detect_code_version(repo_dir: str | Path | None = None) -> str:
    cwd = str(repo_dir) if repo_dir is not None else str(Path.cwd())
    try:
        head = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if head.returncode != 0 or not head.stdout.strip():
            return "unknown"
        version = head.stdout.strip()
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if status.returncode == 0 and status.stdout.strip():
            version += "+dirty"
        return version
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def load_predictions_file(path: str | Path) -> dict[str, list[Any]]:
    """读取 JSONL 回放预测：每行 ``{"case_id": "...", "findings": [...]}``。"""
    pred_path = Path(path)
    try:
        raw_bytes = pred_path.read_bytes()
    except OSError as exc:
        raise RunnerError(f"cannot read predictions file {pred_path}: {exc}") from exc
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RunnerError(f"predictions file is not valid UTF-8: {exc}") from exc

    predictions: dict[str, list[Any]] = {}
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RunnerError(f"predictions line {line_no}: invalid JSON: {exc}") from exc
        if not isinstance(obj, dict) or set(obj) != {"case_id", "findings"}:
            raise RunnerError(
                f"predictions line {line_no}: expected object with exact keys 'case_id' and 'findings'"
            )
        case_id = obj["case_id"]
        findings = obj["findings"]
        if not isinstance(case_id, str) or not case_id:
            raise RunnerError(f"predictions line {line_no}: 'case_id' must be a non-empty string")
        if not isinstance(findings, list):
            raise RunnerError(f"predictions line {line_no}: 'findings' must be an array")
        if case_id in predictions:
            raise RunnerError(f"predictions line {line_no}: duplicate case_id {case_id!r}")
        predictions[case_id] = findings
    return predictions


def _coerce_produced(produced: Any) -> list[Any]:
    if produced is None:
        return []
    if isinstance(produced, (str, bytes, Mapping)):
        raise TypeError(
            "rule_producer must return a sequence of Prediction/finding mappings, "
            f"got {type(produced).__name__}"
        )
    if not isinstance(produced, Sequence):
        try:
            return list(produced)
        except TypeError as exc:
            raise TypeError(
                "rule_producer must return a sequence of Prediction/finding mappings, "
                f"got {type(produced).__name__}"
            ) from exc
    return [item.to_finding() if isinstance(item, Prediction) else item for item in produced]


def run_rules_eval(
    dataset: Dataset,
    split: str,
    *,
    predictions_by_case: Mapping[str, Sequence[Any]] | None = None,
    rule_producer: Callable[[Case], Any] | None = None,
    run_id: str | None = None,
    created_at: str | None = None,
    code_version: str | None = None,
    mode: str = "rules",
    prediction_source: str | None = None,
) -> dict[str, Any]:
    if split not in SPLITS:
        raise RunnerError(f"unknown split: {split!r}; expected one of {list(SPLITS)}")
    if predictions_by_case is not None and rule_producer is not None:
        raise RunnerError("predictions_by_case and rule_producer are mutually exclusive")

    selected = dataset.cases_for_split(split)
    if not selected:
        raise RunnerError(f"split {split!r} contains no cases")

    if predictions_by_case is not None:
        known_ids = {case.id for case in dataset.cases}
        unknown = sorted(set(predictions_by_case) - known_ids)
        if unknown:
            raise RunnerError(f"predictions reference unknown case_id(s): {unknown}")
        for case_id, findings in predictions_by_case.items():
            if not isinstance(findings, (list, tuple)):
                raise RunnerError(f"predictions for case {case_id!r} must be a list")

    if prediction_source is None:
        if predictions_by_case is not None:
            prediction_source = "predictions_file"
        elif rule_producer is not None:
            prediction_source = "rules"
        else:
            prediction_source = "empty"

    if run_id is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{stamp}-{split}-{mode}-{uuid.uuid4().hex[:8]}"
    if created_at is None:
        created_at = utc_now_iso()
    if code_version is None:
        code_version = detect_code_version()

    results = []
    latency_samples: list[float] = []
    failed_latency_samples: list[float] = []
    wall_start = time.perf_counter()

    for case in selected:
        case_start = time.perf_counter()
        failed = False
        error: str | None = None
        raw_findings: list[Any] = []
        try:
            if rule_producer is not None:
                raw_findings = _coerce_produced(rule_producer(case))
            elif predictions_by_case is not None:
                raw_findings = list(predictions_by_case.get(case.id, []))
        except Exception as exc:  # noqa: BLE001 - 单 case 失败需要计入失败率而非终止整次评测
            failed = True
            error = f"{type(exc).__name__}: {exc}"
            raw_findings = []

        if failed:
            result = match_case(case, [], failed=True, error=error)
        else:
            result = match_case(case, raw_findings)
        elapsed_ms = (time.perf_counter() - case_start) * 1000.0
        result.latency_ms = elapsed_ms
        if failed:
            failed_latency_samples.append(elapsed_ms)
        else:
            latency_samples.append(elapsed_ms)
        results.append(result)

    wall_ms = (time.perf_counter() - wall_start) * 1000.0
    report = build_eval_report(
        results=results,
        dataset_path=str(dataset.path),
        dataset_hash=dataset.dataset_hash,
        split=split,
        split_manifest_hash=dataset.manifest_hash(split),
        run_id=run_id,
        created_at=created_at,
        mode=mode,
        prediction_source=prediction_source,
        code_version=code_version,
        latency_samples_ms=latency_samples,
        failed_latency_samples_ms=failed_latency_samples,
        wall_ms=wall_ms,
        annotation_versions=sorted({case.annotation_version for case in selected}),
    )
    return report


def _extract_agent_output(outcome: Any) -> tuple[list[Any], dict[str, Any]]:
    """接受 ``AgentReviewResult`` 或 ``{"report": ..., "stats"/"eval_stats": ...}``。"""
    if isinstance(outcome, Mapping):
        if "report" not in outcome:
            raise TypeError("agent_runner mapping must contain 'report'")
        report = outcome.get("report")
        if "stats" in outcome:
            stats = outcome.get("stats")
        elif "eval_stats" in outcome:
            stats_value = outcome.get("eval_stats")
            stats = stats_value() if callable(stats_value) else stats_value
        else:
            raise TypeError("agent_runner mapping must contain 'stats' or 'eval_stats'")
    else:
        report = getattr(outcome, "report", None)
        eval_stats = getattr(outcome, "eval_stats", None)
        if callable(eval_stats):
            stats = eval_stats()
        else:
            stats = getattr(outcome, "stats", None)
    if not isinstance(report, Mapping):
        raise TypeError("agent_runner must return an object/mapping with a report mapping")
    findings = report.get("findings")
    if not isinstance(findings, list):
        raise TypeError("agent report 'findings' must be a list")
    if not isinstance(stats, Mapping):
        raise TypeError("agent_runner must provide eval stats mapping")
    return findings, dict(stats)


def _failed_agent_stats(case: Case, error: str) -> dict[str, Any]:
    return {
        "case_id": case.id,
        "report_run_id": None,
        "findings_count": 0,
        "status": "failed",
        "degraded": True,
        "degrade_reason": f"runner_error: {error}"[:1200],
        "harness_failed": True,
        "candidate_count": 0,
        "planned_candidate_count": 0,
        "reviewed_candidate_count": 0,
        "unreviewed_candidate_count": 0,
        "used_fallback": False,
        "dropped_by_verifier": 0,
        "dropped_reasons": {},
        "dropped_details": [],
        "planner": {
            "source": "none",
            "degraded": False,
            "reason": "agent_runner failed before planner result",
            "candidate_count": 0,
            "planned_candidate_count": 0,
            "omitted_candidate_ids": [],
            "prompt_hash": None,
        },
        "structured": {
            "tasks": 0,
            "first_pass_legal": 0,
            "final_legal": 0,
            "retry_legal": 0,
            "finally_illegal": 0,
            "first_pass_rate": None,
            "final_legal_rate": None,
            "failure_reasons": {},
        },
        "llm": {"calls": 0, "token_in": 0, "token_out": 0, "cost_cny": 0.0},
        "latency_ms": 0,
        "model": None,
        "prompt_hash": None,
        "timeout_or_budget": False,
        "timeout_or_budget_reasons": [],
        "reporter_audit": None,
    }


def _agent_stats_cost(stats: Mapping[str, Any]) -> float:
    llm = stats.get("llm")
    if not isinstance(llm, Mapping):
        return 0.0
    value = llm.get("cost_cny", 0.0)
    if isinstance(value, bool):
        return 0.0
    try:
        cost = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(cost) or cost < 0:
        return 0.0
    return cost


def run_agent_eval(
    dataset: Dataset,
    split: str,
    *,
    agent_runner: Callable[[Case], Any],
    run_id: str | None = None,
    created_at: str | None = None,
    code_version: str | None = None,
    prediction_source: str = "agent",
    price_table_version: str | None = None,
    cost_note: str | None = None,
    agent_note: str | None = None,
    max_cost_cny: float | None = None,
) -> dict[str, Any]:
    """在指定 split 上运行 agent 全链路，并对最终 report.findings 评分。

    ``max_cost_cny`` 为非负预算上限：在 case 之间检查累计 LLM 成本，达到上限后
    不再调用后续 case 的 agent runner，并把被跳过的 case 标记为失败以便报告
    如实披露；单个 case 执行中可能小幅超出上限。
    """
    if split not in SPLITS:
        raise RunnerError(f"unknown split: {split!r}; expected one of {list(SPLITS)}")
    if not callable(agent_runner):
        raise RunnerError("agent_runner must be callable")
    if max_cost_cny is not None:
        if isinstance(max_cost_cny, bool) or not isinstance(max_cost_cny, (int, float)):
            raise RunnerError("max_cost_cny must be a non-negative number or None")
        if not math.isfinite(float(max_cost_cny)) or float(max_cost_cny) < 0:
            raise RunnerError("max_cost_cny must be a finite non-negative number")
        max_cost_cny = float(max_cost_cny)
    selected = dataset.cases_for_split(split)
    if not selected:
        raise RunnerError(f"split {split!r} contains no cases")
    if run_id is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{stamp}-{split}-agent-{uuid.uuid4().hex[:8]}"
    if created_at is None:
        created_at = utc_now_iso()
    if code_version is None:
        code_version = detect_code_version()

    results = []
    agent_stats: list[dict[str, Any]] = []
    latency_samples: list[float] = []
    failed_latency_samples: list[float] = []
    wall_start = time.perf_counter()
    spent_cost = 0.0
    budget_skipped = 0

    for case in selected:
        case_start = time.perf_counter()
        failed = False
        error: str | None = None
        raw_findings: list[Any] = []
        stats: dict[str, Any]
        if max_cost_cny is not None and spent_cost >= max_cost_cny:
            budget_skipped += 1
            failed = True
            error = (
                "RunnerError: eval budget cap exceeded "
                f"(max_cost_cny={max_cost_cny:g}, spent_cny={spent_cost:.8g})"
            )
            raw_findings = []
            stats = _failed_agent_stats(case, error)
        else:
            try:
                outcome = agent_runner(case)
                raw_findings, stats = _extract_agent_output(outcome)
                stats["case_id"] = case.id
                stats.setdefault("harness_failed", False)
            except Exception as exc:  # noqa: BLE001 - 单 case 失败计入失败率，不终止整次评测
                failed = True
                error = f"{type(exc).__name__}: {exc}"
                raw_findings = []
                stats = _failed_agent_stats(case, error)
            spent_cost += _agent_stats_cost(stats)
        if failed:
            result = match_case(case, [], failed=True, error=error)
        else:
            result = match_case(case, raw_findings)
        elapsed_ms = (time.perf_counter() - case_start) * 1000.0
        result.latency_ms = elapsed_ms
        result.extra["agent"] = stats
        agent_stats.append(stats)
        if failed:
            failed_latency_samples.append(elapsed_ms)
        else:
            latency_samples.append(elapsed_ms)
        results.append(result)

    wall_ms = (time.perf_counter() - wall_start) * 1000.0
    effective_cost_note = cost_note
    if max_cost_cny is not None:
        effective_cost_note = (
            "按 Planner + Reviewer（含重试）实际 LLM 调用 token 与配置单价估算；"
            f"本次设置评测预算上限 max_cost_cny={max_cost_cny:g}，累计成本 {round(spent_cost, 8)} CNY，"
            f"因预算上限跳过 {budget_skipped} 个 case（预算在 case 间检查，单个 case 可能小幅超出上限）。"
        )
    return build_eval_report(
        results=results,
        dataset_path=str(dataset.path),
        dataset_hash=dataset.dataset_hash,
        split=split,
        split_manifest_hash=dataset.manifest_hash(split),
        run_id=run_id,
        created_at=created_at,
        mode="agent",
        prediction_source=prediction_source,
        code_version=code_version,
        latency_samples_ms=latency_samples,
        failed_latency_samples_ms=failed_latency_samples,
        wall_ms=wall_ms,
        annotation_versions=sorted({case.annotation_version for case in selected}),
        agent_stats=agent_stats,
        price_table_version=price_table_version,
        cost_note=effective_cost_note,
        agent_note=agent_note,
    )


def report_to_json(report: Mapping[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
