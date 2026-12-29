"""T5-3 持久化任务队列：SQLite jobs 表原子领取、租约超时回收与有限重试。

设计约束（ADR-007）：
- 不引入 Redis/Celery；单实例 SQLite（WAL）+ ``BEGIN IMMEDIATE`` 事务足够；
- Webhook delivery 记录与 job 入队在同一个事务中完成，重复 delivery 或重复
  ``repo+pr+head_sha+config_hash`` 幂等键不会产生重复任务；
- Worker 通过 ``claim`` 原子领取任务：设置 ``locked_at``/``locked_by`` 并增加
  ``attempts``；超过租约时间未完成的任务会被回收重试，最多 ``max_attempts`` 次；
- 失败原因只保存安全的摘要（不保存 token、diff 原文或源码）。
"""

from __future__ import annotations

import functools
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, TypeVar

from ..storage import Database, StorageError
from .receipts import WebhookJob

_T = TypeVar("_T")
_SQLITE_RETRY_ATTEMPTS = 6
_SQLITE_RETRY_BASE_DELAY_S = 0.02


def _is_transient_sqlite_error(exc: sqlite3.Error) -> bool:
    message = str(exc).lower()
    return any(token in message for token in ("readonly", "locked", "busy"))


def _run_with_sqlite_retry(operation: Callable[[], _T]) -> _T:
    """对 Windows/WAL 下偶发的瞬时 SQLite 写锁错误做短退避重试。

    仅重试 ``readonly``/``locked``/``busy`` 三类瞬时错误；每次重试都重新打开连接并
    回滚未提交事务，不吞掉其他 SQLite 错误。
    """
    for attempt in range(_SQLITE_RETRY_ATTEMPTS):
        try:
            return operation()
        except sqlite3.OperationalError as exc:
            if not _is_transient_sqlite_error(exc) or attempt >= _SQLITE_RETRY_ATTEMPTS - 1:
                raise
            time.sleep(_SQLITE_RETRY_BASE_DELAY_S * (2**attempt))
    raise AssertionError("unreachable")


def _retry_sqlite_write(method: Callable[..., _T]) -> Callable[..., _T]:
    """装饰 SQLite 写方法：瞬时锁错误重试，非瞬时错误仍由方法转成 StorageError。"""

    @functools.wraps(method)
    def wrapper(*args, **kwargs):
        return _run_with_sqlite_retry(lambda: method(*args, **kwargs))

    return wrapper


def _storage_error(message: str, exc: sqlite3.Error) -> sqlite3.Error | StorageError:
    """瞬时错误交回重试装饰器；其他 SQLite 错误保持原有安全错误文案。"""
    return exc if _is_transient_sqlite_error(exc) else StorageError(message)

JOB_STATUSES: tuple[str, ...] = (
    "queued",
    "running",
    "succeeded",
    "failed",
    "superseded",
)


def _format_ts(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )


def _utc_now(clock: Callable[[], float]) -> float:
    return float(clock())


def _safe_limit(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _safe_seconds(value: float, name: str, *, allow_zero: bool = False) -> float:
    import math

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or (float(value) < 0 if allow_zero else float(value) <= 0)
    ):
        op = "非负" if allow_zero else "正"
        raise ValueError(f"{name} must be a finite {op} number")
    return float(value)


@dataclass(frozen=True)
class JobRecord:
    """``jobs`` 表中的一条持久化任务；不含 diff 或源码正文。"""

    id: int
    delivery_id: str
    idempotency_key: str
    repo: str
    pr_number: int
    head_sha: str
    base_sha: str
    action: str
    installation_id: int
    sender_login: str | None
    status: str
    attempts: int
    available_at: str
    locked_at: str | None
    locked_by: str | None
    last_error: str | None
    run_id: str | None
    created_at: str
    updated_at: str

    def to_webhook_job(self) -> WebhookJob:
        return WebhookJob(
            delivery_id=self.delivery_id,
            idempotency_key=self.idempotency_key,
            repo=self.repo,
            pr_number=self.pr_number,
            head_sha=self.head_sha,
            base_sha=self.base_sha,
            action=self.action,
            installation_id=self.installation_id,
            sender_login=self.sender_login,
            received_at=self.created_at,
        )


def _row_to_job(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        id=int(row["id"]),
        delivery_id=str(row["delivery_id"]),
        idempotency_key=str(row["idempotency_key"]),
        repo=str(row["repo"]),
        pr_number=int(row["pr_number"]),
        head_sha=str(row["head_sha"]),
        base_sha=str(row["base_sha"]),
        action=str(row["action"]),
        installation_id=int(row["installation_id"]),
        sender_login=row["sender_login"],
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        available_at=str(row["available_at"]),
        locked_at=row["locked_at"],
        locked_by=row["locked_by"],
        last_error=row["last_error"],
        run_id=row["run_id"],
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _validate_webhook_job(job: WebhookJob) -> None:
    if not isinstance(job, WebhookJob):
        raise TypeError("job 必须是 WebhookJob")


class InMemoryJobQueue:
    """线程安全内存任务队列（测试/注入）；与 SQLite 实现保持相同语义。"""

    backend = "memory"

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        lease_timeout_s: float = 300.0,
        retry_base_delay_s: float = 5.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.max_attempts = _safe_limit(max_attempts, "max_attempts")
        self.lease_timeout_s = _safe_seconds(lease_timeout_s, "lease_timeout_s")
        self.retry_base_delay_s = _safe_seconds(
            retry_base_delay_s, "retry_base_delay_s", allow_zero=True
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._jobs: dict[int, JobRecord] = {}
        self._delivery_ids: set[str] = set()
        self._idempotency_keys: set[str] = set()
        self._next_id = 1

    @property
    def available(self) -> bool:
        return True

    def record(self, job: WebhookJob) -> bool:
        """兼容 Webhook receipt 接口：幂等写入 delivery + 入队。"""
        _validate_webhook_job(job)
        with self._lock:
            if (
                job.delivery_id in self._delivery_ids
                or job.idempotency_key in self._idempotency_keys
            ):
                return False
            now = _format_ts(_utc_now(self._clock))
            record = JobRecord(
                id=self._next_id,
                delivery_id=job.delivery_id,
                idempotency_key=job.idempotency_key,
                repo=job.repo,
                pr_number=job.pr_number,
                head_sha=job.head_sha,
                base_sha=job.base_sha,
                action=job.action,
                installation_id=job.installation_id,
                sender_login=job.sender_login,
                status="queued",
                attempts=0,
                available_at=now,
                locked_at=None,
                locked_by=None,
                last_error=None,
                run_id=None,
                created_at=now,
                updated_at=now,
            )
            self._jobs[record.id] = record
            self._delivery_ids.add(job.delivery_id)
            self._idempotency_keys.add(job.idempotency_key)
            self._next_id += 1
            return True

    enqueue = record

    def get_job(self, job_id: int) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def get_by_idempotency_key(self, idempotency_key: str) -> JobRecord | None:
        if not isinstance(idempotency_key, str) or not idempotency_key:
            return None
        with self._lock:
            for record in self._jobs.values():
                if record.idempotency_key == idempotency_key:
                    return record
            return None

    def list_jobs(self, status: str | None = None) -> list[JobRecord]:
        if status is not None and status not in JOB_STATUSES:
            raise ValueError(f"unknown job status: {status!r}")
        with self._lock:
            records = [
                record
                for record in self._jobs.values()
                if status is None or record.status == status
            ]
        return sorted(records, key=lambda item: item.id)

    def count(self, status: str | None = None) -> int:
        return len(self.list_jobs(status))

    def __len__(self) -> int:
        return self.count()

    def _reclaim_locked(self, now_ts: float, now_iso: str, cutoff_iso: str) -> int:
        reclaimed = 0
        for job_id, record in list(self._jobs.items()):
            if record.status != "running":
                continue
            if record.locked_at is None or record.locked_at > cutoff_iso:
                continue
            if record.attempts >= self.max_attempts:
                self._jobs[job_id] = replace(
                    record,
                    status="failed",
                    locked_at=None,
                    locked_by=None,
                    last_error="lease_timeout",
                    updated_at=now_iso,
                )
            else:
                self._jobs[job_id] = replace(
                    record,
                    status="queued",
                    locked_at=None,
                    locked_by=None,
                    last_error="lease_timeout",
                    available_at=now_iso,
                    updated_at=now_iso,
                )
            reclaimed += 1
        return reclaimed

    def reclaim_expired(self, *, now: float | None = None) -> int:
        now_ts = _utc_now(self._clock) if now is None else float(now)
        now_iso = _format_ts(now_ts)
        cutoff_iso = _format_ts(now_ts - self.lease_timeout_s)
        with self._lock:
            return self._reclaim_locked(now_ts, now_iso, cutoff_iso)

    def claim(
        self,
        worker_id: str | None = None,
        *,
        now: float | None = None,
    ) -> JobRecord | None:
        owner = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        now_ts = _utc_now(self._clock) if now is None else float(now)
        now_iso = _format_ts(now_ts)
        cutoff_iso = _format_ts(now_ts - self.lease_timeout_s)
        with self._lock:
            self._reclaim_locked(now_ts, now_iso, cutoff_iso)
            candidates = [
                record
                for record in self._jobs.values()
                if record.status == "queued"
                and record.available_at <= now_iso
                and record.attempts < self.max_attempts
            ]
            if not candidates:
                return None
            record = min(candidates, key=lambda item: (item.available_at, item.id))
            updated = replace(
                record,
                status="running",
                attempts=record.attempts + 1,
                locked_at=now_iso,
                locked_by=owner,
                updated_at=now_iso,
            )
            self._jobs[record.id] = updated
            return updated

    def complete(
        self,
        job_id: int,
        *,
        run_id: str | None = None,
        now: float | None = None,
    ) -> JobRecord | None:
        now_iso = _format_ts(_utc_now(self._clock) if now is None else float(now))
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:
                return None
            updated = replace(
                record,
                status="succeeded",
                locked_at=None,
                locked_by=None,
                last_error=None,
                run_id=run_id if run_id is not None else record.run_id,
                updated_at=now_iso,
            )
            self._jobs[job_id] = updated
            return updated

    def mark_failed(
        self,
        job_id: int,
        error: str,
        *,
        run_id: str | None = None,
        now: float | None = None,
    ) -> JobRecord | None:
        now_iso = _format_ts(_utc_now(self._clock) if now is None else float(now))
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:
                return None
            updated = replace(
                record,
                status="failed",
                locked_at=None,
                locked_by=None,
                last_error=error,
                run_id=run_id if run_id is not None else record.run_id,
                updated_at=now_iso,
            )
            self._jobs[job_id] = updated
            return updated

    def mark_superseded(
        self,
        job_id: int,
        reason: str = "head_changed",
        *,
        run_id: str | None = None,
        now: float | None = None,
    ) -> JobRecord | None:
        now_iso = _format_ts(_utc_now(self._clock) if now is None else float(now))
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:
                return None
            updated = replace(
                record,
                status="superseded",
                locked_at=None,
                locked_by=None,
                last_error=reason,
                run_id=run_id if run_id is not None else record.run_id,
                updated_at=now_iso,
            )
            self._jobs[job_id] = updated
            return updated

    def requeue_or_fail(
        self,
        job_id: int,
        error: str,
        *,
        now: float | None = None,
    ) -> JobRecord | None:
        now_ts = _utc_now(self._clock) if now is None else float(now)
        now_iso = _format_ts(now_ts)
        with self._lock:
            record = self._jobs.get(job_id)
            if record is None:
                return None
            if record.attempts >= self.max_attempts:
                updated = replace(
                    record,
                    status="failed",
                    locked_at=None,
                    locked_by=None,
                    last_error=error,
                    updated_at=now_iso,
                )
            else:
                delay = self.retry_base_delay_s * (2 ** (record.attempts - 1))
                updated = replace(
                    record,
                    status="queued",
                    locked_at=None,
                    locked_by=None,
                    last_error=error,
                    available_at=_format_ts(now_ts + delay),
                    updated_at=now_iso,
                )
            self._jobs[job_id] = updated
            return updated

    def clear(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._delivery_ids.clear()
            self._idempotency_keys.clear()

    def close(self) -> None:
        """内存队列无资源需要释放。"""


class SqliteJobQueue:
    """SQLite 持久化任务队列；同时实现 Webhook receipt ``record`` 接口。

    入队时在同一事务内写入 ``webhook_deliveries`` 与 ``jobs``，保证不会出现
    “delivery 已被记录但任务未入队”的半成功状态。``claim`` 使用
    ``BEGIN IMMEDIATE`` 串行化并发 worker。
    """

    backend = "sqlite"

    def __init__(
        self,
        db_path_or_database: str | Path | Database,
        *,
        max_attempts: int = 3,
        lease_timeout_s: float = 300.0,
        retry_base_delay_s: float = 5.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.max_attempts = _safe_limit(max_attempts, "max_attempts")
        self.lease_timeout_s = _safe_seconds(lease_timeout_s, "lease_timeout_s")
        self.retry_base_delay_s = _safe_seconds(
            retry_base_delay_s, "retry_base_delay_s", allow_zero=True
        )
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

    @_retry_sqlite_write
    def record(self, job: WebhookJob) -> bool:
        _validate_webhook_job(job)
        now_iso = _format_ts(_utc_now(self._clock))
        try:
            with self._database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    delivery_cursor = connection.execute(
                        """
                        INSERT OR IGNORE INTO webhook_deliveries (
                            delivery_id, idempotency_key, repo, pr_number,
                            head_sha, base_sha, action, installation_id,
                            sender_login, received_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            job.delivery_id,
                            job.idempotency_key,
                            job.repo,
                            job.pr_number,
                            job.head_sha,
                            job.base_sha,
                            job.action,
                            job.installation_id,
                            job.sender_login,
                            job.received_at,
                        ),
                    )
                    if delivery_cursor.rowcount != 1:
                        connection.rollback()
                        return False
                    job_cursor = connection.execute(
                        """
                        INSERT OR IGNORE INTO jobs (
                            delivery_id, idempotency_key, repo, pr_number,
                            head_sha, base_sha, action, installation_id,
                            sender_login, status, attempts, available_at,
                            locked_at, locked_by, last_error, run_id,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, NULL, NULL, NULL, NULL, ?, ?)
                        """,
                        (
                            job.delivery_id,
                            job.idempotency_key,
                            job.repo,
                            job.pr_number,
                            job.head_sha,
                            job.base_sha,
                            job.action,
                            job.installation_id,
                            job.sender_login,
                            now_iso,
                            now_iso,
                            now_iso,
                        ),
                    )
                    if job_cursor.rowcount != 1:
                        connection.rollback()
                        return False
                    connection.commit()
                    return True
                except Exception:
                    connection.rollback()
                    raise
        except sqlite3.Error as exc:
            raise _storage_error("保存 Webhook 任务失败", exc) from None

    enqueue = record

    def get_job(self, job_id: int) -> JobRecord | None:
        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM jobs WHERE id = ?", (int(job_id),)
                ).fetchone()
        except (sqlite3.Error, TypeError, ValueError):
            raise StorageError("读取任务失败") from None
        return _row_to_job(row) if row is not None else None

    def get_by_idempotency_key(self, idempotency_key: str) -> JobRecord | None:
        if not isinstance(idempotency_key, str) or not idempotency_key:
            return None
        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM jobs WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
        except sqlite3.Error:
            raise StorageError("读取任务失败") from None
        return _row_to_job(row) if row is not None else None

    def list_jobs(self, status: str | None = None) -> list[JobRecord]:
        if status is not None and status not in JOB_STATUSES:
            raise ValueError(f"unknown job status: {status!r}")
        try:
            with self._database.connection() as connection:
                if status is None:
                    rows = connection.execute("SELECT * FROM jobs ORDER BY id ASC").fetchall()
                else:
                    rows = connection.execute(
                        "SELECT * FROM jobs WHERE status = ? ORDER BY id ASC", (status,)
                    ).fetchall()
        except sqlite3.Error:
            raise StorageError("读取任务列表失败") from None
        return [_row_to_job(row) for row in rows]

    def count(self, status: str | None = None) -> int:
        if status is not None and status not in JOB_STATUSES:
            raise ValueError(f"unknown job status: {status!r}")
        try:
            with self._database.connection() as connection:
                if status is None:
                    row = connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()
                else:
                    row = connection.execute(
                        "SELECT COUNT(*) AS n FROM jobs WHERE status = ?", (status,)
                    ).fetchone()
        except sqlite3.Error:
            raise StorageError("统计任务失败") from None
        return int(row["n"]) if row is not None else 0

    def __len__(self) -> int:
        return self.count()

    @_retry_sqlite_write
    def reclaim_expired(self, *, now: float | None = None) -> int:
        now_ts = _utc_now(self._clock) if now is None else float(now)
        now_iso = _format_ts(now_ts)
        cutoff_iso = _format_ts(now_ts - self.lease_timeout_s)
        try:
            with self._database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    reclaimed = self._reclaim_in_transaction(
                        connection, now_iso, cutoff_iso
                    )
                    connection.commit()
                    return reclaimed
                except Exception:
                    connection.rollback()
                    raise
        except sqlite3.Error as exc:
            raise _storage_error("回收超时任务失败", exc) from None

    def _reclaim_in_transaction(
        self,
        connection: sqlite3.Connection,
        now_iso: str,
        cutoff_iso: str,
    ) -> int:
        cursor = connection.execute(
            """
            UPDATE jobs
            SET status = CASE WHEN attempts >= ? THEN 'failed' ELSE 'queued' END,
                locked_at = NULL,
                locked_by = NULL,
                last_error = 'lease_timeout',
                available_at = CASE WHEN attempts >= ? THEN available_at ELSE ? END,
                updated_at = ?
            WHERE status = 'running'
              AND locked_at IS NOT NULL
              AND locked_at <= ?
            """,
            (
                self.max_attempts,
                self.max_attempts,
                now_iso,
                now_iso,
                cutoff_iso,
            ),
        )
        return int(cursor.rowcount or 0)

    def claim(
        self,
        worker_id: str | None = None,
        *,
        now: float | None = None,
    ) -> JobRecord | None:
        owner = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        now_ts = _utc_now(self._clock) if now is None else float(now)
        now_iso = _format_ts(now_ts)
        cutoff_iso = _format_ts(now_ts - self.lease_timeout_s)

        def _claim_once() -> JobRecord | None:
            with self._database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    self._reclaim_in_transaction(connection, now_iso, cutoff_iso)
                    row = connection.execute(
                        """
                        SELECT id FROM jobs
                        WHERE status = 'queued'
                          AND available_at <= ?
                          AND attempts < ?
                        ORDER BY available_at ASC, id ASC
                        LIMIT 1
                        """,
                        (now_iso, self.max_attempts),
                    ).fetchone()
                    if row is None:
                        connection.commit()
                        return None
                    job_id = int(row["id"])
                    cursor = connection.execute(
                        """
                        UPDATE jobs
                        SET status = 'running',
                            attempts = attempts + 1,
                            locked_at = ?,
                            locked_by = ?,
                            updated_at = ?
                        WHERE id = ? AND status = 'queued'
                        """,
                        (now_iso, owner, now_iso, job_id),
                    )
                    if cursor.rowcount != 1:
                        connection.rollback()
                        return None
                    claimed = connection.execute(
                        "SELECT * FROM jobs WHERE id = ?", (job_id,)
                    ).fetchone()
                    connection.commit()
                    return _row_to_job(claimed)
                except Exception:
                    connection.rollback()
                    raise

        try:
            return _run_with_sqlite_retry(_claim_once)
        except sqlite3.Error:
            raise StorageError("领取任务失败") from None

    @_retry_sqlite_write
    def complete(
        self,
        job_id: int,
        *,
        run_id: str | None = None,
        now: float | None = None,
    ) -> JobRecord | None:
        now_iso = _format_ts(_utc_now(self._clock) if now is None else float(now))
        try:
            with self._database.connection() as connection:
                with connection:
                    connection.execute(
                        """
                        UPDATE jobs
                        SET status = 'succeeded',
                            locked_at = NULL,
                            locked_by = NULL,
                            last_error = NULL,
                            run_id = COALESCE(?, run_id),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (run_id, now_iso, int(job_id)),
                    )
        except sqlite3.Error as exc:
            raise _storage_error("完成任务失败", exc) from None
        return self.get_job(job_id)

    @_retry_sqlite_write
    def mark_failed(
        self,
        job_id: int,
        error: str,
        *,
        run_id: str | None = None,
        now: float | None = None,
    ) -> JobRecord | None:
        now_iso = _format_ts(_utc_now(self._clock) if now is None else float(now))
        try:
            with self._database.connection() as connection:
                with connection:
                    connection.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed',
                            locked_at = NULL,
                            locked_by = NULL,
                            last_error = ?,
                            run_id = COALESCE(?, run_id),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (str(error)[:500], run_id, now_iso, int(job_id)),
                    )
        except sqlite3.Error as exc:
            raise _storage_error("标记任务失败状态失败", exc) from None
        return self.get_job(job_id)

    @_retry_sqlite_write
    def mark_superseded(
        self,
        job_id: int,
        reason: str = "head_changed",
        *,
        run_id: str | None = None,
        now: float | None = None,
    ) -> JobRecord | None:
        now_iso = _format_ts(_utc_now(self._clock) if now is None else float(now))
        try:
            with self._database.connection() as connection:
                with connection:
                    connection.execute(
                        """
                        UPDATE jobs
                        SET status = 'superseded',
                            locked_at = NULL,
                            locked_by = NULL,
                            last_error = ?,
                            run_id = COALESCE(?, run_id),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (str(reason)[:500], run_id, now_iso, int(job_id)),
                    )
        except sqlite3.Error as exc:
            raise _storage_error("标记任务 superseded 失败", exc) from None
        return self.get_job(job_id)

    @_retry_sqlite_write
    def requeue_or_fail(
        self,
        job_id: int,
        error: str,
        *,
        now: float | None = None,
    ) -> JobRecord | None:
        now_ts = _utc_now(self._clock) if now is None else float(now)
        now_iso = _format_ts(now_ts)
        safe_error = str(error)[:500]
        try:
            with self._database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    row = connection.execute(
                        "SELECT attempts FROM jobs WHERE id = ?", (int(job_id),)
                    ).fetchone()
                    if row is None:
                        connection.rollback()
                        return None
                    attempts = int(row["attempts"])
                    if attempts >= self.max_attempts:
                        connection.execute(
                            """
                            UPDATE jobs
                            SET status = 'failed',
                                locked_at = NULL,
                                locked_by = NULL,
                                last_error = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (safe_error, now_iso, int(job_id)),
                        )
                    else:
                        delay = self.retry_base_delay_s * (2 ** max(0, attempts - 1))
                        available_at = _format_ts(now_ts + delay)
                        connection.execute(
                            """
                            UPDATE jobs
                            SET status = 'queued',
                                locked_at = NULL,
                                locked_by = NULL,
                                last_error = ?,
                                available_at = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (safe_error, available_at, now_iso, int(job_id)),
                        )
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
        except sqlite3.Error as exc:
            raise _storage_error("重试/失败记录任务失败", exc) from None
        return self.get_job(job_id)

    @_retry_sqlite_write
    def clear(self) -> None:
        try:
            with self._database.connection() as connection:
                with connection:
                    connection.execute("DELETE FROM jobs")
                    connection.execute("DELETE FROM webhook_deliveries")
        except sqlite3.Error as exc:
            raise _storage_error("清理任务失败", exc) from None

    def close(self) -> None:
        if self._owns_database:
            self._database.close()


__all__ = [
    "InMemoryJobQueue",
    "JOB_STATUSES",
    "JobRecord",
    "SqliteJobQueue",
]
