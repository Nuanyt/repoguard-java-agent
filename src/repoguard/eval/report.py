"""评测报告构建与 Markdown 渲染（docs/eval-rubric.md §11 v0.1）。"""

from __future__ import annotations

from collections import Counter
from typing import Any, Mapping, Sequence

from ..models import RULE_ORDER
from .dataset import Case
from .matcher import CaseMatchResult
from .metrics import SCOPES, compute_all_scopes

SCHEMA_VERSION = "eval-report-0.1"
SCORER_VERSION = "eval-rubric-v0.1"
RULES_VERSION = "v0.1"


def format_metric(value: float | int | None, digits: int = 4) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return f"{value:.{digits}f}"


def _pct_label(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.4f} ({value * 100:.2f}%)"


def _md_cell(value: Any) -> str:
    text = "N/A" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _target_entry(
    *,
    comparator: str,
    threshold: float,
    actual: float | int | None,
    scope: str = "real_only",
) -> dict[str, Any]:
    if actual is None:
        met: bool | None = None
    elif comparator == ">=":
        met = float(actual) >= threshold
    elif comparator == "<=":
        met = float(actual) <= threshold
    else:
        raise ValueError(f"unsupported comparator: {comparator!r}")
    return {
        "comparator": comparator,
        "threshold": threshold,
        "actual": actual,
        "met": met,
        "scope": scope,
    }


def _case_summary(case: Case) -> dict[str, Any]:
    return {
        "case_id": case.id,
        "repo_url": case.repo_url,
        "pr": case.pr,
        "base_sha": case.base_sha,
        "head_sha": case.head_sha,
        "diff_path": case.diff_path,
        "diff_hash": case.diff_hash,
        "split": case.split,
        "kind": case.kind,
        "source": case.source,
        "tags": list(case.tags),
        "annotation_version": case.annotation_version,
    }


def _case_report(result: CaseMatchResult) -> dict[str, Any]:
    case = result.case
    payload: dict[str, Any] = _case_summary(case)
    payload.update(
        {
            "raw_prediction_count": result.raw_prediction_count,
            "raw_predictions": result.raw_predictions,
            "dedup_dropped": result.dedup_dropped,
            "findings": result.findings,
            "labels": result.labels,
            "matches": result.matches,
            "tp": result.tp,
            "fp": result.fp,
            "fn": result.fn,
            "invalid_predictions": result.invalid_predictions,
            "triggered_negative": result.triggered_negative,
            "failed": result.failed,
            "error": result.error,
            "latency_ms": result.latency_ms,
        }
    )
    return payload


def _failure_analysis(results: Sequence[CaseMatchResult]) -> dict[str, Any]:
    fn_by_rule: Counter[str] = Counter()
    fp_by_reason: Counter[str] = Counter()
    invalid_reasons: Counter[str] = Counter()
    fn_cases: list[dict[str, Any]] = []
    fp_cases: list[dict[str, Any]] = []
    invalid_cases: list[dict[str, Any]] = []

    for result in results:
        case = result.case
        for label in result.labels:
            if label["outcome"] == "FN":
                fn_by_rule[label["rule_id"]] += 1
                if len(fn_cases) < 10:
                    fn_cases.append(
                        {
                            "case_id": case.id,
                            "rule_id": label["rule_id"],
                            "label_id": label["label_id"],
                            "file_path": label["file_path"],
                            "line_start": label["line_start"],
                            "line_end": label["line_end"],
                        }
                    )
        for finding in result.findings:
            if finding.get("outcome") != "FP":
                continue
            reason = finding.get("invalid_reason") or "unmatched_finding"
            fp_by_reason[reason] += 1
            if finding.get("invalid_reason"):
                invalid_reasons[finding["invalid_reason"]] += 1
                if len(invalid_cases) < 10:
                    invalid_cases.append(
                        {
                            "case_id": case.id,
                            "rule_id": finding.get("rule_id"),
                            "file_path": finding.get("file_path"),
                            "line_start": finding.get("line_start"),
                            "line_end": finding.get("line_end"),
                            "invalid_reason": finding["invalid_reason"],
                        }
                    )
            if len(fp_cases) < 10:
                fp_cases.append(
                    {
                        "case_id": case.id,
                        "rule_id": finding.get("rule_id"),
                        "reason": reason,
                        "file_path": finding.get("file_path"),
                        "line_start": finding.get("line_start"),
                        "line_end": finding.get("line_end"),
                    }
                )

    return {
        "fn_by_rule": {rule_id: fn_by_rule[rule_id] for rule_id in RULE_ORDER if fn_by_rule[rule_id]},
        "fp_by_reason": dict(sorted(fp_by_reason.items())),
        "invalid_prediction_reasons": dict(sorted(invalid_reasons.items())),
        "typical_fn_cases": fn_cases,
        "typical_fp_cases": fp_cases,
        "typical_invalid_prediction_cases": invalid_cases,
        "failed_cases": [
            {"case_id": result.case.id, "error": result.error}
            for result in results
            if result.failed
        ],
        "verifier_dropped_typical": [],
        "timeout_or_budget_typical": [],
    }


def build_eval_report(
    *,
    results: Sequence[CaseMatchResult],
    dataset_path: str,
    dataset_hash: str,
    split: str,
    split_manifest_hash: str,
    run_id: str,
    created_at: str,
    mode: str,
    prediction_source: str,
    code_version: str,
    latency_samples_ms: Sequence[float],
    failed_latency_samples_ms: Sequence[float],
    wall_ms: float,
    model: Mapping[str, Any] | None = None,
    annotation_versions: Sequence[str] | None = None,
    target_real_only: bool = True,
) -> dict[str, Any]:
    """把逐 case 匹配结果汇总为可追溯 JSON 报告。"""
    cases = [result.case for result in results]
    labels = [label for case in cases for label in case.labels]
    source_counts = dict(sorted(Counter(case.source for case in cases).items()))
    kind_counts = dict(sorted(Counter(case.kind for case in cases).items()))
    tag_counts = dict(sorted(Counter(tag for case in cases for tag in case.tags).items()))
    annotation_versions_out = sorted(
        set(annotation_versions) if annotation_versions is not None else {c.annotation_version for c in cases}
    )

    scopes = compute_all_scopes(results)
    diagnostics = _failure_analysis(results)

    failed_case_count = sum(1 for result in results if result.failed)
    total_cases = len(results)
    failure_rate = (failed_case_count / total_cases) if total_cases else None
    latency_p50 = _nearest_rank_or_none(latency_samples_ms, 50)
    latency_p95 = _nearest_rank_or_none(latency_samples_ms, 95)

    avg_cost_per_case = 0.0 if total_cases else None
    cost = {
        "currency": "CNY",
        "total_cost_cny": 0.0,
        "avg_cost_per_case_cny": avg_cost_per_case,
        "max_cost_per_case_cny": 0.0,
        "avg_cost_per_pr_cny": None,
        "max_cost_per_pr_cny": None,
        "token_in": 0,
        "token_out": 0,
        "llm_calls": 0,
        "price_table_version": None,
        "note": "rules/回放模式不调用 LLM，成本按 0 计；null 表示不适用或未测量。",
    }

    model_meta = dict(model) if model is not None else {
        "provider": None,
        "name": None,
        "temperature": None,
        "prompt_hash": None,
    }

    real_summary = scopes["real_only"]["summary"]
    targets = {
        "severe_recall": _target_entry(
            comparator=">=", threshold=0.80, actual=real_summary["severe_recall"]
        ),
        "f1": _target_entry(comparator=">=", threshold=0.65, actual=real_summary["f1"]),
        "fp_ratio": _target_entry(
            comparator="<=", threshold=0.20, actual=real_summary["fp_ratio"]
        ),
        "p95_latency_ms": _target_entry(comparator="<=", threshold=60000, actual=latency_p95),
        "avg_cost_per_case_cny": _target_entry(
            comparator="<=", threshold=0.5, actual=avg_cost_per_case
        ),
        "schema_valid_rate_final": _target_entry(
            comparator=">=", threshold=0.98, actual=real_summary["schema_valid_rate"]
        ),
        "target_scope": "real_only" if target_real_only else "with_synthetic",
    }

    latency = {
        "measurement_scope": "逐 case 计时（规则产出/回放 + 归一化 + 去重 + 匹配），不含数据集加载与报告写出。",
        "samples_ms": list(latency_samples_ms),
        "sample_count": len(latency_samples_ms),
        "p50_ms": latency_p50,
        "p95_ms": latency_p95,
        "failed_case_count": failed_case_count,
        "failed_case_samples_ms": list(failed_latency_samples_ms),
        "wall_ms": wall_ms,
        "failure_rate": failure_rate,
        "survivorship_bias_warning": failure_rate is not None and failure_rate > 0.05,
    }

    has_synthetic = any(case.is_synthetic for case in cases)

    limitations: list[str] = []
    if prediction_source == "empty":
        limitations.append(
            "本次运行未提供任何预测（既未通过 `--predictions` 回放，也未提供规则生产者）；"
            "预测为空集合，仅代表 harness 空跑，不代表规则基线真实指标。"
        )
    elif prediction_source == "predictions_file":
        limitations.append(
            "本次运行通过 `--predictions` 回放合成 fixture/离线预测，用于验证匹配器与指标口径；"
            "不是规则引擎或 Agent 的实际产出，不得对外引用为基线或验收结果。"
        )
    elif prediction_source == "rules":
        limitations.append(
            "本次为 rules 模式纯确定性规则基线（T1-5 12 条规则，无 LLM 参与）；"
            "基准集 v0 全部为受控合成补丁，不包含真实 PR 正例，`real-only` 口径无正例标签，"
            "指标仅反映 synthetic 口径下的规则行为，不等同于真实仓库泛化效果。"
        )
    limitations.extend(
        [
            "`rules` / 回放模式不涉及 LLM 结构化输出：Schema 合法率、首次通过率、"
            "dropped_by_verifier、token 与 LLM 成本均记 N/A 或 0，不按 100% 填充。",
            "延迟仅统计本地逐 case 处理耗时，未包含数据集加载、报告落盘与真实 LLM 网络延迟。",
            "当前为 Phase 1 规则基线对照结果，不得作为最终 Agent 验收结论写入简历或对外宣传。",
            "主口径目标核对使用 `real-only`；`with-synthetic` 同时展示供对照。",
        ]
    )
    if split == "test":
        limitations.append(
            "本次在 `test` split 上运行；按 rubric，test 仅允许在候选版本冻结后按预算评估，"
            "若尚未冻结/编号留档则结果仅作探索性参考。"
        )
    if not has_synthetic:
        limitations.append("本 split 不含 synthetic 样本，因此 `real-only` 与 `with-synthetic` 结果相同。")
    else:
        limitations.append(
            f"本 split 含 {sum(1 for c in cases if c.is_synthetic)} 条 synthetic 样本；"
            "`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。"
        )

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "metadata": {
            "mode": mode,
            "scorer_version": SCORER_VERSION,
            "rules_version": RULES_VERSION,
            "dataset_path": dataset_path,
            "dataset_hash": dataset_hash,
            "split": split,
            "split_manifest_hash": split_manifest_hash,
            "code_version": code_version,
            "prediction_source": prediction_source,
            "annotation_versions": annotation_versions_out,
            "rules_catalog_version": RULES_VERSION,
            "model": model_meta,
            "prompt_hash": model_meta.get("prompt_hash"),
            "temperature": model_meta.get("temperature"),
            "price_table_version": None,
        },
        "data_summary": {
            "split": split,
            "case_count": len(cases),
            "positive_cases": kind_counts.get("positive", 0),
            "negative_cases": kind_counts.get("negative", 0),
            "label_count": len(labels),
            "synthetic_cases": sum(1 for case in cases if case.is_synthetic),
            "has_synthetic": has_synthetic,
            "kind_counts": kind_counts,
            "source_counts": source_counts,
            "tag_counts": tag_counts,
            "annotation_versions": annotation_versions_out,
            "test_holdout_note": (
                "split=test：按 rubric 应为未参与调参的留出仓库/样本；本报告不自动验证留出仓库清单。"
                if split == "test"
                else "split∈{dev,val}：仅用于开发迭代与阈值/规则调参。"
            ),
            "total_dataset_cases": None,
        },
        "scopes": scopes,
        "targets": targets,
        "diagnostics": {
            "failed_case_count": failed_case_count,
            "failed_cases": diagnostics["failed_cases"],
            "degraded_runs": 0,
            "dropped_by_verifier": 0,
            "dropped_by_verifier_reasons": {},
            "verifier_applicable": False,
            "invalid_predictions_count": sum(result.invalid_predictions for result in results),
            "invalid_predictions": diagnostics["typical_invalid_prediction_cases"],
            "dedup_dropped_count": sum(len(result.dedup_dropped) for result in results),
            "dedup_dropped_by_reason": dict(
                sorted(Counter(item["reason"] for r in results for item in r.dedup_dropped).items())
            ),
            "dedup_dropped": [item for result in results for item in result.dedup_dropped],
            "schema_applicable": False,
            "schema_valid_rate_first": None,
            "schema_valid_rate_final": None,
            "schema_failure_reasons_top": [],
            "schema_note": "rules/回放模式无 LLM 结构化输出，Schema 合法率记 N/A。",
        },
        "latency": latency,
        "cost": cost,
        "failure_analysis": diagnostics,
        "cases": [_case_report(result) for result in results],
        "limitations": limitations,
        "human_adoption": {
            "applicable": False,
            "note": "尚未进行人工采纳率抽样（≥30 条盲评），记 N/A。",
        },
        "appendix": {
            "run_id": run_id,
            "reproduce_note": "规则/回放模式为本地确定性运行；可用 CLI 参数 --dataset/--split/--mode 及相同预测文件复现。",
            "all_runs_note": "每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。",
        },
    }
    return report


def _nearest_rank_or_none(values: Sequence[float], percentile: float) -> float | None:
    from .metrics import nearest_rank

    return nearest_rank(values, percentile)


def _actual_and_verdict(entry: Mapping[str, Any]) -> tuple[str, str]:
    actual = format_metric(entry.get("actual"))
    met = entry.get("met")
    if met is None:
        verdict = "N/A"
    else:
        verdict = "达标" if met else "未达标"
    return actual, verdict


def _render_scope_table(scope_name: str, scope: Mapping[str, Any], latency: Mapping[str, Any], cost: Mapping[str, Any]) -> list[str]:
    summary = scope["summary"]
    rows = [
        ("TP / FP / FN", f"{summary['tp']} / {summary['fp']} / {summary['fn']}"),
        ("Precision", format_metric(summary["precision"])),
        ("Recall", format_metric(summary["recall"])),
        ("F1 (micro)", format_metric(summary["f1"])),
        ("Macro F1", format_metric(summary["macro_f1"])),
        ("严重问题召回", format_metric(summary["severe_recall"])),
        ("误报占比 FP/(TP+FP)", format_metric(summary["fp_ratio"])),
        ("负样本触发率", _pct_label(summary["negative_trigger_rate"])),
        ("Hard-negative 触发率", _pct_label(summary["hard_negative_trigger_rate"])),
        ("无效预测 invalid_predictions", str(summary["invalid_predictions"])),
        ("去重丢弃 dedup_dropped", str(summary["dedup_dropped"])),
        ("失败 case 数 / 总 case 数", f"{summary['failed_cases']} / {summary['case_count']}"),
        ("Schema 最终合法率", format_metric(summary["schema_valid_rate"])),
        ("P50 / P95 延迟 (ms)", f"{format_metric(latency['p50_ms'], 3)} / {format_metric(latency['p95_ms'], 3)}"),
        ("单 case 平均成本 (CNY)", format_metric(cost["avg_cost_per_case_cny"])),
    ]
    lines = [
        f"### {scope_name}",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
    ]
    lines.extend(f"| {_md_cell(name)} | {_md_cell(value)} |" for name, value in rows)
    lines.append("")
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    meta = report["metadata"]
    data = report["data_summary"]
    scopes = report["scopes"]
    diagnostics = report["diagnostics"]
    latency = report["latency"]
    cost = report["cost"]
    targets = report["targets"]

    lines: list[str] = [
        "# RepoGuard 评测报告",
        "",
        f"- run_id: `{report['run_id']}`",
        f"- 生成时间: `{report['created_at']}`",
        f"- schema_version: `{report['schema_version']}`",
        f"- 主口径目标核对: `real-only`",
        "",
        "## 1. 元信息",
        "",
        "| 字段 | 值 |",
        "|---|---|",
        f"| 代码版本 | {_md_cell(meta.get('code_version'))} |",
        f"| 评测模式 | {_md_cell(meta.get('mode'))} |",
        f"| 预测来源 | {_md_cell(meta.get('prediction_source'))} |",
        f"| 模型 / temperature | {_md_cell(meta['model'].get('name') or 'N/A')} / {_md_cell(meta.get('temperature') if meta.get('temperature') is not None else 'N/A')} |",
        f"| Prompt hash | {_md_cell(meta.get('prompt_hash') or 'N/A')} |",
        f"| 规则版本 | {_md_cell(meta.get('rules_version'))} |",
        f"| 评分口径版本 | {_md_cell(meta.get('scorer_version'))} |",
        f"| annotation_version | {_md_cell(', '.join(meta.get('annotation_versions') or []) or 'N/A')} |",
        f"| 数据集路径 | {_md_cell(meta.get('dataset_path'))} |",
        f"| 数据集 hash | {_md_cell(meta.get('dataset_hash'))} |",
        f"| split | {_md_cell(meta.get('split'))} |",
        f"| split_manifest_hash | {_md_cell(meta.get('split_manifest_hash'))} |",
        f"| 价格表版本 | {_md_cell(meta.get('price_table_version') or 'N/A')} |",
        "",
        "## 2. 数据说明",
        "",
        f"- 本 split 共 {data['case_count']} 条 case：正样本 {data['positive_cases']} 条、负样本 {data['negative_cases']} 条、标签 {data['label_count']} 条；synthetic 样本 {data['synthetic_cases']} 条。",
        f"- source 分布: {json_inline(data['source_counts'])}",
        f"- tag 分布: {json_inline(data['tag_counts'])}",
        f"- 留出说明: {data['test_holdout_note']}",
        "",
        "## 3. 主表（real-only 与 with-synthetic）",
        "",
    ]
    lines.extend(_render_scope_table("real-only（主口径）", scopes["real_only"], latency, cost))
    lines.extend(_render_scope_table("with-synthetic（全量口径）", scopes["with_synthetic"], latency, cost))

    target_rows: list[tuple[str, str, str]] = [
        ("严重问题召回", "≥ 0.8000", "severe_recall"),
        ("F1（micro，主指标）", "≥ 0.6500", "f1"),
        ("误报占比 FP/(TP+FP)", "≤ 0.2000", "fp_ratio"),
        ("P95 延迟 (ms)", "≤ 60000", "p95_latency_ms"),
        ("单 case 平均成本 (CNY)", "≤ 0.5", "avg_cost_per_case_cny"),
        ("Schema 最终合法率", "≥ 0.9800", "schema_valid_rate_final"),
    ]
    lines.extend(
        [
            "### 目标核对（主口径 real-only）",
            "",
            "| 指标 | 目标 | 实测 | 结论 |",
            "|---|---|---|---|",
        ]
    )
    for name, target_text, key in target_rows:
        actual_text, verdict = _actual_and_verdict(targets[key])
        lines.append(f"| {name} | {target_text} | {actual_text} | {verdict} |")
    lines.extend(
        [
            "",
            "> 目标值仅为验收目标，不是已取得成绩；N/A 不参与达标判定。",
            "",
        ]
    )

    lines.extend(["## 4. 逐规则明细", ""])
    for scope_key, title in (("real_only", "real-only"), ("with_synthetic", "with-synthetic")):
        lines.extend(
            [
                f"### {title}",
                "",
                "| rule_id | 类别 | 默认级别 | 标签数 | TP | FP | FN | Precision | Recall | F1 | Macro 计入 | 严重标签召回 | 负样本 FP 数 |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
            ]
        )
        for row in scopes[scope_key]["by_rule"]:
            lines.append(
                "| {rule_id} | {category} | {default_severity} | {label_count} | {tp} | {fp} | {fn} | "
                "{precision} | {recall} | {f1} | {macro} | {severe} | {neg} |".format(
                    rule_id=_md_cell(row["rule_id"]),
                    category=_md_cell(row["category"]),
                    default_severity=_md_cell(row["default_severity"]),
                    label_count=row["label_count"],
                    tp=row["tp"],
                    fp=row["fp"],
                    fn=row["fn"],
                    precision=format_metric(row["precision"]),
                    recall=format_metric(row["recall"]),
                    f1=format_metric(row["f1"]),
                    macro="是" if row["macro_included"] else "否 (N/A)",
                    severe=format_metric(row["severe_recall"]),
                    neg=row["negative_fp_findings"],
                )
            )
        lines.append("")

    lines.extend(
        [
            "## 5. 失败与校验诊断",
            "",
            f"- 失败 case 数: {diagnostics['failed_case_count']}（{json_inline(diagnostics['failed_cases'])}）",
            f"- 降级 run 数: {diagnostics['degraded_runs']}（rules/回放模式为确定性执行，无降级）",
            f"- dropped_by_verifier: {diagnostics['dropped_by_verifier']}（rules 模式未经过 Verifier，记 N/A/0）",
            f"- invalid_predictions: {diagnostics['invalid_predictions_count']}（违规 finding 不丢弃、计 FP）",
            f"- dedup_dropped: {diagnostics['dedup_dropped_count']}，原因分布 {json_inline(diagnostics['dedup_dropped_by_reason'])}",
            f"- Schema 合法率（首次/最终）: {format_metric(diagnostics['schema_valid_rate_first'])} / {format_metric(diagnostics['schema_valid_rate_final'])}（{diagnostics['schema_note']}）",
            "",
            "## 6. 延迟与成本",
            "",
            f"- 计时范围: {latency['measurement_scope']}",
            f"- P50 / P95: {format_metric(latency['p50_ms'], 3)} ms / {format_metric(latency['p95_ms'], 3)} ms（nearest-rank）",
            f"- 延迟原始样本 (ms): {[round(v, 4) for v in latency['samples_ms']]}",
            f"- 失败 case 耗时 (ms): {latency['failed_case_samples_ms']}；失败率: {format_metric(latency['failure_rate'])}",
            f"- 失败率 >5% 幸存者偏差提示: {'是' if latency['survivorship_bias_warning'] else '否'}",
            f"- 墙钟耗时: {format_metric(latency['wall_ms'], 3)} ms",
            f"- 总成本: {format_metric(cost['total_cost_cny'])} CNY；单 case 均值: {format_metric(cost['avg_cost_per_case_cny'])} CNY；单 case 最大: {format_metric(cost['max_cost_per_case_cny'])} CNY",
            f"- token_in / token_out / LLM calls: {cost['token_in']} / {cost['token_out']} / {cost['llm_calls']}",
            f"- 价格表版本: {_md_cell(cost['price_table_version'] or 'N/A')}；说明: {cost['note']}",
            "",
            "## 7. 失败案例分析",
            "",
            f"- 漏报（FN）按规则: {json_inline(report['failure_analysis']['fn_by_rule'])}",
            f"- 误报（FP）按原因: {json_inline(report['failure_analysis']['fp_by_reason'])}",
            f"- 无效预测原因: {json_inline(report['failure_analysis']['invalid_prediction_reasons'])}",
            f"- 典型 FN case: {json_inline(report['failure_analysis']['typical_fn_cases'][:5])}",
            f"- 典型 FP case: {json_inline(report['failure_analysis']['typical_fp_cases'][:5])}",
            f"- 典型无效预测 case: {json_inline(report['failure_analysis']['typical_invalid_prediction_cases'][:5])}",
            "- 标注归因（真实缺陷/标注问题/规则边界）需在人工复核后填写；本自动报告不臆测归因。",
            "",
            "## 8. 人工采纳率",
            "",
            f"- {report['human_adoption']['note']}",
            "",
            "## 9. 已知局限与污染声明",
            "",
        ]
    )
    for item in report["limitations"]:
        lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "## 10. 附录",
            "",
            f"- run_id: `{report['run_id']}`；{report['appendix']['all_runs_note']}",
            f"- 复现说明: {report['appendix']['reproduce_note']}",
            "- 逐 case 摘要:",
            "",
            "| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for case in report["cases"]:
        lines.append(
            "| {cid} | {kind} | {source} | {labels} | {tp} | {fp} | {fn} | {inv} | {trig} | {failed} | {lat} |".format(
                cid=_md_cell(case["case_id"]),
                kind=_md_cell(case["kind"]),
                source=_md_cell(case["source"]),
                labels=len(case["labels"]),
                tp=case["tp"],
                fp=case["fp"],
                fn=case["fn"],
                inv=case["invalid_predictions"],
                trig="是" if case["triggered_negative"] else "否",
                failed="是" if case["failed"] else "否",
                lat=format_metric(case.get("latency_ms"), 3),
            )
        )
    lines.append("")
    return "\n".join(lines)


def json_inline(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
