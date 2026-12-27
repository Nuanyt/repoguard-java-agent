"""有界扫描事件流（SSE 回放 + Last-Event-ID）。

事件只包含进度/候选/校验摘要等元数据，不包含完整源码、unsaved 文本或密钥；
所有 payload 在入队前经过字段白名单与长度裁剪。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping

from .models import EVENT_NAMES, utc_now_iso

DEFAULT_MAX_EVENTS = 2000
DEFAULT_MAX_REPLAY = 500
_MAX_STRING_CHARS = 500
_ERROR_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_FORBIDDEN_KEYS = frozenset(
    {
        "text",
        "content",
        "contents",
        "lines",
        "source",
        "source_text",
        "code",
        "code_text",
        "quote",
        "diff",
        "diff_text",
        "raw",
        "body",
        "unsaved",
        "unsaved_text",
        "document_text",
        "file_content",
        "secret",
        "secrets",
        "token",
        "api_key",
        "private_key",
    }
)


def sanitize_event_payload(value: Any, *, depth: int = 0) -> Any:
    """移除源码/密钥类字段并限制嵌套深度与字符串长度。"""
    if depth > 5:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, str):
        cleaned = value.replace("\r", " ").replace("\n", " ")
        if len(cleaned) > _MAX_STRING_CHARS:
            return cleaned[: _MAX_STRING_CHARS - 1] + "…"
        return cleaned
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            if key.lower() in _FORBIDDEN_KEYS:
                continue
            result[key] = sanitize_event_payload(raw_value, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
        return [sanitize_event_payload(item, depth=depth + 1) for item in items[:100]]
    return str(value)[:_MAX_STRING_CHARS]


@dataclass(frozen=True)
class ScanEvent:
    seq: int
    event: str
    data: dict[str, Any]
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event": self.event,
            "data": self.data,
            "timestamp": self.timestamp,
        }

    def to_sse(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
        return f"id: {self.seq}\nevent: {self.event}\ndata: {payload}\n\n"


class EventBuffer:
    """线程安全的扫描事件缓冲区；保留最近 max_events 条用于有界回放。"""

    def __init__(
        self,
        scan_id: str,
        *,
        max_events: int = DEFAULT_MAX_EVENTS,
        clock_iso: Any | None = None,
    ) -> None:
        if isinstance(max_events, bool) or not isinstance(max_events, int) or max_events < 1:
            raise ValueError("max_events must be a positive integer")
        self.scan_id = scan_id
        self.max_events = max_events
        self._clock_iso = clock_iso or utc_now_iso
        self._events: list[ScanEvent] = []
        self._seq = 0
        self._closed = False
        self._condition = threading.Condition()

    @property
    def last_seq(self) -> int:
        with self._condition:
            return self._seq

    @property
    def closed(self) -> bool:
        with self._condition:
            return self._closed

    def publish(self, event: str, data: Mapping[str, Any] | None = None) -> ScanEvent:
        name = str(event)
        if name not in EVENT_NAMES:
            raise ValueError(f"unknown scan event: {name!r}")
        raw = dict(data or {})
        error_code: str | None = None
        if name == "error":
            candidate = raw.get("code")
            if isinstance(candidate, str) and _ERROR_CODE_PATTERN.fullmatch(candidate):
                error_code = candidate
        payload = sanitize_event_payload(raw)
        if not isinstance(payload, dict):
            payload = {}
        if error_code is not None:
            payload["code"] = error_code
        payload.setdefault("scan_id", self.scan_id)
        with self._condition:
            self._seq += 1
            item = ScanEvent(
                seq=self._seq,
                event=name,
                data=payload,
                timestamp=str(self._clock_iso()),
            )
            self._events.append(item)
            if len(self._events) > self.max_events:
                del self._events[: len(self._events) - self.max_events]
            self._condition.notify_all()
            return item

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def replay(
        self,
        after_seq: int = 0,
        *,
        limit: int = DEFAULT_MAX_REPLAY,
    ) -> tuple[list[ScanEvent], bool]:
        """返回 seq > after_seq 的事件与是否因缓冲区上限被截断。"""
        after = max(0, int(after_seq))
        cap = max(1, min(DEFAULT_MAX_REPLAY, int(limit)))
        with self._condition:
            earliest = self._events[0].seq if self._events else self._seq + 1
            truncated = bool(self._events) and after < earliest - 1
            pending = [item for item in self._events if item.seq > after]
            return pending[:cap], truncated

    def wait_for_events(
        self,
        after_seq: int,
        *,
        timeout: float = 0.5,
        limit: int = 100,
    ) -> tuple[list[ScanEvent], bool]:
        """等待最多 timeout 秒，返回新事件与缓冲区是否已关闭。"""
        after = max(0, int(after_seq))
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            while True:
                pending = [item for item in self._events if item.seq > after]
                if pending or self._closed:
                    return pending[: max(1, limit)], self._closed
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], self._closed
                self._condition.wait(remaining)


__all__ = [
    "DEFAULT_MAX_EVENTS",
    "DEFAULT_MAX_REPLAY",
    "EventBuffer",
    "ScanEvent",
    "sanitize_event_payload",
]
