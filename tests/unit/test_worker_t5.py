"""T5-3 持久化任务队列、GitHub API 客户端与 Worker 离线测试。"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from repoguard.agents import OfflineStubBackend
from repoguard.api import ApiSettings, SqliteReviewStore, create_app, load_api_settings
from repoguard.cli import app
from repoguard.webhook import (
    GitHubAPIClient,
    GitHubAPIError,
    GitHubAppAuth,
    InMemoryJobQueue,
    SqliteJobQueue,
    SqliteWebhookReceiptStore,
    WebhookJob,
    ReviewWorker,
    WorkerResult,
    build_idempotency_key,
)

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
FIXED_NOW = 1_800_000_000.0
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
REPO = "octo-org/shop"
SECRET = "whsec_worker_test_secret_123456"
TOKEN = "ghs_worker_test_secret_token_123"
BODY_MARKER = "UNIQUE_WORKER_BODY_MARKER_SHOULD_NOT_LEAK"


class FakeClock:
    def __init__(self, now: float = FIXED_NOW) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class StaticAuth(GitHubAppAuth):
    """仅用于注入固定 installation token，避免每个测试重复生成 RSA 密钥。"""

    def __init__(self, base_url: str = "https://api.github.test") -> None:
        self._config = SimpleNamespace(api_base_url=base_url, http_timeout_s=5.0)

    def get_installation_token(self, installation_id: int) -> str:
        return TOKEN


def _job(key: str = "1", *, head: str | None = None, pr_number: int = 7) -> WebhookJob:
    sha = head or hashlib.sha1(f"head-{key}".encode("utf-8")).hexdigest()
    return WebhookJob(
        delivery_id=f"delivery-{key}",
        idempotency_key=build_idempotency_key(REPO, pr_number, sha, "mvp-v1"),
        repo=REPO,
        pr_number=pr_number,
        head_sha=sha,
        base_sha=BASE_SHA,
        action="opened",
        installation_id=99,
        sender_login="alice",
        received_at="2026-12-21T00:00:00Z",
    )


def _api(
    handler,
    *,
    clock: FakeClock | None = None,
    sleeps: list[float] | None = None,
    **kwargs,
):
    clock = clock or FakeClock()
    sleeps = sleeps if sleeps is not None else []
    client = httpx.Client(transport=httpx.MockTransport(handler))
    params = {
        "max_attempts": 3,
        "base_backoff_s": 1.0,
        "max_backoff_s": 30.0,
    }
    params.update(kwargs)
    api = GitHubAPIClient(
        StaticAuth(),
        client=client,
        clock=clock,
        sleep=sleeps.append,
        **params,
    )
    return api, client, sleeps


def _webhook_payload(*, head_sha: str = "d" * 40, delivery_repo: str = REPO) -> dict:
    return {
        "action": "opened",
        "number": 7,
        "pull_request": {
            "number": 7,
            "draft": False,
            "head": {"sha": head_sha},
            "base": {"sha": BASE_SHA},
        },
        "repository": {"full_name": delivery_repo},
        "installation": {"id": 99},
        "sender": {"login": "alice"},
        "note": BODY_MARKER,
    }


def _signed_request(payload: dict, *, delivery: str) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = "sha256=" + hmac.new(SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": signature,
    }
    return body, headers


# --------------------------------------------------------------------------- queue/tests
def test_webhook_enqueues_single_job_atomically_across_duplicates_and_restart(tmp_path):
    db_path = tmp_path / "queue.db"
    settings = ApiSettings(
        db_path=str(db_path),
        github_webhook_secret=SECRET,
        github_allowed_repos=(REPO,),
    )
    payload = _webhook_payload()
    body, headers = _signed_request(payload, delivery="delivery-1")

    with TestClient(create_app(settings)) as client:
        accepted = client.post("/webhooks/github", content=body, headers=headers)
        assert accepted.status_code == 202, accepted.text
        replay = client.post("/webhooks/github", content=body, headers=headers)
        assert replay.status_code == 200
        assert replay.json()["status"] == "duplicate"
        renamed = client.post(
            "/webhooks/github",
            content=body,
            headers={**headers, "X-GitHub-Delivery": "delivery-renamed"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["status"] == "duplicate"

        new_payload = _webhook_payload(head_sha="e" * 40)
        new_body, new_headers = _signed_request(new_payload, delivery="delivery-2")
        fresh = client.post("/webhooks/github", content=new_body, headers=new_headers)
        assert fresh.status_code == 202, fresh.text

        assert client.app.state.job_queue.count() == 2

    queue = SqliteJobQueue(db_path)
    try:
        jobs = queue.list_jobs()
        assert [job.status for job in jobs] == ["queued", "queued"]
        first = jobs[0]
        assert first.delivery_id == "delivery-1"
        assert first.idempotency_key == build_idempotency_key(REPO, 7, "d" * 40, "mvp-v1")
        assert first.repo == REPO and first.pr_number == 7
        assert first.head_sha == "d" * 40 and first.base_sha == BASE_SHA
        assert first.action == "opened" and first.installation_id == 99
        assert first.sender_login == "alice"
        assert first.attempts == 0 and first.locked_at is None and first.locked_by is None
        assert first.last_error is None and first.run_id is None
        assert first.available_at == first.created_at == first.updated_at
        assert queue.get_job(first.id) == first
        assert queue.get_by_idempotency_key(first.idempotency_key) == first
        assert queue.get_job(9999) is None
        assert queue.get_by_idempotency_key("missing") is None
        assert queue.count("queued") == 2 and queue.count("running") == 0
        with pytest.raises(ValueError):
            queue.list_jobs("bogus")
        with pytest.raises(ValueError):
            queue.count("bogus")
    finally:
        queue.close()

    receipts = SqliteWebhookReceiptStore(db_path)
    try:
        assert receipts.count() == 2
    finally:
        receipts.close()


def test_sqlite_queue_concurrent_claim_never_double_claims(tmp_path):
    db_path = tmp_path / "concurrent.db"
    clock = FakeClock()
    queue = SqliteJobQueue(db_path, max_attempts=3, lease_timeout_s=60, clock=clock)
    try:
        for index in range(10):
            assert queue.record(_job(f"c{index}")) is True
        barrier = threading.Barrier(4)
        results = []
        errors: list[Exception] = []
        guard = threading.Lock()

        def consume(worker_index: int) -> None:
            try:
                barrier.wait(timeout=5)
                claimed = []
                while True:
                    job = queue.claim(f"worker-{worker_index}", now=clock())
                    if job is None:
                        break
                    claimed.append(job)
                with guard:
                    results.extend(claimed)
            except Exception as exc:  # pragma: no cover - 失败时帮助定位
                with guard:
                    errors.append(exc)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(consume, index) for index in range(4)]
            for future in futures:
                future.result(timeout=20)

        assert errors == []
        ids = [job.id for job in results]
        assert len(ids) == 10
        assert sorted(ids) == list(range(1, 11))
        for job in results:
            assert job.status == "running"
            assert job.attempts == 1
            assert job.locked_at is not None
            assert job.locked_by is not None and job.locked_by.startswith("worker-")
        assert queue.count("running") == 10
        assert queue.count("queued") == 0
    finally:
        queue.close()


def test_queue_reclaims_expired_lease_recovers_after_restart_and_stops_at_max_attempts(tmp_path):
    db_path = tmp_path / "lease.db"
    clock = FakeClock()
    queue_one = SqliteJobQueue(db_path, max_attempts=3, lease_timeout_s=30, clock=clock)
    assert queue_one.record(_job("lease-a")) is True
    queue_one.close()

    # 重启后的新实例仍能领取 queued 任务。
    queue_two = SqliteJobQueue(db_path, max_attempts=3, lease_timeout_s=30, clock=clock)
    try:
        first = queue_two.claim("worker-a", now=clock())
        assert first is not None and first.attempts == 1
        assert first.locked_by == "worker-a"

        # 租约未过期时其他 worker 无法领取。
        assert queue_two.claim("worker-b", now=clock()) is None

        clock.advance(30)
        second = queue_two.claim("worker-b", now=clock())
        assert second is not None
        assert second.id == first.id
        assert second.attempts == 2 and second.locked_by == "worker-b"
        assert second.last_error == "lease_timeout"

        clock.advance(30)
        third = queue_two.claim("worker-c", now=clock())
        assert third is not None and third.attempts == 3

        clock.advance(30)
        assert queue_two.reclaim_expired(now=clock()) == 1
        failed = queue_two.get_job(first.id)
        assert failed is not None
        assert failed.status == "failed"
        assert failed.attempts == 3
        assert failed.last_error == "lease_timeout"
        assert queue_two.claim("worker-d", now=clock()) is None
    finally:
        queue_two.close()

    queue_three = SqliteJobQueue(db_path, max_attempts=3, lease_timeout_s=30, clock=clock)
    try:
        assert queue_three.record(_job("lease-b")) is True
        recovered = queue_three.claim("worker-e", now=clock())
        assert recovered is not None
        assert recovered.delivery_id == "delivery-lease-b"
        assert recovered.attempts == 1
    finally:
        queue_three.close()


def test_in_memory_queue_retry_backoff_completion_and_validation():
    clock = FakeClock()
    queue = InMemoryJobQueue(
        max_attempts=3,
        lease_timeout_s=60,
        retry_base_delay_s=10,
        clock=clock,
    )
    assert queue.available is True
    job = _job("retry")
    assert queue.record(job) is True
    assert queue.record(job) is False
    assert queue.get_by_idempotency_key(job.idempotency_key) is not None
    assert queue.get_by_idempotency_key("") is None
    assert queue.get_job(999) is None

    claimed = queue.claim("w1", now=clock())
    assert claimed is not None and claimed.attempts == 1
    retried = queue.requeue_or_fail(claimed.id, "first_error", now=clock())
    assert retried is not None and retried.status == "queued"
    assert retried.last_error == "first_error"
    clock.advance(9)
    assert queue.claim("w1", now=clock()) is None
    clock.advance(1)
    second = queue.claim("w1", now=clock())
    assert second is not None and second.attempts == 2
    assert queue.requeue_or_fail(second.id, "second_error", now=clock()).status == "queued"
    clock.advance(19)
    assert queue.claim("w1", now=clock()) is None
    clock.advance(1)
    third = queue.claim("w1", now=clock())
    assert third is not None and third.attempts == 3
    failed = queue.requeue_or_fail(third.id, "third_error", now=clock())
    assert failed is not None and failed.status == "failed" and failed.last_error == "third_error"
    assert queue.claim("w1", now=clock()) is None
    assert queue.requeue_or_fail(999, "x") is None
    assert queue.mark_failed(999, "x") is None
    assert queue.mark_superseded(999) is None
    assert queue.complete(999) is None

    # complete / mark_failed / mark_superseded / clear 与事务一致。
    assert queue.record(_job("done")) is True
    done = queue.claim("w1", now=clock())
    completed = queue.complete(done.id, run_id="run-1", now=clock())
    assert completed is not None
    assert completed.status == "succeeded" and completed.run_id == "run-1"
    assert completed.last_error is None and completed.locked_at is None
    assert queue.record(_job("super")) is True
    super_job = queue.claim("w1", now=clock())
    superseded = queue.mark_superseded(super_job.id, "head_changed", run_id="run-2", now=clock())
    assert superseded is not None
    assert superseded.status == "superseded" and superseded.run_id == "run-2"
    assert queue.count("superseded") == 1
    assert queue.count() == 3
    assert len(queue) == 3
    assert queue.reclaim_expired(now=clock()) == 0
    with pytest.raises(ValueError):
        queue.list_jobs("bogus")
    queue.clear()
    assert len(queue) == 0
    queue.close()

    for kwargs in (
        {"max_attempts": 0},
        {"lease_timeout_s": 0},
        {"retry_base_delay_s": -1},
    ):
        with pytest.raises(ValueError):
            InMemoryJobQueue(**kwargs)
    with pytest.raises(TypeError):
        queue.record("not-a-job")  # type: ignore[arg-type]
    memory_queue = SqliteJobQueue(":memory:")  # noqa: S103
    try:
        with pytest.raises(TypeError):
            memory_queue.record("not-a-job")  # type: ignore[arg-type]
    finally:
        memory_queue.close()


def test_sqlite_queue_terminal_updates_validation_and_clear(tmp_path):
    db_path = tmp_path / "states.db"
    clock = FakeClock()
    queue = SqliteJobQueue(
        db_path, max_attempts=2, lease_timeout_s=10, retry_base_delay_s=10, clock=clock
    )
    try:
        assert queue.available is True
        queue.record(_job("done"))
        claimed = queue.claim("w", now=clock())
        completed = queue.complete(claimed.id, run_id="run-x", now=clock())
        assert completed is not None
        assert completed.status == "succeeded" and completed.run_id == "run-x"
        assert queue.complete(999, now=clock()) is None

        queue.record(_job("failed"))
        claimed = queue.claim("w", now=clock())
        failed = queue.mark_failed(claimed.id, "bad_diff", run_id="run-y", now=clock())
        assert failed is not None
        assert failed.status == "failed" and failed.last_error == "bad_diff"
        assert failed.run_id == "run-y"

        queue.record(_job("superseded"))
        claimed = queue.claim("w", now=clock())
        superseded = queue.mark_superseded(claimed.id, "head_changed", now=clock())
        assert superseded is not None and superseded.status == "superseded"
        assert queue.mark_superseded(999) is None
        assert queue.mark_failed(999, "x") is None

        # attempts 达到上限时 requeue_or_fail 落 failed；未达上限时 queued 并设置退避时间。
        queue.record(_job("bounded"))
        claimed = queue.claim("w", now=clock())
        second = queue.requeue_or_fail(claimed.id, "e1", now=clock())
        assert second is not None and second.status == "queued"
        clock.advance(5)
        assert queue.claim("w", now=clock()) is None
        clock.advance(5)
        claimed = queue.claim("w", now=clock())
        assert claimed is not None and claimed.attempts == 2
        final = queue.requeue_or_fail(claimed.id, "e2", now=clock())
        assert final is not None and final.status == "failed" and final.last_error == "e2"
        assert queue.requeue_or_fail(999, "missing") is None
        queue.clear()
        assert queue.count() == 0
    finally:
        queue.close()

    for kwargs in ({"max_attempts": 0}, {"lease_timeout_s": 0}, {"retry_base_delay_s": -1}):
        with pytest.raises(ValueError):
            SqliteJobQueue(db_path, **kwargs)


# --------------------------------------------------------------------------- GitHub API client
def test_github_api_client_fetches_pr_meta_diff_and_paginated_files():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == f"/repos/{REPO}/pulls/7" and request.headers.get("accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, request=request, text=SAMPLE_DIFF)
        if path == f"/repos/{REPO}/pulls/7":
            return httpx.Response(
                200,
                request=request,
                json={
                    "number": 7,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": HEAD_SHA.upper()},
                    "base": {"sha": BASE_SHA},
                },
            )
        if path == f"/repos/{REPO}/pulls/7/files":
            page = request.url.params.get("page")
            if page == "1":
                return httpx.Response(
                    200,
                    request=request,
                    json=[
                        {"filename": "A.java", "status": "added", "additions": 2, "deletions": 0, "changes": 2, "patch": "SECRET_PATCH"},
                        {"filename": "B.java", "status": "modified", "additions": 1, "deletions": 1, "changes": 2},
                    ],
                )
            return httpx.Response(
                200,
                request=request,
                json=[{"filename": "C.java", "status": "removed", "additions": 0, "deletions": 3, "changes": 3}],
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    api, client, sleeps = _api(handler)
    try:
        info = api.get_pull_request(99, REPO.upper(), 7)
        assert info.head_sha == HEAD_SHA and info.base_sha == BASE_SHA
        assert info.number == 7 and info.repo == REPO
        assert info.state == "open" and info.draft is False
        assert calls[0].headers["authorization"] == f"Bearer {TOKEN}"
        assert calls[0].headers["x-github-api-version"] == "2022-11-28"

        diff_text = api.get_pull_request_diff(99, REPO, 7)
        assert diff_text == SAMPLE_DIFF
        assert calls[1].headers["accept"] == "application/vnd.github.v3.diff"

        files = api.list_pull_request_files(99, REPO, 7, per_page=2)
        assert [item.path for item in files] == ["A.java", "B.java", "C.java"]
        assert files[0].status == "added" and files[0].additions == 2
        assert not hasattr(files[0], "patch")
        assert sleeps == []
    finally:
        client.close()

    # max_files 达到上限后停止翻页。
    calls.clear()
    api_limited, limited_client, _ = _api(handler, max_files=1)
    try:
        limited = api_limited.list_pull_request_files(99, REPO, 7, per_page=2)
        assert [item.path for item in limited] == ["A.java"]
        assert len(calls) == 1
        with pytest.raises(ValueError):
            api_limited.list_pull_request_files(99, REPO, 7, per_page=101)
        with pytest.raises(ValueError):
            api_limited.get_pull_request(99, "bad repo", 7)
        with pytest.raises(ValueError):
            api_limited.get_pull_request(99, REPO, 0)
    finally:
        limited_client.close()


@pytest.mark.parametrize("status", [429, 403, 500, 502, 503])
def test_github_api_backoff_honors_retry_after_for_429_403_and_5xx(status):
    calls: list[httpx.Request] = []
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            if status == 403:
                return httpx.Response(
                    403,
                    request=request,
                    headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(clock() + 7))},
                )
            if status == 429:
                return httpx.Response(429, request=request, headers={"Retry-After": "3"})
            return httpx.Response(status, request=request, text="SECRET_GITHUB_ERROR_BODY")
        return httpx.Response(
            200,
            request=request,
            json={
                "state": "open",
                "draft": False,
                "head": {"sha": HEAD_SHA},
                "base": {"sha": BASE_SHA},
            },
        )

    api, client, sleeps = _api(handler, clock=clock)
    try:
        info = api.get_pull_request(99, REPO, 7)
        assert info.head_sha == HEAD_SHA
        assert len(calls) == 2
        expected_sleep = 3.0 if status == 429 else 7.0 if status == 403 else 1.0
        assert sleeps == [expected_sleep]
        assert TOKEN not in repr(sleeps)
    finally:
        client.close()


def test_github_api_retry_exhaustion_permanent_errors_and_network_errors():
    clock = FakeClock()
    calls: list[httpx.Request] = []

    def rate_limited(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            403,
            request=request,
            headers={"Retry-After": "0"},
            text="SECRET_GITHUB_ERROR_BODY",
        )

    api, client, sleeps = _api(rate_limited, clock=clock, max_attempts=3)
    try:
        with pytest.raises(GitHubAPIError) as excinfo:
            api.get_pull_request(99, REPO, 7)
        error = excinfo.value
        assert error.status_code == 403 and error.retryable is True
        assert error.code == "RATE_LIMITED"
        assert error.safe_summary() == "github_api:RATE_LIMITED status=403 retryable=1"
        assert len(calls) == 3 and sleeps == [0.0, 0.0]
        assert TOKEN not in str(error) and "SECRET_GITHUB_ERROR_BODY" not in str(error)
    finally:
        client.close()

    # 普通 403 不重试；404 也不重试。
    for status, code in ((403, "FORBIDDEN"), (404, "NOT_FOUND"), (422, "UNPROCESSABLE")):
        calls.clear()

        def permanent(request: httpx.Request, status=status) -> httpx.Response:
            calls.append(request)
            return httpx.Response(status, request=request, text="SECRET_BODY")

        api, client, sleeps = _api(permanent)
        try:
            with pytest.raises(GitHubAPIError) as excinfo:
                api.get_pull_request(99, REPO, 7)
            assert excinfo.value.status_code == status
            assert excinfo.value.code == code
            assert excinfo.value.retryable is False
            assert len(calls) == 1 and sleeps == []
            assert "SECRET_BODY" not in str(excinfo.value)
        finally:
            client.close()

    # 5xx 指数退避耗尽（1 + 2）。
    calls.clear()

    def always_500(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500, request=request, text="SECRET_BODY")

    api, client, sleeps = _api(always_500, max_attempts=3)
    try:
        with pytest.raises(GitHubAPIError) as excinfo:
            api.get_pull_request(99, REPO, 7)
        assert excinfo.value.retryable is True and excinfo.value.status_code == 500
        assert len(calls) == 3 and sleeps == [1.0, 2.0]
    finally:
        client.close()

    # 网络错误先重试后成功；持续失败则 NETWORK_ERROR。
    calls.clear()

    def flaky_network(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("secret network detail", request=request)
        return httpx.Response(
            200,
            request=request,
            json={"state": "open", "draft": False, "head": {"sha": HEAD_SHA}, "base": {"sha": BASE_SHA}},
        )

    api, client, sleeps = _api(flaky_network, max_attempts=2)
    try:
        assert api.get_pull_request(99, REPO, 7).head_sha == HEAD_SHA
        assert len(calls) == 2 and sleeps == [1.0]
    finally:
        client.close()

    calls.clear()

    def dead_network(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ReadTimeout("secret timeout detail", request=request)

    api, client, sleeps = _api(dead_network, max_attempts=2)
    try:
        with pytest.raises(GitHubAPIError) as excinfo:
            api.get_pull_request(99, REPO, 7)
        assert excinfo.value.code == "NETWORK_ERROR" and excinfo.value.retryable is True
        assert len(calls) == 2 and sleeps == [1.0]
        assert "secret" not in str(excinfo.value).lower()
    finally:
        client.close()


def test_github_api_diff_limits_invalid_responses_and_config_validation():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/pulls/7") and request.headers.get("accept", "").endswith(".diff"):
            if request.url.host == "large.test":
                return httpx.Response(200, request=request, content=b"x" * 200)
            if request.url.host == "binary.test":
                return httpx.Response(200, request=request, content=b"\xff\xfe")
            return httpx.Response(200, request=request, text=SAMPLE_DIFF)
        if path.endswith("/pulls/7"):
            return httpx.Response(200, request=request, json={"head": {"sha": "bad"}, "base": {"sha": BASE_SHA}})
        if path.endswith("/issues/7/comments"):
            return httpx.Response(200, request=request, json={"not": "list"})
        if path.endswith("/pulls/7/comments"):
            return httpx.Response(200, request=request, text="not-json")
        return httpx.Response(200, request=request, json={})

    api, client, _ = _api(handler, max_diff_bytes=100)
    try:
        with pytest.raises(GitHubAPIError) as excinfo:
            api.get_pull_request_diff(99, REPO, 7)
        assert excinfo.value.code == "DIFF_TOO_LARGE"
        with pytest.raises(GitHubAPIError) as excinfo:
            api.get_pull_request(99, REPO, 7)
        assert excinfo.value.code == "INVALID_RESPONSE"
        with pytest.raises(GitHubAPIError) as excinfo:
            api.list_issue_comments(99, REPO, 7)
        assert excinfo.value.code == "INVALID_RESPONSE"
        with pytest.raises(GitHubAPIError) as excinfo:
            api.list_review_comments(99, REPO, 7)
        assert excinfo.value.code == "INVALID_RESPONSE"
    finally:
        client.close()

    # 非 UTF-8 diff 拒绝。
    def binary_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request, content=b"\xff\xfe")

    api_bin, client_bin, _ = _api(binary_handler)
    try:
        with pytest.raises(GitHubAPIError) as excinfo:
            api_bin.get_pull_request_diff(99, REPO, 7)
        assert excinfo.value.code == "INVALID_RESPONSE"
    finally:
        client_bin.close()

    with pytest.raises(TypeError):
        GitHubAPIClient("not-auth")  # type: ignore[arg-type]
    for kwargs in (
        {"max_attempts": 0},
        {"base_backoff_s": -1},
        {"base_backoff_s": 5, "max_backoff_s": 1},
        {"max_diff_bytes": 0},
        {"max_files": 0},
        {"max_comment_pages": 0},
    ):
        with pytest.raises(ValueError):
            GitHubAPIClient(StaticAuth(), **kwargs)


def test_github_api_comment_list_create_update_and_validation():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if request.method == "GET" and path.endswith("/issues/7/comments"):
            page = request.url.params.get("page")
            if page == "1":
                items = [{"id": index + 1, "body": f"summary {index}", "user": {"login": "bot"}} for index in range(100)]
                items.append("ignored-non-object")
                items.append({"id": True, "body": "invalid id"})
                return httpx.Response(200, request=request, json=items)
            return httpx.Response(200, request=request, json=[{"id": 101, "body": "last"}])
        if request.method == "GET" and path.endswith("/pulls/7/comments"):
            return httpx.Response(200, request=request, json=[{"id": 5, "body": "inline"}, {"id": "bad"}])
        if request.method == "POST" and path.endswith("/issues/7/comments"):
            return httpx.Response(201, request=request, json={"id": 55})
        if request.method == "PATCH" and path.endswith("/issues/comments/55"):
            return httpx.Response(200, request=request, json={"id": 55})
        if request.method == "POST" and path.endswith("/pulls/7/comments"):
            return httpx.Response(201, request=request, json={"id": 77})
        if request.method == "POST" and path.endswith("/repos/octo-org/shop/issues/7/comments") and request.url.host == "reject.test":
            return httpx.Response(422, request=request, text="SECRET_VALIDATION_BODY")
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    api, client, _ = _api(handler)
    try:
        issue_comments = api.list_issue_comments(99, REPO, 7)
        assert len(issue_comments) == 101
        assert issue_comments[0] == {"id": 1, "body": "summary 0"}
        assert issue_comments[-1] == {"id": 101, "body": "last"}
        review_comments = api.list_review_comments(99, REPO, 7)
        assert review_comments == [{"id": 5, "body": "inline"}]

        assert api.create_issue_comment(99, REPO, 7, "summary body") == 55
        create_call = calls[-1]
        assert json.loads(create_call.content) == {"body": "summary body"}
        assert create_call.headers["content-type"].startswith("application/json")

        assert api.update_issue_comment(99, REPO, 55, "updated body") == 55
        assert json.loads(calls[-1].content) == {"body": "updated body"}

        assert api.create_review_comment(
            99,
            REPO,
            7,
            body="inline body",
            commit_id=HEAD_SHA,
            path="src/A.java",
            line=12,
            side="RIGHT",
        ) == 77
        review_payload = json.loads(calls[-1].content)
        assert review_payload == {
            "body": "inline body",
            "commit_id": HEAD_SHA,
            "path": "src/A.java",
            "line": 12,
            "side": "RIGHT",
        }

        for invalid in (
            lambda: api.create_issue_comment(99, REPO, 7, " "),
            lambda: api.update_issue_comment(99, REPO, 0, "x"),
            lambda: api.create_review_comment(99, REPO, 7, body="x", commit_id="short", path="a", line=1),
            lambda: api.create_review_comment(99, REPO, 7, body="x", commit_id=HEAD_SHA, path="a", line=0),
            lambda: api.create_review_comment(99, REPO, 7, body="x", commit_id=HEAD_SHA, path="a", line=1, side="LEFT"),
            lambda: api.create_review_comment(99, REPO, 7, body="x", commit_id=HEAD_SHA, path="bad\x01", line=1),
        ):
            with pytest.raises(ValueError):
                invalid()
    finally:
        client.close()

    # 422 不重试；错误消息不回显响应正文。
    def unprocessable(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/access_tokens"):  # pragma: no cover
            return httpx.Response(201, request=request, json={"token": TOKEN, "expires_at": "2030-01-01T00:00:00Z"})
        return httpx.Response(422, request=request, text="SECRET_VALIDATION_BODY")

    api422, client422, sleeps = _api(unprocessable)
    try:
        with pytest.raises(GitHubAPIError) as excinfo:
            api422.create_review_comment(
                99, REPO, 7, body="x", commit_id=HEAD_SHA, path="A.java", line=3
            )
        assert excinfo.value.status_code == 422
        assert excinfo.value.code == "UNPROCESSABLE"
        assert excinfo.value.retryable is False
        assert sleeps == []
        assert "SECRET_VALIDATION_BODY" not in str(excinfo.value)
    finally:
        client422.close()


def test_github_api_retry_after_http_date_and_default_transport(monkeypatch):
    clock = FakeClock()

    class StubResponse:
        def __init__(self, status_code, headers=None, json_data=None):
            self.status_code = status_code
            self.headers = headers or {}
            self._json = json_data

        def json(self):
            return self._json

    call_counter = {"n": 0}

    class StubHTTPClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, **kwargs):
            call_counter["n"] += 1
            if call_counter["n"] == 1:
                return StubResponse(
                    503,
                    headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"},
                )
            return StubResponse(
                200,
                json_data={
                    "state": "open",
                    "draft": False,
                    "head": {"sha": HEAD_SHA},
                    "base": {"sha": BASE_SHA},
                },
            )

    created: list[StubHTTPClient] = []

    def factory(**kwargs):
        client = StubHTTPClient(**kwargs)
        created.append(client)
        return client

    monkeypatch.setattr("repoguard.webhook.github_api.httpx.Client", factory)
    sleeps: list[float] = []
    api = GitHubAPIClient(
        StaticAuth(),
        sleep=sleeps.append,
        clock=clock,
        max_attempts=2,
        base_backoff_s=1.0,
        max_backoff_s=10.0,
    )
    info = api.get_pull_request(99, REPO, 7)
    assert info.head_sha == HEAD_SHA
    assert sleeps == [0.0]
    assert created and created[0].kwargs.get("follow_redirects") is False
    api.close()


# --------------------------------------------------------------------------- worker
def _worker_handler(
    calls: list[httpx.Request],
    *,
    head_sha: str = HEAD_SHA,
    diff_text: str = SAMPLE_DIFF,
    pr_meta_status: int = 200,
):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == f"/repos/{REPO}/pulls/7" and request.headers.get("accept") == "application/vnd.github.v3.diff":
            return httpx.Response(200, request=request, text=diff_text)
        if path == f"/repos/{REPO}/pulls/7":
            if pr_meta_status != 200:
                return httpx.Response(pr_meta_status, request=request, text="SECRET_ERROR_BODY")
            return httpx.Response(
                200,
                request=request,
                json={
                    "state": "open",
                    "draft": False,
                    "head": {"sha": head_sha},
                    "base": {"sha": BASE_SHA},
                },
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    return handler


def _worker(tmp_path: Path, handler, *, queue=None, backend_factory=None, clock=None):
    clock = clock or FakeClock()
    db_path = tmp_path / "worker.db"
    review_store = SqliteReviewStore(db_path)
    job_queue = queue or SqliteJobQueue(
        review_store.repository.database,
        max_attempts=3,
        lease_timeout_s=60,
        retry_base_delay_s=10,
        clock=clock,
    )
    api_client = httpx.Client(transport=httpx.MockTransport(handler))
    github_api = GitHubAPIClient(StaticAuth(), client=api_client, clock=clock, sleep=lambda _: None)
    worker = ReviewWorker(
        queue=job_queue,
        api=github_api,
        review_store=review_store,
        backend_factory=backend_factory or (lambda: OfflineStubBackend()),
        max_diff_bytes=1_000_000,
        max_files=300,
        worker_id="test-worker",
        clock=clock,
    )
    return worker, job_queue, review_store, github_api, api_client


def test_worker_runs_full_review_pipeline_and_persists_report(tmp_path, caplog):
    caplog.set_level("INFO", logger="repoguard.webhook.worker")
    calls: list[httpx.Request] = []
    worker, queue, store, _, http_client = _worker(tmp_path, _worker_handler(calls))
    try:
        job = _job("full", head=HEAD_SHA)
        assert queue.record(job) is True
        result = worker.run_once()
        assert result is not None
        assert result.status == "succeeded"
        assert result.run_id is not None
        assert result.error is None
        record = queue.get_job(result.job_id)
        assert record is not None
        assert record.status == "succeeded"
        assert record.attempts == 1
        assert record.run_id == result.run_id
        assert record.locked_at is None and record.locked_by is None
        assert record.last_error is None
        report = store.repository.get_report(result.run_id)
        assert report is not None
        assert report["head_sha"] == HEAD_SHA and report["base_sha"] == BASE_SHA
        assert report["repo"] == REPO
        assert [finding["rule_id"] for finding in report["findings"]] == ["TX-001"]
        assert [request.url.path for request in calls] == [
            f"/repos/{REPO}/pulls/7",
            f"/repos/{REPO}/pulls/7",
        ]
        assert worker.run_once() is None
        log_text = caplog.text
        assert TOKEN not in log_text
        assert SAMPLE_DIFF not in log_text
        assert "github job finished" in log_text
    finally:
        http_client.close()
        queue.close()
        store.close()


def test_worker_marks_superseded_when_pr_head_advanced_before_review(tmp_path):
    calls: list[httpx.Request] = []
    worker, queue, store, _, http_client = _worker(
        tmp_path, _worker_handler(calls, head_sha="f" * 40)
    )
    try:
        job = _job("stale", head=HEAD_SHA)
        queue.record(job)
        result = worker.run_once()
        assert result is not None
        assert result.status == "superseded" and result.error == "head_changed"
        assert result.run_id is None
        record = queue.get_job(result.job_id)
        assert record is not None and record.status == "superseded"
        assert record.last_error == "head_changed"
        assert store.repository.count_runs() == 0
        assert len(calls) == 1  # 只查询了 PR 元数据，未拉取 diff
    finally:
        http_client.close()
        queue.close()
        store.close()


def test_worker_fails_permanent_diff_errors_without_retry(tmp_path):
    for diff_text, expected in (("   \n", "empty_diff"), ("not a unified diff\n", "diff_rejected:DiffParseError")):
        calls: list[httpx.Request] = []
        worker, queue, store, _, http_client = _worker(
            tmp_path / hashlib.sha1(expected.encode()).hexdigest()[:8],
            _worker_handler(calls, diff_text=diff_text),
        )
        # 目录可能未预先创建；SqliteReviewStore 会自动创建。
        try:
            job = _job(f"bad-diff-{expected}", head=HEAD_SHA)
            queue.record(job)
            result = worker.run_once()
            assert result is not None
            assert result.status == "failed"
            assert result.error == expected
            record = queue.get_job(result.job_id)
            assert record is not None and record.status == "failed" and record.last_error == expected
            assert record.attempts == 1
            assert store.repository.count_runs() == 0
        finally:
            http_client.close()
            queue.close()
            store.close()


def test_worker_retries_transient_github_errors_with_bounded_attempts(tmp_path):
    clock = FakeClock()
    calls: list[httpx.Request] = []
    worker, queue, store, _, http_client = _worker(
        tmp_path,
        _worker_handler(calls, pr_meta_status=500),
        clock=clock,
    )
    try:
        job = _job("retryable", head=HEAD_SHA)
        queue.record(job)
        first = worker.run_once()
        assert first is not None and first.status == "queued"
        record = queue.get_job(first.job_id)
        assert record is not None
        assert record.attempts == 1 and record.locked_at is None
        assert record.last_error == "github_api:HTTP_ERROR status=500 retryable=1"
        assert "SECRET_ERROR_BODY" not in record.last_error
        assert len(calls) == 3  # 每次 worker 执行内部 3 次 HTTP 尝试

        clock.advance(10)
        second = worker.run_once()
        assert second is not None and second.status == "queued"
        assert queue.get_job(first.job_id).attempts == 2
        clock.advance(20)
        third = worker.run_once()
        assert third is not None and third.status == "failed"
        final = queue.get_job(first.job_id)
        assert final is not None and final.attempts == 3 and final.status == "failed"
        assert worker.run_once() is None
        assert store.repository.count_runs() == 0
    finally:
        http_client.close()
        queue.close()
        store.close()


def test_worker_marks_permanent_github_error_failed_and_unexpected_errors_retry(tmp_path):
    calls: list[httpx.Request] = []
    worker, queue, store, _, http_client = _worker(
        tmp_path / "perm",
        _worker_handler(calls, pr_meta_status=404),
    )
    try:
        queue.record(_job("not-found", head=HEAD_SHA))
        result = worker.run_once()
        assert result is not None and result.status == "failed"
        assert result.error == "github_api:NOT_FOUND status=404 retryable=0"
        record = queue.get_job(result.job_id)
        assert record is not None and record.status == "failed" and record.attempts == 1
        assert len(calls) == 1 and store.repository.count_runs() == 0
    finally:
        http_client.close()
        queue.close()
        store.close()

    # 非预期异常只记录类名并在上限内重试，不漏出异常正文/密钥。
    calls2: list[httpx.Request] = []
    worker2, queue2, store2, _, http_client2 = _worker(
        tmp_path / "unexpected",
        _worker_handler(calls2),
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("secret connection failed")

    store2.put = _boom  # type: ignore[method-assign]
    try:
        queue2.record(_job("boom", head=HEAD_SHA))
        result = worker2.run_once()
        assert result is not None and result.status == "queued"
        assert result.error == "worker_error:RuntimeError"
        record = queue2.get_job(result.job_id)
        assert record is not None and record.last_error == "worker_error:RuntimeError"
        assert "secret" not in record.last_error.lower()
    finally:
        http_client2.close()
        queue2.close()
        store2.close()


def test_worker_run_forever_polls_and_stops_and_validates_inputs(tmp_path):
    calls: list[httpx.Request] = []
    worker, queue, store, api_obj, http_client = _worker(tmp_path, _worker_handler(calls))
    try:
        queue.record(_job("forever", head=HEAD_SHA))
        stop_event = threading.Event()
        thread = threading.Thread(
            target=worker.run_forever,
            kwargs={"poll_interval_s": 0.01, "stop_event": stop_event},
        )
        thread.start()
        deadline = time.time() + 10
        while time.time() < deadline and queue.count("succeeded") < 1:
            time.sleep(0.01)
        stop_event.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert queue.count("succeeded") == 1

        immediate_stop = threading.Event()
        immediate_stop.set()
        assert worker.run_forever(poll_interval_s=0.01, stop_event=immediate_stop) is None
        with pytest.raises(ValueError):
            worker.run_forever(poll_interval_s=0)
        with pytest.raises(ValueError):
            ReviewWorker(
                queue=queue,
                api=api_obj,
                review_store=store,
                backend_factory=lambda: OfflineStubBackend(),
                max_diff_bytes=0,
            )
    finally:
        http_client.close()
        queue.close()
        store.close()

    with pytest.raises(TypeError):
        ReviewWorker(queue=None, api=None, review_store=None, backend_factory=None)  # type: ignore[arg-type]


def test_cli_worker_once_processes_empty_queue_and_validates_config(monkeypatch, tmp_path):
    runner = CliRunner()
    db_path = tmp_path / "cli-worker.db"
    key_path = tmp_path / "outside-key.pem"
    for name in (
        "REPOGUARD_GITHUB_APP_ID",
        "REPOGUARD_GITHUB_PRIVATE_KEY_PATH",
        "REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S",
    ):
        monkeypatch.delenv(name, raising=False)
    env = {
        "REPOGUARD_DB_PATH": str(db_path),
        "REPOGUARD_GITHUB_APP_ID": "12345",
        "REPOGUARD_GITHUB_PRIVATE_KEY_PATH": str(key_path),
    }
    missing = runner.invoke(app, ["worker", "--once"], env={"REPOGUARD_DB_PATH": str(db_path)})
    assert missing.exit_code == 2
    assert "GitHub App" in missing.output

    invalid_interval = runner.invoke(
        app,
        ["worker", "--once", "--poll-interval", "0"],
        env=env,
    )
    assert invalid_interval.exit_code == 2

    ok = runner.invoke(app, ["worker", "--once"], env=env)
    assert ok.exit_code == 0, ok.output
    payload = json.loads(ok.stdout)
    assert payload["processed"] is False
    assert payload["job_id"] is None and payload["status"] is None
    assert db_path.is_file()

    help_result = runner.invoke(app, ["worker", "--help"])
    assert help_result.exit_code == 0
    assert "--once" in help_result.output
    assert "--poll-interval" in help_result.output


def test_api_settings_load_worker_job_env_and_validate():
    settings = load_api_settings(
        env={
            "REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S": "2.5",
            "REPOGUARD_GITHUB_JOB_LEASE_S": "120",
            "REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS": "4",
            "REPOGUARD_GITHUB_JOB_RETRY_BASE_S": "7.5",
        }
    )
    assert settings.github_worker_poll_interval_s == 2.5
    assert settings.github_job_lease_s == 120.0
    assert settings.github_job_max_attempts == 4
    assert settings.github_job_retry_base_s == 7.5
    defaults = ApiSettings()
    assert defaults.github_worker_poll_interval_s == 5.0
    assert defaults.github_job_lease_s == 300.0
    assert defaults.github_job_max_attempts == 3
    assert defaults.github_job_retry_base_s == 5.0
    for env in (
        {"REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S": "0"},
        {"REPOGUARD_GITHUB_JOB_LEASE_S": "-1"},
        {"REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS": "0"},
        {"REPOGUARD_GITHUB_JOB_RETRY_BASE_S": "abc"},
    ):
        with pytest.raises(Exception):
            load_api_settings(env=env)
    for kwargs in (
        {"github_worker_poll_interval_s": 0},
        {"github_job_lease_s": 0},
        {"github_job_max_attempts": 0},
        {"github_job_retry_base_s": 0},
    ):
        with pytest.raises(ValueError):
            ApiSettings(**kwargs)
