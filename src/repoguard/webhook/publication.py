"""T5-4 评论发布幂等状态存储（内存与 SQLite）。

状态表 ``publication_comments`` 只记录摘要/行内评论的隐藏 marker、GitHub 评论
ID 与发布状态（published/fallback/failed），不保存评论正文、diff 或源码。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from ..storage import Database, StorageError
from .github import normalize_repo_full_name

PUBLICATION_KINDS: tuple[str, ...] = ("summary", "inline")
PUBLICATION_STATUSES: tuple[str, ...] = ("published", "fallback", "failed")
SUMMARY_FINGERPRINT = "summary"


def _format_ts(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )


def _validate_pr_number(pr_number: int) -> int:
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        raise ValueError("pr_number must be a positive integer")
    return pr_number


def _validate_kind(kind: str) -> str:
    if kind not in PUBLICATION_KINDS:
        raise ValueError(f"kind must be one of {PUBLICATION_KINDS}")
    return kind


def _validate_status(status: str) -> str:
    if status not in PUBLICATION_STATUSES:
        raise ValueError(f"status must be one of {PUBLICATION_STATUSES}")
    return status


def _validate_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _validate_comment_id(comment_id: int | None) -> int | None:
    if comment_id is None:
        return None
    if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id < 1:
        raise ValueError("comment_id must be a positive integer or None")
    return comment_id


@dataclass(frozen=True)
class PublicationRecord:
    """``publication_comments`` 表中的一条状态记录。"""

    id: int | None
    repo: str
    pr_number: int
    kind: str
    fingerprint: str
    marker: str
    head_sha: str
    comment_id: int | None
    status: str
    reason: str | None
    run_id: str | None
    created_at: str
    updated_at: str


def _row_to_record(row: sqlite3.Row) -> PublicationRecord:
    return PublicationRecord(
        id=int(row["id"]),
        repo=str(row["repo"]),
        pr_number=int(row["pr_number"]),
        kind=str(row["kind"]),
        fingerprint=str(row["fingerprint"]),
        marker=str(row["marker"]),
        head_sha=str(row["head_sha"]),
        comment_id=int(row["comment_id"]) if row["comment_id"] is not None else None,
        status=str(row["status"]),
        reason=row["reason"],
        run_id=row["run_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _normalize_put_args(
    *,
    repo: str,
    pr_number: int,
    kind: str,
    fingerprint: str,
    marker: str,
    head_sha: str,
    comment_id: int | None,
    status: str,
    reason: str | None,
    run_id: str | None,
) -> dict[str, Any]:
    normalized_repo = normalize_repo_full_name(repo)
    normalized_reason = None
    if reason is not None:
        normalized_reason = str(reason)[:200]
    normalized_run_id = None if run_id is None else str(run_id)[:128]
    return {
        "repo": normalized_repo,
        "pr_number": _validate_pr_number(pr_number),
        "kind": _validate_kind(kind),
        "fingerprint": _validate_text(fingerprint, "fingerprint"),
        "marker": _validate_text(marker, "marker"),
        "head_sha": _validate_text(head_sha, "head_sha").lower(),
        "comment_id": _validate_comment_id(comment_id),
        "status": _validate_status(status),
        "reason": normalized_reason,
        "run_id": normalized_run_id,
    }


class InMemoryPublicationState:
    """线程安全的内存发布状态存储（单测/无 SQLite 场景）。"""

    backend = "memory"

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._records: dict[tuple[str, int, str, str], PublicationRecord] = {}
        self._next_id = 1

    @property
    def available(self) -> bool:
        return True

    def close(self) -> None:
        """内存后端无资源需要释放。"""

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            self._next_id = 1

    def get(
        self,
        repo: str,
        pr_number: int,
        kind: str,
        fingerprint: str,
    ) -> PublicationRecord | None:
        normalized_repo = normalize_repo_full_name(repo)
        number = _validate_pr_number(pr_number)
        key = (
            normalized_repo,
            number,
            _validate_kind(kind),
            _validate_text(fingerprint, "fingerprint"),
        )
        with self._lock:
            return self._records.get(key)

    def put(
        self,
        *,
        repo: str,
        pr_number: int,
        kind: str,
        fingerprint: str,
        marker: str,
        head_sha: str,
        comment_id: int | None,
        status: str,
        reason: str | None = None,
        run_id: str | None = None,
    ) -> PublicationRecord:
        args = _normalize_put_args(
            repo=repo,
            pr_number=pr_number,
            kind=kind,
            fingerprint=fingerprint,
            marker=marker,
            head_sha=head_sha,
            comment_id=comment_id,
            status=status,
            reason=reason,
            run_id=run_id,
        )
        key = (args["repo"], args["pr_number"], args["kind"], args["fingerprint"])
        now = _format_ts(self._clock())
        with self._lock:
            existing = self._records.get(key)
            record = PublicationRecord(
                id=existing.id if existing is not None else self._next_id,
                created_at=existing.created_at if existing is not None else now,
                updated_at=now,
                **args,
            )
            if existing is None:
                self._next_id += 1
            self._records[key] = record
            return record

    def list_for_pr(self, repo: str, pr_number: int) -> list[PublicationRecord]:
        normalized_repo = normalize_repo_full_name(repo)
        number = _validate_pr_number(pr_number)
        with self._lock:
            rows = [
                record
                for key, record in self._records.items()
                if key[0] == normalized_repo and key[1] == number
            ]
        rows.sort(key=lambda record: (record.kind, record.fingerprint))
        return rows


class SqlitePublicationState:
    """SQLite 发布状态存储；与 ReviewRepository/JobQueue 共享同一个数据库。"""

    backend = "sqlite"

    def __init__(
        self,
        db_path_or_database: str | Path | Database,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        if isinstance(db_path_or_database, Database):
            self._database = db_path_or_database
            self._owns_database = False
        else:
            self._database = Database(db_path_or_database)
            self._owns_database = True

    @property
    def database(self) -> Database:
        return self._database

    @property
    def available(self) -> bool:
        return self._database.ping()

    def close(self) -> None:
        if self._owns_database:
            self._database.close()

    def clear(self) -> None:
        try:
            with self._database.connection() as connection:
                connection.execute("DELETE FROM publication_comments")
                connection.commit()
        except sqlite3.Error as exc:
            raise StorageError("清理发布状态失败") from exc

    def get(
        self,
        repo: str,
        pr_number: int,
        kind: str,
        fingerprint: str,
    ) -> PublicationRecord | None:
        normalized_repo = normalize_repo_full_name(repo)
        number = _validate_pr_number(pr_number)
        normalized_kind = _validate_kind(kind)
        normalized_fp = _validate_text(fingerprint, "fingerprint")
        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM publication_comments "
                    "WHERE repo = ? AND pr_number = ? AND kind = ? AND fingerprint = ?",
                    (normalized_repo, number, normalized_kind, normalized_fp),
                ).fetchone()
        except sqlite3.Error as exc:
            raise StorageError("读取发布状态失败") from exc
        return _row_to_record(row) if row is not None else None

    def put(
        self,
        *,
        repo: str,
        pr_number: int,
        kind: str,
        fingerprint: str,
        marker: str,
        head_sha: str,
        comment_id: int | None,
        status: str,
        reason: str | None = None,
        run_id: str | None = None,
    ) -> PublicationRecord:
        args = _normalize_put_args(
            repo=repo,
            pr_number=pr_number,
            kind=kind,
            fingerprint=fingerprint,
            marker=marker,
            head_sha=head_sha,
            comment_id=comment_id,
            status=status,
            reason=reason,
            run_id=run_id,
        )
        now = _format_ts(self._clock())
        try:
            with self._database.connection() as connection:
                connection.execute(
                    """
                    INSERT INTO publication_comments (
                        repo, pr_number, kind, fingerprint, marker, head_sha,
                        comment_id, status, reason, run_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (repo, pr_number, kind, fingerprint) DO UPDATE SET
                        marker = excluded.marker,
                        head_sha = excluded.head_sha,
                        comment_id = excluded.comment_id,
                        status = excluded.status,
                        reason = excluded.reason,
                        run_id = excluded.run_id,
                        updated_at = excluded.updated_at
                    """,
                    (
                        args["repo"],
                        args["pr_number"],
                        args["kind"],
                        args["fingerprint"],
                        args["marker"],
                        args["head_sha"],
                        args["comment_id"],
                        args["status"],
                        args["reason"],
                        args["run_id"],
                        now,
                        now,
                    ),
                )
                connection.commit()
        except sqlite3.Error as exc:
            raise StorageError("保存发布状态失败") from exc
        record = self.get(
            args["repo"],
            args["pr_number"],
            args["kind"],
            args["fingerprint"],
        )
        if record is None:  # pragma: no cover - 刚写入后读取不应为空
            raise StorageError("保存发布状态后读取失败")
        return record

    def list_for_pr(self, repo: str, pr_number: int) -> list[PublicationRecord]:
        normalized_repo = normalize_repo_full_name(repo)
        number = _validate_pr_number(pr_number)
        try:
            with self._database.connection() as connection:
                rows = connection.execute(
                    "SELECT * FROM publication_comments "
                    "WHERE repo = ? AND pr_number = ? ORDER BY kind, fingerprint",
                    (normalized_repo, number),
                ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError("读取发布状态失败") from exc
        return [_row_to_record(row) for row in rows]

__all__ = [
    "InMemoryPublicationState",
    "PUBLICATION_KINDS",
    "PUBLICATION_STATUSES",
    "PublicationRecord",
    "SUMMARY_FINGERPRINT",
    "SqlitePublicationState",
]
