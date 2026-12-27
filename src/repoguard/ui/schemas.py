"""本地工作台请求模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..models import RULE_CATALOG

MAX_REPO_CHARS = 256
MAX_REF_CHARS = 256
MAX_RULES = len(RULE_CATALOG)
MAX_FINDINGS_LIMIT = 100
MAX_PATH_CHARS = 4096


def _clean_text(value: str, field_name: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be blank")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} is too long")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} must not contain control characters")
    return cleaned


class UIGitReviewRequest(BaseModel):
    """`POST /ui/api/reviews/git` 请求体：本地工作台专用 git 范围审查。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    repo_path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)
    base: str = Field(default="main", min_length=1, max_length=MAX_REF_CHARS)
    head: str = Field(default="HEAD", min_length=1, max_length=MAX_REF_CHARS)
    repo: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    rules: list[str] | None = None
    max_findings: int = Field(default=10, ge=1, le=MAX_FINDINGS_LIMIT)
    use_llm: bool = False

    @field_validator("repo_path")
    @classmethod
    def _validate_repo_path(cls, value: str) -> str:
        return _clean_text(value, "repo_path", max_length=MAX_PATH_CHARS)

    @field_validator("base", "head")
    @classmethod
    def _validate_ref(cls, value: str, info: Any) -> str:
        return _clean_text(value, info.field_name, max_length=MAX_REF_CHARS)

    @field_validator("repo")
    @classmethod
    def _validate_repo(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value, "repo", max_length=MAX_REPO_CHARS)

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
        return list(dict.fromkeys(value))


__all__ = ["UIGitReviewRequest"]
