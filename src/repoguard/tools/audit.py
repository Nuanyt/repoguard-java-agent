"""工具调用审计（T2-4）。

只记录工具名、参数摘要、耗时、截断标记与结果规模；绝不记录文件内容、
检索片段、diff 文本或任何凭证原文。
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_SAFE_PARAM_KEYS = frozenset({"path", "file_path", "start", "end", "symbol", "rule_id", "query", "k", "base", "head"})


def summarize_params(tool_name: str, arguments: Any) -> dict[str, Any]:
    """只提取白名单参数的短摘要；不记录文件内容/响应正文。"""
    if not isinstance(arguments, dict):
        return {"_arguments_type": type(arguments).__name__}
    summary: dict[str, Any] = {}
    for key in sorted(arguments):
        if key not in _SAFE_PARAM_KEYS:
            continue
        value = arguments[key]
        if value is None or isinstance(value, (bool, int)):
            summary[key] = value
        elif isinstance(value, str):
            limit = 80 if key == "query" else 120
            text = value if len(value) <= limit else value[:limit] + "..."
            summary[key] = text
        else:
            summary[key] = f"<{type(value).__name__}>"
    return summary


@dataclass(frozen=True)
class AuditEvent:
    timestamp: str
    tool: str
    status: str
    params_summary: dict[str, Any]
    duration_ms: float
    truncated: bool
    result_count: int
    bytes_out: int
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "tool": self.tool,
            "status": self.status,
            "params_summary": self.params_summary,
            "duration_ms": round(self.duration_ms, 3),
            "truncated": self.truncated,
            "result_count": self.result_count,
            "bytes_out": self.bytes_out,
            "error_code": self.error_code,
        }


class AuditLog:
    """线程安全的内存 + 可选 JSONL 审计日志。"""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        max_entries: int = 2000,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._max_entries = max(1, int(max_entries))
        self._entries: list[AuditEvent] = []
        self._lock = threading.Lock()

    def _timestamp(self) -> str:
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def record(
        self,
        tool: str,
        *,
        status: str,
        params_summary: dict[str, Any],
        duration_ms: float,
        truncated: bool = False,
        result_count: int = 0,
        bytes_out: int = 0,
        error_code: str | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            timestamp=self._timestamp(),
            tool=tool,
            status=status,
            params_summary=dict(params_summary),
            duration_ms=duration_ms,
            truncated=bool(truncated),
            result_count=int(result_count),
            bytes_out=int(bytes_out),
            error_code=error_code,
        )
        with self._lock:
            self._entries.append(event)
            if len(self._entries) > self._max_entries:
                del self._entries[: len(self._entries) - self._max_entries]
            if self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    line = json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                        handle.write(line + "\n")
                except OSError:
                    # 审计写入失败不应阻塞只读工具返回结果。
                    pass
        return event

    @property
    def entries(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            return tuple(self._entries)

    def last(self) -> AuditEvent | None:
        with self._lock:
            return self._entries[-1] if self._entries else None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
