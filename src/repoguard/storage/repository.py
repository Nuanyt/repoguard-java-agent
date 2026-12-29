"""ReviewRepository：保存/回查 ReviewReport、findings、metrics 并预留 feedback。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from ..models import RULE_ORDER
from .db import DEFAULT_DB_PATH, Database, StorageError

FEEDBACK_ACTIONS = ("accepted", "false_positive", "ignored")
FEEDBACK_SOURCES = ("github_comment", "api")
_FINGERPRINT_PREFIX_RE = re.compile(r"^[0-9a-f]{8,64}$")


def _feedback_rate(numerator: int, total: int) -> float | None:
    if total <= 0:
        return None
    return numerator / total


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

    def list_reports(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        repo: str | None = None,
        status: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """分页列出报告摘要（不读取 report_json，不含源码/diff 原文）。"""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise StorageError("limit must be a positive integer")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise StorageError("offset must be a non-negative integer")
        repo_filter = repo.strip() if isinstance(repo, str) and repo.strip() else None
        status_filter = (
            status.strip().lower() if isinstance(status, str) and status.strip() else None
        )
        clauses: list[str] = []
        params: list[Any] = []
        if repo_filter is not None:
            clauses.append("INSTR(LOWER(r.repo), LOWER(?)) > 0")
            params.append(repo_filter)
        if status_filter is not None:
            clauses.append("r.status = ?")
            params.append(status_filter)
        where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        columns = (
            "r.id AS id, r.repo AS repo, r.pr_number AS pr_number, "
            "r.base_sha AS base_sha, r.head_sha AS head_sha, r.status AS status, "
            "r.degraded AS degraded, r.degrade_reason AS degrade_reason, "
            "r.model_provider AS model_provider, r.model_name AS model_name, "
            "r.latency_ms AS latency_ms, r.token_in AS token_in, "
            "r.token_out AS token_out, r.cost_cny AS cost_cny, "
            "r.summary_json AS summary_json, r.created_at AS created_at, "
            "m.candidates AS candidates, "
            "m.dropped_by_verifier AS dropped_by_verifier, "
            "m.llm_calls AS llm_calls, m.schema_failures AS schema_failures"
        )
        try:
            with self.database.connection() as connection:
                count_row = connection.execute(
                    f"SELECT COUNT(*) AS n FROM review_runs AS r{where_sql}",
                    params,
                ).fetchone()
                rows = connection.execute(
                    f"""
                    SELECT {columns}
                    FROM review_runs AS r
                    LEFT JOIN metrics AS m ON m.run_id = r.id
                    {where_sql}
                    ORDER BY r.created_at DESC, r.rowid DESC
                    LIMIT ? OFFSET ?
                    """,
                    [*params, limit, offset],
                ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"读取历史报告列表失败: {exc}") from exc

        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                raw_summary = json.loads(row["summary_json"] or "{}")
            except (TypeError, ValueError):
                raw_summary = {}
            summary = raw_summary if isinstance(raw_summary, dict) else {}
            counts = summary.get("counts_by_severity")
            top_findings = summary.get("top_findings")
            items.append(
                {
                    "run_id": row["id"],
                    "repo": row["repo"],
                    "pr_number": row["pr_number"],
                    "base_sha": row["base_sha"],
                    "head_sha": row["head_sha"],
                    "status": row["status"],
                    "degraded": bool(row["degraded"]),
                    "degrade_reason": row["degrade_reason"],
                    "model": {
                        "provider": row["model_provider"],
                        "name": row["model_name"],
                    },
                    "summary": {
                        "headline": summary.get("headline"),
                        "counts_by_severity": (
                            dict(counts) if isinstance(counts, dict) else {}
                        ),
                        "top_findings": (
                            list(top_findings) if isinstance(top_findings, list) else []
                        ),
                    },
                    "metrics": {
                        "latency_ms": row["latency_ms"],
                        "candidates": row["candidates"],
                        "dropped_by_verifier": row["dropped_by_verifier"],
                        "llm_calls": row["llm_calls"],
                        "token_in": row["token_in"],
                        "token_out": row["token_out"],
                        "cost_cny": row["cost_cny"],
                        "schema_failures": row["schema_failures"],
                    },
                    "created_at": row["created_at"],
                }
            )
        total = int(count_row["n"]) if count_row is not None else 0
        return items, total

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
                    connection.execute("DELETE FROM feedback_receipts")
                    connection.execute("DELETE FROM feedback")
                    connection.execute("DELETE FROM scan_runs")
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

    # ------------------------------------------------------------------ T5-5 反馈入口
    @staticmethod
    def _validate_feedback_repo_pr(
        repo: str | None, pr_number: int | None
    ) -> tuple[str | None, int | None]:
        if repo is None and pr_number is None:
            return None, None
        if repo is None or pr_number is None:
            raise StorageError("repo 与 pr_number 必须同时提供")
        if not isinstance(repo, str) or not repo.strip():
            raise StorageError("repo 必须为非空字符串")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in repo):
            raise StorageError("repo 包含非法控制字符")
        if (
            isinstance(pr_number, bool)
            or not isinstance(pr_number, int)
            or pr_number < 1
        ):
            raise StorageError("pr_number 必须为正整数")
        return repo.strip(), pr_number

    def _latest_run_id_for_pr(
        self, connection: sqlite3.Connection, repo: str, pr_number: int
    ) -> str | None:
        row = connection.execute(
            """
            SELECT id FROM review_runs
            WHERE LOWER(repo) = LOWER(?) AND pr_number = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (repo.strip(), pr_number),
        ).fetchone()
        return str(row["id"]) if row is not None else None

    def resolve_finding_for_pr(
        self,
        repo: str,
        pr_number: int,
        *,
        finding_id: int | None = None,
        fingerprint: str | None = None,
    ) -> dict[str, Any] | None:
        """在当前（最新）run 中按 finding_id 或 fingerprint 前缀解析 finding。

        - ``repo`` 大小写不敏感精确匹配 ``review_runs.repo``；``pr_number`` 必须匹配；
        - 只允许定位当前最新 run 的 finding（历史 run 不作为反馈目标）；
        - fingerprint 前缀需至少 8 位十六进制且在当前 run 内唯一命中，歧义/不存在返回 ``None``。
        """
        if not isinstance(repo, str) or not repo.strip():
            raise StorageError("repo 必须为非空字符串")
        if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
            raise StorageError("pr_number 必须为正整数")
        if (finding_id is None) == (fingerprint is None):
            raise StorageError("finding_id 与 fingerprint 必须且只能提供一个")

        with self.database.connection() as connection:
            run_id = self._latest_run_id_for_pr(connection, repo, pr_number)
            if run_id is None:
                return None
            columns = (
                "id, run_id, fingerprint, rule_id, severity, file_path, "
                "line_start, line_end, status"
            )
            try:
                if finding_id is not None:
                    if (
                        isinstance(finding_id, bool)
                        or not isinstance(finding_id, int)
                        or finding_id < 1
                    ):
                        raise StorageError("finding_id 必须为正整数")
                    rows = connection.execute(
                        f"SELECT {columns} FROM findings WHERE id = ? AND run_id = ?",
                        (finding_id, run_id),
                    ).fetchall()
                else:
                    assert fingerprint is not None
                    if not isinstance(fingerprint, str):
                        return None
                    candidate = fingerprint.strip().lower()
                    if candidate.startswith("sha256:"):
                        candidate = candidate[7:]
                    if not _FINGERPRINT_PREFIX_RE.fullmatch(candidate):
                        return None
                    if len(candidate) == 64:
                        rows = connection.execute(
                            f"SELECT {columns} FROM findings "
                            "WHERE run_id = ? AND LOWER(fingerprint) = ?",
                            (run_id, candidate),
                        ).fetchall()
                    else:
                        rows = connection.execute(
                            f"SELECT {columns} FROM findings "
                            "WHERE run_id = ? AND LOWER(fingerprint) LIKE ? ESCAPE '\\'",
                            (run_id, candidate + "%"),
                        ).fetchall()
            except sqlite3.Error as exc:
                raise StorageError(f"解析 finding 失败: {exc}") from exc
        if len(rows) != 1:
            return None
        return dict(rows[0])

    def record_feedback(
        self,
        action: str,
        *,
        finding_id: int,
        run_id: str,
        actor: str | None = None,
        comment: str | None = None,
        repo: str | None = None,
        pr_number: int | None = None,
        source: str = "api",
        external_id: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """原子写入 feedback（可选幂等 receipt），并校验 finding/run/repo/PR 归属。

        返回 ``{"status": "recorded"|"duplicate", "feedback_id", "finding_id",
        "run_id", "action"}``；不会修改任何规则配置。
        """
        if action not in FEEDBACK_ACTIONS:
            raise StorageError(f"invalid feedback action: {action!r}")
        if isinstance(finding_id, bool) or not isinstance(finding_id, int) or finding_id < 1:
            raise StorageError("finding_id 必须为正整数")
        if not isinstance(run_id, str) or not run_id.strip():
            raise StorageError("run_id 必须为非空字符串")
        if source not in FEEDBACK_SOURCES:
            raise StorageError(f"invalid feedback source: {source!r}")
        if external_id is not None:
            if (
                not isinstance(external_id, str)
                or not external_id.strip()
                or len(external_id) > 256
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in external_id)
            ):
                raise StorageError("external_id 必须为 1-256 个可打印字符")
            external_id = external_id.strip()
        if actor is not None and (not isinstance(actor, str) or len(actor) > 100):
            raise StorageError("actor 必须为不超过 100 字符的字符串或 None")
        if comment is not None and (not isinstance(comment, str) or len(comment) > 500):
            raise StorageError("comment 必须为不超过 500 字符的字符串或 None")
        repo_value, pr_value = self._validate_feedback_repo_pr(repo, pr_number)
        timestamp = created_at or _utc_now()
        duplicate_query = """
            SELECT fr.feedback_id, fb.finding_id, fb.run_id, fb.action
            FROM feedback_receipts AS fr
            JOIN feedback AS fb ON fb.id = fr.feedback_id
            WHERE fr.source = ? AND fr.external_id = ?
        """

        connection = None
        in_transaction = False
        try:
            with self.database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                in_transaction = True
                owned = connection.execute(
                    """
                    SELECT f.id, f.run_id, r.repo, r.pr_number
                    FROM findings AS f
                    JOIN review_runs AS r ON r.id = f.run_id
                    WHERE f.id = ? AND f.run_id = ?
                    """,
                    (finding_id, run_id),
                ).fetchone()
                if owned is None:
                    connection.rollback()
                    in_transaction = False
                    raise StorageError("finding 不存在或不属于指定 run")
                if repo_value is not None:
                    if (
                        str(owned["repo"]).strip().lower() != repo_value.lower()
                        or owned["pr_number"] != pr_value
                    ):
                        connection.rollback()
                        in_transaction = False
                        raise StorageError("finding 不属于指定 repo/PR")
                if external_id is not None:
                    existing = connection.execute(
                        duplicate_query, (source, external_id)
                    ).fetchone()
                    if existing is not None:
                        connection.rollback()
                        in_transaction = False
                        return {
                            "status": "duplicate",
                            "feedback_id": int(existing["feedback_id"]),
                            "finding_id": int(existing["finding_id"]),
                            "run_id": str(existing["run_id"]),
                            "action": str(existing["action"]),
                        }
                cursor = connection.execute(
                    """
                    INSERT INTO feedback (finding_id, run_id, action, actor, comment, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (finding_id, run_id, action, actor, comment, timestamp),
                )
                feedback_id = int(cursor.lastrowid)
                if external_id is not None:
                    connection.execute(
                        """
                        INSERT INTO feedback_receipts (
                            source, external_id, feedback_id, repo, pr_number, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source,
                            external_id,
                            feedback_id,
                            repo_value,
                            pr_value,
                            timestamp,
                        ),
                    )
                connection.commit()
                in_transaction = False
                return {
                    "status": "recorded",
                    "feedback_id": feedback_id,
                    "finding_id": finding_id,
                    "run_id": run_id,
                    "action": action,
                }
        except sqlite3.IntegrityError:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            if external_id is not None:
                try:
                    with self.database.connection() as retry_connection:
                        existing = retry_connection.execute(
                            duplicate_query, (source, external_id)
                        ).fetchone()
                except sqlite3.Error:
                    existing = None
                if existing is not None:
                    return {
                        "status": "duplicate",
                        "feedback_id": int(existing["feedback_id"]),
                        "finding_id": int(existing["finding_id"]),
                        "run_id": str(existing["run_id"]),
                        "action": str(existing["action"]),
                    }
            raise StorageError("保存 feedback 失败：记录冲突") from None
        except StorageError:
            raise
        except sqlite3.Error as exc:
            if connection is not None and in_transaction:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise StorageError(f"保存 feedback 失败: {exc}") from exc

    # ------------------------------------------------------------------ P1 扫描运行元数据
    _SCAN_STATUSES = (
        "queued",
        "preparing",
        "indexing",
        "scanning",
        "verifying",
        "completed",
        "cancelled",
        "degraded",
        "failed",
    )

    def save_scan_run(
        self,
        scan_id: str,
        *,
        source: str,
        scope: str,
        revision: str,
        status: str,
        mode: str,
        created_at: str,
        finished_at: str | None = None,
        report_id: str | None = None,
        summary: Mapping[str, Any] | None = None,
    ) -> None:
        """保存扫描运行元数据（不含源码、diff 或临时快照）。"""
        if not isinstance(scan_id, str) or not scan_id.strip():
            raise StorageError("scan_id 必须为非空字符串")
        if status not in self._SCAN_STATUSES:
            raise StorageError(f"invalid scan status: {status!r}")
        summary_payload = summary if isinstance(summary, Mapping) else {}
        try:
            summary_json = _json_text(dict(summary_payload))
            with self.database.connection() as connection:
                with connection:
                    connection.execute(
                        """
                        INSERT INTO scan_runs (
                            scan_id, source, scope, revision, status, mode,
                            created_at, finished_at, report_id, summary_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(scan_id) DO UPDATE SET
                            source = excluded.source,
                            scope = excluded.scope,
                            revision = excluded.revision,
                            status = excluded.status,
                            mode = excluded.mode,
                            created_at = excluded.created_at,
                            finished_at = excluded.finished_at,
                            report_id = excluded.report_id,
                            summary_json = excluded.summary_json
                        """,
                        (
                            scan_id.strip(),
                            str(source),
                            str(scope),
                            str(revision),
                            status,
                            str(mode),
                            str(created_at),
                            finished_at,
                            report_id,
                            summary_json,
                        ),
                    )
        except sqlite3.Error as exc:
            raise StorageError(f"保存扫描运行失败: {exc}") from exc

    def update_scan_run(
        self,
        scan_id: str,
        *,
        status: str,
        finished_at: str | None = None,
        report_id: str | None = None,
        summary: Mapping[str, Any] | None = None,
    ) -> bool:
        if not isinstance(scan_id, str) or not scan_id.strip():
            return False
        if status not in self._SCAN_STATUSES:
            raise StorageError(f"invalid scan status: {status!r}")
        clauses = ["status = ?"]
        params: list[Any] = [status]
        if finished_at is not None:
            clauses.append("finished_at = ?")
            params.append(finished_at)
        if report_id is not None:
            clauses.append("report_id = ?")
            params.append(report_id)
        if summary is not None:
            clauses.append("summary_json = ?")
            params.append(_json_text(dict(summary)))
        params.append(scan_id.strip())
        try:
            with self.database.connection() as connection:
                with connection:
                    cursor = connection.execute(
                        f"UPDATE scan_runs SET {', '.join(clauses)} WHERE scan_id = ?",
                        params,
                    )
                    return int(cursor.rowcount) > 0
        except sqlite3.Error as exc:
            raise StorageError(f"更新扫描运行失败: {exc}") from exc

    def get_scan_run(self, scan_id: str) -> dict[str, Any] | None:
        if not isinstance(scan_id, str) or not scan_id.strip():
            return None
        try:
            with self.database.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM scan_runs WHERE scan_id = ?", (scan_id.strip(),)
                ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"读取扫描运行失败: {exc}") from exc
        if row is None:
            return None
        data = dict(row)
        try:
            summary = json.loads(data.pop("summary_json", None) or "{}")
        except (TypeError, ValueError):
            summary = {}
        data["summary"] = summary if isinstance(summary, dict) else {}
        return data

    def mark_unfinished_scans_failed(
        self,
        *,
        finished_at: str | None = None,
        reason: str = "中断：服务重启，扫描未完成，请重新扫描",
    ) -> list[str]:
        """启动时将非终态扫描标记为 failed，禁止把历史任务伪装成运行中。"""
        timestamp = finished_at or _utc_now()
        terminal = ("completed", "cancelled", "degraded", "failed")
        placeholders = ",".join("?" for _ in terminal)
        try:
            with self.database.connection() as connection:
                with connection:
                    rows = connection.execute(
                        f"SELECT scan_id, summary_json FROM scan_runs WHERE status NOT IN ({placeholders})",
                        terminal,
                    ).fetchall()
                    interrupted: list[str] = []
                    for row in rows:
                        scan_id = str(row["scan_id"])
                        try:
                            summary = json.loads(row["summary_json"] or "{}")
                        except (TypeError, ValueError):
                            summary = {}
                        if not isinstance(summary, dict):
                            summary = {}
                        summary["interrupted"] = True
                        summary["interrupt_reason"] = reason
                        connection.execute(
                            "UPDATE scan_runs SET status = ?, finished_at = ?, summary_json = ? WHERE scan_id = ?",
                            ("failed", timestamp, _json_text(summary), scan_id),
                        )
                        interrupted.append(scan_id)
                    return interrupted
        except sqlite3.Error as exc:
            raise StorageError(f"恢复未完成扫描失败: {exc}") from exc

    def resolve_finding_for_run(
        self,
        run_id: str,
        *,
        finding_id: int | None = None,
        finding_index: int | None = None,
        fingerprint: str | None = None,
    ) -> dict[str, Any] | None:
        """在指定 run 内按 finding_id / finding_index / fingerprint 前缀解析 finding。"""
        if not isinstance(run_id, str) or not run_id.strip():
            raise StorageError("run_id 必须为非空字符串")
        provided = sum(1 for item in (finding_id, finding_index, fingerprint) if item is not None)
        if provided != 1:
            raise StorageError("finding_id、finding_index、fingerprint 必须且只能提供一个")
        columns = (
            "id, run_id, finding_index, fingerprint, rule_id, severity, file_path, "
            "line_start, line_end, status"
        )
        try:
            with self.database.connection() as connection:
                run_exists = connection.execute(
                    "SELECT 1 AS ok FROM review_runs WHERE id = ?", (run_id.strip(),)
                ).fetchone()
                if run_exists is None:
                    return None
                if finding_id is not None:
                    if (
                        isinstance(finding_id, bool)
                        or not isinstance(finding_id, int)
                        or finding_id < 1
                    ):
                        raise StorageError("finding_id 必须为正整数")
                    rows = connection.execute(
                        f"SELECT {columns} FROM findings WHERE id = ? AND run_id = ?",
                        (finding_id, run_id.strip()),
                    ).fetchall()
                elif finding_index is not None:
                    if (
                        isinstance(finding_index, bool)
                        or not isinstance(finding_index, int)
                        or finding_index < 0
                    ):
                        raise StorageError("finding_index 必须为非负整数")
                    rows = connection.execute(
                        f"SELECT {columns} FROM findings WHERE finding_index = ? AND run_id = ?",
                        (finding_index, run_id.strip()),
                    ).fetchall()
                else:
                    assert fingerprint is not None
                    candidate = str(fingerprint).strip().lower()
                    if candidate.startswith("sha256:"):
                        candidate = candidate[7:]
                    if not _FINGERPRINT_PREFIX_RE.fullmatch(candidate):
                        return None
                    if len(candidate) == 64:
                        rows = connection.execute(
                            f"SELECT {columns} FROM findings "
                            "WHERE run_id = ? AND LOWER(fingerprint) = ?",
                            (run_id.strip(), candidate),
                        ).fetchall()
                    else:
                        rows = connection.execute(
                            f"SELECT {columns} FROM findings "
                            "WHERE run_id = ? AND LOWER(fingerprint) LIKE ? ESCAPE '\\'",
                            (run_id.strip(), candidate + "%"),
                        ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"解析 finding 失败: {exc}") from exc
        if len(rows) != 1:
            return None
        return dict(rows[0])

    def feedback_report(self) -> dict[str, Any]:
        """按规则聚合反馈统计；仅输出报告，不自动修改任何规则。"""
        try:
            with self.database.connection() as connection:
                rows = connection.execute(
                    """
                    SELECT COALESCE(f.rule_id, 'unknown') AS rule_id,
                           COUNT(*) AS total,
                           SUM(CASE WHEN fb.action = 'accepted' THEN 1 ELSE 0 END) AS accepted,
                           SUM(CASE WHEN fb.action = 'false_positive' THEN 1 ELSE 0 END) AS false_positive,
                           SUM(CASE WHEN fb.action = 'ignored' THEN 1 ELSE 0 END) AS ignored,
                           COUNT(DISTINCT CASE WHEN fb.finding_id IS NOT NULL THEN fb.finding_id END)
                               AS distinct_findings
                    FROM feedback AS fb
                    LEFT JOIN findings AS f ON f.id = fb.finding_id
                    GROUP BY COALESCE(f.rule_id, 'unknown')
                    """
                ).fetchall()
                unmapped_row = connection.execute(
                    "SELECT COUNT(*) AS n FROM feedback WHERE finding_id IS NULL"
                ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError(f"统计 feedback 失败: {exc}") from exc

        ordered: dict[str, dict[str, Any]] = {
            rule_id: {
                "rule_id": rule_id,
                "total": 0,
                "accepted": 0,
                "false_positive": 0,
                "ignored": 0,
                "accepted_rate": None,
                "false_positive_rate": None,
                "distinct_findings": 0,
            }
            for rule_id in RULE_ORDER
        }
        for row in rows:
            rule_id = str(row["rule_id"])
            entry = ordered.setdefault(
                rule_id,
                {
                    "rule_id": rule_id,
                    "total": 0,
                    "accepted": 0,
                    "false_positive": 0,
                    "ignored": 0,
                    "accepted_rate": None,
                    "false_positive_rate": None,
                    "distinct_findings": 0,
                },
            )
            entry["total"] = int(row["total"] or 0)
            entry["accepted"] = int(row["accepted"] or 0)
            entry["false_positive"] = int(row["false_positive"] or 0)
            entry["ignored"] = int(row["ignored"] or 0)
            entry["distinct_findings"] = int(row["distinct_findings"] or 0)
            entry["accepted_rate"] = _feedback_rate(entry["accepted"], entry["total"])
            entry["false_positive_rate"] = _feedback_rate(
                entry["false_positive"], entry["total"]
            )
        rule_rows = list(ordered.values())
        return {
            "schema_version": "feedback-report-0.1",
            "generated_at": _utc_now(),
            "total_feedback": sum(row["total"] for row in rule_rows),
            "unmapped_feedback": int(unmapped_row["n"]) if unmapped_row is not None else 0,
            "rules": rule_rows,
            "auto_rule_changes": False,
            "note": "仅记录并统计反馈，不自动禁用、降权或修改任何规则。",
        }


    def feedback_regression_candidates(
        self,
        *,
        actions: tuple[str, ...] = ("false_positive", "accepted"),
    ) -> dict[str, Any]:
        """导出反馈回归候选元数据（不自动修改规则、不包含源码/diff）。

        - ``false_positive`` -> 可用于构造规则 hard-negative 回归样本；
        - ``accepted`` -> 可用于构造正样本/人工复核候选；
        - 仅导出已映射 finding 的反馈；需人工确认后再合入评测集。
        """
        allowed = tuple(action for action in actions if action in FEEDBACK_ACTIONS)
        if not allowed:
            return {
                "schema_version": "feedback-regression-0.1",
                "generated_at": _utc_now(),
                "actions": [],
                "total": 0,
                "counts": {},
                "records": [],
                "auto_rule_changes": False,
                "requires_manual_curation": True,
                "note": "仅记录并导出反馈候选，不自动修改规则或评测集。",
            }
        placeholders = ",".join("?" for _ in allowed)
        try:
            with self.database.connection() as connection:
                rows = connection.execute(
                    f"""
                    SELECT fb.id AS feedback_id, fb.action AS action, fb.actor AS actor,
                           fb.comment AS comment, fb.created_at AS feedback_created_at,
                           f.id AS finding_id, f.run_id AS run_id, f.finding_index AS finding_index,
                           f.fingerprint AS fingerprint, f.rule_id AS rule_id,
                           f.category AS category, f.severity AS severity,
                           f.file_path AS file_path, f.line_start AS line_start,
                           f.line_end AS line_end, f.title AS title, f.evidence AS evidence,
                           f.suggestion AS suggestion, f.confidence AS confidence, f.source AS source,
                           r.repo AS repo, r.pr_number AS pr_number,
                           r.base_sha AS base_sha, r.head_sha AS head_sha,
                           r.created_at AS run_created_at
                    FROM feedback AS fb
                    JOIN findings AS f ON f.id = fb.finding_id
                    JOIN review_runs AS r ON r.id = f.run_id
                    WHERE fb.action IN ({placeholders})
                    ORDER BY fb.id ASC
                    """,
                    allowed,
                ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"导出反馈回归候选失败: {exc}") from exc

        kind_by_action = {
            "false_positive": "hard_negative_candidate",
            "accepted": "positive_candidate",
            "ignored": "excluded",
        }
        counts: dict[str, int] = {action: 0 for action in allowed}
        records: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            action = str(data.get("action") or "")
            counts[action] = counts.get(action, 0) + 1
            records.append(
                {
                    **data,
                    "suggested_case_kind": kind_by_action.get(action, "candidate"),
                    "regression_eligible": action in ("false_positive", "accepted"),
                    "requires_manual_curation": True,
                    "auto_rule_changes": False,
                }
            )
        return {
            "schema_version": "feedback-regression-0.1",
            "generated_at": _utc_now(),
            "actions": list(allowed),
            "total": len(records),
            "counts": counts,
            "records": records,
            "auto_rule_changes": False,
            "requires_manual_curation": True,
            "note": "仅导出反馈候选元数据（不含源码/diff），需人工确认后合入回归集；不会自动修改规则或评测集。",
        }


__all__ = [
    "FEEDBACK_ACTIONS",
    "FEEDBACK_SOURCES",
    "ReviewRepository",
    "StorageError",
    "finding_fingerprint",
]
