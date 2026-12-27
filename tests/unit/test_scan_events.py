"""P1 有界扫描事件缓冲：脱敏、回放、截断、等待与 SSE 编码。"""

from __future__ import annotations

import json
import threading
import time

import pytest

from repoguard.scan.events import (
    DEFAULT_MAX_REPLAY,
    EventBuffer,
    sanitize_event_payload,
)


def test_sanitize_event_payload_removes_source_and_secret_fields():
    payload = {
        "file_path": "A.java\r\nB",
        "text": "secret source",
        "content": "x",
        "lines": ["x"],
        "source": "raw",
        "code": "raw",
        "quote": "raw",
        "token": "tok",
        "API_KEY": "key",
        "nested": {
            "private_key": "private",
            "ok": "v" * 800,
            "items": list(range(150)),
        },
        "score": float("nan"),
        "inf": float("inf"),
        "flag": True,
        "none": None,
        "deep": {"a": {"b": {"c": {"d": {"e": {"f": "too deep"}}}}}},
    }
    cleaned = sanitize_event_payload(payload)
    assert cleaned["file_path"] == "A.java  B"
    for forbidden in ("text", "content", "lines", "source", "code", "quote", "token", "API_KEY"):
        assert forbidden not in cleaned
    assert cleaned["score"] is None and cleaned["inf"] is None
    assert cleaned["flag"] is True and cleaned["none"] is None
    nested = cleaned["nested"]
    assert "private_key" not in nested
    assert nested["ok"].endswith("…") and len(nested["ok"]) == 500
    assert len(nested["items"]) == 100
    assert cleaned["deep"]["a"]["b"]["c"]["d"]["e"] == "[truncated]"


def test_event_buffer_publish_replay_and_sse_format():
    clock = iter(["t1", "t2", "t3", "t4"])
    buffer = EventBuffer("scan-1", max_events=3, clock_iso=lambda: next(clock))
    with pytest.raises(ValueError):
        EventBuffer("x", max_events=0)
    with pytest.raises(ValueError):
        buffer.publish("not_an_event", {})
    first = buffer.publish("scan_started", {"repo": "demo", "text": "source"})
    assert first.seq == 1
    assert first.data == {"repo": "demo", "scan_id": "scan-1"}
    assert first.timestamp == "t1"
    assert first.to_dict()["seq"] == 1
    sse = first.to_sse()
    assert sse.startswith("id: 1\nevent: scan_started\ndata: ")
    assert sse.endswith("\n\n")
    assert json.loads(sse.split("data: ", 1)[1])["repo"] == "demo"
    buffer.publish("file_started", {"file_path": "A.java"})
    buffer.publish("file_completed", {"file_path": "A.java"})
    buffer.publish("scan_completed", {"status": "completed"})
    assert buffer.last_seq == 4
    events, truncated = buffer.replay(0)
    assert [item.seq for item in events] == [2, 3, 4]
    assert truncated is True
    events, truncated = buffer.replay(1)
    assert [item.seq for item in events] == [2, 3, 4]
    assert truncated is False
    events, truncated = buffer.replay(3)
    assert [item.seq for item in events] == [4]
    assert truncated is False
    events, _ = buffer.replay(0, limit=1)
    assert len(events) == 1
    events, _ = buffer.replay(4)
    assert events == []
    assert DEFAULT_MAX_REPLAY == 500


def test_event_buffer_preserves_only_valid_error_code():
    buffer = EventBuffer("scan-3", clock_iso=lambda: "t")
    safe = buffer.publish("error", {"code": "SCAN_TIMEOUT", "text": "secret", "message": "timeout"})
    assert safe.data["code"] == "SCAN_TIMEOUT"
    assert "text" not in safe.data
    unsafe = buffer.publish("error", {"code": "evil value with spaces", "message": "x"})
    assert "code" not in unsafe.data
    nested = buffer.publish("file_progress", {"code": "SCAN_TIMEOUT", "file_path": "A.java"})
    assert "code" not in nested.data


def test_event_buffer_wait_close_and_wakeup():
    buffer = EventBuffer("scan-2")
    started = time.monotonic()
    events, closed = buffer.wait_for_events(0, timeout=0.02)
    assert events == [] and closed is False
    assert time.monotonic() - started >= 0.015

    def publish_later():
        time.sleep(0.03)
        buffer.publish("file_progress", {"file_path": "A.java", "checked_lines": 1})

    thread = threading.Thread(target=publish_later)
    thread.start()
    events, closed = buffer.wait_for_events(0, timeout=2.0)
    thread.join(timeout=2.0)
    assert len(events) == 1 and closed is False
    assert events[0].event == "file_progress"

    buffer.close()
    events, closed = buffer.wait_for_events(0, timeout=1.0)
    assert len(events) == 1 and closed is True
    assert buffer.closed is True
