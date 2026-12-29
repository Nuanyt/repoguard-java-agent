"""P3 质量看板聚合：历史扫描、反馈统计与 eval 结果（离线/live 分开）。

安全与口径边界：
- 只读取 SQLite 扫描元数据摘要、反馈统计与 eval 任务摘要，不返回源码、diff 或日志全文；
- 明确标注样本量、时间范围与离线 stub 限制；auto_rule_changes 恒为 false；
- 实时（live）与离线 stub 的 eval 结果分开展示，不混合质量指标。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..api.app import ApiError
from ..storage import StorageError

_LIMITATIONS = [
    "评测基准 v1 正例仍为受控合成 diff，test 为冻结留出集，开发调参不得使用 test；离线 stub 指标不代表真实 LLM 效果。",
    "反馈统计仅记录 accepted/false_positive/ignored，不自动禁用、降权或修改任何规则（auto_rule_changes=false）。",
    "历史扫描与 eval 数据仅包含当前本地运行时可见记录；样本量较小时比率仅供参考。",
    "未完成真实 LLM live 评测留档前，live 指标显示“待实测”，不伪造真实模型效果或成本。",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_seconds(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError):
        return None


def _p95_nearest_rank(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int(-(-0.95 * len(ordered) // 1)))
    return round(ordered[min(len(ordered), rank) - 1], 2)


def _scan_summary(request: Request) -> dict[str, Any]:
    repository = getattr(request.app.state.store, "repository", None)
    database = getattr(repository, "database", None)
    summary: dict[str, Any] = {
        "available": False,
        "total": 0,
        "by_status": {},
        "by_source": {},
        "by_mode": {},
        "confirmed_findings": 0,
        "candidates": 0,
        "total_cost_cny": 0.0,
        "llm_calls": 0,
        "llm_called_scans": 0,
        "degraded_scans": 0,
        "degrade_rate": None,
        "avg_duration_ms": None,
        "p95_duration_ms": None,
        "duration_sample_count": 0,
        "time_range": {"from": None, "to": None},
        "note": "仅统计 scan_runs 元数据摘要；不读取源码或 diff。成本按报告 metrics/预算累计（免费模型为 0）。",
    }
    if database is None:
        return summary
    try:
        with database.connection() as connection:
            rows = connection.execute(
                "SELECT source, status, mode, created_at, finished_at, summary_json "
                "FROM scan_runs ORDER BY created_at DESC LIMIT 500"
            ).fetchall()
    except (StorageError, Exception):  # noqa: BLE001 - 看板聚合失败不影响主流程
        return summary
    by_status: dict[str, int] = {}
    by_source: dict[str, int] = {}
    by_mode: dict[str, int] = {}
    confirmed = 0
    candidates = 0
    total_cost = 0.0
    llm_calls = 0
    llm_called_scans = 0
    degraded_scans = 0
    durations_ms: list[float] = []
    from_time: str | None = None
    to_time: str | None = None
    for row in rows:
        status = str(row["status"])
        source = str(row["source"])
        mode = str(row["mode"])
        by_status[status] = by_status.get(status, 0) + 1
        by_source[source] = by_source.get(source, 0) + 1
        by_mode[mode] = by_mode.get(mode, 0) + 1
        created = str(row["created_at"] or "")
        finished = str(row["finished_at"] or "")
        if created:
            from_time = created if from_time is None or created < from_time else from_time
        if finished:
            to_time = finished if to_time is None or finished > to_time else to_time
        start_ts = _parse_iso_seconds(created)
        end_ts = _parse_iso_seconds(finished)
        if start_ts is not None and end_ts is not None and end_ts >= start_ts:
            durations_ms.append((end_ts - start_ts) * 1000.0)
        try:
            parsed = json.loads(row["summary_json"] or "{}")
        except (TypeError, ValueError):
            parsed = {}
        if not isinstance(parsed, Mapping):
            parsed = {}
        stats = parsed.get("stats")
        if isinstance(stats, Mapping):
            confirmed += int(stats.get("confirmed") or 0)
            candidates += int(stats.get("candidates") or 0)
        budget = parsed.get("budget") if isinstance(parsed.get("budget"), Mapping) else {}
        try:
            total_cost += float(budget.get("cost_cny") or 0.0)
        except (TypeError, ValueError):
            pass
        try:
            llm_calls += int(budget.get("llm_calls") or 0)
        except (TypeError, ValueError):
            pass
        if parsed.get("llm_called"):
            llm_called_scans += 1
        if parsed.get("degraded") or status == "degraded":
            degraded_scans += 1
    avg_duration = round(sum(durations_ms) / len(durations_ms), 2) if durations_ms else None
    p95_duration = _p95_nearest_rank(durations_ms) if durations_ms else None
    summary.update(
        {
            "available": True,
            "total": len(rows),
            "by_status": by_status,
            "by_source": by_source,
            "by_mode": by_mode,
            "confirmed_findings": confirmed,
            "candidates": candidates,
            "total_cost_cny": round(total_cost, 8),
            "llm_calls": llm_calls,
            "llm_called_scans": llm_called_scans,
            "degraded_scans": degraded_scans,
            "degrade_rate": round(degraded_scans / len(rows), 4) if rows else None,
            "avg_duration_ms": avg_duration,
            "p95_duration_ms": p95_duration,
            "duration_sample_count": len(durations_ms),
            "time_range": {"from": from_time, "to": to_time},
        }
    )
    return summary


def _feedback_summary(request: Request) -> dict[str, Any]:
    repository = getattr(request.app.state.store, "repository", None)
    if repository is None or not callable(getattr(repository, "feedback_report", None)):
        return {
            "available": False,
            "total_feedback": 0,
            "unmapped_feedback": 0,
            "by_action": {"accepted": 0, "false_positive": 0, "ignored": 0},
            "rules": [],
            "auto_rule_changes": False,
            "note": "反馈统计需要 SQLite 持久化存储。",
        }
    try:
        report = repository.feedback_report()
    except StorageError:
        return {
            "available": False,
            "total_feedback": 0,
            "unmapped_feedback": 0,
            "by_action": {"accepted": 0, "false_positive": 0, "ignored": 0},
            "rules": [],
            "auto_rule_changes": False,
            "note": "读取反馈统计失败。",
        }
    rules = report.get("rules") if isinstance(report.get("rules"), list) else []
    by_action = {"accepted": 0, "false_positive": 0, "ignored": 0}
    for item in rules:
        if not isinstance(item, Mapping):
            continue
        for action in by_action:
            by_action[action] += int(item.get(action) or 0)
    return {
        "available": True,
        "total_feedback": int(report.get("total_feedback") or 0),
        "unmapped_feedback": int(report.get("unmapped_feedback") or 0),
        "by_action": by_action,
        "rules": [
            {
                "rule_id": str(item.get("rule_id")),
                "total": int(item.get("total") or 0),
                "accepted": int(item.get("accepted") or 0),
                "false_positive": int(item.get("false_positive") or 0),
                "ignored": int(item.get("ignored") or 0),
            }
            for item in rules
            if isinstance(item, Mapping) and int(item.get("total") or 0) > 0
        ],
        "auto_rule_changes": False,
        "note": "仅记录统计，不自动修改规则。",
    }


def _eval_summary(request: Request) -> dict[str, Any]:
    manager = getattr(request.app.state, "task_manager", None)
    if manager is None:
        return {
            "offline": {"task_count": 0, "tasks": []},
            "live": {"task_count": 0, "tasks": []},
            "test_split_warning": "test 为冻结留出集，仅用于最终评估，开发调参不使用。",
            "note": "未找到评测任务管理器。",
        }
    try:
        listed = manager.list_tasks(kind="eval")
        items = listed.get("items", []) if isinstance(listed, Mapping) else []
    except Exception:  # noqa: BLE001
        items = []
    offline: list[dict[str, Any]] = []
    live: list[dict[str, Any]] = []
    for task in items:
        if not isinstance(task, Mapping):
            continue
        result = task.get("result") if isinstance(task.get("result"), Mapping) else {}
        evaluation = result.get("evaluation") if isinstance(result.get("evaluation"), Mapping) else {}
        is_live = bool(evaluation.get("is_live")) if evaluation else False
        entry = {
            "task_id": task.get("task_id"),
            "status": task.get("status"),
            "created_at": task.get("created_at"),
            "finished_at": task.get("finished_at"),
            "mode": evaluation.get("mode") or (task.get("params") or {}).get("mode") or "-",
            "agent_backend": evaluation.get("agent_backend") or (task.get("params") or {}).get("agent_backend") or "-",
            "split": evaluation.get("split") or (task.get("params") or {}).get("split") or "-",
            "dataset": evaluation.get("dataset") or (task.get("params") or {}).get("dataset") or "-",
            "case_count": int(evaluation.get("case_count") or 0),
            "failed_cases": int(evaluation.get("failed_cases") or 0),
            "skipped_cases": int(evaluation.get("skipped_cases") or 0),
            "total_cost_cny": float(evaluation.get("total_cost_cny") or 0.0),
            "avg_cost_per_case_cny": evaluation.get("avg_cost_per_case_cny"),
            "llm_calls": int(evaluation.get("llm_calls") or 0),
            "token_in": int(evaluation.get("token_in") or 0),
            "token_out": int(evaluation.get("token_out") or 0),
            "latency_p50_ms": evaluation.get("latency_p50_ms"),
            "latency_p95_ms": evaluation.get("latency_p95_ms"),
            "degraded_runs": int(evaluation.get("degraded_runs") or 0),
            "schema_valid_rate_final": evaluation.get("schema_valid_rate_final"),
            "is_stub": bool(evaluation.get("is_stub", not is_live)),
            "is_live": is_live,
            "execution_label": evaluation.get("execution_label") or ("live" if is_live else "offline/stub"),
            "model": evaluation.get("model") or "",
            "metrics": evaluation.get("metrics") if isinstance(evaluation.get("metrics"), Mapping) else {},
            "test_holdout": bool(evaluation.get("test_holdout")) or (
                (evaluation.get("split") or (task.get("params") or {}).get("split")) == "test"
            ),
        }
        (live if is_live else offline).append(entry)

    def _aggregate(tasks: list[dict[str, Any]]) -> dict[str, Any]:
        costs = [float(task.get("total_cost_cny") or 0.0) for task in tasks]
        latencies = [
            float(task["latency_p50_ms"])
            for task in tasks
            if isinstance(task.get("latency_p50_ms"), (int, float))
        ]
        p95s = [
            float(task["latency_p95_ms"])
            for task in tasks
            if isinstance(task.get("latency_p95_ms"), (int, float))
        ]
        schema_rates = [
            float(task["schema_valid_rate_final"])
            for task in tasks
            if isinstance(task.get("schema_valid_rate_final"), (int, float))
        ]
        return {
            "task_count": len(tasks),
            "total_cost_cny": round(sum(costs), 8),
            "avg_cost_per_task_cny": round(sum(costs) / len(costs), 8) if costs else None,
            "llm_calls": sum(int(task.get("llm_calls") or 0) for task in tasks),
            "token_in": sum(int(task.get("token_in") or 0) for task in tasks),
            "token_out": sum(int(task.get("token_out") or 0) for task in tasks),
            "degraded_runs": sum(int(task.get("degraded_runs") or 0) for task in tasks),
            "avg_latency_p50_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
            "avg_latency_p95_ms": round(sum(p95s) / len(p95s), 2) if p95s else None,
            "avg_schema_valid_rate_final": round(sum(schema_rates) / len(schema_rates), 4)
            if schema_rates
            else None,
        }

    return {
        "offline": {"task_count": len(offline), "tasks": offline[:50], "summary": _aggregate(offline)},
        "live": {"task_count": len(live), "tasks": live[:50], "summary": _aggregate(live)},
        "test_split_warning": "test 为冻结留出集，仅用于最终评估，开发调参不使用。",
        "note": "离线 stub/规则结果不代表真实 LLM 效果；live 汇总包含真实成本/降级/平均耗时（未运行时为 0/N/A）。",
    }


def build_dashboard_payload(request: Request) -> dict[str, Any]:
    scans = _scan_summary(request)
    feedback = _feedback_summary(request)
    evaluations = _eval_summary(request)
    time_ranges = [item for item in (scans.get("time_range", {}).get("from"), scans.get("time_range", {}).get("to")) if item]
    live_summary = (evaluations.get("live") or {}).get("summary") or {}
    offline_summary = (evaluations.get("offline") or {}).get("summary") or {}
    observability = {
        "scan_total_cost_cny": scans.get("total_cost_cny", 0.0),
        "scan_llm_calls": scans.get("llm_calls", 0),
        "scan_llm_called_scans": scans.get("llm_called_scans", 0),
        "scan_degraded_scans": scans.get("degraded_scans", 0),
        "scan_degrade_rate": scans.get("degrade_rate"),
        "scan_avg_duration_ms": scans.get("avg_duration_ms"),
        "scan_p95_duration_ms": scans.get("p95_duration_ms"),
        "live_eval_total_cost_cny": live_summary.get("total_cost_cny", 0.0),
        "live_eval_degraded_runs": live_summary.get("degraded_runs", 0),
        "live_eval_avg_latency_p50_ms": live_summary.get("avg_latency_p50_ms"),
        "live_eval_avg_latency_p95_ms": live_summary.get("avg_latency_p95_ms"),
        "live_eval_avg_schema_valid_rate_final": live_summary.get("avg_schema_valid_rate_final"),
        "offline_eval_task_count": offline_summary.get("task_count", 0),
        "note": "扫描成本按预算/报告 metrics 累计；降级率=degraded 扫描数/总扫描数；耗时按 created_at→finished_at；live 评测为任务汇总，未运行显示 0/N/A。",
    }
    return {
        "schema_version": "p3-dashboard-1",
        "generated_at": _utc_now_iso(),
        "time_range": {
            "from": min(time_ranges) if time_ranges else None,
            "to": max(time_ranges) if time_ranges else None,
        },
        "scans": scans,
        "feedback": feedback,
        "evaluations": evaluations,
        "observability": observability,
        "auto_rule_changes": False,
        "limitations": list(_LIMITATIONS),
    }


def register_dashboard_routes(api: FastAPI) -> None:
    @api.get("/ui/api/dashboard", response_model=None)
    def ui_dashboard(request: Request) -> JSONResponse:
        try:
            content = build_dashboard_payload(request)
        except Exception as exc:  # noqa: BLE001 - 不暴露堆栈/内部路径
            raise ApiError(500, "DASHBOARD_FAILED", "读取质量看板数据失败") from exc
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})


__all__ = ["build_dashboard_payload", "register_dashboard_routes"]
