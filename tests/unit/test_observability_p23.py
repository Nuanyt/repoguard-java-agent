"""P2-3 安全与可观测性：结构化日志脱敏、扫描落日志、看板成本/降级/耗时汇总。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from repoguard.agents import OfflineStubBackend
from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.scan.manager import ScanManager
from repoguard.ui.logging import (
    append_structured_log,
    read_structured_log_tail,
    structured_log_path,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}


def test_structured_log_redacts_secret_fields_and_never_overrides_reserved_keys(tmp_path):
    append_structured_log(
        "scan_completed",
        level="warning",
        fields={
            "event": "attempted_override",
            "ts": "1999-01-01T00:00:00Z",
            "scan_id": "scan-log-1",
            "api_key": "sk-live-structured-secret",
            "authorization": "Bearer structured-bearer-secret",
            "nested": {
                "token": "nested-token-secret",
                "password": "nested-password-secret",
                "token_in": 12,
                "token_out": 34,
                "note": "api_key=inline-secret\nforged-line",
            },
            "message": "ghp_1234567890abcdefghij",
            "depth": {"a": {"b": {"c": {"d": {"e": 1}}}}},
        },
        project_root=tmp_path,
    )
    path = structured_log_path(tmp_path)
    assert path == tmp_path / ".repoguard" / "logs" / "ui.jsonl"
    raw = path.read_text(encoding="utf-8")
    for secret in (
        "sk-live-structured-secret",
        "structured-bearer-secret",
        "nested-token-secret",
        "nested-password-secret",
        "inline-secret",
        "ghp_1234567890abcdefghij",
        "1999-01-01T00:00:00Z",
        "attempted_override",
    ):
        assert secret not in raw

    entry = json.loads(raw.strip())
    assert entry["event"] == "scan_completed"
    assert entry["level"] == "warning"
    assert entry["ts"] != "1999-01-01T00:00:00Z"
    assert entry["api_key"] == "[redacted]"
    assert entry["authorization"] == "[redacted]"
    assert entry["message"] == "[redacted]"
    assert entry["nested"]["token"] == "[redacted]"
    assert entry["nested"]["password"] == "[redacted]"
    assert entry["nested"]["token_in"] == 12
    assert entry["nested"]["token_out"] == 34
    assert "\n" not in entry["nested"]["note"]
    assert entry["depth"]["a"]["b"]["c"] == "[truncated]"


def test_read_structured_log_tail_skips_corrupt_lines_and_caps_limit(tmp_path):
    assert read_structured_log_tail(project_root=tmp_path) == []
    path = structured_log_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"event": f"ok-{index}", "level": "info"}) for index in range(6)]
    path.write_text("\n".join(["not-json", *lines, "{broken"]) + "\n", encoding="utf-8")

    entries = read_structured_log_tail(3, project_root=tmp_path)
    assert [entry["event"] for entry in entries] == ["ok-3", "ok-4", "ok-5"]
    assert len(read_structured_log_tail(9999, project_root=tmp_path)) == 6
    assert len(read_structured_log_tail(True, project_root=tmp_path)) <= 6


def test_scan_manager_writes_structured_scan_completed_log_without_source_text(tmp_path):
    manager = ScanManager(
        InMemoryReviewStore(),
        backend_factory=lambda offline: OfflineStubBackend(),
        structured_log_root=tmp_path,
    )
    created = manager.create_local_scan(str(FIXTURE_REPO), mode="rules_fast", max_findings=10)
    scan_id = created["scan_id"]
    deadline = time.time() + 10
    final = None
    while time.time() < deadline:
        current = manager.get_scan(scan_id)
        assert current is not None
        if current["status"] in ("completed", "degraded", "failed", "cancelled"):
            final = current
            break
        time.sleep(0.03)
    assert final is not None, "scan did not finish"

    entries = read_structured_log_tail(10, project_root=tmp_path)
    completed = [item for item in entries if item.get("event") == "scan_completed"]
    assert len(completed) == 1
    entry = completed[0]
    assert entry["scan_id"] == scan_id
    assert entry["source"] == "local_folder"
    assert entry["mode"] == "rules_fast"
    assert entry["status"] == final["status"]
    assert entry["level"] in ("info", "warning")
    assert entry["elapsed_ms"] >= 0
    assert entry["candidates"] >= 0
    assert entry["confirmed"] >= 0
    assert entry["cost_cny"] >= 0
    raw = structured_log_path(tmp_path).read_text(encoding="utf-8")
    assert "@Transactional" not in raw
    assert "class OrderService" not in raw


def _dashboard_client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="p23-api-secret",
        db_path=str(tmp_path / "p23.db"),
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def test_dashboard_exposes_scan_and_live_eval_cost_degrade_latency_summary(tmp_path):
    client, app = _dashboard_client(tmp_path)
    try:
        repository = app.state.store.repository
        repository.save_scan_run(
            "scan-obs-1",
            source="local_folder",
            scope="folder",
            revision="working-tree",
            status="completed",
            mode="rules_fast",
            created_at="2026-12-29T10:00:00Z",
            finished_at="2026-12-29T10:00:02Z",
            summary={
                "stats": {"confirmed": 1, "candidates": 2},
                "budget": {"cost_cny": 0.25, "llm_calls": 2},
                "llm_called": False,
                "degraded": False,
            },
        )
        repository.save_scan_run(
            "scan-obs-2",
            source="github_repo",
            scope="repository",
            revision="b" * 40,
            status="degraded",
            mode="agent_review",
            created_at="2026-12-29T10:00:00Z",
            finished_at="2026-12-29T10:01:00Z",
            summary={
                "stats": {"confirmed": 0, "candidates": 0},
                "budget": {"cost_cny": 0.75, "llm_calls": 5},
                "llm_called": True,
                "degraded": True,
                "degrade_reason": "transport_error",
            },
        )
        app.state.task_manager = SimpleNamespace(
            list_tasks=lambda kind=None: {
                "items": [
                    {
                        "task_id": "eval-offline-obs",
                        "status": "succeeded",
                        "params": {"mode": "rules", "split": "val"},
                        "result": {
                            "evaluation": {
                                "mode": "rules",
                                "agent_backend": "offline",
                                "is_live": False,
                                "is_stub": True,
                                "split": "val",
                                "case_count": 24,
                                "total_cost_cny": 0.0,
                            }
                        },
                    },
                    {
                        "task_id": "eval-live-obs",
                        "status": "succeeded",
                        "params": {"mode": "agent", "split": "val", "agent_backend": "live"},
                        "result": {
                            "evaluation": {
                                "mode": "agent",
                                "agent_backend": "live",
                                "is_live": True,
                                "is_stub": False,
                                "split": "val",
                                "case_count": 24,
                                "total_cost_cny": 0.42,
                                "avg_cost_per_case_cny": 0.0175,
                                "llm_calls": 30,
                                "token_in": 1000,
                                "token_out": 500,
                                "latency_p50_ms": 120,
                                "latency_p95_ms": 240,
                                "degraded_runs": 2,
                                "schema_valid_rate_final": 0.9,
                                "metrics": {"f1": 0.9},
                            }
                        },
                    },
                ]
            }
        )

        response = client.get("/ui/api/dashboard", headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        scans = body["scans"]
        assert scans["total_cost_cny"] == 1.0
        assert scans["llm_calls"] == 7
        assert scans["llm_called_scans"] == 1
        assert scans["degraded_scans"] == 1
        assert scans["degrade_rate"] == 0.5
        assert scans["avg_duration_ms"] == 31000.0
        assert scans["p95_duration_ms"] == 60000.0
        assert scans["duration_sample_count"] == 2

        live_summary = body["evaluations"]["live"]["summary"]
        assert live_summary["task_count"] == 1
        assert live_summary["total_cost_cny"] == 0.42
        assert live_summary["avg_cost_per_task_cny"] == 0.42
        assert live_summary["llm_calls"] == 30
        assert live_summary["token_in"] == 1000
        assert live_summary["token_out"] == 500
        assert live_summary["degraded_runs"] == 2
        assert live_summary["avg_latency_p50_ms"] == 120.0
        assert live_summary["avg_latency_p95_ms"] == 240.0
        assert live_summary["avg_schema_valid_rate_final"] == 0.9
        offline_summary = body["evaluations"]["offline"]["summary"]
        assert offline_summary["task_count"] == 1
        assert offline_summary["total_cost_cny"] == 0.0

        obs = body["observability"]
        assert obs["scan_total_cost_cny"] == 1.0
        assert obs["scan_llm_calls"] == 7
        assert obs["scan_llm_called_scans"] == 1
        assert obs["scan_degraded_scans"] == 1
        assert obs["scan_degrade_rate"] == 0.5
        assert obs["scan_avg_duration_ms"] == 31000.0
        assert obs["scan_p95_duration_ms"] == 60000.0
        assert obs["live_eval_total_cost_cny"] == 0.42
        assert obs["live_eval_degraded_runs"] == 2
        assert obs["live_eval_avg_latency_p50_ms"] == 120.0
        assert obs["live_eval_avg_latency_p95_ms"] == 240.0
        assert obs["live_eval_avg_schema_valid_rate_final"] == 0.9
        assert obs["offline_eval_task_count"] == 1
        assert body["auto_rule_changes"] is False
    finally:
        client.close()


def test_dashboard_observability_defaults_when_no_scans_or_tasks(tmp_path):
    client, _app = _dashboard_client(tmp_path)
    try:
        body = client.get("/ui/api/dashboard", headers=UI_HEADERS).json()
        obs = body["observability"]
        assert obs["scan_total_cost_cny"] == 0.0
        assert obs["scan_degrade_rate"] is None
        assert obs["scan_avg_duration_ms"] is None
        assert obs["live_eval_total_cost_cny"] == 0.0
        assert obs["live_eval_avg_latency_p50_ms"] is None
    finally:
        client.close()
