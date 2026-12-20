"""T4-2 内存 ReviewStore：线程安全、按插入顺序淘汰；T4-3 将替换为 SQLite。"""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from typing import Any, Mapping


class InMemoryReviewStore:
    """保存已校验的 ReviewReport（按 run_id 索引），不保存完整 diff 原文。"""

    def __init__(self, max_entries: int = 1000) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("max_entries must be a positive integer")
        self.max_entries = max_entries
        self._items: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def backend(self) -> str:
        return "memory"

    @property
    def available(self) -> bool:
        return True

    def put(self, report: Mapping[str, Any]) -> str:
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


__all__ = ["InMemoryReviewStore"]
