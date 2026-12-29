"""T4-2/T5-1 API 配置：监听上下文、API Key、请求限制与 GitHub App/Webhook 配置。

非 localhost 绑定时必须配置 ``REPOGUARD_API_KEY``（``repoguard serve --host``
会在启动前显式校验）；配置了 API Key 时即使是 localhost 也要求
``X-API-Key``。``GET /health`` 不返回任何密钥值。

GitHub 相关配置（V1）：
- App 认证：``REPOGUARD_GITHUB_APP_ID`` + ``REPOGUARD_GITHUB_PRIVATE_KEY_PATH``；
- Webhook：``REPOGUARD_GITHUB_WEBHOOK_SECRET`` 与
  ``REPOGUARD_GITHUB_ALLOWED_REPOS``（逗号分隔 ``owner/repo``，空 allowlist
  默认拒绝所有仓库）；请求体上限默认 5 MiB。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlparse

from ..ingest.guards import DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_FILES
from ..storage.db import DEFAULT_DB_PATH
from ..tls import CA_BUNDLE_ENV
from ..webhook.github import (
    DEFAULT_GITHUB_API_BASE_URL,
    GitHubAppConfig,
    RepositoryAllowlist,
    normalize_repo_full_name,
    parse_repo_allowlist,
)

API_KEY_ENV = "REPOGUARD_API_KEY"
API_HOST_ENV = "REPOGUARD_API_HOST"
MAX_DIFF_BYTES_ENV = "REPOGUARD_MAX_DIFF_BYTES"
MAX_FILES_ENV = "REPOGUARD_MAX_FILES"
REVIEW_TIMEOUT_ENV = "REPOGUARD_REVIEW_TIMEOUT_S"
MAX_STORED_REVIEWS_ENV = "REPOGUARD_MAX_STORED_REVIEWS"
DB_PATH_ENV = "REPOGUARD_DB_PATH"

GITHUB_APP_ID_ENV = "REPOGUARD_GITHUB_APP_ID"
GITHUB_PRIVATE_KEY_PATH_ENV = "REPOGUARD_GITHUB_PRIVATE_KEY_PATH"
GITHUB_WEBHOOK_SECRET_ENV = "REPOGUARD_GITHUB_WEBHOOK_SECRET"
GITHUB_ALLOWED_REPOS_ENV = "REPOGUARD_GITHUB_ALLOWED_REPOS"
GITHUB_WEBHOOK_MAX_BYTES_ENV = "REPOGUARD_GITHUB_WEBHOOK_MAX_BYTES"
GITHUB_API_BASE_URL_ENV = "REPOGUARD_GITHUB_API_BASE_URL"
GITHUB_HTTP_TIMEOUT_ENV = "REPOGUARD_GITHUB_HTTP_TIMEOUT_S"
GITHUB_SKIP_DRAFT_ENV = "REPOGUARD_GITHUB_SKIP_DRAFT"
GITHUB_PIPELINE_CONFIG_HASH_ENV = "REPOGUARD_GITHUB_PIPELINE_CONFIG_HASH"
GITHUB_WORKER_POLL_INTERVAL_ENV = "REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S"
GITHUB_JOB_LEASE_ENV = "REPOGUARD_GITHUB_JOB_LEASE_S"
GITHUB_JOB_MAX_ATTEMPTS_ENV = "REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS"
GITHUB_JOB_RETRY_BASE_ENV = "REPOGUARD_GITHUB_JOB_RETRY_BASE_S"
GITHUB_INSTALLATION_ID_ENV = "REPOGUARD_GITHUB_INSTALLATION_ID"
GITHUB_PAT_ENV = "REPOGUARD_GITHUB_PAT"
GITHUB_PAT_FILE_ENV = "REPOGUARD_GITHUB_PAT_FILE"

LLM_PROVIDER_ENV = "REPOGUARD_LLM_PROVIDER"
LLM_MODEL_ENV = "REPOGUARD_LLM_MODEL"
LLM_API_KEY_ENV = "REPOGUARD_LLM_API_KEY"
LLM_BASE_URL_ENV = "REPOGUARD_LLM_BASE_URL"
LLM_TIMEOUT_ENV = "REPOGUARD_LLM_TIMEOUT"
LLM_TEMPERATURE_ENV = "REPOGUARD_LLM_TEMPERATURE"
LLM_INPUT_PRICE_ENV = "REPOGUARD_LLM_INPUT_CNY_PER_1K"
LLM_OUTPUT_PRICE_ENV = "REPOGUARD_LLM_OUTPUT_CNY_PER_1K"
UI_PORT_ENV = "REPOGUARD_UI_PORT"
LIVE_BUDGET_DEFAULT_ENV = "REPOGUARD_LIVE_BUDGET_DEFAULT_CNY"
ENABLE_DEEP_SCAN_ENV = "REPOGUARD_ENABLE_DEEP_SCAN"

DEFAULT_GITHUB_WEBHOOK_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_GITHUB_PIPELINE_CONFIG_HASH = "mvp-v1"
DEFAULT_GITHUB_WORKER_POLL_INTERVAL_S = 5.0
DEFAULT_GITHUB_JOB_LEASE_S = 300.0
DEFAULT_GITHUB_JOB_MAX_ATTEMPTS = 3
DEFAULT_GITHUB_JOB_RETRY_BASE_S = 5.0
DEFAULT_LLM_TIMEOUT_S = 30.0
DEFAULT_LLM_TEMPERATURE = 0.0
DEFAULT_UI_PORT = 8000
DEFAULT_LIVE_BUDGET_CNY = 1.0
OPENAI_COMPATIBLE_PROVIDERS = frozenset({"openai-compatible", "openai_compatible", "openai"})
HELLOAGENTS_PROVIDERS = frozenset({"helloagents", "hello-agents"})

_LOOPBACK_NAMES = frozenset({"localhost", "::1", "0:0:0:0:0:0:0:1"})


class ApiSettingsError(ValueError):
    """API 配置非法或非 localhost 绑定缺少必需 API Key。"""


def is_loopback_host(host: str) -> bool:
    if not isinstance(host, str):
        return False
    normalized = host.strip().lower()
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    if normalized in _LOOPBACK_NAMES:
        return True
    if normalized.startswith("127."):
        return True
    return False


def _env_positive_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ApiSettingsError(f"环境变量 {key} 必须为正整数") from exc
    if value < 1:
        raise ApiSettingsError(f"环境变量 {key} 必须为正整数")
    return value


def _env_positive_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except ValueError as exc:
        raise ApiSettingsError(f"环境变量 {key} 必须为正数") from exc
    if not math.isfinite(value) or value <= 0:
        raise ApiSettingsError(f"环境变量 {key} 必须为有限正数")
    return value


def _env_nonnegative_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except ValueError as exc:
        raise ApiSettingsError(f"环境变量 {key} 必须为非负数") from exc
    if not math.isfinite(value) or value < 0:
        raise ApiSettingsError(f"环境变量 {key} 必须为有限非负数")
    return value


def _env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ApiSettingsError(f"环境变量 {key} 必须为布尔值（true/false）")


def _optional_env_str(env: Mapping[str, str], key: str) -> str | None:
    raw = env.get(key)
    if raw is None:
        return None
    cleaned = str(raw).strip()
    return cleaned or None


@dataclass(frozen=True)
class ApiSettings:
    host: str = "127.0.0.1"
    api_key: str | None = field(default=None, repr=False)
    max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES
    max_files: int = DEFAULT_MAX_FILES
    review_timeout_s: float = 60.0
    max_stored_reviews: int = 1000
    db_path: str = DEFAULT_DB_PATH
    llm_provider: str | None = None
    llm_model_name: str | None = None
    live_llm_configured: bool = False
    github_app_id: str | None = None
    github_private_key_path: str | None = None
    github_api_base_url: str = DEFAULT_GITHUB_API_BASE_URL
    github_http_timeout_s: float = 10.0
    ca_bundle_path: str | None = None
    github_webhook_secret: str | None = field(default=None, repr=False)
    github_allowed_repos: tuple[str, ...] = ()
    github_webhook_max_bytes: int = DEFAULT_GITHUB_WEBHOOK_MAX_BYTES
    github_skip_draft: bool = True
    github_pipeline_config_hash: str = DEFAULT_GITHUB_PIPELINE_CONFIG_HASH
    github_worker_poll_interval_s: float = DEFAULT_GITHUB_WORKER_POLL_INTERVAL_S
    github_job_lease_s: float = DEFAULT_GITHUB_JOB_LEASE_S
    github_job_max_attempts: int = DEFAULT_GITHUB_JOB_MAX_ATTEMPTS
    github_job_retry_base_s: float = DEFAULT_GITHUB_JOB_RETRY_BASE_S
    github_installation_id: str | None = None
    github_pat: str | None = field(default=None, repr=False)
    github_pat_file: str | None = None
    llm_api_key: str | None = field(default=None, repr=False)
    llm_base_url: str | None = None
    llm_timeout_s: float = DEFAULT_LLM_TIMEOUT_S
    llm_temperature: float = DEFAULT_LLM_TEMPERATURE
    llm_input_cny_per_1k: float = 0.0
    llm_output_cny_per_1k: float = 0.0
    llm_missing_fields: tuple[str, ...] = ()
    ui_port: int = DEFAULT_UI_PORT
    live_budget_default_cny: float = DEFAULT_LIVE_BUDGET_CNY
    enable_deep_scan: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.host, str) or not self.host.strip():
            raise ValueError("host must be a non-empty string")
        if self.api_key is not None:
            if not isinstance(self.api_key, str) or not self.api_key.strip():
                raise ValueError("api_key must be a non-empty string or None")
        if not isinstance(self.db_path, str) or not self.db_path.strip():
            raise ValueError("db_path must be a non-empty string")
        if "\x00" in self.db_path:
            raise ValueError("db_path must not contain NUL")
        for name in (
            "max_diff_bytes",
            "max_files",
            "max_stored_reviews",
            "github_webhook_max_bytes",
            "github_job_max_attempts",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        for name in (
            "review_timeout_s",
            "github_http_timeout_s",
            "github_worker_poll_interval_s",
            "github_job_lease_s",
            "github_job_retry_base_s",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) <= 0
            ):
                raise ValueError(f"{name} must be a finite positive number")
        if self.github_app_id is not None:
            if not isinstance(self.github_app_id, str) or not self.github_app_id.strip().isdigit():
                raise ValueError("github_app_id must be a positive integer string or None")
            if int(self.github_app_id.strip()) < 1:
                raise ValueError("github_app_id must be a positive integer string or None")
            object.__setattr__(self, "github_app_id", self.github_app_id.strip())
        if self.github_private_key_path is not None:
            if (
                not isinstance(self.github_private_key_path, str)
                or not self.github_private_key_path.strip()
                or "\x00" in self.github_private_key_path
                or any(
                    ord(ch) < 32 or ord(ch) == 127
                    for ch in self.github_private_key_path
                )
            ):
                raise ValueError("github_private_key_path must be a non-empty path or None")
            object.__setattr__(
                self, "github_private_key_path", self.github_private_key_path.strip()
            )
        if not isinstance(self.github_api_base_url, str) or not self.github_api_base_url.strip():
            raise ValueError("github_api_base_url must be a non-empty URL")
        parsed_url = urlparse(self.github_api_base_url.strip())
        if (
            parsed_url.scheme not in ("https", "http")
            or not parsed_url.netloc
            or parsed_url.username is not None
            or parsed_url.password is not None
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError("github_api_base_url must be a valid HTTP(S) base URL")
        if parsed_url.scheme == "http" and parsed_url.hostname not in (
            "127.0.0.1",
            "localhost",
            "::1",
        ):
            raise ValueError("github_api_base_url must use https outside localhost")
        object.__setattr__(
            self, "github_api_base_url", self.github_api_base_url.strip().rstrip("/")
        )
        if self.github_webhook_secret is not None:
            if (
                not isinstance(self.github_webhook_secret, str)
                or not self.github_webhook_secret.strip()
                or any(
                    ord(ch) < 32 or ord(ch) == 127
                    for ch in self.github_webhook_secret
                )
            ):
                raise ValueError("github_webhook_secret must be a non-empty printable string or None")
        if isinstance(self.github_allowed_repos, str) or not isinstance(
            self.github_allowed_repos, (tuple, list, set, frozenset)
        ):
            raise ValueError("github_allowed_repos must be an iterable of owner/repo strings")
        normalized_repos: list[str] = []
        for item in self.github_allowed_repos:
            if not isinstance(item, str):
                raise ValueError("github_allowed_repos items must be owner/repo strings")
            try:
                normalized = normalize_repo_full_name(item)
            except ValueError as exc:
                raise ValueError(f"github_allowed_repos 项非法: {exc}") from exc
            if normalized not in normalized_repos:
                normalized_repos.append(normalized)
        object.__setattr__(self, "github_allowed_repos", tuple(normalized_repos))
        if not isinstance(self.github_skip_draft, bool):
            raise ValueError("github_skip_draft must be a boolean")
        if (
            not isinstance(self.github_pipeline_config_hash, str)
            or not self.github_pipeline_config_hash.strip()
            or any(
                ord(ch) < 32 or ord(ch) == 127
                for ch in self.github_pipeline_config_hash
            )
        ):
            raise ValueError("github_pipeline_config_hash must be a non-empty string")
        object.__setattr__(
            self, "github_pipeline_config_hash", self.github_pipeline_config_hash.strip()
        )
        if self.github_installation_id is not None:
            if (
                not isinstance(self.github_installation_id, str)
                or not self.github_installation_id.strip().isdigit()
                or int(self.github_installation_id.strip()) < 1
            ):
                raise ValueError("github_installation_id must be a positive integer string or None")
            object.__setattr__(
                self, "github_installation_id", self.github_installation_id.strip()
            )
        for name in ("github_pat", "llm_api_key"):
            value = getattr(self, name)
            if value is not None:
                if (
                    not isinstance(value, str)
                    or not value.strip()
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
                ):
                    raise ValueError(f"{name} must be a non-empty printable string or None")
        for name in ("github_pat_file", "llm_base_url"):
            value = getattr(self, name)
            if value is not None:
                if (
                    not isinstance(value, str)
                    or not value.strip()
                    or "\x00" in value
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
                ):
                    raise ValueError(f"{name} must be a non-empty string or None")
                object.__setattr__(self, name, value.strip())
        if self.llm_base_url is not None:
            parsed_llm = urlparse(self.llm_base_url)
            if (
                parsed_llm.scheme not in ("http", "https")
                or not parsed_llm.netloc
                or parsed_llm.username is not None
                or parsed_llm.password is not None
                or parsed_llm.query
                or parsed_llm.fragment
            ):
                raise ValueError("llm_base_url must be a valid HTTP(S) base URL")
            if parsed_llm.scheme == "http" and parsed_llm.hostname not in (
                "127.0.0.1",
                "localhost",
                "::1",
            ):
                raise ValueError("llm_base_url must use https outside localhost")
            object.__setattr__(
                self, "llm_base_url", self.llm_base_url.rstrip("/")
            )
        for name in (
            "llm_temperature",
            "llm_input_cny_per_1k",
            "llm_output_cny_per_1k",
            "live_budget_default_cny",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0
            ):
                raise ValueError(f"{name} must be a finite non-negative number")
        if float(self.llm_temperature) > 2.0:
            raise ValueError("llm_temperature must be between 0 and 2")
        if not isinstance(self.enable_deep_scan, bool):
            raise ValueError("enable_deep_scan must be a boolean")
        if (
            isinstance(self.ui_port, bool)
            or not isinstance(self.ui_port, int)
            or not 1 <= self.ui_port <= 65535
        ):
            raise ValueError("ui_port must be an integer between 1 and 65535")
        if isinstance(self.llm_missing_fields, str) or not isinstance(
            self.llm_missing_fields, (tuple, list, set, frozenset)
        ):
            raise ValueError("llm_missing_fields must be an iterable of strings")
        object.__setattr__(
            self,
            "llm_missing_fields",
            tuple(str(item) for item in self.llm_missing_fields if isinstance(item, str) and item),
        )

    @property
    def requires_auth(self) -> bool:
        return bool(self.api_key) or not is_loopback_host(self.host)

    @property
    def github_app_configured(self) -> bool:
        return bool(self.github_app_id and self.github_private_key_path)

    @property
    def webhook_configured(self) -> bool:
        return bool(self.github_webhook_secret)

    def github_app_config(self) -> GitHubAppConfig | None:
        """在 App ID 与私钥路径都提供时构造认证配置；不会读取私钥文件。"""
        if not self.github_app_configured:
            return None
        return GitHubAppConfig(
            app_id=self.github_app_id or "",
            private_key_path=self.github_private_key_path or "",
            api_base_url=self.github_api_base_url,
            http_timeout_s=self.github_http_timeout_s,
        )

    def github_repository_allowlist(self) -> RepositoryAllowlist:
        return RepositoryAllowlist(self.github_allowed_repos)

    @property
    def github_pat_configured(self) -> bool:
        """仅表示已配置 PAT 来源（环境变量或本地文件），不读取/暴露凭据。"""
        return bool(self.github_pat or self.github_pat_file)

    def llm_missing_config(self) -> list[str]:
        """返回 LLM 运行所缺的配置项（环境变量名），不包含任何密钥值。"""
        missing: list[str] = []
        provider = (self.llm_provider or "").strip().lower()
        model = (self.llm_model_name or "").strip()
        if not provider:
            missing.append(LLM_PROVIDER_ENV)
        if not model:
            missing.append(LLM_MODEL_ENV)
        if provider in OPENAI_COMPATIBLE_PROVIDERS:
            if not self.llm_api_key:
                missing.append(LLM_API_KEY_ENV)
            if not self.llm_base_url:
                missing.append(LLM_BASE_URL_ENV)
        elif provider in HELLOAGENTS_PROVIDERS:
            # HelloAgents 可通过本地模型/环境配置运行，不强制要求 API Key。
            pass
        elif provider:
            missing.append(LLM_PROVIDER_ENV)
        return missing

    def llm_ready(self) -> bool:
        return not self.llm_missing_config()

    def llm_missing(self) -> list[str]:
        if self.llm_missing_fields:
            return list(self.llm_missing_fields)
        return self.llm_missing_config()

    def ensure_serve_safe(self) -> None:
        """非 localhost 绑定前必须显式提供 API Key，避免裸奔。"""
        if not is_loopback_host(self.host) and not self.api_key:
            raise ApiSettingsError(
                f"绑定非 localhost 地址 {self.host!r} 时必须设置环境变量 {API_KEY_ENV}"
            )


def load_api_settings(
    host: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> ApiSettings:
    source = os.environ if env is None else env
    raw_host = host if host is not None else (source.get(API_HOST_ENV) or "127.0.0.1")
    resolved_host = str(raw_host).strip()
    if not resolved_host:
        raise ApiSettingsError("监听地址不能为空")

    raw_key = source.get(API_KEY_ENV)
    api_key = str(raw_key).strip() if raw_key is not None and str(raw_key).strip() else None

    raw_db_path = source.get(DB_PATH_ENV)
    db_path = (
        str(raw_db_path).strip()
        if raw_db_path is not None and str(raw_db_path).strip()
        else DEFAULT_DB_PATH
    )

    provider = (source.get("REPOGUARD_LLM_PROVIDER") or source.get("LLM_PROVIDER") or "").strip()
    model_name = (source.get("REPOGUARD_LLM_MODEL") or source.get("LLM_MODEL_ID") or "").strip()
    llm_api_key = _optional_env_str(source, LLM_API_KEY_ENV) or _optional_env_str(source, "LLM_API_KEY")
    llm_base_url = _optional_env_str(source, LLM_BASE_URL_ENV) or _optional_env_str(source, "LLM_BASE_URL")

    raw_allowed = source.get(GITHUB_ALLOWED_REPOS_ENV) or ""
    try:
        allowed_repos = parse_repo_allowlist(str(raw_allowed))
    except ValueError as exc:
        raise ApiSettingsError(f"环境变量 {GITHUB_ALLOWED_REPOS_ENV} 非法: {exc}") from exc

    github_api_base_url = (
        _optional_env_str(source, GITHUB_API_BASE_URL_ENV) or DEFAULT_GITHUB_API_BASE_URL
    )
    github_pipeline_hash = (
        _optional_env_str(source, GITHUB_PIPELINE_CONFIG_HASH_ENV)
        or DEFAULT_GITHUB_PIPELINE_CONFIG_HASH
    )
    try:
        base_settings = ApiSettings(
            host=resolved_host,
            api_key=api_key,
            max_diff_bytes=_env_positive_int(source, MAX_DIFF_BYTES_ENV, DEFAULT_MAX_DIFF_BYTES),
            max_files=_env_positive_int(source, MAX_FILES_ENV, DEFAULT_MAX_FILES),
            review_timeout_s=_env_positive_float(source, REVIEW_TIMEOUT_ENV, 60.0),
            max_stored_reviews=_env_positive_int(source, MAX_STORED_REVIEWS_ENV, 1000),
            db_path=db_path,
            llm_provider=provider or None,
            llm_model_name=model_name or None,
            llm_api_key=llm_api_key,
            llm_base_url=llm_base_url,
            llm_timeout_s=_env_positive_float(source, LLM_TIMEOUT_ENV, DEFAULT_LLM_TIMEOUT_S),
            llm_temperature=_env_nonnegative_float(
                source, LLM_TEMPERATURE_ENV, DEFAULT_LLM_TEMPERATURE
            ),
            llm_input_cny_per_1k=_env_nonnegative_float(source, LLM_INPUT_PRICE_ENV, 0.0),
            llm_output_cny_per_1k=_env_nonnegative_float(source, LLM_OUTPUT_PRICE_ENV, 0.0),
            github_app_id=_optional_env_str(source, GITHUB_APP_ID_ENV),
            github_private_key_path=_optional_env_str(source, GITHUB_PRIVATE_KEY_PATH_ENV),
            github_api_base_url=github_api_base_url,
            github_http_timeout_s=_env_positive_float(source, GITHUB_HTTP_TIMEOUT_ENV, 10.0),
            ca_bundle_path=_optional_env_str(source, CA_BUNDLE_ENV),
            github_webhook_secret=_optional_env_str(source, GITHUB_WEBHOOK_SECRET_ENV),
            github_allowed_repos=allowed_repos,
            github_webhook_max_bytes=_env_positive_int(
                source, GITHUB_WEBHOOK_MAX_BYTES_ENV, DEFAULT_GITHUB_WEBHOOK_MAX_BYTES
            ),
            github_skip_draft=_env_bool(source, GITHUB_SKIP_DRAFT_ENV, True),
            github_pipeline_config_hash=github_pipeline_hash,
            github_worker_poll_interval_s=_env_positive_float(
                source, GITHUB_WORKER_POLL_INTERVAL_ENV, DEFAULT_GITHUB_WORKER_POLL_INTERVAL_S
            ),
            github_job_lease_s=_env_positive_float(
                source, GITHUB_JOB_LEASE_ENV, DEFAULT_GITHUB_JOB_LEASE_S
            ),
            github_job_max_attempts=_env_positive_int(
                source, GITHUB_JOB_MAX_ATTEMPTS_ENV, DEFAULT_GITHUB_JOB_MAX_ATTEMPTS
            ),
            github_job_retry_base_s=_env_positive_float(
                source, GITHUB_JOB_RETRY_BASE_ENV, DEFAULT_GITHUB_JOB_RETRY_BASE_S
            ),
            github_installation_id=_optional_env_str(source, GITHUB_INSTALLATION_ID_ENV),
            github_pat=_optional_env_str(source, GITHUB_PAT_ENV),
            github_pat_file=_optional_env_str(source, GITHUB_PAT_FILE_ENV),
            ui_port=_env_positive_int(source, UI_PORT_ENV, DEFAULT_UI_PORT),
            live_budget_default_cny=_env_nonnegative_float(
                source, LIVE_BUDGET_DEFAULT_ENV, DEFAULT_LIVE_BUDGET_CNY
            ),
            enable_deep_scan=_env_bool(source, ENABLE_DEEP_SCAN_ENV, False),
        )
        missing_llm = tuple(base_settings.llm_missing_config())
        return ApiSettings(
            **{
                **base_settings.__dict__,
                "live_llm_configured": not missing_llm,
                "llm_missing_fields": missing_llm,
            }
        )
    except ValueError as exc:
        raise ApiSettingsError(str(exc)) from exc


__all__ = [
    "API_HOST_ENV",
    "API_KEY_ENV",
    "DB_PATH_ENV",
    "DEFAULT_GITHUB_JOB_LEASE_S",
    "DEFAULT_GITHUB_JOB_MAX_ATTEMPTS",
    "DEFAULT_GITHUB_JOB_RETRY_BASE_S",
    "DEFAULT_GITHUB_PIPELINE_CONFIG_HASH",
    "DEFAULT_GITHUB_WORKER_POLL_INTERVAL_S",
    "DEFAULT_GITHUB_WEBHOOK_MAX_BYTES",
    "DEFAULT_LIVE_BUDGET_CNY",
    "DEFAULT_LLM_TEMPERATURE",
    "CA_BUNDLE_ENV",
    "DEFAULT_LLM_TIMEOUT_S",
    "DEFAULT_UI_PORT",
    "ENABLE_DEEP_SCAN_ENV",
    "GITHUB_ALLOWED_REPOS_ENV",
    "GITHUB_API_BASE_URL_ENV",
    "GITHUB_APP_ID_ENV",
    "GITHUB_HTTP_TIMEOUT_ENV",
    "GITHUB_INSTALLATION_ID_ENV",
    "GITHUB_PAT_ENV",
    "GITHUB_PAT_FILE_ENV",
    "GITHUB_JOB_LEASE_ENV",
    "GITHUB_JOB_MAX_ATTEMPTS_ENV",
    "GITHUB_JOB_RETRY_BASE_ENV",
    "GITHUB_PIPELINE_CONFIG_HASH_ENV",
    "GITHUB_PRIVATE_KEY_PATH_ENV",
    "GITHUB_SKIP_DRAFT_ENV",
    "GITHUB_WEBHOOK_MAX_BYTES_ENV",
    "GITHUB_WEBHOOK_SECRET_ENV",
    "GITHUB_WORKER_POLL_INTERVAL_ENV",
    "HELLOAGENTS_PROVIDERS",
    "LIVE_BUDGET_DEFAULT_ENV",
    "LLM_API_KEY_ENV",
    "LLM_BASE_URL_ENV",
    "LLM_INPUT_PRICE_ENV",
    "LLM_MODEL_ENV",
    "LLM_OUTPUT_PRICE_ENV",
    "LLM_PROVIDER_ENV",
    "LLM_TEMPERATURE_ENV",
    "LLM_TIMEOUT_ENV",
    "OPENAI_COMPATIBLE_PROVIDERS",
    "UI_PORT_ENV",
    "ApiSettings",
    "ApiSettingsError",
    "is_loopback_host",
    "load_api_settings",
]
