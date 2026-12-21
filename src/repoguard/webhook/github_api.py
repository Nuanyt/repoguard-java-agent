"""T5-3 GitHub REST API 客户端：PR 元数据/diff/files 与评论读写。

- 认证复用 :class:`GitHubAppAuth` 的 installation token（仅保存在内存缓存）；
- 429/403（rate limit）/5xx 与网络错误使用指数退避，尊重 ``Retry-After`` 与
  ``X-RateLimit-Reset``；重试次数有上限，统计/错误信息不包含 token 或响应体；
- 只暴露发布器与 Worker 需要的受控字段，不保存响应正文到 SQLite 或日志。
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping

import httpx

from .github import (
    GITHUB_API_VERSION,
    GitHubAppAuth,
    GitHubAppAuthError,
    normalize_repo_full_name,
)

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
DEFAULT_MAX_DIFF_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_FILES = 300
DEFAULT_MAX_COMMENT_PAGES = 20
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_BACKOFF_S = 0.5
DEFAULT_MAX_BACKOFF_S = 60.0
USER_AGENT = "repoguard-github-app/0.1"

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class GitHubAPIError(RuntimeError):
    """GitHub API 调用失败；消息与属性不包含 token、JWT 或响应正文。"""

    def __init__(
        self,
        status_code: int | None,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = str(code)
        self.message = str(message)
        self.retryable = bool(retryable)
        self.retry_after_s = retry_after_s

    def safe_summary(self) -> str:
        status = "none" if self.status_code is None else str(self.status_code)
        return f"github_api:{self.code} status={status} retryable={int(self.retryable)}"


@dataclass(frozen=True)
class PullRequestInfo:
    """PR 当前状态中发布器/Worker 需要的受控字段。"""

    number: int
    repo: str
    head_sha: str
    base_sha: str
    state: str
    draft: bool


@dataclass(frozen=True)
class PullRequestFile:
    """PR changed files 的最小元数据（不携带 patch 原文）。"""

    path: str
    status: str
    additions: int
    deletions: int
    changes: int


def _header(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value)
    return None


def _validate_repo(repo: str) -> str:
    return normalize_repo_full_name(repo)


def _validate_pr_number(pr_number: int) -> int:
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        raise ValueError("pr_number must be a positive integer")
    return pr_number


def _valid_sha(value: Any) -> str:
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value.strip()):
        raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回的 SHA 非法")
    return value.strip().lower()


class GitHubAPIClient:
    """GitHub REST API 最小客户端（安装 token + 重试/退避 + 受控响应）。"""

    def __init__(
        self,
        auth: GitHubAppAuth,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        base_backoff_s: float = DEFAULT_BASE_BACKOFF_S,
        max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
        max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
        max_comment_pages: int = DEFAULT_MAX_COMMENT_PAGES,
    ) -> None:
        if not isinstance(auth, GitHubAppAuth):
            raise TypeError("auth must be a GitHubAppAuth")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        for name, value in (
            ("base_backoff_s", base_backoff_s),
            ("max_backoff_s", max_backoff_s),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0
            ):
                raise ValueError(f"{name} must be a finite non-negative number")
        if float(max_backoff_s) < float(base_backoff_s):
            raise ValueError("max_backoff_s must be >= base_backoff_s")
        for name, value in (
            ("max_diff_bytes", max_diff_bytes),
            ("max_files", max_files),
            ("max_comment_pages", max_comment_pages),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self._auth = auth
        self._client = client
        self._clock = clock
        self._sleep = sleep
        self._max_attempts = max_attempts
        self._base_backoff_s = float(base_backoff_s)
        self._max_backoff_s = float(max_backoff_s)
        self._max_diff_bytes = max_diff_bytes
        self._max_files = max_files
        self._max_comment_pages = max_comment_pages

    @property
    def base_url(self) -> str:
        return self._auth.config.api_base_url.rstrip("/")

    def close(self) -> None:
        """客户端使用调用方注入的连接或无状态短连接，无资源需要释放。"""

    # ------------------------------------------------------------------ HTTP 基础
    def _send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        if self._client is not None:
            return self._client.request(
                method,
                url,
                headers=dict(headers),
                params=dict(params) if params else None,
                json=dict(json_body) if json_body is not None else None,
            )
        with httpx.Client(
            timeout=self._auth.config.http_timeout_s,
            follow_redirects=False,
        ) as client:
            return client.request(
                method,
                url,
                headers=dict(headers),
                params=dict(params) if params else None,
                json=dict(json_body) if json_body is not None else None,
            )

    def _is_retryable(self, status_code: int, headers: Mapping[str, str]) -> bool:
        if status_code == 429 or status_code in _RETRYABLE_STATUS_CODES:
            return True
        if status_code == 403:
            remaining = _header(headers, "x-ratelimit-remaining")
            return remaining == "0" or _header(headers, "retry-after") is not None
        return False

    def _retry_after_seconds(self, headers: Mapping[str, str]) -> float | None:
        raw_retry_after = _header(headers, "retry-after")
        if raw_retry_after is not None and raw_retry_after.strip():
            text = raw_retry_after.strip()
            try:
                seconds = float(text)
            except ValueError:
                seconds = None
            if seconds is not None and math.isfinite(seconds) and seconds >= 0:
                return min(seconds, self._max_backoff_s)
            try:
                parsed = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                parsed = None
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                delta = parsed.timestamp() - float(self._clock())
                if math.isfinite(delta):
                    return min(max(0.0, delta), self._max_backoff_s)
        raw_reset = _header(headers, "x-ratelimit-reset")
        if raw_reset is not None and raw_reset.strip():
            try:
                reset_ts = float(raw_reset.strip())
            except ValueError:
                reset_ts = None
            if reset_ts is not None and math.isfinite(reset_ts):
                delta = reset_ts - float(self._clock())
                return min(max(0.0, delta), self._max_backoff_s)
        return None

    def _delay_for(self, response: httpx.Response, attempt_index: int) -> float:
        retry_after = self._retry_after_seconds(response.headers)
        if retry_after is not None:
            return retry_after
        return min(self._max_backoff_s, self._base_backoff_s * (2 ** attempt_index))

    def _request(
        self,
        method: str,
        path: str,
        *,
        installation_id: int,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        accept: str | None = None,
        expect: tuple[int, ...] = (200,),
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"
        token = self._auth.get_installation_token(installation_id)
        request_headers = {
            "Authorization": f"Bearer {token}",
            "Accept": accept or "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": USER_AGENT,
        }
        if headers:
            request_headers.update(headers)
        if json_body is not None:
            request_headers["Content-Type"] = "application/json"
        attempts = max(1, int(self._max_attempts))
        for attempt in range(attempts):
            try:
                response = self._send(
                    method,
                    url,
                    headers=request_headers,
                    params=params,
                    json_body=json_body,
                )
            except httpx.HTTPError:
                if attempt + 1 >= attempts:
                    raise GitHubAPIError(
                        None,
                        "NETWORK_ERROR",
                        "GitHub API 请求失败（网络错误）",
                        retryable=True,
                    ) from None
                self._sleep(min(self._max_backoff_s, self._base_backoff_s * (2 ** attempt)))
                continue
            status = int(response.status_code)
            if status in expect:
                return response
            retryable = self._is_retryable(status, response.headers)
            if retryable:
                retry_after = self._retry_after_seconds(response.headers)
                if attempt + 1 >= attempts:
                    raise GitHubAPIError(
                        status,
                        "RATE_LIMITED" if status in (403, 429) else "HTTP_ERROR",
                        f"GitHub API 请求失败（HTTP {status}）",
                        retryable=True,
                        retry_after_s=retry_after,
                    )
                self._sleep(self._delay_for(response, attempt))
                continue
            code = {
                401: "UNAUTHORIZED",
                403: "FORBIDDEN",
                404: "NOT_FOUND",
                422: "UNPROCESSABLE",
            }.get(status, "REQUEST_FAILED")
            raise GitHubAPIError(
                status,
                code,
                f"GitHub API 请求失败（HTTP {status}）",
                retryable=False,
            )
        raise GitHubAPIError(
            None,
            "NETWORK_ERROR",
            "GitHub API 请求失败（重试耗尽）",
            retryable=True,
        )  # pragma: no cover - 循环内已覆盖

    def _json_object(self, response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError:
            raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回非法 JSON") from None
        if not isinstance(payload, dict):
            raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回格式非法")
        return payload

    # ------------------------------------------------------------------ PR 读取
    def get_pull_request(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
    ) -> PullRequestInfo:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        response = self._request(
            "GET",
            f"/repos/{normalized_repo}/pulls/{number}",
            installation_id=installation_id,
        )
        payload = self._json_object(response)
        head = payload.get("head")
        base = payload.get("base")
        if not isinstance(head, Mapping) or not isinstance(base, Mapping):
            raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回的 PR 缺少 head/base")
        head_sha = _valid_sha(head.get("sha"))
        base_sha = _valid_sha(base.get("sha"))
        state = payload.get("state")
        if not isinstance(state, str) or not state:
            state = "unknown"
        draft = payload.get("draft", False)
        if not isinstance(draft, bool):
            raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回的 PR draft 非法")
        return PullRequestInfo(
            number=number,
            repo=normalized_repo,
            head_sha=head_sha,
            base_sha=base_sha,
            state=state,
            draft=draft,
        )

    def get_pull_request_diff(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
    ) -> str:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        response = self._request(
            "GET",
            f"/repos/{normalized_repo}/pulls/{number}",
            installation_id=installation_id,
            accept="application/vnd.github.v3.diff",
        )
        content = response.content
        if len(content) > self._max_diff_bytes:
            raise GitHubAPIError(
                413,
                "DIFF_TOO_LARGE",
                f"PR diff 超过限制（最大 {self._max_diff_bytes} 字节）",
                retryable=False,
            )
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError:
            raise GitHubAPIError(None, "INVALID_RESPONSE", "PR diff 不是合法 UTF-8") from None

    # ------------------------------------------------------------------ PR files
    def list_pull_request_files(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
        *,
        per_page: int = 100,
    ) -> list[PullRequestFile]:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        page_size = _validate_pr_number(per_page)
        if page_size > 100:
            raise ValueError("per_page must be <= 100")
        files: list[PullRequestFile] = []
        page = 1
        while len(files) < self._max_files and page <= self._max_comment_pages:
            response = self._request(
                "GET",
                f"/repos/{normalized_repo}/pulls/{number}/files",
                installation_id=installation_id,
                params={"per_page": page_size, "page": page},
            )
            try:
                items = response.json()
            except ValueError:
                raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回非法 JSON") from None
            if not isinstance(items, list):
                raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回格式非法")
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                path = item.get("filename")
                if not isinstance(path, str) or not path:
                    continue
                files.append(
                    PullRequestFile(
                        path=path,
                        status=str(item.get("status") or "unknown"),
                        additions=int(item.get("additions") or 0),
                        deletions=int(item.get("deletions") or 0),
                        changes=int(item.get("changes") or 0),
                    )
                )
                if len(files) >= self._max_files:
                    break
            if len(items) < page_size:
                break
            page += 1
        return files

    # ------------------------------------------------------------------ 评论读取
    def _paginated_objects(
        self,
        path: str,
        *,
        installation_id: int,
        per_page: int = 100,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        limit = max_pages or self._max_comment_pages
        while page <= limit:
            response = self._request(
                "GET",
                path,
                installation_id=installation_id,
                params={"per_page": per_page, "page": page},
            )
            try:
                payload = response.json()
            except ValueError:
                raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回非法 JSON") from None
            if not isinstance(payload, list):
                raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回格式非法")
            for item in payload:
                if isinstance(item, Mapping):
                    items.append(dict(item))
            if len(payload) < per_page:
                break
            page += 1
        return items

    def list_issue_comments(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
    ) -> list[dict[str, Any]]:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        raw_items = self._paginated_objects(
            f"/repos/{normalized_repo}/issues/{number}/comments",
            installation_id=installation_id,
        )
        return [
            {
                "id": item.get("id"),
                "body": item.get("body") if isinstance(item.get("body"), str) else "",
            }
            for item in raw_items
            if isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
        ]

    def list_review_comments(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
    ) -> list[dict[str, Any]]:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        raw_items = self._paginated_objects(
            f"/repos/{normalized_repo}/pulls/{number}/comments",
            installation_id=installation_id,
        )
        return [
            {
                "id": item.get("id"),
                "body": item.get("body") if isinstance(item.get("body"), str) else "",
            }
            for item in raw_items
            if isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
        ]

    # ------------------------------------------------------------------ 评论写入
    def _comment_id(self, response: httpx.Response) -> int:
        payload = self._json_object(response)
        comment_id = payload.get("id")
        if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id < 1:
            raise GitHubAPIError(None, "INVALID_RESPONSE", "GitHub API 返回的评论 ID 非法")
        return comment_id

    def create_issue_comment(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
        body: str,
    ) -> int:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        if not isinstance(body, str) or not body.strip():
            raise ValueError("comment body must be a non-empty string")
        response = self._request(
            "POST",
            f"/repos/{normalized_repo}/issues/{number}/comments",
            installation_id=installation_id,
            json_body={"body": body},
            expect=(201,),
        )
        return self._comment_id(response)

    def update_issue_comment(
        self,
        installation_id: int,
        repo: str,
        comment_id: int,
        body: str,
    ) -> int:
        normalized_repo = _validate_repo(repo)
        if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id < 1:
            raise ValueError("comment_id must be a positive integer")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("comment body must be a non-empty string")
        response = self._request(
            "PATCH",
            f"/repos/{normalized_repo}/issues/comments/{comment_id}",
            installation_id=installation_id,
            json_body={"body": body},
            expect=(200,),
        )
        return self._comment_id(response)

    def create_review_comment(
        self,
        installation_id: int,
        repo: str,
        pr_number: int,
        *,
        body: str,
        commit_id: str,
        path: str,
        line: int,
        side: str = "RIGHT",
    ) -> int:
        normalized_repo = _validate_repo(repo)
        number = _validate_pr_number(pr_number)
        if not isinstance(body, str) or not body.strip():
            raise ValueError("comment body must be a non-empty string")
        try:
            sha = _valid_sha(commit_id)
        except GitHubAPIError:
            raise ValueError("commit_id must be a 40-hex commit SHA") from None
        if not isinstance(path, str) or not path.strip() or any(ord(ch) < 32 for ch in path):
            raise ValueError("path must be a non-empty printable string")
        if isinstance(line, bool) or not isinstance(line, int) or line < 1:
            raise ValueError("line must be a positive integer")
        if side != "RIGHT":
            raise ValueError("side must be RIGHT")
        response = self._request(
            "POST",
            f"/repos/{normalized_repo}/pulls/{number}/comments",
            installation_id=installation_id,
            json_body={
                "body": body,
                "commit_id": sha,
                "path": path,
                "line": line,
                "side": side,
            },
            expect=(201,),
        )
        return self._comment_id(response)


__all__ = [
    "DEFAULT_BASE_BACKOFF_S",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_MAX_BACKOFF_S",
    "DEFAULT_MAX_COMMENT_PAGES",
    "DEFAULT_MAX_DIFF_BYTES",
    "DEFAULT_MAX_FILES",
    "GitHubAPIClient",
    "GitHubAPIError",
    "PullRequestFile",
    "PullRequestInfo",
]
