"""T4-2 API 配置：监听上下文、API Key 开关与请求限制。

非 localhost 绑定时必须配置 ``REPOGUARD_API_KEY``（``repoguard serve --host``
会在启动前显式校验）；配置了 API Key 时即使是 localhost 也要求
``X-API-Key``。``GET /health`` 不返回任何密钥值。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Mapping

from ..ingest.guards import DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_FILES
from ..storage.db import DEFAULT_DB_PATH

API_KEY_ENV = "REPOGUARD_API_KEY"
API_HOST_ENV = "REPOGUARD_API_HOST"
MAX_DIFF_BYTES_ENV = "REPOGUARD_MAX_DIFF_BYTES"
MAX_FILES_ENV = "REPOGUARD_MAX_FILES"
REVIEW_TIMEOUT_ENV = "REPOGUARD_REVIEW_TIMEOUT_S"
MAX_STORED_REVIEWS_ENV = "REPOGUARD_MAX_STORED_REVIEWS"
DB_PATH_ENV = "REPOGUARD_DB_PATH"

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


@dataclass(frozen=True)
class ApiSettings:
    host: str = "127.0.0.1"
    api_key: str | None = None
    max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES
    max_files: int = DEFAULT_MAX_FILES
    review_timeout_s: float = 60.0
    max_stored_reviews: int = 1000
    db_path: str = DEFAULT_DB_PATH
    llm_provider: str | None = None
    llm_model_name: str | None = None
    live_llm_configured: bool = False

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
        for name in ("max_diff_bytes", "max_files", "max_stored_reviews"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (
            isinstance(self.review_timeout_s, bool)
            or not isinstance(self.review_timeout_s, (int, float))
            or not math.isfinite(float(self.review_timeout_s))
            or float(self.review_timeout_s) <= 0
        ):
            raise ValueError("review_timeout_s must be a finite positive number")

    @property
    def requires_auth(self) -> bool:
        return bool(self.api_key) or not is_loopback_host(self.host)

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
    return ApiSettings(
        host=resolved_host,
        api_key=api_key,
        max_diff_bytes=_env_positive_int(source, MAX_DIFF_BYTES_ENV, DEFAULT_MAX_DIFF_BYTES),
        max_files=_env_positive_int(source, MAX_FILES_ENV, DEFAULT_MAX_FILES),
        review_timeout_s=_env_positive_float(source, REVIEW_TIMEOUT_ENV, 60.0),
        max_stored_reviews=_env_positive_int(source, MAX_STORED_REVIEWS_ENV, 1000),
        db_path=db_path,
        llm_provider=provider or None,
        llm_model_name=model_name or None,
        live_llm_configured=bool(model_name),
    )


__all__ = [
    "API_HOST_ENV",
    "API_KEY_ENV",
    "DB_PATH_ENV",
    "ApiSettings",
    "ApiSettingsError",
    "is_loopback_host",
    "load_api_settings",
]
