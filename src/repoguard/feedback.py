"""T5-5 反馈指令解析与规则统计渲染（仅记录，不自动修改规则）。

评论指令格式（只解析首行非空内容，必须以 ``/rg`` 开头）：

    /rg accept <finding_id|#finding_id|fingerprint> [note]
    /rg false-positive <finding_id|#finding_id|fingerprint> [note]
    /rg ignore <finding_id|#finding_id|fingerprint> [note]

- ``finding_id`` 为 SQLite ``findings.id`` 正整数；
- ``fingerprint`` 支持报告中的 ``sha256:<hex>``、``fp:<hex>`` 或 8-64 位十六进制前缀；
- 未知指令、缺少目标或非法目标会抛出 :class:`FeedbackCommandError`，由入口忽略且不写入；
- 非 ``/rg`` 开头的评论返回 ``None``（忽略，不记录）。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

FEEDBACK_COMMAND_PREFIX = "/rg"
MAX_FEEDBACK_NOTE_CHARS = 500
MAX_FEEDBACK_ACTOR_CHARS = 100

# 只有仓库 OWNER / MEMBER / COLLABORATOR 的评论指令才允许写入反馈。
AUTHORIZED_REVIEW_ASSOCIATIONS: frozenset[str] = frozenset(
    {"OWNER", "MEMBER", "COLLABORATOR"}
)

COMMAND_ACTION_MAP: dict[str, str] = {
    "accept": "accepted",
    "accepted": "accepted",
    "false-positive": "false_positive",
    "false_positive": "false_positive",
    "falsepositive": "false_positive",
    "fp": "false_positive",
    "ignore": "ignored",
    "ignored": "ignored",
}

_FINDING_ID_RE = re.compile(r"^#?([1-9][0-9]{0,18})$")
_FINGERPRINT_RE = re.compile(
    r"^(?:(?:sha256|fp|fingerprint):)?([0-9a-fA-F]{8,64})$"
)


class FeedbackCommandError(ValueError):
    """评论指令格式错误；``reason`` 为可安全记录的稳定原因码。"""

    def __init__(self, reason: str, message: str | None = None) -> None:
        super().__init__(message or reason)
        self.reason = str(reason)


@dataclass(frozen=True)
class FeedbackCommand:
    """解析后的反馈指令；``note`` 已去除控制字符并限制长度。"""

    action: str
    target_kind: str
    target_value: str | int
    note: str | None = None


def sanitize_feedback_text(value: str | None, *, limit: int) -> str | None:
    """清洗用户文本：移除控制字符、折叠空白并截断；不回显原始控制字符。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("value must be a string or None")
    cleaned = "".join(
        ch if (ord(ch) >= 32 or ch == "\t") and ord(ch) != 127 else " " for ch in value
    )
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return None
    return cleaned[:limit]


def parse_feedback_command(body: str) -> FeedbackCommand | None:
    """解析 PR 评论中的 ``/rg`` 反馈指令。

    返回 ``None`` 表示不是反馈指令（普通评论，忽略）；以 ``/rg`` 开头但格式
    不合法时抛出 :class:`FeedbackCommandError`，调用方应忽略且不写反馈。
    """
    if not isinstance(body, str):
        raise FeedbackCommandError("invalid_body")
    first_line: str | None = None
    for line in body.splitlines():
        stripped = line.strip()
        if stripped:
            first_line = stripped
            break
    if first_line is None:
        return None
    if not first_line.startswith(FEEDBACK_COMMAND_PREFIX):
        return None
    if (
        len(first_line) > len(FEEDBACK_COMMAND_PREFIX)
        and first_line[len(FEEDBACK_COMMAND_PREFIX)] not in (" ", "\t")
    ):
        return None

    tokens = first_line.split()
    if len(tokens) < 2:
        raise FeedbackCommandError("unknown_command")
    action_token = tokens[1].lower()
    action = COMMAND_ACTION_MAP.get(action_token)
    if action is None:
        raise FeedbackCommandError("unknown_command")
    if len(tokens) < 3:
        raise FeedbackCommandError("missing_target")

    raw_target = tokens[2].strip()
    id_match = _FINDING_ID_RE.fullmatch(raw_target)
    if id_match:
        finding_id = int(id_match.group(1))
        if finding_id > 2**63 - 1:
            raise FeedbackCommandError("invalid_target")
        return FeedbackCommand(
            action=action,
            target_kind="finding_id",
            target_value=finding_id,
            note=sanitize_feedback_text(" ".join(tokens[3:]), limit=MAX_FEEDBACK_NOTE_CHARS),
        )

    fp_match = _FINGERPRINT_RE.fullmatch(raw_target)
    if fp_match:
        return FeedbackCommand(
            action=action,
            target_kind="fingerprint",
            target_value=fp_match.group(1).lower(),
            note=sanitize_feedback_text(" ".join(tokens[3:]), limit=MAX_FEEDBACK_NOTE_CHARS),
        )
    raise FeedbackCommandError("invalid_target")


def _format_rate(value: Any) -> str:
    if value is None:
        return "N/A"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "N/A"
    if not math.isfinite(float(value)):
        return "N/A"
    return f"{float(value):.4f}"


def render_feedback_markdown(report: Mapping[str, Any]) -> str:
    """将 :meth:`ReviewRepository.feedback_report` 结果渲染为 Markdown。"""
    if not isinstance(report, Mapping):
        raise TypeError("report must be a mapping")
    rows = report.get("rules")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        rows = []
    lines = [
        "# RepoGuard 规则反馈统计",
        "",
        f"- 生成时间: `{report.get('generated_at', 'N/A')}`",
        f"- schema_version: `{report.get('schema_version', 'feedback-report-0.1')}`",
        f"- 反馈总数: {report.get('total_feedback', 0)}",
        f"- 未关联 finding 的反馈数: {report.get('unmapped_feedback', 0)}",
        "",
        "> 本报告仅汇总已记录的反馈，**不会自动禁用、降权或修改任何规则**；"
        "规则调整需人工复核。",
        "",
        "| rule_id | total | accepted | false_positive | ignored | accepted_rate | false_positive_rate | distinct_findings |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        rule_id = str(raw.get("rule_id", "")).replace("|", "\\|")
        lines.append(
            "| {rule_id} | {total} | {accepted} | {false_positive} | {ignored} | "
            "{accepted_rate} | {false_positive_rate} | {distinct_findings} |".format(
                rule_id=rule_id,
                total=raw.get("total", 0),
                accepted=raw.get("accepted", 0),
                false_positive=raw.get("false_positive", 0),
                ignored=raw.get("ignored", 0),
                accepted_rate=_format_rate(raw.get("accepted_rate")),
                false_positive_rate=_format_rate(raw.get("false_positive_rate")),
                distinct_findings=raw.get("distinct_findings", 0),
            )
        )
    lines.extend(["", f"- 说明: {report.get('note', '仅记录统计，不自动修改规则。')}", ""])
    return "\n".join(lines)


__all__ = [
    "AUTHORIZED_REVIEW_ASSOCIATIONS",
    "COMMAND_ACTION_MAP",
    "FEEDBACK_COMMAND_PREFIX",
    "MAX_FEEDBACK_ACTOR_CHARS",
    "MAX_FEEDBACK_NOTE_CHARS",
    "FeedbackCommand",
    "FeedbackCommandError",
    "parse_feedback_command",
    "render_feedback_markdown",
    "sanitize_feedback_text",
]
