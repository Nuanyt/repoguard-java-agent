"""T5-1 GitHub App 认证：权限清单、仓库 allowlist、RS256 JWT 与安装 token 短期缓存。

安全约束：
- 最小权限：``contents: read``、``pull_requests: write``、``metadata: read``、
  ``issues: read``（仅用于订阅 ``issue_comment`` 事件接收 PR 评论指令反馈）；
  绝不申请 ``issues: write`` 或 ``contents: write``。
- 私钥只从本地文件读取并在内存中用于签名；安装 token 只保存在进程内短期缓存，
  不写入 SQLite、日志或 HTTP 响应；错误消息不回显 GitHub 响应体、私钥或 token。
"""

from __future__ import annotations

import math
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import serialization

DEFAULT_GITHUB_API_BASE_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
DEFAULT_TOKEN_MARGIN_S = 60.0
JWT_LIFETIME_S = 540  # 9 分钟；GitHub App JWT 有效期上限为 10 分钟
JWT_IAT_SKEW_S = 60  # 允许 60 秒时钟偏差

# 最小权限清单：用于文档与测试对齐，不包含 issues: write / contents: write。
# ``issues: read`` 用于订阅 issue_comment 事件以接收 PR 评论指令反馈。
GITHUB_APP_PERMISSIONS: dict[str, str] = {
    "contents": "read",
    "pull_requests": "write",
    "metadata": "read",
    "issues": "read",
}
# 评论指令反馈所需的只读权限（已包含在默认权限清单中，永不申请 issues: write）。
GITHUB_APP_OPTIONAL_PERMISSIONS: dict[str, str] = {"issues": "read"}
GITHUB_APP_WEBHOOK_EVENTS: tuple[str, ...] = ("pull_request", "issue_comment")

_REPO_FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class GitHubAppConfigError(ValueError):
    """GitHub App 配置非法。"""


class GitHubAppAuthError(RuntimeError):
    """GitHub App JWT 或 installation token 获取失败。"""


def normalize_repo_full_name(value: str) -> str:
    """校验并规范化 ``owner/repo``（GitHub 仓库名大小写不敏感）。"""
    if not isinstance(value, str):
        raise ValueError("repo full_name 必须是字符串")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 256 or not _REPO_FULL_NAME_RE.fullmatch(cleaned):
        raise ValueError("repo full_name 必须为 owner/repo 格式")
    owner, name = cleaned.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise ValueError("repo full_name 不能包含 . 或 .. 路径段")
    return f"{owner}/{name}".lower()


def parse_repo_allowlist(raw: str) -> tuple[str, ...]:
    """解析逗号分隔的 ``owner/repo`` allowlist；空字符串返回空元组（fail closed）。"""
    if not isinstance(raw, str):
        raise ValueError("allowlist 必须是字符串")
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    return tuple(dict.fromkeys(normalize_repo_full_name(part) for part in parts))


class RepositoryAllowlist:
    """精确匹配的仓库 allowlist；空 allowlist 拒绝所有仓库（fail closed）。"""

    def __init__(self, repos: Iterable[str] = ()) -> None:
        if isinstance(repos, str):
            raise ValueError("repos 必须是 owner/repo 的可迭代对象，而不是单个字符串")
        self._repos = frozenset(normalize_repo_full_name(item) for item in repos)

    @property
    def entries(self) -> tuple[str, ...]:
        return tuple(sorted(self._repos))

    def __len__(self) -> int:
        return len(self._repos)

    def __contains__(self, full_name: object) -> bool:
        return self.is_allowed(full_name)

    def is_allowed(self, full_name: object) -> bool:
        if not isinstance(full_name, str):
            return False
        try:
            normalized = normalize_repo_full_name(full_name)
        except ValueError:
            return False
        return normalized in self._repos

    def __repr__(self) -> str:
        return f"RepositoryAllowlist({list(self.entries)!r})"


@dataclass(frozen=True)
class GitHubAppConfig:
    """GitHub App 认证配置；只保存私钥路径，不保存私钥内容。"""

    app_id: str
    private_key_path: str
    api_base_url: str = DEFAULT_GITHUB_API_BASE_URL
    http_timeout_s: float = 10.0

    def __post_init__(self) -> None:
        raw_app_id = self.app_id
        if isinstance(raw_app_id, int) and not isinstance(raw_app_id, bool):
            raw_app_id = str(raw_app_id)
        if not isinstance(raw_app_id, str) or not raw_app_id.strip().isdigit():
            raise GitHubAppConfigError("github_app_id 必须为正整数")
        if int(raw_app_id.strip()) < 1:
            raise GitHubAppConfigError("github_app_id 必须为正整数")
        object.__setattr__(self, "app_id", raw_app_id.strip())

        raw_path = self.private_key_path
        if isinstance(raw_path, Path):
            raw_path = str(raw_path)
        if (
            not isinstance(raw_path, str)
            or not raw_path.strip()
            or "\x00" in raw_path
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path)
        ):
            raise GitHubAppConfigError("github_private_key_path 必须为非空文件路径")
        object.__setattr__(self, "private_key_path", raw_path.strip())

        raw_url = self.api_base_url
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise GitHubAppConfigError("github_api_base_url 不能为空")
        url = raw_url.strip()
        parsed = urlparse(url)
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise GitHubAppConfigError("github_api_base_url 必须是合法的 HTTP(S) 基地址")
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise GitHubAppConfigError("github_api_base_url 非 localhost 时必须使用 https")
        object.__setattr__(self, "api_base_url", url.rstrip("/"))

        timeout = self.http_timeout_s
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or float(timeout) <= 0
        ):
            raise GitHubAppConfigError("github_http_timeout_s 必须为有限正数")
        object.__setattr__(self, "http_timeout_s", float(timeout))


@dataclass(frozen=True)
class CachedInstallationToken:
    """内存缓存项；``token`` 不进入 repr，避免被意外打印。"""

    token: str = field(repr=False)
    expires_at: float
    installation_id: int


class InstallationTokenCache:
    """线程安全的安装 token 短期缓存，带过期安全边距。"""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        margin_s: float = DEFAULT_TOKEN_MARGIN_S,
    ) -> None:
        if (
            isinstance(margin_s, bool)
            or not isinstance(margin_s, (int, float))
            or not math.isfinite(float(margin_s))
            or float(margin_s) < 0
        ):
            raise ValueError("margin_s 必须为有限非负数")
        self._clock = clock
        self._margin_s = float(margin_s)
        self._tokens: dict[int, CachedInstallationToken] = {}
        self._lock = threading.Lock()

    def get(self, installation_id: int) -> str | None:
        with self._lock:
            entry = self._tokens.get(installation_id)
            if entry is None:
                return None
            if entry.expires_at - self._clock() <= self._margin_s:
                self._tokens.pop(installation_id, None)
                return None
            return entry.token

    def set(self, installation_id: int, token: str, expires_at: float) -> None:
        if isinstance(installation_id, bool) or not isinstance(installation_id, int) or installation_id < 1:
            raise ValueError("installation_id 必须为正整数")
        if not isinstance(token, str) or not token:
            raise ValueError("token 必须为非空字符串")
        if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
            raise ValueError("expires_at 必须为数字时间戳")
        with self._lock:
            self._tokens[installation_id] = CachedInstallationToken(
                token=token,
                expires_at=float(expires_at),
                installation_id=installation_id,
            )

    def invalidate(self, installation_id: int | None = None) -> None:
        with self._lock:
            if installation_id is None:
                self._tokens.clear()
            else:
                self._tokens.pop(installation_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._tokens)


def _parse_github_timestamp(value: Any) -> float:
    if not isinstance(value, str) or not value.strip():
        raise GitHubAppAuthError("GitHub API 返回的 installation token expires_at 非法")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise GitHubAppAuthError("GitHub API 返回的 installation token expires_at 非法") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class GitHubAppAuth:
    """GitHub App JWT 生成与 installation token 获取（不记录任何敏感值）。"""

    def __init__(
        self,
        config: GitHubAppConfig,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
        cache: InstallationTokenCache | None = None,
        token_margin_s: float = DEFAULT_TOKEN_MARGIN_S,
    ) -> None:
        if not isinstance(config, GitHubAppConfig):
            raise TypeError("config 必须是 GitHubAppConfig")
        self._config = config
        self._client = client
        self._clock = clock
        self._cache = cache if cache is not None else InstallationTokenCache(
            clock=clock,
            margin_s=token_margin_s,
        )
        self._private_key_pem: bytes | None = None
        self._key_lock = threading.Lock()
        self._fetch_lock = threading.Lock()

    @property
    def config(self) -> GitHubAppConfig:
        return self._config

    @property
    def cache(self) -> InstallationTokenCache:
        return self._cache

    def _load_private_key(self) -> bytes:
        with self._key_lock:
            if self._private_key_pem is not None:
                return self._private_key_pem
            try:
                data = Path(self._config.private_key_path).expanduser().read_bytes()
            except OSError:
                raise GitHubAppAuthError("无法读取 GitHub App 私钥文件") from None
            try:
                serialization.load_pem_private_key(data, password=None)
            except Exception:  # noqa: BLE001 - 不把底层异常/密钥内容带到调用方
                raise GitHubAppAuthError("GitHub App 私钥格式非法") from None
            self._private_key_pem = data
            return data

    def create_app_jwt(self, *, now: float | None = None) -> str:
        """生成短时 RS256 JWT（iat 提前 60s，exp 为 9 分钟）。"""
        current = self._clock() if now is None else float(now)
        payload = {
            "iat": int(current - JWT_IAT_SKEW_S),
            "exp": int(current + JWT_LIFETIME_S),
            "iss": self._config.app_id,
        }
        key = self._load_private_key()
        try:
            token = jwt.encode(payload, key, algorithm="RS256")
        except Exception:  # noqa: BLE001 - 不泄漏底层错误或密钥
            raise GitHubAppAuthError("生成 GitHub App JWT 失败") from None
        if isinstance(token, bytes):  # PyJWT 1.x 兼容；当前版本返回 str
            token = token.decode("ascii")
        return token

    def _post_token_request(self, installation_id: int, app_jwt: str) -> Any:
        url = f"{self._config.api_base_url}/app/installations/{installation_id}/access_tokens"
        headers = {
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "repoguard-github-app/0.1",
        }
        try:
            if self._client is not None:
                return self._client.post(url, headers=headers)
            with httpx.Client(
                timeout=self._config.http_timeout_s,
                follow_redirects=False,
            ) as client:
                return client.post(url, headers=headers)
        except httpx.HTTPError:
            raise GitHubAppAuthError("GitHub API 请求失败") from None

    def get_installation_token(self, installation_id: int) -> str:
        """获取/复用 installation token；token 只返回给调用方，不落盘不打印。"""
        if (
            isinstance(installation_id, bool)
            or not isinstance(installation_id, int)
            or installation_id < 1
        ):
            raise ValueError("installation_id 必须为正整数")
        cached = self._cache.get(installation_id)
        if cached is not None:
            return cached
        with self._fetch_lock:
            cached = self._cache.get(installation_id)
            if cached is not None:
                return cached
            app_jwt = self.create_app_jwt()
            response = self._post_token_request(installation_id, app_jwt)
            status_code = getattr(response, "status_code", None)
            if status_code != 201:
                raise GitHubAppAuthError(
                    f"GitHub API 创建 installation token 失败（HTTP {status_code}）"
                )
            try:
                data = response.json()
            except ValueError:
                raise GitHubAppAuthError("GitHub API 返回的 token 响应不是合法 JSON") from None
            if not isinstance(data, dict):
                raise GitHubAppAuthError("GitHub API 返回的 token 响应格式非法")
            token = data.get("token")
            if not isinstance(token, str) or not token.strip():
                raise GitHubAppAuthError("GitHub API 返回的 installation token 非法")
            expires_at = _parse_github_timestamp(data.get("expires_at"))
            if expires_at <= self._clock():
                raise GitHubAppAuthError("GitHub API 返回的 installation token 已过期")
            token = token.strip()
            self._cache.set(installation_id, token, expires_at)
            return token


__all__ = [
    "CachedInstallationToken",
    "DEFAULT_GITHUB_API_BASE_URL",
    "DEFAULT_TOKEN_MARGIN_S",
    "GITHUB_APP_OPTIONAL_PERMISSIONS",
    "GITHUB_APP_PERMISSIONS",
    "GITHUB_APP_WEBHOOK_EVENTS",
    "GITHUB_API_VERSION",
    "GitHubAppAuth",
    "GitHubAppAuthError",
    "GitHubAppConfig",
    "GitHubAppConfigError",
    "InstallationTokenCache",
    "JWT_IAT_SKEW_S",
    "JWT_LIFETIME_S",
    "RepositoryAllowlist",
    "normalize_repo_full_name",
    "parse_repo_allowlist",
]
