"""Live 评测对比：同一 split 上对比纯规则基线与真实 LLM Agent 全链路。

本模块只负责把两次已有评测报告聚合为可读、可复核的对比结论；不伪造指标，
对失败/降级/Schema 不合法、小样本与受控基准分布等局限显式披露。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import urlsplit

SCHEMA_VERSION = "live-eval-compare-0.1"

_LIMITATIONS = [
    "本对比基于受控评测集（val split，24 条 Java/Spring 场景，含合成补丁与 hard-negative），样本量小，不能直接外推为真实仓库泛化效果。",
    "规则基线不调用 LLM；实时 Agent 结果受模型版本、思考/推理参数、限流（429）、网络与温度影响，复现时需同时记录模型名与配置档位。",
    "若 Agent 出现 degraded/降级，其指标包含规则兜底，不代表真实 LLM 复核收益；应结合 schema 失败率、降级率与错误分布解读。",
    "命中数过少或全为满分时不可用于对外宣称“准确率 100%”，应以 live 结果与失败案例为准并保留原始报告。",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def classify_model_tier(name: str | None, base_url: str | None = None, provider: str | None = None) -> str:
    """粗粒度模型档位：free_api / paid_api / local / unknown（用于评测归因，不影响调用）。"""
    model = (name or "").strip().lower()
    base = (base_url or "").strip().lower()
    prov = (provider or "").strip().lower()
    if not model:
        return "unknown"
    host = ""
    try:
        host = (urlsplit(base).hostname or "").lower() if base else ""
    except ValueError:
        host = ""
    if prov in ("ollama",) or host in ("127.0.0.1", "localhost", "::1") or "ollama" in base:
        return "local"
    if any(token in model for token in ("flash", ":free", "-free", "free-")):
        return "free_api"
    if prov in ("offline-stub", "offline") or model.startswith("deterministic-offline"):
        return "offline_stub"
    return "paid_api"


def describe_live_model(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """从环境变量读取当前 effective live 模型描述（不包含任何密钥内容）。"""
    import os

    source = os.environ if environ is None else environ
    provider = (source.get("REPOGUARD_LLM_PROVIDER") or "openai-compatible").strip()
    name = (source.get("REPOGUARD_LLM_MODEL") or "").strip()
    base_url = (source.get("REPOGUARD_LLM_BASE_URL") or "").strip()
    host = ""
    try:
        host = (urlsplit(base_url).hostname or "") if base_url else ""
    except ValueError:
        host = ""
    return {
        "provider": provider,
        "name": name or "unconfigured",
        "base_url_host": host,
        "tier": classify_model_tier(name, base_url, provider),
        "api_key_configured": bool(source.get("REPOGUARD_LLM_API_KEY") or source.get("LLM_API_KEY")),
    }


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def _summary_from_report(report: Mapping[str, Any]) -> dict[str, Any]:
    scope = ((report.get("scopes") or {}).get("with_synthetic") or {}).get("summary") or {}
    latency = report.get("latency") or {}
    cost = report.get("cost") or {}
    diagnostics = report.get("diagnostics") or {}
    meta = report.get("metadata") or {}
    data = report.get("data_summary") or {}
    summary: dict[str, Any] = {
        "mode": meta.get("mode"),
        "prediction_source": meta.get("prediction_source"),
        "cases": data.get("case_count"),
        "positive_cases": scope.get("positive_cases"),
        "negative_cases": scope.get("negative_cases"),
        "tp": _num(scope.get("tp")),
        "fp": _num(scope.get("fp")),
        "fn": _num(scope.get("fn")),
        "precision": _num(scope.get("precision")),
        "recall": _num(scope.get("recall")),
        "f1": _num(scope.get("f1")),
        "severe_recall": _num(scope.get("severe_recall")),
        "fp_ratio": _num(scope.get("fp_ratio")),
        "negative_trigger_rate": _num(scope.get("negative_trigger_rate")),
        "failed_cases": _num(scope.get("failed_cases")),
        "latency_p50_ms": _num(latency.get("p50_ms")),
        "latency_p95_ms": _num(latency.get("p95_ms")),
        "wall_ms": _num(latency.get("wall_ms")),
        "llm_calls": _num(cost.get("llm_calls")),
        "token_in": _num(cost.get("token_in")),
        "token_out": _num(cost.get("token_out")),
        "cost_cny": _num(cost.get("total_cost_cny")),
        "avg_cost_per_case_cny": _num(cost.get("avg_cost_per_case_cny")),
    }
    if meta.get("prediction_source") == "agent_live" or diagnostics.get("schema_applicable"):
        summary.update(
            {
                "schema_valid_rate_first": _num(diagnostics.get("schema_valid_rate_first")),
                "schema_valid_rate_final": _num(diagnostics.get("schema_valid_rate_final")),
                "structured_tasks": _num(diagnostics.get("structured_tasks")),
                "structured_first_pass_legal": _num(diagnostics.get("structured_first_pass_legal")),
                "structured_final_legal": _num(diagnostics.get("structured_final_legal")),
                "structured_finally_illegal": _num(diagnostics.get("structured_finally_illegal")),
                "schema_failure_reasons": diagnostics.get("schema_failure_reasons") or {},
                "degraded_runs": _num(diagnostics.get("degraded_runs")),
                "degraded_rate": (
                    round((_num(diagnostics.get("degraded_runs")) or 0) / data["case_count"], 4)
                    if data.get("case_count")
                    else None
                ),
                "degraded_reason_categories": diagnostics.get("degraded_reason_categories") or {},
                "degraded_reasons": diagnostics.get("degraded_reasons") or {},
                "planner_degraded_runs": _num(diagnostics.get("planner_degraded_runs")),
                "used_fallback_runs": _num(diagnostics.get("used_fallback_runs")),
                "dropped_by_verifier": _num(diagnostics.get("dropped_by_verifier")),
                "harness_failed_cases": _num(diagnostics.get("harness_failed_cases")),
                "timeout_or_budget_runs": _num(diagnostics.get("timeout_or_budget_runs")),
            }
        )
    return summary


def _delta(base: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    def diff(key: str) -> float | int | None:
        a = _num(base.get(key))
        b = _num(live.get(key))
        if a is None or b is None:
            return None
        value = round(float(b) - float(a), 6)
        return int(value) if isinstance(a, int) and isinstance(b, int) else value

    return {
        "precision_delta": diff("precision"),
        "recall_delta": diff("recall"),
        "f1_delta": diff("f1"),
        "severe_recall_delta": diff("severe_recall"),
        "fp_ratio_delta": diff("fp_ratio"),
        "tp_delta": diff("tp"),
        "fp_delta": diff("fp"),
        "fn_delta": diff("fn"),
        "latency_p95_delta_ms": diff("latency_p95_ms"),
        "llm_calls_delta": diff("llm_calls"),
        "token_in_delta": diff("token_in"),
        "token_out_delta": diff("token_out"),
        "cost_delta_cny": diff("cost_cny"),
    }


def build_live_comparison(
    *,
    rules_report: Mapping[str, Any],
    agent_report: Mapping[str, Any],
    model: Mapping[str, Any] | None = None,
    dataset_label: str | None = None,
    limitations: list[str] | None = None,
) -> dict[str, Any]:
    rules_summary = _summary_from_report(rules_report)
    agent_summary = _summary_from_report(agent_report)
    meta = agent_report.get("metadata") or {}
    model_payload = dict(model or {})
    if not model_payload.get("name"):
        model_meta = meta.get("model") or {}
        model_payload.update(
            {
                "provider": model_meta.get("provider"),
                "name": model_meta.get("name") or "unknown",
                "tier": classify_model_tier(model_meta.get("name"), None, model_meta.get("provider")),
            }
        )
    degraded = _num(agent_summary.get("degraded_runs")) or 0
    cases = _num(agent_summary.get("cases")) or 0
    failed = _num(agent_summary.get("failed_cases")) or 0
    delta = _delta(rules_summary, agent_summary)

    notes: list[str] = []
    if cases:
        notes.append(f"同一 split 共 {cases} 个 case；规则基线模式为 rules，Agent 模式为 agent + live。")
    if degraded:
        notes.append(
            f"live Agent 有 {degraded}/{cases} 个 case 发生降级（degrade_rate={agent_summary.get('degraded_rate')}），"
            "指标包含规则兜底，不能把结果全部归因为模型复核收益。"
        )
    else:
        notes.append("live Agent 本次无降级 case。")
    if failed:
        notes.append(f"存在 {failed} 个失败 case，请查看子报告中 failed_cases。")
    if delta.get("f1_delta") is not None:
        notes.append(
            f"相对规则基线：F1 变化 {delta['f1_delta']:+.4f}，Recall 变化 "
            f"{(delta.get('recall_delta') or 0):+.4f}，FP 变化 {delta.get('fp_delta')}。"
        )
    if agent_summary.get("schema_valid_rate_final") is not None:
        notes.append(
            f"结构化 Schema 最终合法率 {agent_summary.get('schema_valid_rate_final')}，"
            f"失败原因: {json.dumps(agent_summary.get('schema_failure_reasons'), ensure_ascii=False)}。"
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": utc_now_iso(),
        "dataset": dataset_label or meta.get("dataset_path"),
        "split": meta.get("split"),
        "sample_count": cases,
        "model": model_payload,
        "rules": rules_summary,
        "agent_live": agent_summary,
        "delta": delta,
        "verdict_notes": notes,
        "limitations": list(limitations or _LIMITATIONS),
        "reports": {"rules": dict(rules_report), "agent_live": dict(agent_report)},
    }


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _fmt_delta(value: Any, digits: int = 4) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:+.{digits}f}" if isinstance(value, float) else f"{value:+d}"
    return str(value)


def render_live_comparison_markdown(comparison: Mapping[str, Any]) -> str:
    model = comparison.get("model") or {}
    rules = comparison.get("rules") or {}
    live = comparison.get("agent_live") or {}
    delta = comparison.get("delta") or {}
    lines: list[str] = [
        "# RepoGuard Live 评测对比报告（规则基线 vs 规则 + Agent 真实 LLM）",
        "",
        f"- 生成时间：`{comparison.get('generated_at')}`",
        f"- 数据集：`{comparison.get('dataset')}` · split：`{comparison.get('split')}` · 样本数：`{comparison.get('sample_count')}`",
        f"- 模型：`{model.get('provider', 'N/A')}` / `{model.get('name', 'N/A')}` · 档位：`{model.get('tier', 'unknown')}`"
        + (f" · 端点主机：`{model.get('base_url_host')}`" if model.get("base_url_host") else ""),
    ]
    if "api_key_configured" in model:
        lines.append(f"- API Key 已配置：`{model.get('api_key_configured')}`")
    lines.extend(
        [
            "",
            "## 1. 同口径对比（with_synthetic）",
            "",
            "| 指标 | 规则基线（rules） | 规则 + Agent（live） | 变化 |",
            "|---|---:|---:|---:|",
        ]
    )
    rows = [
        ("TP / FP / FN", f"{_fmt(rules.get('tp'))} / {_fmt(rules.get('fp'))} / {_fmt(rules.get('fn'))}",
         f"{_fmt(live.get('tp'))} / {_fmt(live.get('fp'))} / {_fmt(live.get('fn'))}",
         f"{_fmt_delta(delta.get('tp_delta'))} / {_fmt_delta(delta.get('fp_delta'))} / {_fmt_delta(delta.get('fn_delta'))}"),
        ("Precision", _fmt(rules.get("precision")), _fmt(live.get("precision")), _fmt_delta(delta.get("precision_delta"))),
        ("Recall", _fmt(rules.get("recall")), _fmt(live.get("recall")), _fmt_delta(delta.get("recall_delta"))),
        ("F1", _fmt(rules.get("f1")), _fmt(live.get("f1")), _fmt_delta(delta.get("f1_delta"))),
        ("Severe Recall", _fmt(rules.get("severe_recall")), _fmt(live.get("severe_recall")), _fmt_delta(delta.get("severe_recall_delta"))),
        ("FP Ratio", _fmt(rules.get("fp_ratio")), _fmt(live.get("fp_ratio")), _fmt_delta(delta.get("fp_ratio_delta"))),
        ("Negative Trigger Rate", _fmt(rules.get("negative_trigger_rate")), _fmt(live.get("negative_trigger_rate")), "N/A"),
        ("Failed Cases", _fmt(rules.get("failed_cases")), _fmt(live.get("failed_cases")), "N/A"),
        ("Latency P50 (ms)", _fmt(rules.get("latency_p50_ms"), 2), _fmt(live.get("latency_p50_ms"), 2), "N/A"),
        ("Latency P95 (ms)", _fmt(rules.get("latency_p95_ms"), 2), _fmt(live.get("latency_p95_ms"), 2), _fmt_delta(delta.get("latency_p95_delta_ms"), 2)),
        ("LLM Calls", _fmt(rules.get("llm_calls")), _fmt(live.get("llm_calls")), _fmt_delta(delta.get("llm_calls_delta"))),
        ("Token In / Out", f"{_fmt(rules.get('token_in'))} / {_fmt(rules.get('token_out'))}",
         f"{_fmt(live.get('token_in'))} / {_fmt(live.get('token_out'))}", "N/A"),
        ("Cost (CNY)", _fmt(rules.get("cost_cny"), 6), _fmt(live.get("cost_cny"), 6), _fmt_delta(delta.get("cost_delta_cny"), 6)),
        ("Schema 首次 / 最终合法率", "N/A",
         f"{_fmt(live.get('schema_valid_rate_first'))} / {_fmt(live.get('schema_valid_rate_final'))}", "N/A"),
        ("结构化任务数（首次/最终/失败）", "N/A",
         f"{_fmt(live.get('structured_tasks'))} / {_fmt(live.get('structured_final_legal'))} / {_fmt(live.get('structured_finally_illegal'))}", "N/A"),
        ("降级 Runs / 比例", "N/A",
         f"{_fmt(live.get('degraded_runs'))} / {_fmt(live.get('degraded_rate'))}", "N/A"),
        ("Planner 降级 / 规则兜底 / Verifier 丢弃", "N/A",
         f"{_fmt(live.get('planner_degraded_runs'))} / {_fmt(live.get('used_fallback_runs'))} / {_fmt(live.get('dropped_by_verifier'))}", "N/A"),
        ("Harness 失败 Cases", "N/A", _fmt(live.get("harness_failed_cases")), "N/A"),
    ]
    for name, left, right, change in rows:
        lines.append(f"| {name} | {left} | {right} | {change} |")
    lines.extend(["", "## 2. 结论与解读", ""])
    for note in comparison.get("verdict_notes") or []:
        lines.append(f"- {note}")
    failure_reasons = live.get("schema_failure_reasons") or {}
    if failure_reasons:
        lines.append(
            "- Schema 失败原因："
            + "、".join(f"`{key}`×{value}" for key, value in sorted(failure_reasons.items()))
        )
    degraded_categories = live.get("degraded_reason_categories") or {}
    if degraded_categories:
        lines.append(
            "- 降级类别："
            + "、".join(f"`{key}`×{value}" for key, value in sorted(degraded_categories.items()))
        )
    lines.extend(["", "## 3. 已知局限与口径声明", ""])
    for item in comparison.get("limitations") or []:
        lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "## 4. 复现命令",
            "",
            "```bash",
            "repoguard eval-compare --dataset eval/cases_v1.jsonl --split val --output-dir eval/reports/live-compare",
            "```",
            "",
            "> 报告中的每个指标均可追溯到 `reports.rules` 与 `reports.agent_live` 原始子报告；不会把离线 stub 或降级兜底结果标记为真实模型提升。",
            "",
        ]
    )
    return "\n".join(lines)


def comparison_to_json(comparison: Mapping[str, Any]) -> str:
    return json.dumps(comparison, ensure_ascii=False, indent=2, default=str) + "\n"
