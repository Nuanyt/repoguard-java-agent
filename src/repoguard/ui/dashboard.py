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
        "time_range": {"from": None, "to": None},
        "note": "仅统计 scan_runs 元数据摘要；不读取源码或 diff。",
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
        try:
            parsed = json.loads(row["summary_json"] or "{}")
        except (TypeError, ValueError):
            parsed = {}
        stats = parsed.get("stats") if isinstance(parsed, Mapping) else None
        if isinstance(stats, Mapping):
            confirmed += int(stats.get("confirmed") or 0)
            candidates += int(stats.get("candidates") or 0)
    summary.update(
        {
            "available": True,
            "total": len(rows),
            "by_status": by_status,
            "by_source": by_source,
            "by_mode": by_mode,
            "confirmed_findings": confirmed,
            "candidates": candidates,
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
    return {
        "offline": {"task_count": len(offline), "tasks": offline[:50]},
        "live": {"task_count": len(live), "tasks": live[:50]},
        "test_split_warning": "test 为冻结留出集，仅用于最终评估，开发调参不使用。",
        "note": "离线 stub/规则结果不代表真实 LLM 效果；live 结果需显式配置且真实 live 指标待实测。",
    }


def build_dashboard_payload(request: Request) -> dict[str, Any]:
    scans = _scan_summary(request)
    feedback = _feedback_summary(request)
    evaluations = _eval_summary(request)
    time_ranges = [item for item in (scans.get("time_range", {}).get("from"), scans.get("time_range", {}).get("to")) if item]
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
