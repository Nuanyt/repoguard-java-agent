"""T3-5 Reporter：确定性去重、排序、摘要模板与 report.json/report.md 写出。

Reporter 不调用 LLM，只消费经 Evidence Verifier 校验后的运行结果：
- 输入 finding 必须先通过 finding schema，否则拒绝生成报告（不静默伪造或改写）；
- 去重优先级与评测 matcher 一致，保证报告与评测口径可复现；
- 支持 ``max_findings`` 截断，截断会以 ``degraded`` 与明确原因对读者可见；
- 生成结果再次通过 ``report.schema.json`` 全量校验后返回。
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

from ..models import SEVERITIES, severity_rank
from .prompts import load_schema
from .verifier import ReviewRunResult

REPORT_SCHEMA_NAME = "report.schema.json"
FINDING_SCHEMA_NAME = "finding.schema.json"
DEFAULT_MAX_FINDINGS = 10
DEFAULT_TOP_FINDINGS = 3
_METRIC_FIELDS = (
    "latency_ms",
    "candidates",
    "dropped_by_verifier",
    "llm_calls",
    "token_in",
    "token_out",
    "cost_cny",
    "schema_failures",
)


class ReportError(ValueError):
    """Reporter 输入或最终报告契约错误。"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _fingerprint(finding: Mapping[str, Any]) -> str:
    normalized_evidence = _normalize_whitespace(str(finding.get("evidence", "")))[:256]
    base = (
        f"{finding['rule_id']}|{finding['file_path']}|"
        f"{finding['line_start']}-{finding['line_end']}|{normalized_evidence}"
    )
    return "sha256:" + hashlib.sha256(base.encode("utf-8")).hexdigest()


def _priority_key(finding: Mapping[str, Any], index: int, fingerprint: str) -> tuple[Any, ...]:
    return (
        -float(finding["confidence"]),
        -severity_rank(str(finding["severity"])),
        str(finding["file_path"]),
        int(finding["line_start"]),
        int(finding["line_end"]),
        fingerprint,
        index,
    )


def _final_sort_key(finding: Mapping[str, Any], fingerprint: str) -> tuple[Any, ...]:
    return (
        -severity_rank(str(finding["severity"])),
        -float(finding["confidence"]),
        str(finding["file_path"]),
        int(finding["line_start"]),
        int(finding["line_end"]),
        str(finding["rule_id"]),
        fingerprint,
    )


def _schema_error_text(error: Any) -> str:
    location = "/".join(str(part) for part in error.absolute_path) or "$"
    return f"{location}: {error.message}"


def _dedupe_findings(
    findings: Sequence[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], str]], list[dict[str, Any]]]:
    indexed = [(index, finding, _fingerprint(finding)) for index, finding in enumerate(findings)]
    ordered = sorted(indexed, key=lambda item: _priority_key(item[1], item[0], item[2]))

    seen_fingerprints: set[str] = set()
    after_fingerprint: list[tuple[int, dict[str, Any], str]] = []
    dropped: list[dict[str, Any]] = []
    for index, finding, fingerprint in ordered:
        if fingerprint in seen_fingerprints:
            dropped.append(
                {
                    "index": index,
                    "rule_id": finding["rule_id"],
                    "file_path": finding["file_path"],
                    "line_start": finding["line_start"],
                    "line_end": finding["line_end"],
                    "reason": "duplicate_fingerprint",
                    "fingerprint": fingerprint,
                }
            )
            continue
        seen_fingerprints.add(fingerprint)
        after_fingerprint.append((index, finding, fingerprint))

    kept_by_file_rule: dict[tuple[str, str], list[dict[str, Any]]] = {}
    kept: list[tuple[int, dict[str, Any], str]] = []
    for index, finding, fingerprint in after_fingerprint:
        key = (str(finding["file_path"]), str(finding["rule_id"]))
        overlap: dict[str, Any] | None = None
        for existing in kept_by_file_rule.get(key, []):
            if (
                int(finding["line_start"]) <= int(existing["line_end"])
                and int(existing["line_start"]) <= int(finding["line_end"])
            ):
                overlap = existing
                break
        if overlap is not None:
            dropped.append(
                {
                    "index": index,
                    "rule_id": finding["rule_id"],
                    "file_path": finding["file_path"],
                    "line_start": finding["line_start"],
                    "line_end": finding["line_end"],
                    "reason": "overlapping_same_rule",
                    "fingerprint": fingerprint,
                    "kept_line_start": overlap["line_start"],
                    "kept_line_end": overlap["line_end"],
                }
            )
            continue
        kept.append((index, finding, fingerprint))
        kept_by_file_rule.setdefault(key, []).append(finding)

    kept.sort(key=lambda item: _final_sort_key(item[1], item[2]))
    dropped.sort(key=lambda item: (item["index"], item["reason"]))
    return [(finding, fingerprint) for _, finding, fingerprint in kept], dropped


def _headline(counts: Mapping[str, int], total: int) -> str:
    if total == 0:
        return "未发现需要报告的问题（0 个 finding）"
    high_total = counts["CRITICAL"] + counts["HIGH"]
    parts = [f"{counts[sev]} 个 {sev}" for sev in SEVERITIES if counts[sev] > 0]
    detail = "、".join(parts)
    if high_total == total:
        return f"发现 {high_total} 个高优先级问题（{detail}）"
    if high_total > 0:
        return f"发现 {total} 个问题，其中 {high_total} 个高优先级问题（{detail}）"
    return f"发现 {total} 个问题（{detail}）"


def _top_finding_text(finding: Mapping[str, Any]) -> str:
    return (
        f"{finding['rule_id']} {finding['severity']} "
        f"{finding['file_path']}:{finding['line_start']}-{finding['line_end']} "
        f"{finding['title']}"
    )


def _coerce_run_payload(run_result: Any) -> dict[str, Any]:
    if isinstance(run_result, ReviewRunResult):
        return run_result.to_dict()
    if isinstance(run_result, Mapping):
        return copy.deepcopy(dict(run_result))
    if hasattr(run_result, "to_dict") and callable(run_result.to_dict):
        payload = run_result.to_dict()
        if isinstance(payload, Mapping):
            return copy.deepcopy(dict(payload))
    raise ReportError(
        "run_result must be ReviewRunResult or a mapping with status/degraded/"
        "degrade_reason/findings/metrics/model/prompt_hash"
    )


class Reporter:
    """ReviewRunResult → report.schema.json 报告对象与本地可读 Markdown。"""

    def __init__(
        self,
        *,
        max_findings: int = DEFAULT_MAX_FINDINGS,
        top_n: int = DEFAULT_TOP_FINDINGS,
        report_schema: Mapping[str, Any] | None = None,
        finding_schema: Mapping[str, Any] | None = None,
    ) -> None:
        if isinstance(max_findings, bool) or not isinstance(max_findings, int) or max_findings < 1:
            raise ValueError("max_findings must be a positive integer")
        if isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= DEFAULT_TOP_FINDINGS:
            raise ValueError("top_n must be between 1 and 3")
        report_schema_dict = dict(report_schema) if report_schema is not None else load_schema(REPORT_SCHEMA_NAME)
        finding_schema_dict = dict(finding_schema) if finding_schema is not None else load_schema(FINDING_SCHEMA_NAME)
        try:
            Draft202012Validator.check_schema(report_schema_dict)
            Draft202012Validator.check_schema(finding_schema_dict)
        except SchemaError as exc:
            raise ValueError(f"invalid report/finding schema: {exc.message}") from exc
        self.max_findings = max_findings
        self.top_n = top_n
        self.report_schema = report_schema_dict
        self.finding_schema = finding_schema_dict
        self._report_validator = Draft202012Validator(report_schema_dict, format_checker=FormatChecker())
        self._finding_validator = Draft202012Validator(finding_schema_dict, format_checker=FormatChecker())
        self._last_audit: dict[str, Any] = {}

    def _validate_findings(self, raw_findings: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_findings, (list, tuple)):
            raise ReportError("run_result.findings must be a list")
        validated: list[dict[str, Any]] = []
        for index, raw in enumerate(raw_findings):
            if not isinstance(raw, Mapping):
                raise ReportError(f"findings[{index}] must be a JSON object")
            finding = copy.deepcopy(dict(raw))
            # 独立 finding schema 不应携带 fingerprint 等额外字段。
            errors = sorted(
                self._finding_validator.iter_errors(finding),
                key=lambda error: [str(part) for part in error.absolute_path],
            )
            if errors:
                raise ReportError(
                    f"findings[{index}] violates finding schema: {_schema_error_text(errors[0])}"
                )
            validated.append(finding)
        return validated

    def _metrics(self, raw_metrics: Any) -> dict[str, Any]:
        if not isinstance(raw_metrics, Mapping):
            raise ReportError("run_result.metrics must be a mapping")
        missing = [field for field in _METRIC_FIELDS if field not in raw_metrics]
        if missing:
            raise ReportError(f"run_result.metrics missing field(s): {', '.join(missing)}")
        return {field: copy.deepcopy(raw_metrics[field]) for field in _METRIC_FIELDS}

    def _model_info(self, raw_model: Any) -> dict[str, Any]:
        if not isinstance(raw_model, Mapping):
            raise ReportError("run_result.model must be a mapping with provider/name/temperature")
        missing = [field for field in ("provider", "name", "temperature") if field not in raw_model]
        if missing:
            raise ReportError(f"run_result.model missing field(s): {', '.join(missing)}")
        return {field: copy.deepcopy(raw_model[field]) for field in ("provider", "name", "temperature")}

    def build_report(
        self,
        run_result: Any,
        *,
        repo: str,
        base_sha: str,
        head_sha: str,
        run_id: str | None = None,
        created_at: str | None = None,
        max_findings: int | None = None,
    ) -> dict[str, Any]:
        limit = self.max_findings if max_findings is None else max_findings
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ReportError("max_findings must be a positive integer")
        for name, value in (("repo", repo), ("base_sha", base_sha), ("head_sha", head_sha)):
            if not isinstance(value, str) or not value.strip():
                raise ReportError(f"{name} must be a non-empty string")

        payload = _coerce_run_payload(run_result)
        status = payload.get("status")
        if status not in {"completed", "degraded", "failed"}:
            raise ReportError(f"unsupported run status: {status!r}")
        degraded = payload.get("degraded")
        if not isinstance(degraded, bool):
            raise ReportError("run_result.degraded must be a boolean")
        degrade_reason = payload.get("degrade_reason")
        if degraded:
            if not isinstance(degrade_reason, str) or not degrade_reason.strip():
                raise ReportError("degraded run must provide a non-empty degrade_reason")
        elif degrade_reason is not None:
            raise ReportError("non-degraded run must have degrade_reason=null")
        if status == "degraded" and not degraded:
            raise ReportError("status=degraded requires degraded=true")
        if status == "completed" and degraded:
            raise ReportError("status=completed requires degraded=false")

        prompt_hash = payload.get("prompt_hash")
        if not isinstance(prompt_hash, str) or not prompt_hash.strip():
            raise ReportError("run_result.prompt_hash must be a non-empty string")

        findings = self._validate_findings(payload.get("findings", []))
        kept, dedup_dropped = _dedupe_findings(findings)
        total_before_limit = len(kept)
        omitted = max(0, total_before_limit - limit)
        final_findings = [finding for finding, _ in kept[:limit]]

        effective_degraded = degraded
        effective_status = status
        reasons: list[str] = []
        if degraded and isinstance(degrade_reason, str) and degrade_reason.strip():
            reasons.append(degrade_reason.strip())
        if omitted:
            effective_degraded = True
            if effective_status != "failed":
                effective_status = "degraded"
            reasons.append(
                f"report_truncated: max_findings={limit} omitted {omitted} finding(s) "
                f"out of {total_before_limit}"
            )
        effective_reason = "; ".join(reasons) if effective_degraded else None
        if effective_degraded and not effective_reason:
            raise ReportError("degraded report requires a non-empty reason")

        counts = {severity: 0 for severity in SEVERITIES}
        for finding in final_findings:
            counts[str(finding["severity"])] += 1
        top_findings = [_top_finding_text(finding) for finding in final_findings[: self.top_n]]

        report: dict[str, Any] = {
            "schema_version": "0.1",
            "run_id": run_id or f"rg-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}",
            "repo": repo.strip(),
            "base_sha": base_sha.strip(),
            "head_sha": head_sha.strip(),
            "status": effective_status,
            "degraded": effective_degraded,
            "degrade_reason": effective_reason,
            "summary": {
                "headline": _headline(counts, len(final_findings)),
                "counts_by_severity": counts,
                "top_findings": top_findings,
            },
            "findings": final_findings,
            "metrics": self._metrics(payload.get("metrics")),
            "model": self._model_info(payload.get("model")),
            "prompt_hash": prompt_hash.strip(),
            "created_at": created_at or _utc_now_iso(),
        }

        errors = sorted(
            self._report_validator.iter_errors(report),
            key=lambda error: [str(part) for part in error.absolute_path],
        )
        if errors:
            raise ReportError(f"generated report violates report schema: {_schema_error_text(errors[0])}")

        # 截断/去重审计信息不写入 report.json（schema additionalProperties=false），
        # 以元数据方式返回给调用方/评测统计，避免污染对外报告契约。
        self._last_audit = {
            "dedup_dropped": dedup_dropped,
            "dedup_dropped_count": len(dedup_dropped),
            "input_finding_count": len(findings),
            "deduped_count": total_before_limit,
            "truncated": bool(omitted),
            "omitted_by_max_findings": omitted,
            "max_findings": limit,
        }
        return report

    @property
    def last_audit(self) -> dict[str, Any]:
        """最近一次 build_report 的去重/截断审计（非报告 schema 字段）。"""
        return copy.deepcopy(self._last_audit)

    def render_markdown(self, report: Mapping[str, Any]) -> str:
        return render_report_markdown(report)

    def write(self, report: Mapping[str, Any], output_dir: str | Path) -> tuple[Path, Path]:
        return write_report_files(report, output_dir)


def _md_escape_inline(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _md_code_quote(text: Any) -> str:
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
    if "`" in raw:
        return raw.replace("`", "\\`").replace("\n", " ")
    return "`" + raw.replace("\n", " ") + "`"


def render_report_markdown(report: Mapping[str, Any]) -> str:
    """把已校验的 report 对象渲染为本地可读 Markdown（中文 UTF-8）。"""
    summary = report["summary"]
    counts = summary["counts_by_severity"]
    findings = report.get("findings", [])
    metrics = report["metrics"]
    model = report["model"]
    status_label = {
        "completed": "completed（正常完成）",
        "degraded": "degraded（降级结果）",
        "failed": "failed（失败）",
    }.get(str(report["status"]), str(report["status"]))

    lines: list[str] = [
        "# RepoGuard 审查报告",
        "",
    ]
    if report.get("degraded"):
        lines.extend(
            [
                f"> **降级/截断提示**：{_md_escape_inline(report.get('degrade_reason') or '')}",
                "",
            ]
        )
    lines.extend(
        [
            "## 元信息",
            "",
            "| 字段 | 值 |",
            "|---|---|",
            f"| run_id | {_md_escape_inline(report['run_id'])} |",
            f"| 仓库 | {_md_escape_inline(report['repo'])} |",
            f"| base_sha | `{_md_escape_inline(report['base_sha'])}` |",
            f"| head_sha | `{_md_escape_inline(report['head_sha'])}` |",
            f"| 状态 | {_md_escape_inline(status_label)} |",
            f"| 降级 | {'是' if report['degraded'] else '否'} |",
            f"| 模型 | {_md_escape_inline(model['provider'])} / {_md_escape_inline(model['name'])}（temperature={model['temperature']}） |",
            f"| Prompt hash | `{_md_escape_inline(report['prompt_hash'])}` |",
            f"| 生成时间 | {_md_escape_inline(report['created_at'])} |",
            f"| schema_version | `{_md_escape_inline(report['schema_version'])}` |",
            "",
            "## 摘要",
            "",
            f"**{_md_escape_inline(summary['headline'])}**",
            "",
            "| CRITICAL | HIGH | MEDIUM | LOW | 合计 |",
            "|---:|---:|---:|---:|---:|",
            f"| {counts['CRITICAL']} | {counts['HIGH']} | {counts['MEDIUM']} | {counts['LOW']} | {len(findings)} |",
            "",
        ]
    )
    if summary["top_findings"]:
        lines.append("### Top 3 优先处理")
        lines.append("")
        for index, item in enumerate(summary["top_findings"], start=1):
            lines.append(f"{index}. {_md_escape_inline(item)}")
        lines.append("")
    else:
        lines.extend(["### Top 3 优先处理", "", "无。", ""])

    lines.extend(
        [
            "## 运行指标",
            "",
            "| 指标 | 值 |",
            "|---|---:|",
            f"| latency_ms | {metrics['latency_ms']} |",
            f"| candidates | {metrics['candidates']} |",
            f"| dropped_by_verifier | {metrics['dropped_by_verifier']} |",
            f"| llm_calls | {metrics['llm_calls']} |",
            f"| token_in | {metrics['token_in']} |",
            f"| token_out | {metrics['token_out']} |",
            f"| cost_cny | {metrics['cost_cny']} |",
            f"| schema_failures | {metrics['schema_failures']} |",
            "",
            "## 审查发现",
            "",
        ]
    )
    if not findings:
        lines.extend(["未发现需要报告的问题（findings 为空）。", ""])
    else:
        for index, finding in enumerate(findings, start=1):
            lines.extend(
                [
                    f"### {index}. [{finding['severity']}] {_md_escape_inline(finding['title'])}",
                    "",
                    f"- 规则: `{finding['rule_id']}`（{finding['category']}）",
                    f"- 位置: `{finding['file_path']}:{finding['line_start']}-{finding['line_end']}`",
                    f"- 级别: {finding['severity']}",
                    f"- 置信度: {finding['confidence']}",
                    f"- 来源: {finding['source']}",
                    f"- 状态: {finding['status']}",
                    f"- 证据: {_md_escape_inline(finding['evidence'])}",
                    "- 证据引用:",
                ]
            )
            for ref in finding["evidence_refs"]:
                lines.append(
                    f"  - `{ref['file_path']}:{ref['line_start']}-{ref['line_end']}`: "
                    f"{_md_code_quote(ref['quote'])}"
                )
            lines.extend(
                [
                    f"- 建议: {_md_escape_inline(finding['suggestion'])}",
                    "",
                ]
            )

    lines.extend(
        [
            "---",
            "",
            "本报告由 RepoGuard Reporter 基于确定性模板生成；finding 均经 Evidence Verifier 校验。",
            "",
        ]
    )
    return "\n".join(lines)


def write_report_files(report: Mapping[str, Any], output_dir: str | Path) -> tuple[Path, Path]:
    """写出 ``<output_dir>/report.json`` 与 ``report.md``，返回两个路径。"""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "report.json"
    md_path = directory / "report.md"
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    json_path.write_text(json_text, encoding="utf-8", newline="\n")
    md_path.write_text(render_report_markdown(report), encoding="utf-8", newline="\n")
    return json_path, md_path


__all__ = [
    "DEFAULT_MAX_FINDINGS",
    "DEFAULT_TOP_FINDINGS",
    "FINDING_SCHEMA_NAME",
    "REPORT_SCHEMA_NAME",
    "ReportError",
    "Reporter",
    "render_report_markdown",
    "write_report_files",
]
