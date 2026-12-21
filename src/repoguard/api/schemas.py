"""T4-2 API 请求模型：只接受 diff 文本与元数据，不接受服务器文件路径。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..feedback import MAX_FEEDBACK_ACTOR_CHARS, MAX_FEEDBACK_NOTE_CHARS, sanitize_feedback_text
from ..models import RULE_CATALOG

MAX_REPO_CHARS = 256
MAX_SHA_CHARS = 256
MAX_RULES = len(RULE_CATALOG)
MAX_FINDINGS_LIMIT = 100
MAX_FINDING_ID = 2**63 - 1


def _clean_metadata(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} must not contain control characters")
    return cleaned


class ReviewRequest(BaseModel):
    """``POST /review`` 请求体。

    刻意不提供 ``path``/``repo_dir``/``diff_file`` 等字段：API 只处理客户端
    提交的 diff 文本，不能借此读取任意服务器文件；``extra="forbid"`` 会拒绝
    任何多余字段。
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    repo: str = Field(min_length=1, max_length=MAX_REPO_CHARS)
    base_sha: str = Field(min_length=1, max_length=MAX_SHA_CHARS)
    head_sha: str = Field(min_length=1, max_length=MAX_SHA_CHARS)
    diff: str
    rules: list[str] | None = None
    max_findings: int = Field(default=10, ge=1, le=MAX_FINDINGS_LIMIT)
    use_llm: bool = False

    @field_validator("repo", "base_sha", "head_sha")
    @classmethod
    def _validate_metadata(cls, value: str, info: Any) -> str:
        return _clean_metadata(value, info.field_name)

    @field_validator("rules")
    @classmethod
    def _validate_rules(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("rules must not be empty when provided")
        if len(value) > MAX_RULES:
            raise ValueError(f"rules may contain at most {MAX_RULES} entries")
        unknown = sorted({rule_id for rule_id in value if rule_id not in RULE_CATALOG})
        if unknown:
            raise ValueError(f"unknown rule_id(s): {', '.join(unknown)}")
        # 保留请求顺序并去重；只影响候选过滤，不改变规则本身。
        return list(dict.fromkeys(value))


class FeedbackRequest(BaseModel):
    """``POST /feedback`` 请求体（必须带 ``X-API-Key``）。

    只接受带鉴权的反馈记录请求；``repo`` + ``pr_number`` + ``finding_id`` 会与
    当前最新 run 做归属校验，仅写入 ``feedback`` 表，不自动修改任何规则。
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["accepted", "false_positive", "ignored"]
    finding_id: int = Field(ge=1, le=MAX_FINDING_ID)
    repo: str = Field(min_length=1, max_length=MAX_REPO_CHARS)
    pr_number: int = Field(ge=1, le=MAX_FINDING_ID)
    actor: str = Field(min_length=1, max_length=MAX_FEEDBACK_ACTOR_CHARS)
    comment: str | None = Field(default=None, max_length=MAX_FEEDBACK_NOTE_CHARS * 4)

    @field_validator("repo", "actor")
    @classmethod
    def _validate_feedback_metadata(cls, value: str, info: Any) -> str:
        return _clean_metadata(value, info.field_name)

    @field_validator("comment")
    @classmethod
    def _validate_feedback_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = sanitize_feedback_text(value, limit=MAX_FEEDBACK_NOTE_CHARS)
        return cleaned


__all__ = ["FeedbackRequest", "ReviewRequest"]
