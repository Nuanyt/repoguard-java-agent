"""ReviewRepository：保存/回查 ReviewReport、findings、metrics 并预留 feedback。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .db import DEFAULT_DB_PATH, Database, StorageError

FEEDBACK_ACTIONS = ("accepted", "false_positive", "ignored")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def finding_fingerprint(finding: Mapping[str, Any]) -> str:
    """按 plan 约定生成稳定 fingerprint：rule_id + file_path + 行范围 + 证据摘要。"""
    rule_id = str(finding.get("rule_id", ""))
    file_path = str(finding.get("file_path", ""))
    line_start = finding.get("line_start")
    line_end = finding.get("line_end")
    evidence = " ".join(str(finding.get("evidence", "")).split())
    raw = f"{rule_id}|{file_path}|{line_start}:{line_end}|{evidence}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _required_str(report: Mapping[str, Any], key: str) -> str:
    value = report.get(key)
    if not isinstance(value, str) or not value.strip():
        raise StorageError(f"report.{key} must be a non-empty string")
    return value


class ReviewRepository:
    """SQLite repository 层；API 与测试通过它读写持久化报告。"""

    backend = "sqlite"

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        database: Database | None = None,
    ) -> None:
        self.database = database if database is not None else Database(db_path)

    @property
    def available(self) -> bool:
        return self.database.ping()

    def close(self) -> None:
        self.database.close()

    def save_report(
        self,
        report: Mapping[str, Any],
        *,
        diff_hash: str | None = None,
        pr_number: int | None = None,
        dataset_version: str | None = None,
    ) -> str:
        """保存完整 ReviewReport 到 review_runs/findings/metrics。

        ``report_json`` 仅包含已校验报告（finding 证据片段），不会接收或保存 diff 原文；
        ``diff_hash`` 由调用方传入 SHA-256 摘要。
        """
        if not isinstance(report, Mapping):
            raise StorageError("report must be a mapping")
        try:
            snapshot = json.loads(json.dumps(dict(report), ensure_ascii=False, default=str))
        except (TypeError, ValueError) as exc:
            raise StorageError(f"report 无法序列化: {exc}") from exc

        run_id = _required_str(snapshot, "run_id")
        repo = _required_str(snapshot, "repo")
        base_sha = _required_str(snapshot, "base_sha")
        head_sha = _required_str(snapshot, "head_sha")
        status = _required_str(snapshot, "status")
        if status not in ("completed", "degraded", "failed"):
            raise StorageError(f"invalid report.status: {status!r}")
        created_at = _required_str(snapshot, "created_at")
        prompt_hash = str(snapshot.get("prompt_hash") or "")
        schema_version = str(snapshot.get("schema_version") or "0.1")
        degraded = 1 if snapshot.get("degraded") else 0
        degrade_reason = snapshot.get("degrade_reason")
        if degrade_reason is not None and not isinstance(degrade_reason, str):
            degrade_reason = str(degrade_reason)

        summary = snapshot.get("summary") or {}
        metrics = snapshot.get("metrics") or {}
        if not isinstance(summary, Mapping):
            raise StorageError("report.summary must be an object")
        if not isinstance(metrics, Mapping):
            raise StorageError("report.metrics must be an object")
        model = snapshot.get("model") or {}
        if not isinstance(model, Mapping):
            raise StorageError("report.model must be an object")
        model_provider = model.get("provider")
        model_name = model.get("name")
        findings = snapshot.get("findings") or []
        if not isinstance(findings, list):
            raise StorageError("report.findings must be an array")

        report_json = _json_text(snapshot)
        summary_json = _json_text(summary)
        model_json = _json_text(model)

        try:
            with self.database.connection() as connection:
                with connection:
                    # 相同 run_id 重存时先清理旧行（FK ON DELETE CASCADE 会清理 findings/metrics）。
                    connection.execute("DELETE FROM review_runs WHERE id = ?", (run_id,))
                    connection.execute(
                        """
                        INSERT INTO review_runs (
                            id, schema_version, repo, pr_number, base_sha, head_sha,
                            status, degraded, degrade_reason, model, model_provider,
                            model_name, prompt_hash, dataset_version, latency_ms,
                            token_in, token_out, cost_cny, diff_hash, summary_json,
                            report_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            schema_version,
                            repo,
                            pr_number,
                            base_sha,
                            head_sha,
                            status,
                            degraded,
                            degrade_reason,
                            model_json,
                            model_provider,
                            model_name,
                            prompt_hash,
                            dataset_version,
                            metrics.get("latency_ms"),
                            metrics.get("token_in"),
                            metrics.get("token_out"),
                            metrics.get("cost_cny"),
                            diff_hash,
                            summary_json,
                            report_json,
                            created_at,
                        ),
                    )
                    for index, raw_finding in enumerate(findings):
                        if not isinstance(raw_finding, Mapping):
                            raise StorageError("report.findings 项必须为对象")
                        fingerprint = raw_finding.get("fingerprint")
                        if not isinstance(fingerprint, str) or not fingerprint.strip():
                            fingerprint = finding_fingerprint(raw_finding)
                        connection.execute(
                            """
                            INSERT INTO findings (
                                run_id, finding_index, fingerprint, rule_id, category,
                                severity, file_path, line_start, line_end, title, evidence,
                                evidence_refs_json, suggestion, confidence, source, status,
                                created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                run_id,
                                index,
                                fingerprint,
                                raw_finding.get("rule_id"),
                                raw_finding.get("category"),
                                raw_finding.get("severity"),
                                raw_finding.get("file_path"),
                                raw_finding.get("line_start"),
                                raw_finding.get("line_end"),
                                raw_finding.get("title"),
                                raw_finding.get("evidence"),
                                _json_text(raw_finding.get("evidence_refs") or []),
                                raw_finding.get("suggestion"),
                                raw_finding.get("confidence"),
                                raw_finding.get("source"),
                                raw_finding.get("status"),
                                created_at,
                            ),
                        )
                    connection.execute(
                        """
                        INSERT INTO metrics (
                            run_id, latency_ms, candidates, dropped_by_verifier,
                            llm_calls, token_in, token_out, cost_cny, schema_failures
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            metrics.get("latency_ms"),
                            metrics.get("candidates"),
                            metrics.get("dropped_by_verifier"),
                            metrics.get("llm_calls"),
                            metrics.get("token_in"),
                            metrics.get("token_out"),
                            metrics.get("cost_cny"),
                            metrics.get("schema_failures"),
                        ),
                    )
        except sqlite3.Error as exc:
            raise StorageError(f"保存 ReviewReport 失败: {exc}") from exc
        return run_id

    def get_report(self, run_id: str) -> dict[str, Any] | None:
        if not isinstance(run_id, str) or not run_id:
            return None
        try:
            with self.database.connection() as connection:
                row = connection.execute(
                    "SELECT report_json FROM review_runs WHERE id = ?", (run_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"读取 ReviewReport 失败: {exc}") from exc
        if row is None:
            return None
        try:
            payload = json.loads(row["report_json"])
        except (TypeError, ValueError) as exc:
            raise StorageError(f"数据库中的 report_json 损坏: {exc}") from exc
        if not isinstance(payload, dict):
            raise StorageError("数据库中的 report_json 不是对象")
        return payload

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """返回不含 report_json 的 run 元数据（用于诊断/测试，不含源码）。"""
        if not isinstance(run_id, str) or not run_id:
            return None
        try:
            with self.database.connection() as connection:
                row = connection.execute(
                    """
                    SELECT r.*, m.candidates, m.dropped_by_verifier, m.llm_calls,
                           m.schema_failures
                    FROM review_runs AS r
                    LEFT JOIN metrics AS m ON m.run_id = r.id
                    WHERE r.id = ?
                    """,
                    (run_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"读取 run 元数据失败: {exc}") from exc
        if row is None:
            return None
        data = dict(row)
        data.pop("report_json", None)
        return data

    def list_findings(self, run_id: str) -> list[dict[str, Any]]:
        try:
            with self.database.connection() as connection:
                rows = connection.execute(
                    """
                    SELECT * FROM findings
                    WHERE run_id = ?
                    ORDER BY finding_index ASC, id ASC
                    """,
                    (run_id,),
                ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"读取 findings 失败: {exc}") from exc
        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["evidence_refs"] = json.loads(item.pop("evidence_refs_json") or "[]")
            except (TypeError, ValueError):
                item["evidence_refs"] = []
            items.append(item)
        return items

    def get_metrics(self, run_id: str) -> dict[str, Any] | None:
        try:
            with self.database.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM metrics WHERE run_id = ?", (run_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"读取 metrics 失败: {exc}") from exc
        return dict(row) if row is not None else None

    def count_runs(self) -> int:
        try:
            with self.database.connection() as connection:
                row = connection.execute("SELECT COUNT(*) AS n FROM review_runs").fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"统计 review_runs 失败: {exc}") from exc
        return int(row["n"]) if row is not None else 0

    def count_findings(self) -> int:
        try:
            with self.database.connection() as connection:
                row = connection.execute("SELECT COUNT(*) AS n FROM findings").fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"统计 findings 失败: {exc}") from exc
        return int(row["n"]) if row is not None else 0

    def clear(self) -> None:
        try:
            with self.database.connection() as connection:
                with connection:
                    connection.execute("DELETE FROM feedback")
                    connection.execute("DELETE FROM review_runs")
                    connection.execute("DELETE FROM findings")
                    connection.execute("DELETE FROM metrics")
        except sqlite3.Error as exc:
            raise StorageError(f"清空数据库失败: {exc}") from exc

    def add_feedback(
        self,
        action: str,
        *,
        finding_id: int | None = None,
        run_id: str | None = None,
        actor: str | None = None,
        comment: str | None = None,
        created_at: str | None = None,
    ) -> int:
        if action not in FEEDBACK_ACTIONS:
            raise StorageError(f"invalid feedback action: {action!r}")
        if finding_id is not None and (isinstance(finding_id, bool) or not isinstance(finding_id, int)):
            raise StorageError("finding_id must be an integer or None")
        try:
            with self.database.connection() as connection:
                with connection:
                    cursor = connection.execute(
                        """
                        INSERT INTO feedback (finding_id, run_id, action, actor, comment, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            finding_id,
                            run_id,
                            action,
                            actor,
                            comment,
                            created_at or _utc_now(),
                        ),
                    )
                    return int(cursor.lastrowid)
        except sqlite3.Error as exc:
            raise StorageError(f"保存 feedback 失败: {exc}") from exc

    def list_feedback(self, run_id: str | None = None) -> list[dict[str, Any]]:
        try:
            with self.database.connection() as connection:
                if run_id is None:
                    rows = connection.execute(
                        "SELECT * FROM feedback ORDER BY id ASC"
                    ).fetchall()
                else:
                    rows = connection.execute(
                        "SELECT * FROM feedback WHERE run_id = ? ORDER BY id ASC", (run_id,)
                    ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"读取 feedback 失败: {exc}") from exc
        return [dict(row) for row in rows]


__all__ = [
    "FEEDBACK_ACTIONS",
    "ReviewRepository",
    "StorageError",
    "finding_fingerprint",
]
