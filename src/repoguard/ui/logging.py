"""本地工作台日志写入与脱敏读取。

日志只记录启动/停止等摘要信息；读取时仍对密钥模式做兜底脱敏。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .paths import ui_log_path

_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|authorization|private[_-]?key)\b"
    r"(\s*[=:]\s*)([^\s]+)"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization\s*[=:]\s*)((?:bearer|basic|token)\s+)?[^\s]+"
)
_TOKEN_RE = re.compile(r"\b(?:sk|ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_\-]{8,}\b")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
_SECRET_FIELD_NAMES = {
    "api_key",
    "apikey",
    "authorization",
    "client_secret",
    "github_pat",
    "password",
    "pat",
    "private_key",
    "secret",
    "token",
    "webhook_secret",
}
_SECRET_FIELD_SUFFIXES = (
    "_api_key",
    "_access_token",
    "_private_key",
    "_refresh_token",
    "_secret",
    "_password",
)
_RESERVED_LOG_FIELDS = {"ts", "level", "event"}


def _is_secret_field(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")
    if not normalized:
        return False
    if normalized in _SECRET_FIELD_NAMES:
        return True
    return normalized.endswith(_SECRET_FIELD_SUFFIXES)


def sanitize_ui_log_line(line: str) -> str:
    """把单行日志转成可展示文本，脱敏常见密钥/令牌模式。"""
    cleaned = _PRIVATE_KEY_RE.sub("[private key redacted]", str(line))
    cleaned = _TOKEN_RE.sub("[redacted]", cleaned)
    cleaned = _AUTH_HEADER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _SECRET_ASSIGNMENT_RE.sub(r"\1\2[redacted]", cleaned)
    return cleaned.replace("\r", " ").replace("\n", " ").strip()


def append_ui_log(message: str, *, project_root: str | Path | None = None) -> None:
    """追加一条脱敏后的本地工作台日志。"""
    single_line = " ".join(str(message).splitlines())
    safe_line = sanitize_ui_log_line(single_line)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = ui_log_path(project_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{timestamp} {safe_line}\n")
    except OSError:
        # 日志失败不影响服务启动/退出。
        return


def read_ui_log_tail(
    lines: int = 100,
    *,
    project_root: str | Path | None = None,
) -> list[str]:
    """读取最近 N 行脱敏日志（1-500 行）。"""
    if isinstance(lines, bool) or not isinstance(lines, int):
        lines = 100
    count = max(1, min(500, lines))
    path = ui_log_path(project_root)
    if not path.is_file():
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    tail = content.splitlines()[-count:]
    result: list[str] = []
    for line in tail:
        cleaned = sanitize_ui_log_line(line)
        if len(cleaned) > 1000:
            cleaned = cleaned[:1000] + "…"
        result.append(cleaned)
    return result


def structured_log_path(project_root: str | Path | None = None) -> Path:
    """结构化 JSONL 日志路径：与 ui.log 同目录的 ui.jsonl。"""
    return ui_log_path(project_root).with_name("ui.jsonl")


def _sanitize_log_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 3:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        cleaned = sanitize_ui_log_line(value)
        return cleaned[:500] + ("…" if len(cleaned) > 500 else "")
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in list(value.items())[:30]:
            safe_key = sanitize_ui_log_line(str(key))[:80]
            if _is_secret_field(safe_key):
                result[safe_key] = "[redacted]"
            else:
                result[safe_key] = _sanitize_log_value(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_sanitize_log_value(item, depth=depth + 1) for item in list(value)[:30]]
    return sanitize_ui_log_line(str(value))


def append_structured_log(
    event: str,
    *,
    level: str = "info",
    fields: Mapping[str, Any] | None = None,
    project_root: str | Path | None = None,
) -> None:
    """追加一条结构化 JSONL 日志（事件名 + 脱敏字段；写入失败不影响主流程）。"""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe_event = sanitize_ui_log_line(str(event))[:120]
    payload: dict[str, Any] = {
        "ts": timestamp,
        "level": str(level or "info").lower()[:16],
        "event": safe_event,
    }
    if fields:
        sanitized = _sanitize_log_value(dict(fields))
        if isinstance(sanitized, dict):
            for key, value in sanitized.items():
                if key and key not in _RESERVED_LOG_FIELDS:
                    payload[key] = value
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    path = structured_log_path(project_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
    except OSError:
        return


def read_structured_log_tail(
    limit: int = 100,
    *,
    project_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """读取最近 N 条结构化日志（已脱敏）；损坏行跳过。"""
    if isinstance(limit, bool) or not isinstance(limit, int):
        limit = 100
    count = max(1, min(500, limit))
    path = structured_log_path(project_root)
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries: list[dict[str, Any]] = []
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(item, dict):
            entries.append(item)
            if len(entries) >= count:
                break
    entries.reverse()
    return entries


__all__ = [
    "append_structured_log",
    "append_ui_log",
    "read_structured_log_tail",
    "read_ui_log_tail",
    "sanitize_ui_log_line",
    "structured_log_path",
]
