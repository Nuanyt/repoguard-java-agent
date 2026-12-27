"""本地工作台日志写入与脱敏读取。

日志只记录启动/停止等摘要信息；读取时仍对密钥模式做兜底脱敏。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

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


__all__ = ["append_ui_log", "read_ui_log_tail", "sanitize_ui_log_line"]
