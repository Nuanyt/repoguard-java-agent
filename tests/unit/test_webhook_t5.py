"""T5-2 Webhook 安全入口：验签顺序、大小上限、事件过滤、allowlist、重放与持久化。"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.webhook import (
    InMemoryWebhookReceiptStore,
    SqliteWebhookReceiptStore,
    WebhookError,
    build_idempotency_key,
    compute_signature,
    read_limited_body,
    verify_signature,
)

SECRET = "whsec_unit_test_secret_value_123456"
ALLOWED_REPO = "octo-org/shop"
BODY_MARKER = "UNIQUE_WEBHOOK_BODY_MARKER_SHOULD_NOT_LOG_OR_STORE"


def _payload(
    *,
    action="opened",
    draft=False,
    repo=ALLOWED_REPO,
    pr_number=7,
    head_sha="b" * 40,
    base_sha="a" * 40,
    installation_id=99,
    sender="alice",
    note=BODY_MARKER,
):
    return {
        "action": action,
        "number": pr_number,
        "pull_request": {
            "number": pr_number,
            "draft": draft,
            "head": {"sha": head_sha},
            "base": {"sha": base_sha},
        },
        "repository": {"full_name": repo},
        "installation": {"id": installation_id},
        "sender": {"login": sender},
        "note": note,
    }


def _body(payload: dict | None = None) -> bytes:
    data = payload if payload is not None else _payload()
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _headers(
    body: bytes,
    *,
    event: str | None = "pull_request",
    delivery: str | None = "delivery-1",
    secret: str = SECRET,
    signature: str | None = None,
    omit_signature: bool = False,
) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if event is not None:
        headers["X-GitHub-Event"] = event
    if delivery is not None:
        headers["X-GitHub-Delivery"] = delivery
    if not omit_signature:
        headers["X-Hub-Signature-256"] = signature if signature is not None else _sign(body, secret)
    return headers


def _settings(**overrides) -> ApiSettings:
    values = {
        "github_webhook_secret": SECRET,
        "github_allowed_repos": (ALLOWED_REPO,),
    }
    values.update(overrides)
    return ApiSettings(**values)


def _client(settings: ApiSettings | None = None, **kwargs):
    if settings is None:
        settings = _settings()
    review_store = kwargs.pop("store", None)
    if review_store is None:
        review_store = InMemoryReviewStore()
    webhook_store = kwargs.pop("webhook_receipt_store", None)
    if webhook_store is None:
        webhook_store = InMemoryWebhookReceiptStore()
    app = create_app(
        settings,
        store=review_store,
        webhook_receipt_store=webhook_store,
        **kwargs,
    )
    return TestClient(app), review_store, webhook_store


def _assert_error(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


def test_valid_webhook_returns_202_records_job_without_running_review():
    client, review_store, webhook_store = _client()
    body = _body()
    response = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery="delivery-valid-1"),
    )
    assert response.status_code == 202, response.text
    data = response.json()
    assert data["status"] == "accepted"
    assert data["delivery_id"] == "delivery-valid-1"
    assert data["repo"] == ALLOWED_REPO
    assert data["pr_number"] == 7
    assert data["head_sha"] == "b" * 40
    assert data["action"] == "opened"
    expected_key = build_idempotency_key(
        ALLOWED_REPO, 7, "b" * 40, "mvp-v1"
    )
    assert data["idempotency_key"] == expected_key
    assert expected_key.startswith("sha256:")

    assert len(webhook_store) == 1
    job = webhook_store.get(expected_key)
    assert job is not None
    assert job.installation_id == 99
    assert job.base_sha == "a" * 40
    assert job.sender_login == "alice"
    assert job.received_at.endswith("Z")

    # Webhook 入口不执行审查/LLM，不产生 review run。
    assert len(review_store) == 0
    assert SECRET not in response.text
    assert BODY_MARKER not in response.text


def test_webhook_replay_returns_200_duplicate_without_duplicate_record():
    client, _, webhook_store = _client()
    body = _body()
    headers = _headers(body, delivery="delivery-replay-1")
    first = client.post("/webhooks/github", content=body, headers=headers)
    assert first.status_code == 202
    assert len(webhook_store) == 1

    # 相同 delivery 重放 -> 200 duplicate。
    second = client.post("/webhooks/github", content=body, headers=headers)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(webhook_store) == 1

    # 攻击者改写 delivery header 重放同一签名 payload：幂等键来自签名 payload，仍判重复。
    renamed = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery="delivery-replay-renamed"),
    )
    assert renamed.status_code == 200
    assert renamed.json()["status"] == "duplicate"
    assert len(webhook_store) == 1

    # 新提交（不同 head SHA）正常接受。
    new_body = _body(_payload(head_sha="c" * 40))
    fresh = client.post(
        "/webhooks/github",
        content=new_body,
        headers=_headers(new_body, delivery="delivery-replay-2"),
    )
    assert fresh.status_code == 202
    assert len(webhook_store) == 2


def test_webhook_signature_failures_are_401_before_json_parsing(caplog):
    client, _, webhook_store = _client()
    body = _body()

    for name, headers in (
        ("missing", _headers(body, omit_signature=True)),
        ("empty", _headers(body, signature="")),
        ("wrong_secret", _headers(body, secret="wrong-secret")),
        ("wrong_prefix", _headers(body, signature="sha1=" + "0" * 64)),
        ("short", _headers(body, signature="sha256=deadbeef")),
    ):
        response = client.post("/webhooks/github", content=body, headers=headers)
        error = _assert_error(response, 401, "INVALID_SIGNATURE")
        assert name
        assert error["message"]
        assert SECRET not in response.text
        assert BODY_MARKER not in response.text
        assert "X-Hub-Signature-256" in error["message"]

    # 篡改 body 但复用旧签名。
    tampered = body.replace(b"alice", b"mallory")
    response = client.post(
        "/webhooks/github",
        content=tampered,
        headers=_headers(body, delivery="delivery-tampered"),
    )
    _assert_error(response, 401, "INVALID_SIGNATURE")
    assert len(webhook_store) == 0

    # 验签在 JSON 解析之前：坏 JSON + 坏签名必须是 401，而不是 400。
    bad_json = b"{not-json " + BODY_MARKER.encode("utf-8")
    bad_sig = client.post(
        "/webhooks/github",
        content=bad_json,
        headers=_headers(bad_json, signature="sha256=" + "0" * 64),
    )
    _assert_error(bad_sig, 401, "INVALID_SIGNATURE")

    # 合法签名下坏 JSON 才是 400 INVALID_PAYLOAD。
    good_sig = client.post(
        "/webhooks/github",
        content=bad_json,
        headers=_headers(bad_json, delivery="delivery-bad-json"),
    )
    error = _assert_error(good_sig, 400, "INVALID_PAYLOAD")
    assert BODY_MARKER not in good_sig.text
    assert "not-json" not in good_sig.text

    # 签名错误日志不包含密钥、签名或请求体正文。
    log_text = caplog.text
    assert SECRET not in log_text
    assert BODY_MARKER not in log_text
    assert "invalid_signature" in log_text


def test_webhook_json_and_payload_validation_after_valid_signature():
    client, _, webhook_store = _client()

    non_object = b'["not", "object"]'
    response = client.post(
        "/webhooks/github",
        content=non_object,
        headers=_headers(non_object, delivery="delivery-non-object"),
    )
    _assert_error(response, 400, "INVALID_PAYLOAD")

    missing_event = _body()
    response = client.post(
        "/webhooks/github",
        content=missing_event,
        headers=_headers(missing_event, event=None, delivery="delivery-no-event"),
    )
    _assert_error(response, 400, "MISSING_EVENT")

    missing_action = _body({k: v for k, v in _payload().items() if k != "action"})
    response = client.post(
        "/webhooks/github",
        content=missing_action,
        headers=_headers(missing_action, delivery="delivery-no-action"),
    )
    _assert_error(response, 400, "INVALID_PAYLOAD")

    invalid_payloads = []
    base = _payload()
    invalid_payloads.append({k: v for k, v in base.items() if k != "repository"})
    invalid_payloads.append({**base, "repository": {"full_name": "bad repo"}})
    invalid_payloads.append({**base, "number": 0})
    invalid_payloads.append({**base, "number": "7"})
    invalid_payloads.append({**base, "pull_request": {**base["pull_request"], "number": 8}})
    invalid_payloads.append(
        {**base, "pull_request": {**base["pull_request"], "head": {"sha": "xyz"}}}
    )
    invalid_payloads.append(
        {**base, "pull_request": {**base["pull_request"], "base": {"sha": "a" * 39}}}
    )
    invalid_payloads.append(
        {**base, "pull_request": {**base["pull_request"], "draft": "false"}}
    )
    invalid_payloads.append({**base, "installation": {}})
    invalid_payloads.append({**base, "installation": {"id": 0}})
    for index, payload in enumerate(invalid_payloads):
        body = _body(payload)
        response = client.post(
            "/webhooks/github",
            content=body,
            headers=_headers(body, delivery=f"delivery-invalid-{index}"),
        )
        _assert_error(response, 400, "INVALID_PAYLOAD")
        assert BODY_MARKER not in response.text
    assert len(webhook_store) == 0

    body = _body()
    missing_delivery = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery=None),
    )
    _assert_error(missing_delivery, 400, "MISSING_DELIVERY")
    bad_delivery = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery="bad delivery\nvalue"),
    )
    _assert_error(bad_delivery, 400, "INVALID_DELIVERY")
    assert len(webhook_store) == 0


def test_webhook_body_size_limit_returns_413_before_reading():
    body = _body()
    limit = len(body) // 2
    client, _, webhook_store = _client(_settings(github_webhook_max_bytes=limit))
    response = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery="delivery-too-large"),
    )
    error = _assert_error(response, 413, "WEBHOOK_TOO_LARGE")
    assert error["details"] == {"max_webhook_bytes": limit}
    assert BODY_MARKER not in response.text
    assert len(webhook_store) == 0


@pytest.mark.asyncio
async def test_read_limited_body_enforces_stream_limit_without_content_length():
    payload = b"x" * 600

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/webhooks/github",
            "headers": [],
        },
        receive,
    )
    with pytest.raises(WebhookError) as excinfo:
        await read_limited_body(request, 512)
    assert excinfo.value.status_code == 413
    assert excinfo.value.code == "WEBHOOK_TOO_LARGE"
    assert excinfo.value.details == {"max_webhook_bytes": 512}

    async def receive_bad_length():
        return {"type": "http.request", "body": b"", "more_body": False}

    bad_request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/webhooks/github",
            "headers": [(b"content-length", b"not-an-int")],
        },
        receive_bad_length,
    )
    with pytest.raises(WebhookError) as excinfo:
        await read_limited_body(bad_request, 512)
    assert excinfo.value.status_code == 400
    assert excinfo.value.code == "INVALID_CONTENT_LENGTH"

    async def receive_ok():
        return {"type": "http.request", "body": b"ok", "more_body": False}

    ok_request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/webhooks/github",
            "headers": [(b"content-length", b"2")],
        },
        receive_ok,
    )
    assert await read_limited_body(ok_request, 512) == b"ok"


def test_webhook_ignores_unsupported_event_action_and_draft_and_logs(caplog):
    caplog.set_level("INFO", logger="repoguard.webhook")
    client, _, webhook_store = _client()

    body = _body()
    push = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, event="push", delivery="delivery-push"),
    )
    assert push.status_code == 204
    assert push.text == ""

    closed_body = _body(_payload(action="closed"))
    closed = client.post(
        "/webhooks/github",
        content=closed_body,
        headers=_headers(closed_body, delivery="delivery-closed"),
    )
    assert closed.status_code == 204

    draft_body = _body(_payload(action="opened", draft=True))
    draft = client.post(
        "/webhooks/github",
        content=draft_body,
        headers=_headers(draft_body, delivery="delivery-draft"),
    )
    assert draft.status_code == 204

    # ready_for_review 且非草稿（GitHub 实际载荷常见形态）正常接受。
    ready_body = _body(_payload(action="ready_for_review", draft=False))
    ready = client.post(
        "/webhooks/github",
        content=ready_body,
        headers=_headers(ready_body, delivery="delivery-ready"),
    )
    assert ready.status_code == 202
    assert len(webhook_store) == 1

    log_text = caplog.text
    assert "unsupported_event" in log_text and "event=push" in log_text
    assert "unsupported_action" in log_text and "action=closed" in log_text
    assert "reason=draft" in log_text
    assert "github webhook accepted" in log_text
    assert SECRET not in log_text
    assert BODY_MARKER not in log_text
    assert _sign(body) not in log_text


def test_webhook_repository_allowlist_is_fail_closed_and_case_insensitive(caplog):
    caplog.set_level("INFO", logger="repoguard.webhook")
    client, _, webhook_store = _client()

    denied_body = _body(_payload(repo="evil-org/shop"))
    denied = client.post(
        "/webhooks/github",
        content=denied_body,
        headers=_headers(denied_body, delivery="delivery-denied"),
    )
    assert denied.status_code == 204
    assert len(webhook_store) == 0
    assert "repo_not_allowed" in caplog.text
    assert "evil-org/shop" in caplog.text
    assert BODY_MARKER not in caplog.text

    # 空 allowlist 拒绝所有仓库。
    empty_client, _, empty_store = _client(_settings(github_allowed_repos=()))
    body = _body()
    empty = empty_client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery="delivery-empty"),
    )
    assert empty.status_code == 204
    assert len(empty_store) == 0

    # 大小写不敏感匹配允许仓库。
    mixed_client, _, mixed_store = _client(_settings(github_allowed_repos=("Octo-Org/Shop",)))
    mixed_body = _body(_payload(repo="OCTO-ORG/SHOP"))
    mixed = mixed_client.post(
        "/webhooks/github",
        content=mixed_body,
        headers=_headers(mixed_body, delivery="delivery-mixed"),
    )
    assert mixed.status_code == 202
    assert mixed.json()["repo"] == "octo-org/shop"
    assert len(mixed_store) == 1


def test_webhook_requires_secret_configuration_and_does_not_use_api_key_auth():
    body = _body()
    headers = _headers(body, delivery="delivery-no-secret")
    unconfigured, _, unconfigured_store = _client(
        ApiSettings(api_key="api-key-should-not-auth-webhook", github_allowed_repos=(ALLOWED_REPO,))
    )
    response = unconfigured.post("/webhooks/github", content=body, headers=headers)
    _assert_error(response, 503, "WEBHOOK_NOT_CONFIGURED")
    assert len(unconfigured_store) == 0
    assert "api-key-should-not-auth-webhook" not in response.text

    # 配置 Webhook secret 后无需 X-API-Key（GitHub 使用签名鉴权）。
    configured, _, configured_store = _client(_settings(api_key="review-api-key"))
    ok = configured.post("/webhooks/github", content=body, headers=headers)
    assert ok.status_code == 202
    assert len(configured_store) == 1

    health = configured.get("/health").json()
    assert health["github"] == {
        "app_configured": False,
        "webhook_configured": True,
        "allowlist_size": 1,
    }
    assert SECRET not in json.dumps(health)
    assert "review-api-key" not in json.dumps(health)


def test_webhook_receipts_persist_in_sqlite_across_restart_and_store_no_body(tmp_path):
    db_path = tmp_path / "webhook.db"
    settings = _settings(db_path=str(db_path))
    body = _body(_payload(head_sha="d" * 40, note=BODY_MARKER))

    with TestClient(create_app(settings)) as first:
        created = first.post(
            "/webhooks/github",
            content=body,
            headers=_headers(body, delivery="delivery-sqlite-1"),
        )
        assert created.status_code == 202, created.text

    # 模拟服务重启：同一 SQLite 文件仍能识别重放。
    with TestClient(create_app(settings)) as second:
        replay = second.post(
            "/webhooks/github",
            content=body,
            headers=_headers(body, delivery="delivery-sqlite-1"),
        )
        assert replay.status_code == 200
        assert replay.json()["status"] == "duplicate"

        new_body = _body(_payload(head_sha="e" * 40, note=BODY_MARKER))
        fresh = second.post(
            "/webhooks/github",
            content=new_body,
            headers=_headers(new_body, delivery="delivery-sqlite-2"),
        )
        assert fresh.status_code == 202

    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT * FROM webhook_deliveries ORDER BY id ASC"
        ).fetchall()
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(webhook_deliveries)").fetchall()
        }
    assert len(rows) == 2
    assert rows[0]["delivery_id"] == "delivery-sqlite-1"
    assert rows[0]["repo"] == ALLOWED_REPO
    assert rows[0]["head_sha"] == "d" * 40
    assert rows[0]["installation_id"] == 99
    assert rows[1]["delivery_id"] == "delivery-sqlite-2"
    assert not {"payload", "body", "raw_body", "diff_text"} & columns

    invoice_store = SqliteWebhookReceiptStore(db_path)
    try:
        assert invoice_store.count() == 2
        invoice_store.clear()
        assert invoice_store.count() == 0
    finally:
        invoice_store.close()

    # 重放记录与原始正文都不应出现在 DB 文件中。
    db_bytes = db_path.read_bytes()
    assert BODY_MARKER.encode("utf-8") not in db_bytes


def test_signature_helpers_are_constant_time_shape_and_handle_edge_cases():
    body = b'{"ok":true}'
    signature = compute_signature(SECRET, body)
    assert signature.startswith("sha256=")
    assert verify_signature(SECRET, body, signature) is True
    assert verify_signature(SECRET, body, "  " + signature + "  ") is True
    assert verify_signature(SECRET, body, signature.upper()) is False
    assert verify_signature(SECRET, body + b" ", signature) is False
    assert verify_signature(SECRET, body, None) is False
    assert verify_signature(SECRET, body, "sha256=é" * 16) is False
    assert verify_signature("", body, signature) is False
    assert verify_signature(SECRET, bytearray(body), signature) is True
    with pytest.raises(ValueError):
        compute_signature("", body)
    with pytest.raises(TypeError):
        compute_signature(SECRET, "not-bytes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_idempotency_key(ALLOWED_REPO, 0, "a" * 40, "mvp-v1")
    with pytest.raises(ValueError):
        build_idempotency_key(ALLOWED_REPO, 1, "short", "mvp-v1")
    with pytest.raises(ValueError):
        build_idempotency_key(ALLOWED_REPO, 1, "a" * 40, " ")
