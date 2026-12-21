"""T5-2 Webhook 安全校验：原始字节 HMAC、请求体上限、事件解析与幂等键。

固定处理顺序：读取原始 body（带上限）→ 校验 ``X-Hub-Signature-256`` →
才允许 JSON 解析 → 事件/动作/仓库过滤 → 记录 delivery。任何失败都不回显
请求体、签名或密钥。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from .github import normalize_repo_full_name

SIGNATURE_HEADER = "X-Hub-Signature-256"
EVENT_HEADER = "X-GitHub-Event"
DELIVERY_HEADER = "X-GitHub-Delivery"

SUPPORTED_PULL_REQUEST_ACTIONS = frozenset(
    {"opened", "synchronize", "reopened", "ready_for_review"}
)
SUPPORTED_ISSUE_COMMENT_ACTIONS = frozenset({"created"})
MAX_ISSUE_COMMENT_BODY_CHARS = 65536
DEFAULT_WEBHOOK_MAX_BYTES = 5 * 1024 * 1024

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_DELIVERY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class WebhookError(Exception):
    """Webhook 入口的可映射 HTTP 错误（统一错误包络）。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Any | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = details
        self.headers = dict(headers) if headers else None


def get_header(headers: Mapping[str, str], name: str) -> str | None:
    """大小写不敏感读取单个请求头（兼容 Starlette Headers 与普通 dict）。"""
    if headers is None:
        return None
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return value
    return None


def compute_signature(secret: str, body: bytes) -> str:
    """计算 GitHub 风格的 ``sha256=<hex>`` HMAC-SHA256 签名。"""
    if not isinstance(secret, str) or not secret:
        raise ValueError("webhook secret 不能为空")
    if not isinstance(body, (bytes, bytearray)):
        raise TypeError("body 必须是 bytes")
    digest = hmac.new(secret.encode("utf-8"), bytes(body), hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """常量时间校验 ``X-Hub-Signature-256``；缺失/格式错误/不匹配均返回 False。"""
    if not isinstance(secret, str) or not secret:
        return False
    if not isinstance(body, (bytes, bytearray)):
        return False
    if not isinstance(header, str):
        return False
    candidate = header.strip()
    if not candidate.startswith("sha256="):
        return False
    expected = compute_signature(secret, bytes(body))
    return hmac.compare_digest(expected.encode("ascii"), candidate.encode("utf-8"))


async def read_limited_body(request: Any, max_bytes: int) -> bytes:
    """在读取/缓存前检查 Content-Length，并在流式读取时累计强制上限。"""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("max_bytes 必须为正整数")
    headers = getattr(request, "headers", {})
    content_length = get_header(headers, "content-length")
    if content_length is not None:
        try:
            declared = int(str(content_length).strip())
        except (TypeError, ValueError):
            raise WebhookError(400, "INVALID_CONTENT_LENGTH", "Content-Length 非法") from None
        if declared < 0:
            raise WebhookError(400, "INVALID_CONTENT_LENGTH", "Content-Length 非法")
        if declared > max_bytes:
            raise WebhookError(
                413,
                "WEBHOOK_TOO_LARGE",
                f"Webhook 请求体超过限制（最大 {max_bytes} 字节）",
                details={"max_webhook_bytes": max_bytes},
            )
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise WebhookError(
                413,
                "WEBHOOK_TOO_LARGE",
                f"Webhook 请求体超过限制（最大 {max_bytes} 字节）",
                details={"max_webhook_bytes": max_bytes},
            )
        chunks.append(bytes(chunk))
    return b"".join(chunks)


def parse_webhook_json(raw_body: bytes) -> dict[str, Any]:
    """验签通过后才调用的 JSON 解析；错误信息不回显正文。"""
    try:
        text = raw_body.decode("utf-8")
    except (UnicodeDecodeError, AttributeError):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 请求体不是合法 UTF-8 JSON") from None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 请求体不是合法 JSON") from None
    if not isinstance(payload, dict):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 载荷必须为 JSON 对象")
    return payload


def validate_delivery_id(value: str | None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WebhookError(400, "MISSING_DELIVERY", "缺少 X-GitHub-Delivery")
    cleaned = value.strip()
    if not _DELIVERY_RE.fullmatch(cleaned):
        raise WebhookError(400, "INVALID_DELIVERY", "X-GitHub-Delivery 格式非法")
    return cleaned


def _valid_sha(value: Any) -> str:
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value.strip()):
        raise ValueError("invalid commit sha")
    return value.strip().lower()


@dataclass(frozen=True)
class PullRequestEvent:
    """从已验签 payload 中提取的受控字段（不含任意源码/正文内容）。"""

    action: str
    repo_full_name: str
    pr_number: int
    head_sha: str
    base_sha: str
    draft: bool
    installation_id: int
    sender_login: str | None = None


def parse_pull_request_event(payload: Mapping[str, Any], action: str) -> PullRequestEvent:
    """严格解析 pull_request webhook 载荷；不合法时抛出 WebhookError(400)。"""
    if not isinstance(payload, Mapping):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 载荷必须为 JSON 对象")
    pull_request = payload.get("pull_request")
    repository = payload.get("repository")
    installation = payload.get("installation")
    if not all(isinstance(item, Mapping) for item in (pull_request, repository, installation)):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 缺少 pull_request/repository/installation")

    try:
        repo_full_name = normalize_repo_full_name(repository.get("full_name"))
    except ValueError:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook repository.full_name 非法") from None

    number = payload.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook PR number 非法")
    pr_number = pull_request.get("number")
    if pr_number is not None:
        if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number != number:
            raise WebhookError(400, "INVALID_PAYLOAD", "Webhook pull_request.number 与 number 不一致")

    head = pull_request.get("head")
    base = pull_request.get("base")
    if not isinstance(head, Mapping) or not isinstance(base, Mapping):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 缺少 PR head/base")
    try:
        head_sha = _valid_sha(head.get("sha"))
        base_sha = _valid_sha(base.get("sha"))
    except ValueError:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook PR head/base SHA 非法") from None

    draft = pull_request.get("draft", False)
    if not isinstance(draft, bool):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook pull_request.draft 必须为布尔值")

    installation_id = installation.get("id")
    if (
        isinstance(installation_id, bool)
        or not isinstance(installation_id, int)
        or installation_id < 1
    ):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook installation.id 非法")

    sender_login: str | None = None
    sender = payload.get("sender")
    if isinstance(sender, Mapping):
        login = sender.get("login")
        if (
            isinstance(login, str)
            and login.strip()
            and len(login.strip()) <= 100
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in login)
        ):
            sender_login = login.strip()

    return PullRequestEvent(
        action=action,
        repo_full_name=repo_full_name,
        pr_number=number,
        head_sha=head_sha,
        base_sha=base_sha,
        draft=draft,
        installation_id=installation_id,
        sender_login=sender_login,
    )


@dataclass(frozen=True)
class IssueCommentEvent:
    """从已验签 ``issue_comment`` payload 提取的受控字段（PR 评论指令反馈）。"""

    action: str
    repo_full_name: str
    pr_number: int
    comment_id: int
    body: str
    author_login: str
    author_association: str
    installation_id: int


def _safe_login(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.strip()) > 100
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value.strip())
    ):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook comment.user.login 非法")
    return value.strip()


def parse_issue_comment_event(payload: Mapping[str, Any], action: str) -> IssueCommentEvent:
    """严格解析 PR 的 ``issue_comment`` webhook 载荷；不合法时抛 WebhookError(400)。"""
    if not isinstance(payload, Mapping):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 载荷必须为 JSON 对象")
    issue = payload.get("issue")
    comment = payload.get("comment")
    repository = payload.get("repository")
    installation = payload.get("installation")
    if not all(
        isinstance(item, Mapping) for item in (issue, comment, repository, installation)
    ):
        raise WebhookError(
            400, "INVALID_PAYLOAD", "Webhook 缺少 issue/comment/repository/installation"
        )
    if not isinstance(issue.get("pull_request"), Mapping):
        raise WebhookError(400, "INVALID_PAYLOAD", "issue_comment 不是 PR 评论")
    try:
        repo_full_name = normalize_repo_full_name(repository.get("full_name"))
    except ValueError:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook repository.full_name 非法") from None

    number = issue.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook issue.number 非法")
    comment_id = comment.get("id")
    if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id < 1:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook comment.id 非法")
    body = comment.get("body")
    if not isinstance(body, str) or len(body) > MAX_ISSUE_COMMENT_BODY_CHARS:
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook comment.body 非法")
    user = comment.get("user")
    if not isinstance(user, Mapping):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook comment.user 缺失")
    author_login = _safe_login(user.get("login"))
    association = comment.get("author_association")
    if (
        not isinstance(association, str)
        or not association.strip()
        or len(association.strip()) > 64
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in association.strip())
    ):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook comment.author_association 非法")
    installation_id = installation.get("id")
    if (
        isinstance(installation_id, bool)
        or not isinstance(installation_id, int)
        or installation_id < 1
    ):
        raise WebhookError(400, "INVALID_PAYLOAD", "Webhook installation.id 非法")

    return IssueCommentEvent(
        action=action,
        repo_full_name=repo_full_name,
        pr_number=number,
        comment_id=comment_id,
        body=body,
        author_login=author_login,
        author_association=association.strip().upper(),
        installation_id=installation_id,
    )


def build_idempotency_key(
    repo_full_name: str,
    pr_number: int,
    head_sha: str,
    config_hash: str,
) -> str:
    """生成与提交绑定的幂等键（签名 payload 内字段，不依赖可伪造 header）。"""
    repo = normalize_repo_full_name(repo_full_name)
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        raise ValueError("pr_number 必须为正整数")
    sha = _valid_sha(head_sha)
    if not isinstance(config_hash, str) or not config_hash.strip():
        raise ValueError("config_hash 不能为空")
    raw = f"{repo}|{pr_number}|{sha}|{config_hash.strip()}"
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_WEBHOOK_MAX_BYTES",
    "DELIVERY_HEADER",
    "EVENT_HEADER",
    "IssueCommentEvent",
    "MAX_ISSUE_COMMENT_BODY_CHARS",
    "PullRequestEvent",
    "SIGNATURE_HEADER",
    "SUPPORTED_ISSUE_COMMENT_ACTIONS",
    "SUPPORTED_PULL_REQUEST_ACTIONS",
    "WebhookError",
    "build_idempotency_key",
    "compute_signature",
    "get_header",
    "parse_issue_comment_event",
    "parse_pull_request_event",
    "parse_webhook_json",
    "read_limited_body",
    "validate_delivery_id",
    "verify_signature",
]
