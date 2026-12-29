"""Agent 执行摘要与反馈沉淀回归候选测试。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from repoguard.agents import OfflineStubBackend
from repoguard.api import ApiSettings, create_app
from repoguard.cli import app as cli_app
from repoguard.scan.models import ScanLimits, ScanSnapshot
from repoguard.scan.scanner import scan_snapshot
from repoguard.scan.sources.local import load_local_source
from repoguard.storage import ReviewRepository

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"
UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}


def test_agent_review_timeline_exposes_four_agent_phases(tmp_path, monkeypatch):
    monkeypatch.delenv("REPOGUARD_SCAN_RETRIEVAL_CONTEXT", raising=False)
    repo = tmp_path / "repo"
    target = repo / ORDER_SERVICE
    target.parent.mkdir(parents=True)
    shutil.copy2(FIXTURE_REPO / ORDER_SERVICE, target)
    source = load_local_source(str(repo), limits=ScanLimits(), selection=None)
    snapshot = ScanSnapshot(
        scan_id="scan-flow-test",
        source="local_folder",
        repo=source.repo,
        project_root=source.project_root,
        revision=source.revision,
        scope="folder",
        target_scope="folder",
        files=source.files,
        primary_file=source.primary_file,
        content_hash=source.content_hash,
        is_dirty=source.is_dirty,
        limits=ScanLimits(),
        warnings=source.warnings,
    )
    result = scan_snapshot(
        snapshot,
        mode="agent_review",
        backend=OfflineStubBackend(),
        max_findings=10,
    )
    steps = [entry for entry in result.timeline if isinstance(entry, dict)]
    policy_steps = [entry for entry in steps if entry.get("step") == "model_policy"]
    assert policy_steps and policy_steps[0]["status"] == "completed"
    assert policy_steps[0]["tier"] in ("offline_stub", "unknown")
    assert policy_steps[0]["decision_reason"]
    summaries = [entry for entry in steps if entry.get("step") == "agent_summary"]
    assert len(summaries) == 1
    summary = summaries[0]
    assert [phase["id"] for phase in summary["phases"]] == [
        "task_decomposition",
        "model_adaptation",
        "execution",
        "validation",
    ]
    assert summary["phases"][0]["label"] == "任务拆解"
    assert summary["phases"][1]["label"] == "模型适配决策"
    assert summary["phases"][2]["label"] == "执行推进"
    assert summary["phases"][3]["label"] == "结果校验"
    evidence = summary["evidence"]
    assert evidence["candidates"] >= 1
    assert "tool_calls" in evidence and "reflection_rounds" in evidence
    assert "retrieval_blocks" in evidence
    assert summary["degrade_path"]
    assert all(phase["detail"] for phase in summary["phases"])


def _finding(index: int = 1) -> dict:
    return {
        "rule_id": "TX-001",
        "category": "transaction",
        "severity": "HIGH",
        "file_path": f"src/main/java/demo/Service{index}.java",
        "line_start": 10 + index,
        "line_end": 10 + index,
        "title": f"finding {index}",
        "evidence": f"evidence line {index}",
        "evidence_refs": [],
        "suggestion": "fix it",
        "confidence": 0.9,
        "source": "rule",
        "status": "open",
    }


def _report(run_id: str) -> dict:
    return {
        "schema_version": "0.1",
        "run_id": run_id,
        "repo": "octo-org/shop",
        "pr": 7,
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "status": "completed",
        "degraded": False,
        "degrade_reason": None,
        "created_at": "2026-12-29T00:00:00Z",
        "prompt_hash": "sha256:" + "0" * 64,
        "model": {"provider": "openai-compatible", "name": "glm-4.7-flash"},
        "summary": {"headline": "test", "counts_by_severity": {}, "top_findings": []},
        "metrics": {"latency_ms": 1, "candidates": 1},
        "findings": [_finding(1), _finding(2)],
    }


def test_feedback_regression_export_storage_cli_and_ui(tmp_path):
    db_path = tmp_path / "regression.db"
    repository = ReviewRepository(db_path)
    repository.save_report(_report("run-reg"), pr_number=7)
    findings = repository.list_findings("run-reg")
    repository.record_feedback(
        "false_positive",
        finding_id=findings[0]["id"],
        run_id="run-reg",
        actor="alice",
        comment="not a real bug",
        repo="octo-org/shop",
        pr_number=7,
        source="api",
    )
    repository.record_feedback(
        "accepted",
        finding_id=findings[1]["id"],
        run_id="run-reg",
        actor="bob",
        repo="octo-org/shop",
        pr_number=7,
        source="api",
    )
    payload = repository.feedback_regression_candidates()
    assert payload["auto_rule_changes"] is False
    assert payload["requires_manual_curation"] is True
    assert payload["total"] == 2
    assert payload["counts"] == {"false_positive": 1, "accepted": 1}
    by_action = {record["action"]: record for record in payload["records"]}
    assert by_action["false_positive"]["suggested_case_kind"] == "hard_negative_candidate"
    assert by_action["false_positive"]["regression_eligible"] is True
    assert by_action["accepted"]["suggested_case_kind"] == "positive_candidate"
    assert by_action["false_positive"]["repo"] == "octo-org/shop"
    assert by_action["false_positive"]["evidence"] == "evidence line 1"
    repository.close()

    runner = CliRunner()
    out_file = tmp_path / "feedback-regression.jsonl"
    result = runner.invoke(
        cli_app,
        ["feedback", "export-regression", "--db", str(db_path), "--output", str(out_file)],
    )
    assert result.exit_code == 0, result.output
    lines = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert {line["action"] for line in lines} == {"false_positive", "accepted"}
    json_result = runner.invoke(
        cli_app,
        ["feedback", "export-regression", "--db", str(db_path), "--format", "json"],
    )
    assert json_result.exit_code == 0
    assert json.loads(json_result.output)["total"] == 2
    bad_action = runner.invoke(
        cli_app,
        ["feedback", "export-regression", "--db", str(db_path), "--actions", "bogus"],
    )
    assert bad_action.exit_code == 2

    # UI API：JSON 元数据与 JSONL 下载；不自动改规则，不返回整份源码/私钥。
    settings = ApiSettings(host="127.0.0.1", api_key="test-key", db_path=str(db_path))
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    api = client.get("/ui/api/feedback/regression", headers=UI_HEADERS)
    assert api.status_code == 200, api.text
    body = api.json()
    assert body["total"] == 2 and body["auto_rule_changes"] is False
    download = client.get("/ui/api/feedback/regression?download=1", headers=UI_HEADERS)
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]
    assert len([line for line in download.text.splitlines() if line.strip()]) == 2
    assert "auto_rule_changes" in download.text
