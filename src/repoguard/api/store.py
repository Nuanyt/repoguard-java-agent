"""ReviewStore 实现：默认 SQLite 持久化；保留轻量内存实现用于测试/注入。"""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Mapping

from ..storage import DEFAULT_DB_PATH, ReviewRepository


class InMemoryReviewStore:
    """线程安全内存 ReviewStore（按插入顺序 LRU 淘汰），不保存完整 diff 原文。"""

    backend = "memory"

    def __init__(self, max_entries: int = 1000) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("max_entries must be a positive integer")
        self.max_entries = max_entries
        self._items: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return True

    def put(
        self,
        report: Mapping[str, Any],
        *,
        diff_hash: str | None = None,
        pr_number: int | None = None,
        dataset_version: str | None = None,
    ) -> str:
        del diff_hash, pr_number, dataset_version  # 内存 store 不持久化这些元数据
        run_id = report.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("report.run_id must be a non-empty string")
        snapshot = copy.deepcopy(dict(report))
        with self._lock:
            self._items[run_id] = snapshot
            self._items.move_to_end(run_id)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)
        return run_id

    def get(self, run_id: str) -> dict[str, Any] | None:
        if not isinstance(run_id, str) or not run_id:
            return None
        with self._lock:
            item = self._items.get(run_id)
            if item is None:
                return None
            self._items.move_to_end(run_id)
            return copy.deepcopy(item)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def close(self) -> None:
        """内存 store 无资源需要释放。"""


class SqliteReviewStore:
    """T4-3 默认 ReviewStore：通过 ReviewRepository 持久化到 SQLite（WAL）。"""

    backend = "sqlite"

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.repository = ReviewRepository(db_path)

    @property
    def available(self) -> bool:
        return self.repository.available

    def put(
        self,
        report: Mapping[str, Any],
        *,
        diff_hash: str | None = None,
        pr_number: int | None = None,
        dataset_version: str | None = None,
    ) -> str:
        return self.repository.save_report(
            report,
            diff_hash=diff_hash,
            pr_number=pr_number,
            dataset_version=dataset_version,
        )

    def get(self, run_id: str) -> dict[str, Any] | None:
        return self.repository.get_report(run_id)

    def __len__(self) -> int:
        return self.repository.count_runs()

    def clear(self) -> None:
        self.repository.clear()

    def close(self) -> None:
        self.repository.close()


__all__ = ["InMemoryReviewStore", "SqliteReviewStore"]
