"""本地工作台请求模型。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


MAX_DOCUMENT_CHARS = 2 * 1024 * 1024
MAX_COMMENT_CHARS = 1000
_SCAN_SOURCES = frozenset(
    {"local_folder", "local_file", "local", "ide_vscode", "ide_intellij", "github_repo"}
)
_SCAN_MODES = frozenset({"rules_fast", "agent_review", "deep_scan"})
_IDE_SCAN_MODES = frozenset({"rules_fast", "agent_review"})
_AGENT_BACKENDS = frozenset({"offline", "live"})
_FEEDBACK_ACTIONS = frozenset({"accepted", "false_positive", "ignored"})
_REPO_AUTH_MODES = {
    "public": "public",
    "app": "app",
    "github_app": "app",
    "github-app": "app",
    "pat": "pat",
}


def _normalize_auth_mode_value(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("auth_mode must be public, app or pat")
    normalized = _REPO_AUTH_MODES.get(value.strip().lower())
    if normalized is None:
        raise ValueError("auth_mode must be public, app or pat")
    return normalized



def _clean_optional(
    value: str | None,
    field_name: str,
    *,
    max_length: int,
    allow_empty: bool = False,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return None
        raise ValueError(f"{field_name} must not be blank")
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} is too long")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} must not contain control characters")
    return cleaned


class UIScanCreateRequest(BaseModel):
    """`POST /ui/api/scans` 严格请求体：本地/IDE/GitHub 统一扫描创建。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    source: str = Field(min_length=1, max_length=32)
    path: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    local_path: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    repo: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    github_repo: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    repo_url: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    ref: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    github_ref: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    branch: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    directory: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    github_path: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    project_root: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    file_path: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    text: str | None = None
    document_version: int | str | None = None
    is_dirty: bool = False
    selection: list[int] | None = None
    line_start: int | None = None
    line_end: int | None = None
    repo_label: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    rules: list[str] | None = None
    mode: str = "rules_fast"
    max_findings: int = Field(default=20, ge=1, le=MAX_FINDINGS_LIMIT)
    agent_backend: str = "offline"
    max_cost_cny: float | None = None
    max_llm_calls: int | None = None
    timeout_s: float | None = None
    auth_mode: str = "public"
    github_auth_mode: str | None = None
    skill: str | None = Field(default=None, max_length=64)
    confirm_deep_scan: bool = False

    @field_validator("skill")
    @classmethod
    def _validate_skill(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _clean_text(value, "skill", max_length=64)
        if not all(ch.islower() or ch.isdigit() or ch == "-" for ch in cleaned):
            raise ValueError("skill must match ^[a-z0-9][a-z0-9-]{0,63}$")
        return cleaned

    @field_validator("auth_mode", "github_auth_mode")
    @classmethod
    def _validate_auth_mode(cls, value: str | None, info: Any) -> str | None:
        if value is None:
            return None
        return _normalize_auth_mode_value(value)

    @field_validator("source")
    @classmethod
    def _validate_source(cls, value: str) -> str:
        cleaned = _clean_text(value, "source", max_length=32)
        if cleaned not in _SCAN_SOURCES:
            raise ValueError("unsupported scan source")
        return cleaned

    @field_validator("mode")
    @classmethod
    def _validate_scan_mode(cls, value: str) -> str:
        if not isinstance(value, str) or value not in _SCAN_MODES:
            raise ValueError("mode must be rules_fast, agent_review or deep_scan")
        return value

    @field_validator("agent_backend")
    @classmethod
    def _validate_agent_backend(cls, value: str) -> str:
        if not isinstance(value, str) or value not in _AGENT_BACKENDS:
            raise ValueError("agent_backend must be offline or live")
        return value

    @field_validator("path", "local_path")
    @classmethod
    def _validate_path(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_PATH_CHARS)

    @field_validator("repo", "github_repo", "repo_url", "repo_label")
    @classmethod
    def _validate_repo(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_REPO_CHARS)

    @field_validator("ref", "github_ref", "branch")
    @classmethod
    def _validate_ref(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_REF_CHARS)

    @field_validator("directory", "github_path")
    @classmethod
    def _validate_directory(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(
            value, info.field_name, max_length=MAX_PATH_CHARS, allow_empty=True
        )

    @field_validator("project_root", "file_path")
    @classmethod
    def _validate_project_fields(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_PATH_CHARS)

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("text must be a string")
        if len(value) > MAX_DOCUMENT_CHARS:
            raise ValueError("text is too long")
        return value

    @field_validator("document_version")
    @classmethod
    def _validate_document_version(cls, value: int | str | None) -> int | str | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("document_version must be an integer or string")
        if isinstance(value, int):
            if value < 0:
                raise ValueError("document_version must be non-negative")
            return value
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned or len(cleaned) > 128:
                raise ValueError("document_version is invalid")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
                raise ValueError("document_version contains control characters")
            return cleaned
        raise ValueError("document_version must be an integer or string")

    @field_validator("max_cost_cny", "timeout_s", mode="before")
    @classmethod
    def _allow_int_for_float(cls, value: Any) -> Any:
        if isinstance(value, int) and not isinstance(value, bool):
            return float(value)
        return value

    @field_validator("selection")
    @classmethod
    def _validate_selection(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if len(value) != 2 or any(isinstance(item, bool) or not isinstance(item, int) for item in value):
            raise ValueError("selection must be [start_line, end_line]")
        if value[0] < 1 or value[1] < value[0]:
            raise ValueError("selection line range is invalid")
        return value

    @field_validator("rules")
    @classmethod
    def _validate_scan_rules(cls, value: list[str] | None) -> list[str] | None:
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

    @model_validator(mode="after")
    def _validate_conditional(self) -> "UIScanCreateRequest":
        if self.path is not None and self.local_path is not None and self.path != self.local_path:
            raise ValueError("path and local_path conflict")
        repo_values = [item for item in (self.repo, self.github_repo, self.repo_url) if item is not None]
        if len(set(repo_values)) > 1:
            raise ValueError("repo aliases conflict")
        ref_values = [item for item in (self.ref, self.github_ref, self.branch) if item is not None]
        if len(set(ref_values)) > 1:
            raise ValueError("ref aliases conflict")
        dir_values = [item for item in (self.directory, self.github_path) if item is not None]
        if len(set(dir_values)) > 1:
            raise ValueError("directory aliases conflict")
        if self.selection is not None and (self.line_start is not None or self.line_end is not None):
            raise ValueError("selection conflicts with line_start/line_end")
        if (self.line_start is None) != (self.line_end is None):
            raise ValueError("line_start and line_end must be provided together")
        if self.line_start is not None and self.line_end is not None:
            if self.line_start < 1 or self.line_end < self.line_start:
                raise ValueError("line range is invalid")
        auth_values = [
            getattr(self, name)
            for name in ("auth_mode", "github_auth_mode")
            if name in self.model_fields_set and getattr(self, name) is not None
        ]
        if len(set(auth_values)) > 1:
            raise ValueError("auth_mode aliases conflict")
        if self.source != "github_repo" and self.resolved_auth_mode() != "public":
            raise ValueError("auth_mode is only supported for github_repo scans")
        if self.source.startswith("ide_"):
            if self.project_root is None or self.file_path is None:
                raise ValueError("IDE scan requires project_root and file_path")
            if self.text is None:
                raise ValueError("IDE scan requires text")
            if self.path is not None or self.local_path is not None:
                raise ValueError("IDE scan does not accept local path")
        elif self.source == "github_repo":
            if not repo_values:
                raise ValueError("GitHub scan requires repo")
            if self.text is not None:
                raise ValueError("GitHub scan does not accept document text")
            if self.project_root is not None or self.file_path is not None:
                raise ValueError("GitHub scan does not accept project_root/file_path")
            if self.repo_label is not None:
                raise ValueError("GitHub scan does not accept repo_label")
        else:
            if self.path is None and self.local_path is None:
                raise ValueError("local scan requires path")
            if self.text is not None or self.project_root is not None or self.file_path is not None:
                raise ValueError("local scan does not accept IDE/GitHub fields")
            if self.selection is not None or self.line_start is not None:
                # 文件夹扫描不支持选区；单文件时由 manager 再次校验。
                pass
        return self

    def resolved_local_path(self) -> str:
        return str(self.path or self.local_path or "")

    def resolved_repo(self) -> str:
        return str(self.repo or self.github_repo or self.repo_url or "")

    def resolved_ref(self) -> str | None:
        return self.ref or self.github_ref or self.branch

    def resolved_auth_mode(self) -> str:
        return self.github_auth_mode or self.auth_mode or "public"

    def resolved_directory(self) -> str | None:
        if self.directory is not None:
            return self.directory
        if self.github_path is not None:
            return self.github_path
        if self.source == "github_repo" and self.path is not None:
            return self.path
        return None

    def resolved_selection(self) -> tuple[int, int] | None:
        if self.selection is not None:
            return (self.selection[0], self.selection[1])
        if self.line_start is not None and self.line_end is not None:
            return (self.line_start, self.line_end)
        return None


class UIScanOptions(BaseModel):
    """`POST /ui/api/ide/scan` 可选扫描选项（由扩展在显式触发扫描时附带）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    rules: list[str] | None = None
    mode: str = "rules_fast"
    max_findings: int = Field(default=20, ge=1, le=MAX_FINDINGS_LIMIT)
    agent_backend: str = "offline"
    max_cost_cny: float | None = None
    max_llm_calls: int | None = None
    timeout_s: float | None = None

    @field_validator("mode")
    @classmethod
    def _validate_mode(cls, value: str) -> str:
        if not isinstance(value, str) or value not in _IDE_SCAN_MODES:
            raise ValueError("mode must be rules_fast or agent_review")
        return value

    @field_validator("agent_backend")
    @classmethod
    def _validate_backend(cls, value: str) -> str:
        if not isinstance(value, str) or value not in _AGENT_BACKENDS:
            raise ValueError("agent_backend must be offline or live")
        return value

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

    @field_validator("max_cost_cny", "timeout_s", mode="before")
    @classmethod
    def _allow_int_for_float(cls, value: Any) -> Any:
        if isinstance(value, int) and not isinstance(value, bool):
            return float(value)
        return value

    @field_validator("max_llm_calls")
    @classmethod
    def _validate_max_llm_calls(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("max_llm_calls must be non-negative")
        return value


class UIIDEJumpRequest(BaseModel):
    """`POST /ui/api/ide/jump`：请求 IDE 打开文件并定位到 1 基行号范围。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    file_path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)
    line_start: int = Field(ge=1)
    line_end: int | None = Field(default=None, ge=1)
    scan_id: str | None = Field(default=None, max_length=128)

    @field_validator("file_path")
    @classmethod
    def _validate_jump_path(cls, value: str) -> str:
        return _clean_text(value, "file_path", max_length=MAX_PATH_CHARS)

    @model_validator(mode="after")
    def _validate_range(self) -> "UIIDEJumpRequest":
        if self.line_end is not None and self.line_end < self.line_start:
            raise ValueError("line_end must not be less than line_start")
        return self


class UIScanFeedbackRequest(BaseModel):
    """`POST /ui/api/scans/{id}/feedback`：记录 finding 反馈，不自动修改规则。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    action: str = Field(min_length=1, max_length=32)
    finding_id: int | None = None
    finding_index: int | None = None
    fingerprint: str | None = Field(default=None, max_length=128)
    actor: str | None = Field(default=None, max_length=128)
    comment: str | None = Field(default=None, max_length=MAX_COMMENT_CHARS)

    @field_validator("action")
    @classmethod
    def _validate_action(cls, value: str) -> str:
        if value not in _FEEDBACK_ACTIONS:
            raise ValueError("action must be accepted, false_positive or ignored")
        return value

    @field_validator("fingerprint", "actor")
    @classmethod
    def _validate_optional_text(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=128)

    @field_validator("comment")
    @classmethod
    def _validate_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("comment must be a string")
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > MAX_COMMENT_CHARS:
            raise ValueError("comment is too long")
        if any(ord(ch) < 32 and ch not in ("\n", "\t") or ord(ch) == 127 for ch in cleaned):
            raise ValueError("comment contains control characters")
        return cleaned

    @model_validator(mode="after")
    def _validate_identifier(self) -> "UIScanFeedbackRequest":
        provided = sum(
            1 for item in (self.finding_id, self.finding_index, self.fingerprint) if item is not None
        )
        if provided != 1:
            raise ValueError("finding_id、finding_index、fingerprint 必须且只能提供一个")
        if self.finding_id is not None and self.finding_id < 1:
            raise ValueError("finding_id must be positive")
        if self.finding_index is not None and self.finding_index < 0:
            raise ValueError("finding_index must be non-negative")
        return self


class UIGitHubInspectRequest(BaseModel):
    """`POST /ui/api/github/repo/inspect`：公开仓库信息/文件树预览。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    repo: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    github_repo: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    repo_url: str | None = Field(default=None, max_length=MAX_REPO_CHARS)
    ref: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    github_ref: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    branch: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    directory: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    github_path: str | None = Field(default=None, max_length=MAX_PATH_CHARS)
    auth_mode: str = "public"
    github_auth_mode: str | None = None

    @field_validator("auth_mode", "github_auth_mode")
    @classmethod
    def _validate_auth_mode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_auth_mode_value(value)

    @field_validator("repo", "github_repo", "repo_url")
    @classmethod
    def _validate_repo(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_REPO_CHARS)

    @field_validator("ref", "github_ref", "branch")
    @classmethod
    def _validate_ref(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_REF_CHARS)

    @field_validator("directory", "github_path")
    @classmethod
    def _validate_dir(cls, value: str | None, info: Any) -> str | None:
        return _clean_optional(value, info.field_name, max_length=MAX_PATH_CHARS, allow_empty=True)

    @model_validator(mode="after")
    def _validate_aliases(self) -> "UIGitHubInspectRequest":
        repos = [item for item in (self.repo, self.github_repo, self.repo_url) if item]
        if not repos:
            raise ValueError("repo is required")
        if len(set(repos)) > 1:
            raise ValueError("repo aliases conflict")
        refs = [item for item in (self.ref, self.github_ref, self.branch) if item]
        if len(set(refs)) > 1:
            raise ValueError("ref aliases conflict")
        dirs = [item for item in (self.directory, self.github_path) if item is not None]
        if len(set(dirs)) > 1:
            raise ValueError("directory aliases conflict")
        auths = [
            getattr(self, name)
            for name in ("auth_mode", "github_auth_mode")
            if name in self.model_fields_set and getattr(self, name) is not None
        ]
        if len(set(auths)) > 1:
            raise ValueError("auth_mode aliases conflict")
        return self

    def resolved_repo(self) -> str:
        return str(self.repo or self.github_repo or self.repo_url or "")

    def resolved_ref(self) -> str | None:
        return self.ref or self.github_ref or self.branch

    def resolved_directory(self) -> str | None:
        return self.directory if self.directory is not None else self.github_path

    def resolved_auth_mode(self) -> str:
        return self.github_auth_mode or self.auth_mode or "public"


__all__ = [
    "UIGitReviewRequest",
    "UIIDEJumpRequest",
    "UIGitHubInspectRequest",
    "UIScanCreateRequest",
    "UIScanFeedbackRequest",
    "UIScanOptions",
]
