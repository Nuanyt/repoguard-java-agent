"""P2 GitHub 仓库访问认证：公开仓库 / GitHub App / 本地 PAT。

安全边界：
- GitHub App 复用 :class:`GitHubAppAuth` 的短期 JWT 与 installation token 缓存，
  要求配置 installation_id 与精确 allowlist；
- 本地 PAT 仅从环境变量或本地受保护文件读取，永不写入 SQLite、响应、日志或报告；
- 任何错误消息只包含安全的配置项名称与排障指引，不包含 token、私钥或响应体；
- allowlist 在认证访问私有仓库时为 fail-closed（空 allowlist 拒绝访问）。
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import httpx

from ..scan.models import SourceFetchError
from ..webhook.github import (
    GitHubAppAuth,
    GitHubAppAuthError,
    RepositoryAllowlist,
    normalize_repo_full_name,
)

_MAX_PAT_FILE_BYTES = 4096
_AUTH_MODES = {"public": "public", "app": "app", "github_app": "app", "github-app": "app", "pat": "pat"}
_MODE_LABELS = {"public": "公开访问", "app": "GitHub App", "pat": "PAT（本地）"}


def normalize_repo_auth_mode(value: Any) -> str:
    if not isinstance(value, str):
        raise SourceFetchError("INVALID_AUTH_MODE", "GitHub 认证模式必须为 public、app 或 pat", status_code=422)
    normalized = _AUTH_MODES.get(value.strip().lower())
    if normalized is None:
        raise SourceFetchError("INVALID_AUTH_MODE", "GitHub 认证模式必须为 public、app 或 pat", status_code=422)
    return normalized


def auth_mode_label(mode: str) -> str:
    try:
        normalized = normalize_repo_auth_mode(mode)
    except SourceFetchError:
        return "公开访问"
    return _MODE_LABELS.get(normalized, "公开访问")


class GitHubRepoAuthProvider:
    """为 GitHub 仓库客户端提供按仓库校验后的 token（或公开匿名访问）。"""

    def __init__(
        self,
        *,
        mode: str = "public",
        app_auth: GitHubAppAuth | None = None,
        installation_id: int | str | None = None,
        pat: str | None = None,
        pat_file: str | Path | None = None,
        allowlist: RepositoryAllowlist | None = None,
        owns_app_client: bool = False,
    ) -> None:
        self.mode = normalize_repo_auth_mode(mode)
        self._app_auth = app_auth
        self._installation_id: int | None = None
        if installation_id is not None:
            raw = str(installation_id).strip()
            if not raw.isdigit() or int(raw) < 1:
                raise SourceFetchError(
                    "GITHUB_CONFIG_INVALID",
                    "REPOGUARD_GITHUB_INSTALLATION_ID 必须为正整数",
                    status_code=400,
                )
            self._installation_id = int(raw)
        self._pat = pat if isinstance(pat, str) and pat.strip() else None
        self._pat_file = Path(pat_file) if pat_file is not None else None
        self._allowlist = allowlist
        self._owns_app_client = owns_app_client

    @property
    def label(self) -> str:
        return _MODE_LABELS.get(self.mode, "公开访问")

    def close(self) -> None:
        if self._owns_app_client and self._app_auth is not None:
            client = getattr(self._app_auth, "_client", None)
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass

    def missing_config(self) -> list[str]:
        missing: list[str] = []
        if self.mode == "app":
            if self._app_auth is None:
                missing.extend(
                    ["REPOGUARD_GITHUB_APP_ID", "REPOGUARD_GITHUB_PRIVATE_KEY_PATH"]
                )
            if self._installation_id is None:
                missing.append("REPOGUARD_GITHUB_INSTALLATION_ID")
        elif self.mode == "pat":
            if not self._pat and self._pat_file is None:
                missing.append("REPOGUARD_GITHUB_PAT")
        if self.mode != "public" and not self._has_allowlist_entries():
            missing.append("REPOGUARD_GITHUB_ALLOWED_REPOS")
        return missing

    def _has_allowlist_entries(self) -> bool:
        return self._allowlist is not None and len(self._allowlist) > 0

    def validate_repo(self, repo_full_name: str) -> str:
        try:
            normalized = normalize_repo_full_name(repo_full_name)
        except ValueError as exc:
            raise SourceFetchError("INVALID_GITHUB_REPO", "GitHub 仓库必须为 owner/repo 格式", status_code=422) from exc
        if self.mode == "public":
            return normalized
        if not self._has_allowlist_entries():
            raise SourceFetchError(
                "GITHUB_REPO_NOT_ALLOWED",
                "使用私有仓库认证前必须在设置中配置 REPOGUARD_GITHUB_ALLOWED_REPOS（逗号分隔 owner/repo）",
                status_code=403,
                details={"missing": ["REPOGUARD_GITHUB_ALLOWED_REPOS"]},
            )
        if not self._allowlist.is_allowed(normalized):  # type: ignore[union-attr]
            raise SourceFetchError(
                "GITHUB_REPO_NOT_ALLOWED",
                "该仓库不在 GitHub allowlist 中，请先在设置中添加允许的 owner/repo",
                status_code=403,
            )
        return normalized

    def pat_file_status(self) -> dict[str, Any]:
        """返回本地 PAT 文件的可读性与权限提示；不读取或返回文件内容。"""
        if self._pat_file is None:
            return {"configured": False, "readable": False, "warning": None}
        path = self._pat_file.expanduser()
        readable = path.is_file() and os.access(path, os.R_OK)
        warning: str | None = None
        if readable and os.name != "nt":
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
                if mode & 0o077:
                    warning = "PAT 文件权限过宽，建议执行 chmod 600 并确保文件已加入 .gitignore"
            except OSError:
                warning = None
        return {"configured": True, "readable": bool(readable), "warning": warning}

    def _load_pat(self) -> str:
        if self._pat:
            token = self._pat.strip()
        elif self._pat_file is not None:
            path = self._pat_file.expanduser()
            try:
                if not path.is_file():
                    raise SourceFetchError(
                        "GITHUB_PAT_UNREADABLE",
                        "无法读取本地 GitHub PAT 文件，请检查路径与读取权限",
                        status_code=403,
                    )
                data = path.read_bytes()
            except OSError as exc:
                raise SourceFetchError(
                    "GITHUB_PAT_UNREADABLE",
                    "无法读取本地 GitHub PAT 文件，请检查路径与读取权限",
                    status_code=403,
                ) from exc
            if len(data) > _MAX_PAT_FILE_BYTES:
                raise SourceFetchError("GITHUB_PAT_INVALID", "本地 GitHub PAT 文件内容过大", status_code=403)
            try:
                token = data.decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise SourceFetchError("GITHUB_PAT_INVALID", "本地 GitHub PAT 文件不是 UTF-8 文本", status_code=403) from exc
        else:
            raise SourceFetchError(
                "GITHUB_PAT_MISSING",
                "未配置本地 GitHub PAT（REPOGUARD_GITHUB_PAT 或 REPOGUARD_GITHUB_PAT_FILE）",
                status_code=403,
                details={"missing": ["REPOGUARD_GITHUB_PAT"]},
            )
        if not token or len(token) > 2048 or any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
            raise SourceFetchError(
                "GITHUB_PAT_INVALID",
                "GitHub PAT 格式非法（需为不含空白/控制字符的单行文本）",
                status_code=403,
            )
        return token

    def token_for(self, repo_full_name: str) -> str | None:
        self.validate_repo(repo_full_name)
        if self.mode == "public":
            return None
        if self.mode == "pat":
            return self._load_pat()
        missing = self.missing_config()
        if missing:
            raise SourceFetchError(
                "GITHUB_AUTH_CONFIG_MISSING",
                "GitHub App 仓库访问配置不完整，请先在设置中补齐：" + "、".join(missing),
                status_code=403,
                details={"missing": missing},
            )
        assert self._app_auth is not None and self._installation_id is not None
        try:
            return self._app_auth.get_installation_token(self._installation_id)
        except GitHubAppAuthError as exc:
            text = str(exc)
            if "HTTP 404" in text:
                raise SourceFetchError(
                    "GITHUB_APP_NOT_INSTALLED",
                    "GitHub App 未安装到该目标仓库，或 installation_id 不正确；请确认 App 已安装并授权仓库",
                    status_code=403,
                ) from exc
            if "HTTP 401" in text or "HTTP 403" in text:
                raise SourceFetchError(
                    "GITHUB_AUTH_FAILED",
                    "GitHub App 认证失败或凭据已被撤销/过期，请检查 App ID 与私钥后重试",
                    status_code=403,
                ) from exc
            if "私钥" in text or "JWT" in text:
                raise SourceFetchError(
                    "GITHUB_APP_CONFIG_INVALID",
                    "GitHub App 配置无效：无法读取或解析私钥文件，请检查私钥路径与 PEM 格式",
                    status_code=403,
                ) from exc
            raise SourceFetchError(
                "GITHUB_AUTH_FAILED",
                "GitHub App 安装凭据获取失败，请稍后重试或重新配置 GitHub App",
                status_code=403,
            ) from exc

    def token_provider(self, repo_full_name: str) -> Any:
        """返回绑定到指定仓库的 token 回调（客户端调用前会再次做 allowlist 校验）。"""
        normalized = self.validate_repo(repo_full_name)

        def _provider() -> str | None:
            return self.token_for(normalized)

        return _provider


def build_repo_auth_provider(
    settings: Any,
    mode: str = "public",
    *,
    transport: httpx.BaseTransport | None = None,
    app_auth: GitHubAppAuth | None = None,
) -> GitHubRepoAuthProvider:
    """从 :class:`ApiSettings` 构建仓库认证提供器；不读取私钥/PAT 文件内容。"""
    normalized = normalize_repo_auth_mode(mode)
    if normalized == "public":
        return GitHubRepoAuthProvider(mode="public")
    allowlist = None
    raw_allowlist = getattr(settings, "github_allowed_repos", None)
    if raw_allowlist is not None:
        try:
            allowlist = RepositoryAllowlist(raw_allowlist)
        except ValueError:
            allowlist = RepositoryAllowlist(())
    if normalized == "pat":
        return GitHubRepoAuthProvider(
            mode="pat",
            pat=getattr(settings, "github_pat", None),
            pat_file=getattr(settings, "github_pat_file", None),
            allowlist=allowlist,
        )
    resolved_app_auth = app_auth
    owns_client = False
    if resolved_app_auth is None:
        config_getter = getattr(settings, "github_app_config", None)
        config = config_getter() if callable(config_getter) else None
        if config is not None:
            client = None
            if transport is not None:
                client = httpx.Client(
                    timeout=httpx.Timeout(float(config.http_timeout_s)),
                    follow_redirects=False,
                    transport=transport,
                )
                owns_client = True
            resolved_app_auth = GitHubAppAuth(config, client=client)
    return GitHubRepoAuthProvider(
        mode="app",
        app_auth=resolved_app_auth,
        installation_id=getattr(settings, "github_installation_id", None),
        allowlist=allowlist,
        owns_app_client=owns_client,
    )


__all__ = [
    "GitHubRepoAuthProvider",
    "auth_mode_label",
    "build_repo_auth_provider",
    "normalize_repo_auth_mode",
]
