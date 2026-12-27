"""T4-3 SQLite 持久化：schema/WAL、repository、API 重启回查与不存 diff 原文。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker

from repoguard.agents import load_schema
from repoguard.api import (
    ApiSettings,
    InMemoryReviewStore,
    SqliteReviewStore,
    create_app,
    load_api_settings,
)
from repoguard.storage import (
    DEFAULT_DB_PATH,
    Database,
    ReviewRepository,
    StorageError,
    finding_fingerprint,
)

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
REPORT_VALIDATOR = Draft202012Validator(
    load_schema("report.schema.json"), format_checker=FormatChecker()
)


def _payload(**overrides):
    body = {
        "repo": "github.com/demo/shop",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "diff": SAMPLE_DIFF,
    }
    body.update(overrides)
    return body


def _assert_report_schema(report: dict) -> None:
    errors = sorted(REPORT_VALIDATOR.iter_errors(report), key=lambda item: list(item.absolute_path))
    assert not errors, [error.message for error in errors]


def test_database_initializes_schema_wal_and_expected_tables(tmp_path):
    db_path = tmp_path / "nested" / "repoguard.db"
    database = Database(db_path)
    assert db_path.is_file()
    assert database.ping() is True
    with database.connection() as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        assert version == 6
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {
            "review_runs", "findings", "metrics", "feedback",
            "feedback_receipts", "webhook_deliveries", "jobs",
            "publication_comments", "scan_runs",
        } <= tables
        job_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
        }
        assert {
            "id", "delivery_id", "idempotency_key", "repo", "pr_number", "head_sha",
            "status", "attempts", "available_at", "locked_at", "last_error", "created_at",
        } <= job_columns
        assert not {"diff", "diff_text", "source_code", "payload", "body"} & job_columns
        publication_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(publication_comments)").fetchall()
        }
        assert {
            "repo", "pr_number", "kind", "fingerprint", "marker",
            "head_sha", "comment_id", "status", "updated_at",
        } <= publication_columns
        assert not {"diff", "diff_text", "source_code", "payload", "body"} & publication_columns
        receipt_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(feedback_receipts)").fetchall()
        }
        assert {
            "source", "external_id", "feedback_id", "repo", "pr_number", "created_at",
        } <= receipt_columns
        assert not {"body", "comment", "diff", "source_code"} & receipt_columns
        run_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(review_runs)").fetchall()
        }
        assert {"id", "repo", "base_sha", "head_sha", "status", "model", "prompt_hash",
                "latency_ms", "token_in", "token_out", "cost_cny", "diff_hash", "report_json"} <= run_columns
        assert "diff" not in run_columns and "diff_text" not in run_columns
        assert "source_code" not in run_columns
        scan_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(scan_runs)").fetchall()
        }
        assert {
            "scan_id", "source", "scope", "revision", "status", "mode",
            "created_at", "finished_at", "report_id", "summary_json",
        } <= scan_columns
        assert not {
            "text", "source_code", "content", "diff", "diff_text", "lines", "token",
        } & scan_columns

    db_json = tmp_path / "settings.db"
    settings = load_api_settings(env={})
    assert settings.db_path == DEFAULT_DB_PATH == ".repoguard/repoguard.db"
    custom = load_api_settings(env={"REPOGUARD_DB_PATH": f"  {db_json}  "})
    assert custom.db_path == str(db_json)
    with pytest.raises(StorageError):
        Database("")
    with pytest.raises(StorageError):
        Database(tmp_path / "bad\x00.db")

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".repoguard/" in gitignore
    assert "*.db" in gitignore and "*.db-wal" in gitignore


def test_repository_persists_report_findings_metrics_diff_hash_and_feedback(tmp_path):
    db_path = tmp_path / "repo.db"
    settings = ApiSettings(db_path=str(db_path))
    client = TestClient(create_app(settings))
    marker = "UNIQUE_DIFF_ONLY_MARKER_12345"
    diff = SAMPLE_DIFF + (
        "\ndiff --git a/Notes.java b/Notes.java\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/Notes.java\n"
        "@@ -0,0 +1,3 @@\n"
        "+public class Notes {\n"
        f"+    // {marker}\n"
        "+}\n"
    )
    response = client.post("/review", json=_payload(diff=diff, rules=["TX-001"]))
    assert response.status_code == 200, response.text
    report = response.json()
    _assert_report_schema(report)
    review_id = response.headers["X-Review-Id"]
    diff_hash = hashlib.sha256(diff.encode("utf-8")).hexdigest()

    repository = ReviewRepository(db_path)
    assert repository.available is True
    assert repository.get_report(review_id) == report
    assert repository.get_report("does-not-exist") is None
    assert repository.count_runs() == 1
    assert repository.count_findings() == len(report["findings"]) >= 1

    run = repository.get_run(review_id)
    assert run is not None
    assert run["repo"] == "github.com/demo/shop"
    assert run["base_sha"] == "a" * 40
    assert run["head_sha"] == "b" * 40
    assert run["status"] == "completed"
    assert run["degraded"] == 0
    assert run["model_provider"] == "offline-stub"
    assert run["model_name"] == "deterministic-offline-stub"
    assert run["prompt_hash"] == report["prompt_hash"]
    assert run["diff_hash"] == diff_hash
    assert run["candidates"] == report["metrics"]["candidates"]
    assert "report_json" not in run
    assert marker not in json.dumps(run, ensure_ascii=False)

    metrics = repository.get_metrics(review_id)
    assert metrics is not None
    for key in (
        "latency_ms",
        "candidates",
        "dropped_by_verifier",
        "llm_calls",
        "token_in",
        "token_out",
        "cost_cny",
        "schema_failures",
    ):
        assert metrics[key] == report["metrics"][key]

    findings = repository.list_findings(review_id)
    assert len(findings) == len(report["findings"])
    first = findings[0]
    assert first["rule_id"] == report["findings"][0]["rule_id"] == "TX-001"
    assert first["fingerprint"] == finding_fingerprint(report["findings"][0])
    assert first["evidence_refs"] == report["findings"][0]["evidence_refs"]
    assert first["file_path"] == report["findings"][0]["file_path"]
    assert first["status"] == "open"

    with closing(sqlite3.connect(db_path)) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.commit()
        stored = connection.execute(
            "SELECT report_json FROM review_runs WHERE id = ?", (review_id,)
        ).fetchone()[0]
    assert marker not in stored
    assert "diff --git" not in stored
    assert marker not in db_path.read_bytes().decode("latin1", errors="ignore")

    feedback_id = repository.add_feedback(
        "accepted",
        finding_id=first["id"],
        run_id=review_id,
        actor="tester",
        comment="valid finding",
    )
    assert isinstance(feedback_id, int) and feedback_id > 0
    feedback = repository.list_feedback(review_id)
    assert len(feedback) == 1
    assert feedback[0]["action"] == "accepted"
    assert feedback[0]["finding_id"] == first["id"]
    assert feedback[0]["actor"] == "tester"
    assert feedback[0]["comment"] == "valid finding"
    assert feedback[0]["created_at"]

    with pytest.raises(StorageError):
        repository.add_feedback("invalid-action", run_id=review_id)
    with pytest.raises(StorageError):
        repository.add_feedback("accepted", finding_id=999999, run_id=review_id)

    # 同一 run_id 重存时替换旧 findings/metrics，不残留重复记录。
    updated = dict(report, findings=[])
    updated["summary"] = dict(report["summary"], top_findings=[])
    assert repository.save_report(updated, diff_hash=diff_hash) == review_id
    assert repository.get_report(review_id) == updated
    assert repository.list_findings(review_id) == []
    assert repository.count_runs() == 1

    repository.clear()
    assert repository.count_runs() == 0
    assert repository.count_findings() == 0
    assert repository.list_feedback() == []
    client.close()


def test_api_review_report_survives_service_restart_and_health_reports_sqlite(tmp_path):
    db_path = tmp_path / "persist.db"
    with TestClient(create_app(ApiSettings(db_path=str(db_path)))) as first_client:
        health = first_client.get("/health")
        assert health.status_code == 200
        assert health.json()["database"] == {"backend": "sqlite", "available": True}
        assert str(db_path) not in health.text
        created = first_client.post("/review", json=_payload())
        assert created.status_code == 200, created.text
        report = created.json()
        review_id = created.headers["X-Review-Id"]

    assert db_path.is_file()

    # 模拟服务重启：全新 app/store 实例只共享磁盘数据库。
    with TestClient(create_app(ApiSettings(db_path=str(db_path)))) as second_client:
        fetched = second_client.get(f"/review/{review_id}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.json() == report

        missing = second_client.get("/review/not-persisted")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "NOT_FOUND"


def test_sqlite_store_memory_database_and_storage_error_envelope(tmp_path):
    store = SqliteReviewStore(":memory:")
    assert store.backend == "sqlite"
    assert store.available is True
    report = {
        "schema_version": "0.1",
        "run_id": "r-mem",
        "repo": "demo/repo",
        "base_sha": "a",
        "head_sha": "b",
        "status": "completed",
        "degraded": False,
        "degrade_reason": None,
        "summary": {"headline": "ok", "counts_by_severity": {}, "top_findings": []},
        "findings": [],
        "metrics": {
            "latency_ms": 1,
            "candidates": 0,
            "dropped_by_verifier": 0,
            "llm_calls": 0,
            "token_in": 0,
            "token_out": 0,
            "cost_cny": 0.0,
            "schema_failures": 0,
        },
        "model": {"provider": "offline-stub", "name": "deterministic-offline-stub", "temperature": 0},
        "prompt_hash": "hash",
        "created_at": "2026-12-20T00:00:00Z",
    }
    assert store.put(report, diff_hash="abc") == "r-mem"
    assert store.get("r-mem") == report
    assert len(store) == 1
    with pytest.raises(StorageError):
        store.put({"run_id": ""})
    store.clear()
    assert len(store) == 0
    store.close()

    class BrokenStore:
        backend = "sqlite"
        available = False

        def put(self, report, *, diff_hash=None):
            raise StorageError("disk full /secret/path")

        def get(self, run_id):
            raise StorageError("disk full /secret/path")

    client = TestClient(create_app(ApiSettings(), store=BrokenStore()))
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["database"] == {"backend": "sqlite", "available": False}
    failed = client.post("/review", json=_payload())
    assert failed.status_code == 500
    assert failed.json() == {
        "error": {"code": "STORAGE_ERROR", "message": "报告存储操作失败"}
    }
    assert "/secret/path" not in failed.text
    missing = client.get("/review/r1")
    assert missing.status_code == 500
    assert missing.json()["error"]["code"] == "STORAGE_ERROR"

    # 注入内存 store 时仍可工作（供测试/嵌入式用法）。
    memory_client = TestClient(create_app(ApiSettings(), store=InMemoryReviewStore()))
    try:
        assert memory_client.get("/health").json()["database"] == {
            "backend": "memory",
            "available": True,
        }
    finally:
        memory_client.close()
    client.close()
