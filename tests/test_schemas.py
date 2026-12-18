"""T0-3 数据契约 Schema 的离线校验测试。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS_DIR = ROOT / "schemas"
EXAMPLES_DIR = SCHEMAS_DIR / "examples"


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


FINDING_SCHEMA = load_json(SCHEMAS_DIR / "finding.schema.json")
REPORT_SCHEMA = load_json(SCHEMAS_DIR / "report.schema.json")
REVIEWER_OUTPUT_SCHEMA = load_json(SCHEMAS_DIR / "reviewer-output.schema.json")

VALID_FINDING = load_json(EXAMPLES_DIR / "finding.valid.json")
VALID_REPORT = load_json(EXAMPLES_DIR / "report.valid.json")
VALID_REVIEWER_FINDING = load_json(EXAMPLES_DIR / "reviewer-output.finding.json")
VALID_REVIEWER_EMPTY = load_json(EXAMPLES_DIR / "reviewer-output.empty.json")


def make_validator(schema: dict) -> Draft202012Validator:
    return Draft202012Validator(schema, format_checker=FormatChecker())


def assert_valid(schema: dict, instance: dict) -> None:
    errors = list(make_validator(schema).iter_errors(instance))
    assert not errors, "\n".join(error.message for error in errors)


def assert_invalid(schema: dict, instance: dict) -> None:
    errors = list(make_validator(schema).iter_errors(instance))
    assert errors, f"expected invalid instance to be rejected: {instance!r}"


def test_schemas_are_valid_draft_2020_12() -> None:
    for schema in (FINDING_SCHEMA, REPORT_SCHEMA, REVIEWER_OUTPUT_SCHEMA):
        Draft202012Validator.check_schema(schema)


def test_examples_are_valid() -> None:
    assert_valid(FINDING_SCHEMA, VALID_FINDING)
    assert_valid(REPORT_SCHEMA, VALID_REPORT)
    assert_valid(REVIEWER_OUTPUT_SCHEMA, VALID_REVIEWER_FINDING)
    assert_valid(REVIEWER_OUTPUT_SCHEMA, VALID_REVIEWER_EMPTY)


def test_embedded_finding_matches_standalone_schema() -> None:
    standalone = {
        key: value
        for key, value in FINDING_SCHEMA.items()
        if key not in {"$schema", "$id", "$defs"}
    }
    assert REPORT_SCHEMA["$defs"]["finding"] == standalone
    assert REVIEWER_OUTPUT_SCHEMA["$defs"]["finding"] == standalone

    for schema in (REPORT_SCHEMA, REVIEWER_OUTPUT_SCHEMA):
        assert schema["$defs"]["evidence_ref"] == FINDING_SCHEMA["$defs"]["evidence_ref"]


def test_empty_report_is_valid() -> None:
    report = copy.deepcopy(VALID_REPORT)
    report["findings"] = []
    report["summary"]["counts_by_severity"] = {
        "CRITICAL": 0,
        "HIGH": 0,
        "MEDIUM": 0,
        "LOW": 0,
    }
    report["summary"]["top_findings"] = []
    assert_valid(REPORT_SCHEMA, report)


@pytest.mark.parametrize(
    "rule_id, category, severity",
    [
        ("TX-001", "transaction", "HIGH"),
        ("TX-002", "transaction", "HIGH"),
        ("MB-001", "persistence", "HIGH"),
        ("MB-002", "persistence", "CRITICAL"),
        ("CA-001", "cache", "MEDIUM"),
        ("CA-002", "cache", "MEDIUM"),
        ("CA-003", "cache", "HIGH"),
        ("LK-001", "lock", "HIGH"),
        ("MQ-001", "messaging", "HIGH"),
        ("CC-001", "concurrency", "HIGH"),
        ("CC-002", "concurrency", "HIGH"),
        ("SE-001", "serialization", "MEDIUM"),
    ],
)
def test_rule_id_category_severity_matrix(rule_id: str, category: str, severity: str) -> None:
    finding = copy.deepcopy(VALID_FINDING)
    finding.update(rule_id=rule_id, category=category, severity=severity)
    assert_valid(FINDING_SCHEMA, finding)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda f: f.update(extra="x"), id="additional-property"),
        pytest.param(lambda f: f.pop("evidence_refs"), id="missing-evidence-refs"),
        pytest.param(lambda f: f.update(evidence_refs=[]), id="empty-evidence-refs"),
        pytest.param(lambda f: f.update(status="resolved"), id="status-not-open"),
        pytest.param(lambda f: f.update(confidence=1.01), id="confidence-above-1"),
        pytest.param(lambda f: f.update(confidence=-0.01), id="confidence-below-0"),
        pytest.param(lambda f: f.update(line_start=0), id="line-start-not-1-based"),
        pytest.param(lambda f: f.update(line_end=0), id="line-end-not-1-based"),
        pytest.param(lambda f: f.update(source="bot"), id="unknown-source"),
        pytest.param(lambda f: f.update(rule_id="TX-999"), id="unknown-rule"),
        pytest.param(lambda f: f.update(rule_id="MB-002"), id="rule-mismatch-category-severity"),
        pytest.param(lambda f: f.update(severity="CRITICAL"), id="reviewer-cannot-upgrade-severity"),
        pytest.param(lambda f: f.update(category="cache"), id="category-mismatch"),
        pytest.param(lambda f: f.update(severity="LOW"), id="severity-default-mismatch"),
        pytest.param(
            lambda f: f["evidence_refs"][0].update(extra="x"),
            id="evidence-ref-additional-property",
        ),
        pytest.param(
            lambda f: f["evidence_refs"][0].pop("quote"),
            id="evidence-ref-missing-quote",
        ),
        pytest.param(
            lambda f: f["evidence_refs"][0].update(quote=""),
            id="evidence-ref-empty-quote",
        ),
        pytest.param(lambda f: f.update(file_path="/etc/passwd"), id="absolute-path"),
        pytest.param(
            lambda f: f.update(file_path="src\\main\\java\\A.java"),
            id="backslash-path",
        ),
        pytest.param(
            lambda f: f.update(file_path="src/../secret/A.java"),
            id="dotdot-segment",
        ),
        pytest.param(lambda f: f.update(file_path=".."), id="dotdot-only"),
        pytest.param(
            lambda f: f.update(file_path="C:/repo/src/A.java"),
            id="drive-letter-path",
        ),
        pytest.param(lambda f: f.update(file_path=""), id="empty-path"),
    ],
)
def test_invalid_findings_are_rejected(mutate) -> None:
    finding = copy.deepcopy(VALID_FINDING)
    mutate(finding)
    assert_invalid(FINDING_SCHEMA, finding)


@pytest.mark.parametrize(
    "path",
    [
        "src/main/java/com/example/order/OrderServiceImpl.java",
        "src/main/java/..hidden/Foo.java",
        "src/main/java/version.../Foo.java",
        "README.md",
    ],
)
def test_posix_relative_paths_are_accepted(path: str) -> None:
    finding = copy.deepcopy(VALID_FINDING)
    finding["file_path"] = path
    finding["evidence_refs"][0]["file_path"] = path
    assert_valid(FINDING_SCHEMA, finding)


def test_valid_degraded_report_is_accepted() -> None:
    report = copy.deepcopy(VALID_REPORT)
    report["status"] = "degraded"
    report["degraded"] = True
    report["degrade_reason"] = "llm_timeout: budget exhausted; fell back to rule candidates"
    assert_valid(REPORT_SCHEMA, report)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda r: r.update(degraded=True, degrade_reason=None),
            id="degraded-without-reason",
        ),
        pytest.param(
            lambda r: r.update(degraded=True, degrade_reason=""),
            id="degraded-empty-reason",
        ),
        pytest.param(
            lambda r: r.update(degraded=False, degrade_reason="should be null"),
            id="not-degraded-with-reason",
        ),
        pytest.param(
            lambda r: r.update(status="degraded"),
            id="status-degraded-flag-false",
        ),
        pytest.param(
            lambda r: r.update(
                status="completed",
                degraded=True,
                degrade_reason="inconsistent",
            ),
            id="status-completed-flag-true",
        ),
        pytest.param(lambda r: r.update(extra="x"), id="report-additional-property"),
        pytest.param(lambda r: r.pop("metrics"), id="report-missing-metrics"),
        pytest.param(
            lambda r: r["metrics"].update(dropped_by_verifier=-1),
            id="negative-metric",
        ),
        pytest.param(
            lambda r: r["findings"].append(dict(VALID_FINDING, status="resolved")),
            id="invalid-finding-in-report",
        ),
        pytest.param(
            lambda r: r["summary"]["counts_by_severity"].pop("LOW"),
            id="missing-severity-count",
        ),
        pytest.param(
            lambda r: r["summary"].update(top_findings=["a", "b", "c", "d"]),
            id="top-findings-over-3",
        ),
        pytest.param(
            lambda r: r.update(created_at="not-a-date"),
            id="invalid-created-at",
        ),
    ],
)
def test_invalid_reports_are_rejected(mutate) -> None:
    report = copy.deepcopy(VALID_REPORT)
    mutate(report)
    assert_invalid(REPORT_SCHEMA, report)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda o: o.pop("findings"), id="missing-findings"),
        pytest.param(lambda o: o.update(extra="x"), id="additional-property"),
        pytest.param(
            lambda o: o.update(
                findings=[copy.deepcopy(VALID_FINDING) for _ in range(6)]
            ),
            id="more-than-5-findings",
        ),
        pytest.param(
            lambda o: o["findings"][0].update(severity="CRITICAL"),
            id="invalid-finding",
        ),
    ],
)
def test_invalid_reviewer_outputs_are_rejected(mutate) -> None:
    output = copy.deepcopy(VALID_REVIEWER_FINDING)
    mutate(output)
    assert_invalid(REVIEWER_OUTPUT_SCHEMA, output)
