"""公开 GitHub 仓库获取层（P1）：严格 URL 解析、API 版本固定与安全归档解压。

安全边界：
- 只接受 ``owner/repo`` 或 ``https://github.com/owner/repo``；拒绝任意 git 协议、
  本地文件 URL、携带凭据的 URL、命令注入字符与非法 ref；
- 只通过 GitHub API 获取元数据/commit/归档，不调用 git clone，不执行仓库脚本；
- 分支/标签先解析为具体 commit SHA，后续归档下载固定到该 SHA；
- 归档在独立临时目录下载并逐条检查路径穿越/绝对路径/符号链接/大小/文件数；
  只读取受支持的 Java/MyBatis XML 文件，敏感/生成/二进制/不支持文件不落盘；
- 成功、失败、取消均由上下文清理临时下载目录；异常文本不包含源码或凭据。
"""

from __future__ import annotations

import json
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping
from urllib.parse import quote, urljoin, urlsplit

import httpx

from ..scan.models import (
    SKIP_REASON_LABELS,
    ScanError,
    ScanLimits,
    SnapshotFile,
    SourceFetchError,
    split_source_lines,
    normalize_text,
)
from ..scan.sources.common import (
    build_snapshot_file_from_text,
    classify_relative_path,
    decode_utf8,
    skipped_file,
)
from ..tls import resolve_ca_bundle
from .github_auth import (
    GitHubRepoAuthProvider,
    auth_mode_label,
    normalize_repo_auth_mode,
)

DEFAULT_GITHUB_API_BASE_URL = "https://api.github.com"
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@{}~^:-]{0,127}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ALLOWED_REDIRECT_HOSTS = frozenset(
    {
        "github.com",
        "www.github.com",
        "api.github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
    }
)
_MAX_REDIRECTS = 3
_MAX_JSON_BYTES = 4 * 1024 * 1024


def parse_github_repo_input(value: Any) -> tuple[str, str]:
    """解析并严格校验 GitHub 仓库输入，返回 ``(owner, repo)``。"""
    if not isinstance(value, str):
        raise ScanError("INVALID_GITHUB_REPO", "GitHub 仓库必须为 owner/repo 或 GitHub URL")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ScanError("INVALID_GITHUB_REPO", "GitHub 仓库输入包含非法控制字符")
    text = value.strip()
    if not text or len(text) > 256:
        raise ScanError("INVALID_GITHUB_REPO", "GitHub 仓库输入为空或过长")
    if any(ch.isspace() for ch in text):
        raise ScanError("INVALID_GITHUB_REPO", "GitHub 仓库输入不能包含空白字符")
    if "\\" in text or "@" in text:
        raise ScanError("INVALID_GITHUB_REPO", "不接受带凭据或非标准格式的仓库地址")

    owner: str
    repo: str
    if "://" in text or text.startswith("github.com/"):
        candidate = text if "://" in text else f"https://{text}"
        try:
            parsed = urlsplit(candidate)
        except ValueError as exc:
            raise ScanError("INVALID_GITHUB_REPO", "GitHub URL 格式非法") from exc
        if parsed.scheme.lower() != "https":
            raise ScanError("INVALID_GITHUB_REPO", "只接受 HTTPS GitHub 仓库 URL")
        if parsed.username is not None or parsed.password is not None:
            raise ScanError("INVALID_GITHUB_REPO", "不接受携带凭据的 GitHub URL")
        if parsed.port is not None:
            raise ScanError("INVALID_GITHUB_REPO", "不接受自定义端口的 GitHub URL")
        if parsed.query or parsed.fragment:
            raise ScanError("INVALID_GITHUB_REPO", "GitHub URL 不允许包含查询参数或片段")
        if (parsed.hostname or "").lower() not in ("github.com", "www.github.com"):
            raise ScanError("INVALID_GITHUB_REPO", "只接受 github.com 域名的仓库地址")
        path_parts = [part for part in parsed.path.split("/") if part]
        if len(path_parts) != 2:
            raise ScanError("INVALID_GITHUB_REPO", "GitHub URL 必须指向 owner/repo")
        owner, repo = path_parts
        if repo.endswith(".git"):
            repo = repo[:-4]
    else:
        parts = text.split("/")
        if len(parts) != 2:
            raise ScanError("INVALID_GITHUB_REPO", "GitHub 仓库必须为 owner/repo 或 GitHub URL")
        owner, repo = parts
    if not _OWNER_RE.fullmatch(owner):
        raise ScanError("INVALID_GITHUB_REPO", "GitHub owner 名称非法")
    if not _REPO_RE.fullmatch(repo) or repo.strip(".") == "":
        raise ScanError("INVALID_GITHUB_REPO", "GitHub 仓库名称非法")
    return owner, repo


def validate_github_ref(value: Any) -> str:
    """校验分支/标签/commit ref；不接受命令注入/选项/范围表达式。"""
    if not isinstance(value, str):
        raise ScanError("INVALID_GITHUB_REF", "GitHub ref 必须为字符串")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ScanError("INVALID_GITHUB_REF", "GitHub ref 包含非法控制字符")
    text = value.strip()
    if not text or len(text) > 128:
        raise ScanError("INVALID_GITHUB_REF", "GitHub ref 为空或过长")
    if ".." in text or text.startswith("-") or text.startswith("/") or text.endswith("/"):
        raise ScanError("INVALID_GITHUB_REF", "GitHub ref 格式非法")
    if "//" in text or "\\" in text or not _REF_RE.fullmatch(text):
        raise ScanError("INVALID_GITHUB_REF", "GitHub ref 包含非法字符")
    return text


def validate_repo_subpath(value: Any) -> str | None:
    """校验仓库内目录/文件过滤路径，返回规范 POSIX 相对路径或 None。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ScanError("INVALID_GITHUB_PATH", "仓库路径必须为字符串")
    text = value.strip()
    if not text or text == "/":
        return None
    if len(text) > 512:
        raise ScanError("INVALID_GITHUB_PATH", "仓库路径过长")
    try:
        from ..ingest.guards import canonical_repo_path

        return canonical_repo_path(text.rstrip("/"))
    except (ValueError, TypeError) as exc:
        raise ScanError("INVALID_GITHUB_PATH", "仓库路径非法（不允许绝对路径或 .. 越界）") from exc


def _validate_api_base(api_base_url: str) -> str:
    if not isinstance(api_base_url, str) or not api_base_url.strip():
        raise SourceFetchError("GITHUB_CONFIG_INVALID", "GitHub API 地址未配置", status_code=500)
    cleaned = api_base_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise SourceFetchError("GITHUB_CONFIG_INVALID", "GitHub API 地址非法", status_code=500)
    if parsed.scheme == "http" and (parsed.hostname or "").lower() not in (
        "127.0.0.1",
        "localhost",
        "::1",
    ):
        raise SourceFetchError("GITHUB_CONFIG_INVALID", "GitHub API 地址必须使用 HTTPS", status_code=500)
    return cleaned


@dataclass(frozen=True)
class GitHubRepoTarget:
    owner: str
    repo: str
    full_name: str
    default_branch: str
    ref: str
    commit_sha: str


class GitHubRepoClient:
    """基于 GitHub REST API 的仓库客户端（公开/App/PAT）；支持注入 httpx transport 用于测试。"""

    def __init__(
        self,
        *,
        api_base_url: str = DEFAULT_GITHUB_API_BASE_URL,
        timeout_s: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        token_provider: Callable[[], str | None] | None = None,
        auth_mode: str = "public",
        verify: Any | None = None,
    ) -> None:
        self.api_base_url = _validate_api_base(api_base_url)
        self.timeout_s = max(0.1, float(timeout_s))
        self._transport = transport
        self._token_provider = token_provider
        resolved_mode = normalize_repo_auth_mode(auth_mode)
        if resolved_mode == "public" and token_provider is not None:
            self._auth_mode = "authenticated"
        else:
            self._auth_mode = resolved_mode
        self._allows_private = self._auth_mode != "public"
        self._base_host = (urlsplit(self.api_base_url).hostname or "").lower()
        ca_bundle = verify if verify is not None else resolve_ca_bundle()
        self._verify: Any = ca_bundle if ca_bundle else True
        self._client = httpx.Client(
            timeout=httpx.Timeout(self.timeout_s),
            follow_redirects=False,
            transport=transport,
            verify=self._verify,
        )

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "RepoGuard/0.2.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token_provider is not None:
            try:
                token = self._token_provider()
            except SourceFetchError:
                raise
            except Exception as exc:  # noqa: BLE001 - 不泄漏底层认证细节
                raise SourceFetchError(
                    "GITHUB_AUTH_FAILED",
                    "GitHub 仓库访问认证失败，请重新配置认证方式后重试",
                    status_code=403,
                ) from exc
            if not isinstance(token, str) or not token.strip():
                if self._auth_mode != "public":
                    raise SourceFetchError(
                        "GITHUB_AUTH_FAILED",
                        "GitHub 仓库访问凭据不可用，请重新配置认证方式后重试",
                        status_code=403,
                    )
            else:
                headers["Authorization"] = f"Bearer {token.strip()}"
        return headers

    def _allowed_redirect_host(self, host: str) -> bool:
        return host == self._base_host or host in _ALLOWED_REDIRECT_HOSTS

    @staticmethod
    def _rate_limited(response: httpx.Response) -> bool:
        headers = response.headers
        if str(headers.get("x-ratelimit-remaining", "")).strip() == "0":
            return True
        if "retry-after" in headers:
            return True
        try:
            text = response.text[:2000].lower()
        except Exception:  # noqa: BLE001
            text = ""
        return "rate limit" in text or "secondary rate" in text

    def _map_response_error(self, response: httpx.Response, *, context: str) -> SourceFetchError:
        status = response.status_code
        authenticated = self._allows_private
        if status == 429 or (status == 403 and self._rate_limited(response)):
            return SourceFetchError(
                "GITHUB_RATE_LIMITED",
                "GitHub API 触发限流，请稍后重试；如频繁触发请检查认证模式或降低请求频率",
                status_code=429,
            )
        if status == 404:
            if authenticated:
                message = (
                    "GitHub 仓库、分支或 commit 不存在，或当前凭据无权访问；"
                    "请检查 allowlist、installation_id 与 App/PAT 对目标仓库的访问权限"
                )
            else:
                message = "GitHub 仓库、分支或 commit 不存在；私有仓库请切换 GitHub App 或本地 PAT 认证"
            return SourceFetchError("GITHUB_REPO_NOT_FOUND", message, status_code=404)
        if status == 403:
            if authenticated:
                message = (
                    "无权访问该 GitHub 仓库：请确认 GitHub App 已安装且具备 contents: read 权限，"
                    "或本地 PAT 具备目标仓库 contents: read/repo 权限"
                )
            else:
                message = "无权访问该 GitHub 仓库；私有仓库请切换 GitHub App 或本地 PAT 认证"
            return SourceFetchError("GITHUB_FORBIDDEN", message, status_code=403)
        if status in (401, 451):
            if authenticated:
                message = "GitHub 认证凭据无效、已过期或已被撤销，请重新配置 App 私钥/installation 或本地 PAT"
            else:
                message = "访问该 GitHub 仓库需要认证；请切换 GitHub App 或本地 PAT 认证"
            return SourceFetchError(
                "GITHUB_AUTH_REQUIRED",
                message,
                status_code=status if status == 451 else 403,
            )
        if status == 413:
            return SourceFetchError("GITHUB_REPO_TOO_LARGE", "GitHub 仓库归档过大", status_code=413)
        return SourceFetchError(
            "GITHUB_FETCH_FAILED",
            f"GitHub 请求失败（{context}，HTTP {status}）",
            status_code=502,
        )

    def _get_with_redirects(
        self,
        url: str,
        *,
        stream: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            parsed = urlsplit(current)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
            ):
                raise SourceFetchError("GITHUB_UNSAFE_REDIRECT", "GitHub 返回了不安全的跳转地址", status_code=502)
            if not self._allowed_redirect_host(parsed.hostname.lower()):
                raise SourceFetchError("GITHUB_UNSAFE_REDIRECT", "GitHub 跳转目标域名不被允许", status_code=502)
            request_headers = dict(headers or self._headers())
            try:
                if stream:
                    request = self._client.build_request("GET", current, headers=request_headers)
                    response = self._client.send(request, stream=True)
                else:
                    response = self._client.get(current, headers=request_headers)
            except httpx.TimeoutException as exc:
                raise SourceFetchError("GITHUB_TIMEOUT", "GitHub 请求超时，请检查网络后重试", status_code=504) from exc
            except httpx.ProxyError as exc:
                raise SourceFetchError(
                    "GITHUB_PROXY_ERROR",
                    "GitHub 代理连接失败：请检查 HTTP_PROXY/HTTPS_PROXY/NO_PROXY 环境变量或关闭不可用代理",
                    status_code=502,
                ) from exc
            except httpx.ConnectError as exc:
                text = str(exc).lower()
                if any(marker in text for marker in ("certificate", "cert verify", "ssl", "tls")):
                    raise SourceFetchError(
                        "GITHUB_TLS_ERROR",
                        "GitHub HTTPS 证书校验失败：请关闭 HTTPS 加速/代理拦截，或在设置 → 高级参数配置受信任的 CA 证书（REPOGUARD_CA_BUNDLE）",
                        status_code=502,
                    ) from exc
                if "proxy" in text:
                    raise SourceFetchError(
                        "GITHUB_PROXY_ERROR",
                        "GitHub 代理连接失败：请检查 HTTP_PROXY/HTTPS_PROXY/NO_PROXY 环境变量或关闭不可用代理",
                        status_code=502,
                    ) from exc
                raise SourceFetchError("GITHUB_FETCH_FAILED", "GitHub 网络请求失败", status_code=502) from exc
            except httpx.HTTPError as exc:
                raise SourceFetchError("GITHUB_FETCH_FAILED", "GitHub 网络请求失败", status_code=502) from exc
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if stream:
                    response.close()
                else:
                    response.close()
                if not location:
                    raise SourceFetchError("GITHUB_FETCH_FAILED", "GitHub 重定向缺少 Location", status_code=502)
                current = urljoin(current, location)
                continue
            return response
        raise SourceFetchError("GITHUB_FETCH_FAILED", "GitHub 重定向次数过多", status_code=502)

    def _get_json(self, path: str, *, context: str) -> dict[str, Any]:
        url = f"{self.api_base_url}{path}"
        response = self._get_with_redirects(url)
        try:
            if response.status_code != 200:
                raise self._map_response_error(response, context=context)
            raw = response.content
            if len(raw) > _MAX_JSON_BYTES:
                raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 响应体过大", status_code=502)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 返回了无法解析的响应", status_code=502) from exc
            if not isinstance(payload, dict):
                raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 响应格式非法", status_code=502)
            return payload
        finally:
            response.close()

    def get_repo_metadata(self, owner: str, repo: str) -> dict[str, Any]:
        metadata = self._get_json(
            f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}",
            context="repository",
        )
        if metadata.get("private") is True and not self._allows_private:
            raise SourceFetchError(
                "GITHUB_PRIVATE_REPO_UNSUPPORTED",
                "公开访问不支持私有 GitHub 仓库；请在界面切换 GitHub App 或本地 PAT 认证",
                status_code=403,
            )
        if self._allows_private:
            permissions = metadata.get("permissions")
            if isinstance(permissions, Mapping) and permissions.get("pull") is False:
                raise SourceFetchError(
                    "GITHUB_PERMISSION_DENIED",
                    "当前凭据对目标仓库缺少 contents: read 读取权限，请检查 GitHub App/PAT 权限配置",
                    status_code=403,
                )
        full_name = metadata.get("full_name")
        if not isinstance(full_name, str) or not full_name.strip():
            metadata["full_name"] = f"{owner}/{repo}"
        default_branch = metadata.get("default_branch")
        if not isinstance(default_branch, str) or not default_branch.strip():
            raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 仓库缺少默认分支信息", status_code=502)
        return metadata

    def resolve_commit(self, owner: str, repo: str, ref: str) -> str:
        payload = self._get_json(
            f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/commits/{quote(ref, safe='')}",
            context="commit",
        )
        sha = payload.get("sha")
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 返回了无效的 commit SHA", status_code=502)
        return sha.lower()

    def resolve_target(self, repo_input: str, *, ref: str | None = None) -> tuple[GitHubRepoTarget, dict[str, Any]]:
        owner, repo = parse_github_repo_input(repo_input)
        requested_ref = validate_github_ref(ref) if ref is not None and str(ref).strip() else ""
        metadata = self.get_repo_metadata(owner, repo)
        default_branch = str(metadata.get("default_branch"))
        resolved_ref = requested_ref or validate_github_ref(default_branch)
        commit_sha = self.resolve_commit(owner, repo, resolved_ref)
        full_name = str(metadata.get("full_name") or f"{owner}/{repo}")
        return (
            GitHubRepoTarget(
                owner=owner,
                repo=repo,
                full_name=full_name,
                default_branch=default_branch,
                ref=resolved_ref,
                commit_sha=commit_sha,
            ),
            metadata,
        )

    def list_branches(self, owner: str, repo: str, *, limit: int = 50) -> list[dict[str, str]]:
        """获取分支名称与 commit SHA 预览（最多 limit 条，不含源码）。"""
        path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/branches?per_page=100"
        url = f"{self.api_base_url}{path}"
        response = self._get_with_redirects(url)
        try:
            if response.status_code != 200:
                raise self._map_response_error(response, context="branches")
            raw = response.content
            if len(raw) > _MAX_JSON_BYTES:
                raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 响应体过大", status_code=502)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 返回了无法解析的响应", status_code=502) from exc
            if not isinstance(payload, list):
                raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 返回了无效的分支列表", status_code=502)
            branches: list[dict[str, str]] = []
            for item in payload[: max(1, min(int(limit), 100))]:
                if not isinstance(item, Mapping):
                    continue
                name = item.get("name")
                commit = item.get("commit")
                sha = commit.get("sha") if isinstance(commit, Mapping) else None
                if isinstance(name, str) and name and len(name) <= 256:
                    branches.append(
                        {
                            "name": name,
                            "commit_sha": sha.lower() if isinstance(sha, str) and _SHA_RE.fullmatch(sha) else "",
                        }
                    )
            return branches
        finally:
            response.close()

    def get_tree(self, owner: str, repo: str, commit_sha: str) -> dict[str, Any]:
        return self._get_json(
            f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/git/trees/{quote(commit_sha, safe='')}?recursive=1",
            context="tree",
        )

    def download_archive(
        self,
        owner: str,
        repo: str,
        commit_sha: str,
        destination: Path,
        *,
        max_bytes: int,
    ) -> int:
        url = (
            f"{self.api_base_url}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
            f"/tarball/{quote(commit_sha, safe='')}"
        )
        response = self._get_with_redirects(url, stream=True)
        try:
            if response.status_code != 200:
                if response.status_code in (301, 302, 303, 307, 308):
                    raise SourceFetchError("GITHUB_FETCH_FAILED", "GitHub 归档重定向失败", status_code=502)
                raise self._map_response_error(response, context="archive")
            content_length = response.headers.get("content-length")
            if content_length is not None:
                try:
                    if int(content_length) > max_bytes:
                        raise SourceFetchError(
                            "GITHUB_REPO_TOO_LARGE",
                            f"GitHub 仓库归档超过大小限制（最大 {max_bytes} 字节）",
                            status_code=413,
                        )
                except ValueError:
                    pass
            total = 0
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise SourceFetchError(
                            "GITHUB_REPO_TOO_LARGE",
                            f"GitHub 仓库归档超过大小限制（最大 {max_bytes} 字节）",
                            status_code=413,
                        )
                    handle.write(chunk)
            return total
        finally:
            response.close()


@dataclass(frozen=True)
class GitHubRepoSource:
    repo: str
    project_root: str
    revision: str
    ref: str
    default_branch: str
    files: tuple[SnapshotFile, ...]
    primary_file: str
    content_hash: str
    scope: str
    target_scope: str
    warnings: tuple[str, ...] = ()
    repo_size_kb: int = 0
    directory: str | None = None
    auth_mode: str = "public"
    private: bool = False


def _safe_rel_from_archive(name: str) -> str | None:
    """校验归档条目路径并去掉 GitHub tarball 顶层目录，返回 POSIX 相对路径。"""
    if not isinstance(name, str) or not name:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise SourceFetchError("GITHUB_ARCHIVE_UNSAFE", "GitHub 归档包含非法路径字符", status_code=422)
    if "\\" in name or name.startswith("/") or _DRIVE_RE.match(name):
        raise SourceFetchError("GITHUB_ARCHIVE_UNSAFE", "GitHub 归档包含绝对路径或非法分隔符", status_code=422)
    raw_parts = name.split("/")
    if any(part == ".." for part in raw_parts):
        raise SourceFetchError("GITHUB_ARCHIVE_UNSAFE", "GitHub 归档包含路径穿越条目", status_code=422)
    parts = [part for part in raw_parts if part not in ("", ".")]
    if len(parts) <= 1:
        return None
    rel_parts = parts[1:]
    if not rel_parts:
        return None
    return PurePosixPath(*rel_parts).as_posix()


def _path_in_directory(path: str, directory: str | None) -> bool:
    if directory is None:
        return True
    return path == directory or path.startswith(directory + "/")


@dataclass(frozen=True)
class _ArchiveResult:
    files: tuple[SnapshotFile, ...]
    warnings: tuple[str, ...]
    matched: bool


def _extract_archive_snapshot(
    archive_path: Path,
    *,
    limits: ScanLimits,
    directory: str | None,
) -> _ArchiveResult:
    files: list[SnapshotFile] = []
    warnings: list[str] = []
    supported_count = 0
    consumed_lines = 0
    extracted_bytes = 0
    member_count = 0
    matched = False
    try:
        archive = tarfile.open(archive_path, mode="r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise SourceFetchError("GITHUB_ARCHIVE_INVALID", "GitHub 仓库归档损坏或格式不受支持", status_code=422) from exc
    try:
        with archive:
            for member in archive:
                member_count += 1
                if member_count > max(limits.max_archive_files * 4, limits.max_archive_files + 100):
                    raise SourceFetchError(
                        "GITHUB_REPO_TOO_LARGE",
                        f"GitHub 仓库归档条目数超过限制（最多 {limits.max_archive_files} 个文件）",
                        status_code=413,
                    )
                rel_path = _safe_rel_from_archive(member.name)
                if member.isdir():
                    continue
                if member.issym() or member.islnk():
                    raise SourceFetchError(
                        "GITHUB_ARCHIVE_UNSAFE",
                        "GitHub 归档包含不允许的符号链接/硬链接，已拒绝",
                        status_code=422,
                    )
                if not member.isfile():
                    raise SourceFetchError(
                        "GITHUB_ARCHIVE_UNSAFE",
                        "GitHub 归档包含不支持的特殊文件类型，已拒绝",
                        status_code=422,
                    )
                if rel_path is None:
                    continue
                if not _path_in_directory(rel_path, directory):
                    continue
                matched = True
                try:
                    canonical, path_skip = classify_relative_path(rel_path)
                except ScanError:
                    files.append(skipped_file(rel_path, "invalid_path"))
                    continue
                size = max(0, int(member.size or 0))
                if path_skip is not None:
                    files.append(skipped_file(canonical, path_skip, size_bytes=size))
                    continue
                lowered = canonical.lower()
                if not (lowered.endswith(".java") or lowered.endswith(".xml")):
                    files.append(skipped_file(canonical, "unsupported", size_bytes=size))
                    continue
                if size > limits.max_file_bytes:
                    files.append(skipped_file(canonical, "too_large", size_bytes=size))
                    continue
                if supported_count >= limits.max_files:
                    files.append(skipped_file(canonical, "too_many_files", size_bytes=size))
                    continue
                try:
                    extracted = archive.extractfile(member)
                except (tarfile.TarError, OSError):
                    files.append(skipped_file(canonical, "read_error", size_bytes=size))
                    continue
                if extracted is None:
                    files.append(skipped_file(canonical, "read_error", size_bytes=size))
                    continue
                try:
                    data = extracted.read(limits.max_file_bytes + 1)
                finally:
                    extracted.close()
                if len(data) > limits.max_file_bytes:
                    files.append(skipped_file(canonical, "too_large", size_bytes=len(data)))
                    continue
                extracted_bytes += len(data)
                if extracted_bytes > limits.max_archive_total_bytes:
                    raise SourceFetchError(
                        "GITHUB_REPO_TOO_LARGE",
                        f"GitHub 仓库归档解压内容超过大小限制（最大 {limits.max_archive_total_bytes} 字节）",
                        status_code=413,
                    )
                text = decode_utf8(data)
                if text is None:
                    files.append(skipped_file(canonical, "binary", size_bytes=len(data)))
                    continue
                line_count = len(split_source_lines(normalize_text(text)))
                if consumed_lines + line_count > limits.max_total_lines:
                    files.append(skipped_file(canonical, "too_many_lines", size_bytes=len(data)))
                    continue
                prepared = build_snapshot_file_from_text(
                    canonical,
                    text,
                    target_mode="repository",
                    limits=limits,
                    size_bytes=len(data),
                )
                files.append(prepared.file)
                if prepared.file.supported:
                    supported_count += 1
                    consumed_lines += prepared.consumed_lines
    except SourceFetchError:
        raise
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise SourceFetchError("GITHUB_ARCHIVE_INVALID", "GitHub 仓库归档损坏或解压失败", status_code=422) from exc
    if directory is not None and not matched:
        raise SourceFetchError("GITHUB_PATH_NOT_FOUND", "指定路径不在该仓库 commit 中", status_code=404)
    ordered = tuple(sorted(files, key=lambda item: item.file_path))
    return _ArchiveResult(files=ordered, warnings=tuple(warnings), matched=matched)


def load_github_source(
    repo_input: str,
    *,
    ref: str | None = None,
    directory: str | None = None,
    limits: ScanLimits | None = None,
    api_base_url: str = DEFAULT_GITHUB_API_BASE_URL,
    timeout_s: float = 10.0,
    transport: httpx.BaseTransport | None = None,
    token_provider: Callable[[], str | None] | None = None,
    auth_provider: GitHubRepoAuthProvider | None = None,
    auth_mode: str = "public",
    ca_bundle: str | None = None,
) -> GitHubRepoSource:
    """下载 GitHub 仓库到隔离临时目录、安全解压并构建内存快照，随后清理临时目录。"""
    resolved_limits = limits or ScanLimits()
    target_dir = validate_repo_subpath(directory)
    resolved_auth_mode = normalize_repo_auth_mode(auth_mode)
    resolved_token_provider = token_provider
    if auth_provider is not None:
        owner, repo = parse_github_repo_input(repo_input)
        resolved_auth_mode = auth_provider.mode
        resolved_token_provider = auth_provider.token_provider(f"{owner}/{repo}")
    client = GitHubRepoClient(
        api_base_url=api_base_url,
        timeout_s=timeout_s,
        transport=transport,
        token_provider=resolved_token_provider,
        auth_mode=resolved_auth_mode,
        verify=ca_bundle if ca_bundle else None,
    )
    temp_dir_path: Path | None = None
    try:
        target, metadata = client.resolve_target(repo_input, ref=ref)
        temp_dir_path = Path(tempfile.mkdtemp(prefix="repoguard-gh-"))
        archive_path = temp_dir_path / "archive.tar.gz"
        client.download_archive(
            target.owner,
            target.repo,
            target.commit_sha,
            archive_path,
            max_bytes=resolved_limits.max_archive_bytes,
        )
        result = _extract_archive_snapshot(
            archive_path,
            limits=resolved_limits,
            directory=target_dir,
        )
    except SourceFetchError:
        raise
    except ScanError:
        raise
    finally:
        client.close()
        if temp_dir_path is not None:
            try:
                shutil.rmtree(temp_dir_path, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass

    primary = next((item.file_path for item in result.files if item.supported and not item.is_skipped), "")
    primary_hash = next((item.content_hash for item in result.files if item.file_path == primary), "")
    if target_dir is not None:
        has_exact_file = any(item.file_path == target_dir for item in result.files)
        if has_exact_file:
            scope = "file"
            target_scope = "whole_file"
        else:
            scope = "folder"
            target_scope = "folder"
    else:
        scope = "repository"
        target_scope = "repository"
    repo_size = metadata.get("size") if isinstance(metadata, dict) else 0
    try:
        size_kb = max(0, int(repo_size))
    except (TypeError, ValueError):
        size_kb = 0
    return GitHubRepoSource(
        repo=target.full_name,
        project_root=target.full_name,
        revision=target.commit_sha,
        ref=target.ref,
        default_branch=target.default_branch,
        files=result.files,
        primary_file=primary,
        content_hash=primary_hash,
        scope=scope,
        target_scope=target_scope,
        warnings=result.warnings,
        repo_size_kb=size_kb,
        directory=target_dir,
        auth_mode=resolved_auth_mode,
        private=bool(metadata.get("private")) if isinstance(metadata, dict) else False,
    )


def inspect_github_repo(
    repo_input: str,
    *,
    ref: str | None = None,
    directory: str | None = None,
    limits: ScanLimits | None = None,
    api_base_url: str = DEFAULT_GITHUB_API_BASE_URL,
    timeout_s: float = 10.0,
    transport: httpx.BaseTransport | None = None,
    auth_provider: GitHubRepoAuthProvider | None = None,
    auth_mode: str = "public",
    ca_bundle: str | None = None,
) -> dict[str, Any]:
    """仓库信息/文件树/分支预览：不下载源码正文，只返回元数据与分类统计。"""
    resolved_limits = limits or ScanLimits()
    target_dir = validate_repo_subpath(directory)
    resolved_auth_mode = normalize_repo_auth_mode(auth_mode)
    resolved_token_provider: Callable[[], str | None] | None = None
    if auth_provider is not None:
        owner, repo = parse_github_repo_input(repo_input)
        resolved_auth_mode = auth_provider.mode
        resolved_token_provider = auth_provider.token_provider(f"{owner}/{repo}")
    client = GitHubRepoClient(
        api_base_url=api_base_url,
        timeout_s=timeout_s,
        transport=transport,
        token_provider=resolved_token_provider,
        auth_mode=resolved_auth_mode,
        verify=ca_bundle if ca_bundle else None,
    )
    branches: list[dict[str, str]] = []
    try:
        target, metadata = client.resolve_target(repo_input, ref=ref)
        tree_payload = client.get_tree(target.owner, target.repo, target.commit_sha)
        try:
            branches = client.list_branches(target.owner, target.repo)
        except SourceFetchError:
            branches = []
    finally:
        client.close()
    raw_tree = tree_payload.get("tree")
    if not isinstance(raw_tree, list):
        raise SourceFetchError("GITHUB_INVALID_RESPONSE", "GitHub 返回了无效的文件树", status_code=502)
    supported: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    directories: list[str] = []
    total_entries = 0
    for entry in raw_tree:
        if not isinstance(entry, Mapping):
            continue
        entry_type = str(entry.get("type") or "")
        raw_path = entry.get("path")
        if entry_type == "tree" and isinstance(raw_path, str):
            directories.append(raw_path)
            continue
        if entry_type != "blob" or not isinstance(raw_path, str):
            continue
        if not _path_in_directory(raw_path, target_dir):
            continue
        total_entries += 1
        try:
            canonical, path_skip = classify_relative_path(raw_path)
        except ScanError:
            skipped.append(
                {
                    "file_path": raw_path,
                    "supported": False,
                    "skip_reason": "invalid_path",
                    "skip_reason_label": SKIP_REASON_LABELS.get("invalid_path", ""),
                    "size_bytes": 0,
                }
            )
            continue
        size = 0
        try:
            size = max(0, int(entry.get("size") or 0))
        except (TypeError, ValueError):
            size = 0
        if path_skip is not None:
            skipped.append(
                {
                    "file_path": canonical,
                    "supported": False,
                    "skip_reason": path_skip,
                    "skip_reason_label": SKIP_REASON_LABELS.get(path_skip, ""),
                    "size_bytes": size,
                }
            )
            continue
        lowered = canonical.lower()
        if not (lowered.endswith(".java") or lowered.endswith(".xml")):
            skipped.append(
                {
                    "file_path": canonical,
                    "supported": False,
                    "skip_reason": "unsupported",
                    "skip_reason_label": SKIP_REASON_LABELS.get("unsupported", ""),
                    "size_bytes": size,
                }
            )
            continue
        if size > resolved_limits.max_file_bytes:
            skipped.append(
                {
                    "file_path": canonical,
                    "supported": False,
                    "skip_reason": "too_large",
                    "skip_reason_label": SKIP_REASON_LABELS.get("too_large", ""),
                    "size_bytes": size,
                }
            )
            continue
        if len(supported) >= resolved_limits.max_files:
            skipped.append(
                {
                    "file_path": canonical,
                    "supported": False,
                    "skip_reason": "too_many_files",
                    "skip_reason_label": SKIP_REASON_LABELS.get("too_many_files", ""),
                    "size_bytes": size,
                }
            )
            continue
        supported.append(
            {
                "file_path": canonical,
                "supported": True,
                "skip_reason": None,
                "skip_reason_label": "",
                "size_bytes": size,
                "language": "java" if lowered.endswith(".java") else "xml",
            }
        )
    supported.sort(key=lambda item: str(item["file_path"]))
    skipped.sort(key=lambda item: str(item["file_path"]))
    repo_size = metadata.get("size") if isinstance(metadata, dict) else 0
    try:
        size_kb = max(0, int(repo_size))
    except (TypeError, ValueError):
        size_kb = 0
    return {
        "repo": target.full_name,
        "owner": target.owner,
        "name": target.repo,
        "default_branch": target.default_branch,
        "ref": target.ref,
        "commit_sha": target.commit_sha,
        "private": bool(metadata.get("private")) if isinstance(metadata, dict) else False,
        "size_kb": size_kb,
        "directory": target_dir,
        "public_only": resolved_auth_mode == "public",
        "auth_mode": resolved_auth_mode,
        "auth_label": auth_mode_label(resolved_auth_mode),
        "branches": branches,
        "tree": {
            "truncated": bool(tree_payload.get("truncated", False)),
            "total_files": total_entries,
            "supported_count": len(supported),
            "skipped_count": len(skipped),
            "supported_files": supported[: resolved_limits.max_files],
            "skipped_files": skipped[:500],
            "directories": directories[:500],
            "limits": {
                "max_files": resolved_limits.max_files,
                "max_file_bytes": resolved_limits.max_file_bytes,
                "max_total_lines": resolved_limits.max_total_lines,
            },
        },
    }


__all__ = [
    "DEFAULT_GITHUB_API_BASE_URL",
    "GitHubRepoClient",
    "GitHubRepoSource",
    "GitHubRepoTarget",
    "inspect_github_repo",
    "load_github_source",
    "parse_github_repo_input",
    "validate_github_ref",
    "validate_repo_subpath",
]
