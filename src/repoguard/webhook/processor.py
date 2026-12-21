"""T5-2 GitHub Webhook 处理器：验签、过滤、allowlist 与幂等记录（不阻塞、不调 LLM）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from .github import RepositoryAllowlist
from .receipts import WebhookJob
from .security import (
    DELIVERY_HEADER,
    EVENT_HEADER,
    SIGNATURE_HEADER,
    SUPPORTED_PULL_REQUEST_ACTIONS,
    WebhookError,
    build_idempotency_key,
    get_header,
    parse_pull_request_event,
    parse_webhook_json,
    validate_delivery_id,
    verify_signature,
)

logger = logging.getLogger("repoguard.webhook")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_log(value: object, limit: int = 128) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127).strip()
    return cleaned[:limit]


@dataclass(frozen=True)
class WebhookResult:
    status_code: int
    body: dict[str, Any] | None = None


class GitHubWebhookProcessor:
    """处理已读取的原始 webhook 字节；始终先验签再解析 JSON。"""

    def __init__(
        self,
        *,
        secret: str | None,
        allowlist: RepositoryAllowlist,
        receipts: Any,
        skip_draft: bool = True,
        pipeline_config_hash: str = "mvp-v1",
        log: logging.Logger | None = None,
    ) -> None:
        if not isinstance(allowlist, RepositoryAllowlist):
            raise TypeError("allowlist 必须是 RepositoryAllowlist")
        if receipts is None or not hasattr(receipts, "record"):
            raise TypeError("receipts 必须提供 record(job) 方法")
        if not isinstance(skip_draft, bool):
            raise ValueError("skip_draft 必须为布尔值")
        if not isinstance(pipeline_config_hash, str) or not pipeline_config_hash.strip():
            raise ValueError("pipeline_config_hash 不能为空")
        self._secret = secret if isinstance(secret, str) and secret else None
        self._allowlist = allowlist
        self._receipts = receipts
        self._skip_draft = skip_draft
        self._pipeline_config_hash = pipeline_config_hash.strip()
        self._logger = log or logger

    def _log_ignored(self, reason: str, *, delivery_id: str | None, event: str | None, **extra: object) -> None:
        parts = [f"reason={reason}"]
        if event:
            parts.append(f"event={_safe_log(event)}")
        if delivery_id:
            parts.append(f"delivery={_safe_log(delivery_id)}")
        for key, value in extra.items():
            parts.append(f"{key}={_safe_log(value)}")
        self._logger.info("github webhook ignored: %s", " ".join(parts))

    def process(self, *, raw_body: bytes, headers: Mapping[str, str]) -> WebhookResult:
        if not self._secret:
            raise WebhookError(
                503,
                "WEBHOOK_NOT_CONFIGURED",
                "GitHub Webhook 未配置（缺少 REPOGUARD_GITHUB_WEBHOOK_SECRET）",
            )

        event_header = get_header(headers, EVENT_HEADER)
        delivery_header = get_header(headers, DELIVERY_HEADER)
        signature = get_header(headers, SIGNATURE_HEADER)

        # 1) 先验签（原始字节），任何 JSON 解析都在其后。
        if not verify_signature(self._secret, raw_body, signature):
            self._logger.warning(
                "github webhook rejected: reason=invalid_signature event=%s delivery=%s",
                _safe_log(event_header),
                _safe_log(delivery_header),
            )
            raise WebhookError(
                401,
                "INVALID_SIGNATURE",
                "缺少或无效的 X-Hub-Signature-256",
                headers={"WWW-Authenticate": "GitHub-Webhook-Signature"},
            )

        # 2) 验签通过后才解析 JSON。
        payload = parse_webhook_json(raw_body)

        # 3) 事件与 action 过滤。
        if not isinstance(event_header, str) or not event_header.strip():
            raise WebhookError(400, "MISSING_EVENT", "缺少 X-GitHub-Event")
        event_name = event_header.strip().lower()
        if event_name != "pull_request":
            self._log_ignored(
                "unsupported_event",
                delivery_id=delivery_header,
                event=event_name,
            )
            return WebhookResult(204)

        action_raw = payload.get("action")
        if (
            not isinstance(action_raw, str)
            or not action_raw.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in action_raw)
        ):
            raise WebhookError(400, "INVALID_PAYLOAD", "Webhook 缺少合法 action")
        action = action_raw.strip()
        if action not in SUPPORTED_PULL_REQUEST_ACTIONS:
            self._log_ignored(
                "unsupported_action",
                delivery_id=delivery_header,
                event=event_name,
                action=action,
            )
            return WebhookResult(204)

        pr_event = parse_pull_request_event(payload, action)
        if pr_event.draft and self._skip_draft:
            self._log_ignored(
                "draft",
                delivery_id=delivery_header,
                event=event_name,
                action=action,
                repo=pr_event.repo_full_name,
                pr=str(pr_event.pr_number),
            )
            return WebhookResult(204)

        # 4) 仓库 allowlist（空 allowlist fail closed）。
        if not self._allowlist.is_allowed(pr_event.repo_full_name):
            self._log_ignored(
                "repo_not_allowed",
                delivery_id=delivery_header,
                event=event_name,
                action=action,
                repo=pr_event.repo_full_name,
                pr=str(pr_event.pr_number),
            )
            return WebhookResult(204)

        delivery_id = validate_delivery_id(delivery_header)
        idempotency_key = build_idempotency_key(
            pr_event.repo_full_name,
            pr_event.pr_number,
            pr_event.head_sha,
            self._pipeline_config_hash,
        )
        job = WebhookJob(
            delivery_id=delivery_id,
            idempotency_key=idempotency_key,
            repo=pr_event.repo_full_name,
            pr_number=pr_event.pr_number,
            head_sha=pr_event.head_sha,
            base_sha=pr_event.base_sha,
            action=pr_event.action,
            installation_id=pr_event.installation_id,
            sender_login=pr_event.sender_login,
            received_at=_utc_now(),
        )
        inserted = bool(self._receipts.record(job))
        if not inserted:
            self._logger.info(
                "github webhook duplicate: delivery=%s repo=%s pr=%s head=%s",
                _safe_log(job.delivery_id),
                _safe_log(job.repo),
                job.pr_number,
                job.head_sha,
            )
            return WebhookResult(200, job.public_response("duplicate"))
        self._logger.info(
            "github webhook accepted: delivery=%s repo=%s pr=%s head=%s action=%s",
            _safe_log(job.delivery_id),
            _safe_log(job.repo),
            job.pr_number,
            job.head_sha,
            _safe_log(job.action),
        )
        return WebhookResult(202, job.public_response("accepted"))


__all__ = ["GitHubWebhookProcessor", "WebhookResult"]
