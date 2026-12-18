"""规则相关配置键索引（T2-1）：application*.yml / application*.properties。

只保留事务、Jackson、缓存、线程池、MyBatis/AOP 相关键；凭证类键值脱敏，
不把完整配置或任何密钥值写入缓存。
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from .models import ConfigEntry

REDACTED_VALUE = "[REDACTED]"

_CONFIG_NAME_RE = re.compile(r"^application.*\.(?:ya?ml|properties)$", re.IGNORECASE)
_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "credential",
    "privatekey",
    "accesskey",
    "apikey",
    "apiv3key",
    "appid",
    "mchid",
    "mchserialno",
    "username",
)
_SENSITIVE_VALUE_RE = re.compile(
    r"(?:password|passwd|secret|token|access[-_]?key|api[-_]?key)\s*[:=]"
    r"|://[^/\s:@]+:[^@\s/]+@",
    re.IGNORECASE,
)
_MAX_VALUE_LENGTH = 300


def is_application_config_name(name: str) -> bool:
    return bool(_CONFIG_NAME_RE.match(name))


def classify_config_key(key: str) -> str | None:
    """把配置键归类到规则相关类别；不相关返回 None。"""
    lowered = key.lower()
    if not lowered or "datasource" in lowered or "alioss" in lowered:
        return None
    if "transaction" in lowered or "rollback" in lowered:
        return "transaction"
    if "jackson" in lowered:
        return "jackson"
    if "mybatis" in lowered:
        return "mybatis"
    if lowered.startswith("spring.aop") or lowered.startswith("aop."):
        return "aop"
    if "cache" in lowered or "redis" in lowered:
        return "cache"
    if (
        "thread-pool" in lowered
        or "threadpool" in lowered
        or "thread_pool" in lowered
        or "task.execution" in lowered
        or "executor" in lowered
        or "async" in lowered
        or lowered.endswith(("pool.core-size", "pool.max-size", "pool.queue-capacity"))
    ):
        return "thread_pool"
    return None


def _is_sensitive_key(key: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(token in compact for token in _SENSITIVE_KEY_TOKENS)


def _sanitize_value(key: str, value: str) -> str:
    text = value.strip()
    if _is_sensitive_key(key) or _SENSITIVE_VALUE_RE.search(text):
        return REDACTED_VALUE
    if len(text) > _MAX_VALUE_LENGTH:
        return text[: _MAX_VALUE_LENGTH - 3] + "..."
    return text


def _add_entry(
    entries: list[ConfigEntry],
    key: str,
    raw_value: str,
    line_start: int,
    line_end: int,
    source_format: str,
) -> None:
    category = classify_config_key(key)
    if category is None:
        return
    entries.append(
        ConfigEntry(
            key=key,
            value=_sanitize_value(key, raw_value),
            category=category,
            line_start=max(1, line_start),
            line_end=max(1, line_end),
            source_format=source_format,
        )
    )


def _walk_yaml_node(node: Any, prefix: str, entries: list[ConfigEntry]) -> None:
    if isinstance(node, yaml.MappingNode):
        for key_node, value_node in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                continue
            key = str(key_node.value)
            if key == "<<":
                continue
            full_key = f"{prefix}.{key}" if prefix else key
            if isinstance(value_node, yaml.MappingNode):
                _walk_yaml_node(value_node, full_key, entries)
            elif isinstance(value_node, yaml.ScalarNode):
                line_start = min(key_node.start_mark.line, value_node.start_mark.line) + 1
                line_end = max(key_node.end_mark.line, value_node.end_mark.line) + 1
                _add_entry(
                    entries,
                    full_key,
                    str(value_node.value),
                    line_start,
                    line_end,
                    "yaml",
                )
            elif isinstance(value_node, yaml.SequenceNode):
                scalars: list[str] = []
                for item in value_node.value:
                    if not isinstance(item, yaml.ScalarNode):
                        scalars = []
                        break
                    scalars.append(str(item.value))
                if scalars:
                    line_start = min(key_node.start_mark.line, value_node.start_mark.line) + 1
                    line_end = max(key_node.end_mark.line, value_node.end_mark.line) + 1
                    _add_entry(entries, full_key, ",".join(scalars), line_start, line_end, "yaml")


def parse_yaml_config(text: str) -> tuple[tuple[ConfigEntry, ...], tuple[str, ...]]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    entries: list[ConfigEntry] = []
    errors: list[str] = []
    try:
        nodes = list(yaml.compose_all(normalized, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        return (), (f"yaml parse error: {exc}",)
    for node in nodes:
        if node is not None:
            _walk_yaml_node(node, "", entries)
    entries.sort(key=lambda item: (item.line_start, item.line_end, item.key))
    return tuple(entries), tuple(errors)


def _parse_properties_pair(content: str) -> tuple[str, str]:
    stripped = content.strip()
    for index, ch in enumerate(stripped):
        if ch in "=:":
            return stripped[:index].strip(), stripped[index + 1 :].strip()
        if ch.isspace():
            return stripped[:index].strip(), stripped[index + 1 :].strip()
    return stripped, ""


def parse_properties_config(text: str) -> tuple[tuple[ConfigEntry, ...], tuple[str, ...]]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    entries: list[ConfigEntry] = []
    errors: list[str] = []
    pending: str = ""
    pending_start = 0

    def flush(content: str, start: int, end: int) -> None:
        key, value = _parse_properties_pair(content)
        if key:
            _add_entry(entries, key, value, start, end, "properties")

    for line_no, raw in enumerate(normalized.split("\n"), start=1):
        stripped = raw.strip()
        if pending:
            if stripped.endswith("\\"):
                pending += stripped[:-1]
                continue
            pending += stripped
            flush(pending, pending_start, line_no)
            pending = ""
            continue
        if not stripped or stripped.startswith(("#", "!")):
            continue
        if stripped.endswith("\\"):
            pending = stripped[:-1]
            pending_start = line_no
            continue
        flush(stripped, line_no, line_no)
    if pending:
        flush(pending, pending_start, len(normalized.split("\n")))
    entries.sort(key=lambda item: (item.line_start, item.line_end, item.key))
    return tuple(entries), tuple(errors)


def parse_config_text(
    text: str, source_format: str
) -> tuple[tuple[ConfigEntry, ...], tuple[str, ...]]:
    normalized = source_format.lower().lstrip(".")
    if normalized in {"yml", "yaml"}:
        return parse_yaml_config(text)
    if normalized == "properties":
        return parse_properties_config(text)
    return (), (f"unsupported config format: {source_format}",)
