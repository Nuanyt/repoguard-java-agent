"""T3-5 Reporter 单测：去重/排序/Top3、max_findings 截断、降级可见、空报告与快照。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from repoguard.agents import (
    DEFAULT_MAX_FINDINGS,
    ReportError,
    Reporter,
    load_schema,
)
from repoguard.models import RULE_CATALOG

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = ROOT / "tests" / "snapshots" / "report"
REPORT_SCHEMA = load_schema("report.schema.json")
VALIDATOR = Draft202012Validator(REPORT_SCHEMA, format_checker=FormatChecker())
PATH = "src/main/java/com/example/order/OrderServiceImpl.java"
OTHER_PATH = "src/main/java/com/example/cache/CacheService.java"


def _finding(
    rule_id: str = "TX-001",
    *,
    file_path: str = PATH,
    line_start: int = 20,
    line_end: int | None = None,
    title: str | None = None,
    evidence: str | None = None,
    confidence: float = 0.88,
    source: str = "rule+llm",
) -> dict:
    spec = RULE_CATALOG[rule_id]
    end = line_end if line_end is not None else line_start
    return {
        "rule_id": rule_id,
        "category": spec.category,
        "severity": spec.severity,
        "file_path": file_path,
        "line_start": line_start,
        "line_end": end,
        "title": title or f"{rule_id} finding",
        "evidence": evidence or f"{rule_id} 证据说明 at {file_path}:{line_start}-{end}",
        "evidence_refs": [
            {
                "file_path": file_path,
                "line_start": line_start,
                "line_end": line_start,
                "quote": "this.createOrder(request);",
            }
        ],
        "suggestion": "拆分到独立 Spring Bean 并通过代理调用，补充回归测试。",
        "confidence": confidence,
        "source": source,
        "status": "open",
    }


def _run(
    findings: list[dict] | None = None,
    *,
    status: str = "completed",
    degraded: bool = False,
    degrade_reason: str | None = None,
    metrics: dict | None = None,
    model: dict | None = None,
    prompt_hash: str = "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
) -> dict:
    base_metrics = {
        "latency_ms": 18420,
        "candidates": 7,
        "dropped_by_verifier": 1,
        "llm_calls": 4,
        "token_in": 9320,
        "token_out": 740,
        "cost_cny": 0.086,
        "schema_failures": 0,
    }
    if metrics:
        base_metrics.update(metrics)
    return {
        "status": status,
        "degraded": degraded,
        "degrade_reason": degrade_reason,
        "findings": copy.deepcopy(findings or []),
        "metrics": base_metrics,
        "model": model or {"provider": "openai-compatible", "name": "pinned-model-name", "temperature": 0},
        "prompt_hash": prompt_hash,
    }


def _build(run: dict, *, max_findings: int | None = None) -> dict:
    reporter = Reporter() if max_findings is None else Reporter(max_findings=max_findings)
    return reporter.build_report(
        run,
        repo="example/local-life-service",
        base_sha="abc1234",
        head_sha="def5678",
        run_id="rg-20261220-report-test",
        created_at="2026-12-20T08:00:00Z",
    )


def _snapshot_assert(name: str, actual: str) -> None:
    path = SNAPSHOT_DIR / name
    expected = path.read_text(encoding="utf-8")
    assert actual == expected


def test_report_snapshot_json_and_markdown_are_stable():
    findings = [
        _finding("TX-001", line_start=20, line_end=23, title="事务方法自调用导致 @Transactional 失效", confidence=0.9),
        _finding(
            "CA-002",
            file_path=OTHER_PATH,
            line_start=42,
            line_end=44,
            title="缓存更新缺少过期时间",
            evidence="缓存写入后未设置 TTL，可能长期驻留。",
            confidence=0.72,
            source="llm",
        ),
    ]
    report = _build(_run(findings))
    assert list(VALIDATOR.iter_errors(report)) == []
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    md_text = Reporter().render_markdown(report)
    if os.environ.get("UPDATE_REPORTS") == "1":
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        (SNAPSHOT_DIR / "report.basic.json").write_text(json_text, encoding="utf-8", newline="\n")
        (SNAPSHOT_DIR / "report.basic.md").write_text(md_text, encoding="utf-8", newline="\n")
    _snapshot_assert("report.basic.json", json_text)
    _snapshot_assert("report.basic.md", md_text)

    assert report["summary"]["headline"] == "发现 2 个问题，其中 1 个高优先级问题（1 个 HIGH、1 个 MEDIUM）"
    assert report["summary"]["counts_by_severity"] == {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 1, "LOW": 0}
    assert report["summary"]["top_findings"][0].startswith(f"TX-001 HIGH {PATH}:20-23")
    assert "位置" in md_text and f"`{PATH}:20-23`" in md_text
    assert "置信度: 0.9" in md_text
    assert "证据引用" in md_text
    assert "建议" in md_text


def test_dedupe_sort_top3_deterministic_and_audit():
    findings = [
        _finding("MB-002", line_start=10, line_end=10, confidence=0.70),
        _finding("TX-001", line_start=20, line_end=23, confidence=0.80, evidence="same evidence"),
        _finding("TX-001", line_start=21, line_end=22, confidence=0.95, evidence="other evidence"),
        _finding("TX-001", line_start=20, line_end=23, confidence=0.80, evidence="same evidence"),
        _finding("CA-001", line_start=5, line_end=5, confidence=0.99),
        _finding("CA-002", file_path=OTHER_PATH, line_start=30, line_end=30, confidence=0.66),
    ]
    reporter = Reporter()
    report = reporter.build_report(
        _run(findings),
        repo="example/repo",
        base_sha="a",
        head_sha="b",
        run_id="run-dedupe",
        created_at="2026-12-20T00:00:00Z",
    )
    assert list(VALIDATOR.iter_errors(report)) == []
    # 指纹去重 + 同文件同规则重叠去重；保留置信度更高者。
    assert len(report["findings"]) == 4
    assert report["findings"][0]["rule_id"] == "MB-002"  # CRITICAL 最高
    assert [item.split()[0] for item in report["summary"]["top_findings"]] == ["MB-002", "TX-001", "CA-001"]
    assert report["summary"]["top_findings"][1].startswith(f"TX-001 HIGH {PATH}:21-22")
    # 排序：severity desc → confidence desc
    assert [(f["severity"], f["confidence"]) for f in report["findings"]] == [
        ("CRITICAL", 0.7),
        ("HIGH", 0.95),
        ("MEDIUM", 0.99),
        ("MEDIUM", 0.66),
    ]
    audit = reporter.last_audit
    assert audit["dedup_dropped_count"] == 2
    assert {item["reason"] for item in audit["dedup_dropped"]} == {
        "duplicate_fingerprint",
        "overlapping_same_rule",
    }


def test_empty_findings_still_produces_valid_normal_report(tmp_path):
    reporter = Reporter()
    report = reporter.build_report(
        _run([]),
        repo="example/repo",
        base_sha="a",
        head_sha="b",
        run_id="run-empty",
        created_at="2026-12-20T00:00:00Z",
    )
    assert list(VALIDATOR.iter_errors(report)) == []
    assert report["status"] == "completed"
    assert report["degraded"] is False and report["degrade_reason"] is None
    assert report["findings"] == []
    assert report["summary"]["counts_by_severity"] == {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    assert report["summary"]["top_findings"] == []
    assert report["summary"]["headline"]
    md = reporter.render_markdown(report)
    assert "findings 为空" in md
    assert "降级/截断提示" not in md
    json_path, md_path = reporter.write(report, tmp_path / "out")
    assert json_path == tmp_path / "out" / "report.json"
    assert md_path == tmp_path / "out" / "report.md"
    assert json.loads(json_path.read_text(encoding="utf-8")) == report
    assert md_path.read_text(encoding="utf-8") == md


def test_max_findings_truncation_is_visible_and_schema_valid():
    findings = [
        _finding("MB-002", line_start=10, confidence=0.90),
        _finding("TX-001", line_start=20, confidence=0.85),
        _finding("CA-001", line_start=30, confidence=0.80),
        _finding("LK-001", line_start=40, confidence=0.75),
    ]
    reporter = Reporter(max_findings=2)
    report = reporter.build_report(
        _run(findings),
        repo="example/repo",
        base_sha="a",
        head_sha="b",
        run_id="run-truncated",
        created_at="2026-12-20T00:00:00Z",
    )
    assert list(VALIDATOR.iter_errors(report)) == []
    assert len(report["findings"]) == 2
    assert report["status"] == "degraded"
    assert report["degraded"] is True
    assert "report_truncated" in report["degrade_reason"]
    assert "max_findings=2" in report["degrade_reason"]
    assert "omitted 2" in report["degrade_reason"]
    assert sum(report["summary"]["counts_by_severity"].values()) == 2
    assert len(report["summary"]["top_findings"]) == 2
    md = reporter.render_markdown(report)
    assert "降级/截断提示" in md
    assert "report_truncated" in md
    assert reporter.last_audit["truncated"] is True
    assert reporter.last_audit["omitted_by_max_findings"] == 2


def test_degraded_reason_preserved_with_truncation_and_without():
    run = _run(
        [_finding("TX-001", line_start=20), _finding("CA-001", line_start=30)],
        status="degraded",
        degraded=True,
        degrade_reason="all_batches_failed: LLM_TIMEOUT; deterministic rule fallback applied",
    )
    report = _build(run, max_findings=5)
    assert list(VALIDATOR.iter_errors(report)) == []
    assert report["status"] == "degraded"
    assert report["degrade_reason"] == run["degrade_reason"]
    assert report["findings"][0]["source"] == "rule+llm"  # Reporter 不改写已验证 finding
    md = Reporter().render_markdown(report)
    assert "LLM_TIMEOUT" in md and "降级/截断提示" in md

    truncated = _build(run, max_findings=1)
    assert list(VALIDATOR.iter_errors(truncated)) == []
    assert truncated["degraded"] is True
    assert run["degrade_reason"] in truncated["degrade_reason"]
    assert "report_truncated" in truncated["degrade_reason"]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda run: run["findings"][0].update(severity="CRITICAL"), id="rule-mismatch"),
        pytest.param(lambda run: run["findings"][0].pop("evidence_refs"), id="missing-refs"),
        pytest.param(lambda run: run["findings"][0].update(extra="x"), id="extra-field"),
        pytest.param(lambda run: run["findings"].append("not-a-dict"), id="non-mapping"),
    ],
)
def test_invalid_finding_is_rejected_not_fabricated(mutate):
    run = _run([_finding()])
    mutate(run)
    with pytest.raises(ReportError):
        _build(run)


@pytest.mark.parametrize(
    "run",
    [
        {"status": "completed", "degraded": True, "degrade_reason": "x"},
        {"status": "degraded", "degraded": True, "degrade_reason": None},
        {"status": "completed", "degraded": False, "degrade_reason": "unexpected"},
        {"status": "unknown", "degraded": False, "degrade_reason": None},
    ],
)
def test_invalid_run_contract_is_rejected(run):
    base = _run([])
    base.update(run)
    with pytest.raises(ReportError):
        _build(base)


def test_reporter_constructor_validation():
    assert DEFAULT_MAX_FINDINGS == 10
    with pytest.raises(ValueError):
        Reporter(max_findings=0)
    with pytest.raises(ValueError):
        Reporter(max_findings=True)
    with pytest.raises(ValueError):
        Reporter(top_n=0)
    with pytest.raises(ValueError):
        Reporter(top_n=4)
