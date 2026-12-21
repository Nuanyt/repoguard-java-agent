"""T5-2 Webhook delivery 幂等记录：内存实现（测试/注入）与 SQLite 持久化。"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..storage import Database, StorageError


@dataclass(frozen=True)
class WebhookJob:
    """Webhook 验签通过后待入队的受控任务元数据（不含源码或 webhook 正文）。"""

    delivery_id: str
    idempotency_key: str
    repo: str
    pr_number: int
    head_sha: str
    base_sha: str
    action: str
    installation_id: int
    sender_login: str | None
    received_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "delivery_id": self.delivery_id,
            "idempotency_key": self.idempotency_key,
            "repo": self.repo,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "base_sha": self.base_sha,
            "action": self.action,
            "installation_id": self.installation_id,
            "sender_login": self.sender_login,
            "received_at": self.received_at,
        }

    def public_response(self, status: str) -> dict[str, Any]:
        return {
            "status": status,
            "delivery_id": self.delivery_id,
            "idempotency_key": self.idempotency_key,
            "repo": self.repo,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "action": self.action,
        }


class InMemoryWebhookReceiptStore:
    """线程安全内存幂等记录：delivery_id 与 idempotency_key 任一重复即判定重复。"""

    backend = "memory"

    def __init__(self) -> None:
        self._jobs: dict[str, WebhookJob] = {}
        self._delivery_ids: set[str] = set()
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return True

    def record(self, job: WebhookJob) -> bool:
        if not isinstance(job, WebhookJob):
            raise TypeError("job 必须是 WebhookJob")
        with self._lock:
            if (
                job.delivery_id in self._delivery_ids
                or job.idempotency_key in self._jobs
            ):
                return False
            self._delivery_ids.add(job.delivery_id)
            self._jobs[job.idempotency_key] = job
            return True

    def get(self, idempotency_key: str) -> WebhookJob | None:
        with self._lock:
            return self._jobs.get(idempotency_key)

    def count(self) -> int:
        with self._lock:
            return len(self._jobs)

    def __len__(self) -> int:
        return self.count()

    def clear(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._delivery_ids.clear()

    def close(self) -> None:
        """内存 store 无资源需要释放。"""


class SqliteWebhookReceiptStore:
    """SQLite 幂等记录，复用 ``webhook_deliveries`` 表；不保存 webhook 正文。"""

    backend = "sqlite"

    def __init__(self, db_path_or_database: str | Path | Database) -> None:
        if isinstance(db_path_or_database, Database):
            self._database = db_path_or_database
            self._owns_database = False
        else:
            self._database = Database(db_path_or_database)
            self._owns_database = True

    @property
    def available(self) -> bool:
        return self._database.ping()

    def record(self, job: WebhookJob) -> bool:
        if not isinstance(job, WebhookJob):
            raise TypeError("job 必须是 WebhookJob")
        try:
            with self._database.connection() as connection:
                with connection:
                    cursor = connection.execute(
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
                    return cursor.rowcount == 1
        except sqlite3.Error:
            raise StorageError("保存 Webhook delivery 失败") from None

    def count(self) -> int:
        try:
            with self._database.connection() as connection:
                row = connection.execute(
                    "SELECT COUNT(*) AS n FROM webhook_deliveries"
                ).fetchone()
        except sqlite3.Error:
            raise StorageError("统计 webhook_deliveries 失败") from None
        return int(row["n"]) if row is not None else 0

    def __len__(self) -> int:
        return self.count()

    def clear(self) -> None:
        try:
            with self._database.connection() as connection:
                with connection:
                    connection.execute("DELETE FROM webhook_deliveries")
        except sqlite3.Error:
            raise StorageError("清理 webhook_deliveries 失败") from None

    def close(self) -> None:
        if self._owns_database:
            self._database.close()


__all__ = [
    "InMemoryWebhookReceiptStore",
    "SqliteWebhookReceiptStore",
    "WebhookJob",
]
