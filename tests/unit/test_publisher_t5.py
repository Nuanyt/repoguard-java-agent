"""T5-4 发布器、发布状态与 Worker 发布集成离线测试。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from repoguard.agents import OfflineStubBackend
from repoguard.api import SqliteReviewStore
from repoguard.storage import Database, StorageError, finding_fingerprint
from repoguard.webhook import (
    DEFAULT_MAX_INLINE_COMMENTS,
    DEFAULT_MIN_INLINE_CONFIDENCE,
    GitHubAPIClient,
    GitHubAPIError,
    GitHubAppAuth,
    GitHubPublisher,
    InMemoryPublicationState,
    PUBLICATION_KINDS,
    PUBLICATION_STATUSES,
    PublicationPermanentError,
    ReviewWorker,
    SqliteJobQueue,
    SqlitePublicationState,
    SUMMARY_FINGERPRINT,
    WebhookJob,
    build_idempotency_key,
    inline_marker,
    summary_marker,
)

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
FIXED_NOW = 1_800_000_000.0
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
NEXT_HEAD_SHA = "c" * 40
REPO = "octo-org/shop"
TOKEN = "ghs_publisher_test_secret_token_123"
PATH = "src/main/java/com/repoguard/shop/order/OrderServiceImpl.java"
SECRET_EVIDENCE = "UNIQUE_SOURCE_EVIDENCE_SHOULD_NOT_BE_POSTED_TO_GITHUB_9876"
SECRET_BODY = "SECRET_GITHUB_ERROR_BODY_SHOULD_NOT_LEAK"


class FakeClock:
    def __init__(self, now: float = FIXED_NOW) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class StaticAuth(GitHubAppAuth):
    def __init__(self, base_url: str = "https://api.github.test") -> None:
        self._config = SimpleNamespace(api_base_url=base_url, http_timeout_s=5.0)

    def get_installation_token(self, installation_id: int) -> str:
        return TOKEN


def _finding(
    rule_id: str = "TX-001",
    *,
    severity: str = "HIGH",
    confidence: float = 0.90,
    path: str = PATH,
    line_start: int | None = 19,
    line_end: int | None = None,
    title: str | None = None,
    suggestion: str = "使用 REQUIRED 事务传播并校验订单状态。",
    evidence: str = SECRET_EVIDENCE,
    status: str = "open",
) -> dict:
    return {
        "rule_id": rule_id,
        "category": "transaction",
        "severity": severity,
        "file_path": path,
        "line_start": line_start,
        "line_end": line_start if line_end is None else line_end,
        "title": title or f"{rule_id} finding",
        "evidence": evidence,
        "evidence_refs": [],
        "suggestion": suggestion,
        "confidence": confidence,
        "source": "rule",
        "status": status,
    }


def _report(
    findings: list[dict] | None = None,
    *,
    status: str = "completed",
    degraded: bool = False,
    degrade_reason: str | None = None,
    run_id: str = "rg-20261221T000000Z-pubtest",
    top_findings: list[str] | None = None,
) -> dict:
    findings = list(findings or [])
    counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for finding in findings:
        severity = finding.get("severity")
        if severity in counts:
            counts[severity] += 1
    if top_findings is None:
        top_findings = [
            f"{item['severity']} {item['rule_id']} {item['file_path']}:{item['line_start']}"
            for item in findings[:3]
        ]
    return {
        "schema_version": "0.1",
        "run_id": run_id,
        "repo": REPO,
        "base_sha": BASE_SHA,
        "head_sha": HEAD_SHA,
        "status": status,
        "degraded": degraded,
        "degrade_reason": degrade_reason,
        "summary": {
            "headline": f"{len(findings)} finding(s)",
            "counts_by_severity": counts,
            "top_findings": top_findings,
        },
        "findings": findings,
        "metrics": {
            "latency_ms": 10,
            "candidates": len(findings),
            "dropped_by_verifier": 0,
            "llm_calls": 0,
            "token_in": 0,
            "token_out": 0,
            "cost_cny": 0.0,
            "schema_failures": 0,
        },
        "model": {"provider": "offline", "name": "stub", "temperature": 0.0},
        "prompt_hash": "p" * 64,
        "created_at": "2026-12-21T00:00:00Z",
    }


def _job(
    *,
    head: str = HEAD_SHA,
    repo: str = REPO,
    pr_number: int = 7,
    installation_id: int = 99,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        repo=repo,
        pr_number=pr_number,
        head_sha=head,
        base_sha=BASE_SHA,
        installation_id=installation_id,
    )


def _webhook_job(*, head: str = HEAD_SHA, delivery_id: str = "delivery-pub-1") -> WebhookJob:
    return WebhookJob(
        delivery_id=delivery_id,
        idempotency_key=build_idempotency_key(REPO, 7, head, "mvp-v1"),
        repo=REPO,
        pr_number=7,
        head_sha=head,
        base_sha=BASE_SHA,
        action="opened",
        installation_id=99,
        sender_login="alice",
        received_at="2026-12-21T00:00:00Z",
    )


class FakeGitHub:
    """内存 GitHub API：支持 PR HEAD、diff、评论读写与失败注入。"""

    def __init__(self, *, head: str = HEAD_SHA, diff_text: str = SAMPLE_DIFF) -> None:
        self.head = head
        self.diff_text = diff_text
        self.head_sequence: list[str] = []
        self.issue_comments: list[dict] = []
        self.review_comments: list[dict] = []
        self.requests: list[dict] = []
        self.next_id = 1000
        self.reject_inline_positions: set[tuple[str, int]] = set()
        self.failures: dict[str, list[tuple[int, dict[str, str]]]] = {}
        self.meta_requests = 0

    def fail_next(self, kind: str, status: int, headers: dict[str, str] | None = None) -> None:
        self.failures.setdefault(kind, []).append((status, dict(headers or {})))

    def _pop_failure(self, kind: str) -> httpx.Response | None:
        queue = self.failures.get(kind)
        if queue:
            status, headers = queue.pop(0)
            return httpx.Response(
                status,
                json={"message": SECRET_BODY},
                headers=headers,
            )
        return None

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path
        accept = request.headers.get("accept", "")
        json_body = None
        if request.content:
            try:
                json_body = json.loads(request.content.decode("utf-8"))
            except ValueError:
                json_body = None
        record = {
            "method": method,
            "path": path,
            "accept": accept,
            "json": json_body,
            "params": dict(request.url.params),
            "auth": request.headers.get("authorization"),
        }
        self.requests.append(record)

        if method == "GET" and path == f"/repos/{REPO}/pulls/7":
            if "application/vnd.github.v3.diff" in accept:
                failure = self._pop_failure("diff")
                if failure is not None:
                    return failure
                return httpx.Response(200, content=self.diff_text.encode("utf-8"))
            failure = self._pop_failure("pr_meta")
            if failure is not None:
                return failure
            self.meta_requests += 1
            head = self.head_sequence.pop(0) if self.head_sequence else self.head
            return httpx.Response(
                200,
                json={
                    "number": 7,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": head},
                    "base": {"sha": BASE_SHA},
                },
            )

        if method == "GET" and path == f"/repos/{REPO}/issues/7/comments":
            failure = self._pop_failure("issue_list")
            if failure is not None:
                return failure
            return httpx.Response(200, json=self.issue_comments)

        if method == "POST" and path == f"/repos/{REPO}/issues/7/comments":
            failure = self._pop_failure("issue_post")
            if failure is not None:
                return failure
            self.next_id += 1
            comment = {"id": self.next_id, "body": json_body["body"]}
            self.issue_comments.append(comment)
            return httpx.Response(201, json=comment)

        if method == "PATCH" and path.startswith(f"/repos/{REPO}/issues/comments/"):
            failure = self._pop_failure("issue_patch")
            if failure is not None:
                return failure
            comment_id = int(path.rsplit("/", 1)[1])
            for comment in self.issue_comments:
                if comment["id"] == comment_id:
                    comment["body"] = json_body["body"]
                    return httpx.Response(200, json=comment)
            return httpx.Response(404, json={"message": "not found"})

        if method == "GET" and path == f"/repos/{REPO}/pulls/7/comments":
            failure = self._pop_failure("review_list")
            if failure is not None:
                return failure
            return httpx.Response(200, json=self.review_comments)

        if method == "POST" and path == f"/repos/{REPO}/pulls/7/comments":
            failure = self._pop_failure("review_post")
            if failure is not None:
                return failure
            position = (json_body.get("path"), json_body.get("line"))
            if position in self.reject_inline_positions or json_body.get("commit_id") != self.head:
                return httpx.Response(422, json={"message": "Unprocessable position"})
            self.next_id += 1
            comment = {
                "id": self.next_id,
                "body": json_body["body"],
                "path": position[0],
                "line": position[1],
            }
            self.review_comments.append(comment)
            return httpx.Response(201, json=comment)

        return httpx.Response(404, json={"message": "unknown endpoint"})

    # 辅助统计 -------------------------------------------------------------
    def writes(self) -> list[dict]:
        return [item for item in self.requests if item["method"] in ("POST", "PATCH")]

    def inline_posts(self) -> list[dict]:
        return [
            item
            for item in self.requests
            if item["method"] == "POST" and item["path"] == f"/repos/{REPO}/pulls/7/comments"
        ]

    def issue_posts(self) -> list[dict]:
        return [
            item
            for item in self.requests
            if item["method"] == "POST" and item["path"] == f"/repos/{REPO}/issues/7/comments"
        ]

    def issue_patches(self) -> list[dict]:
        return [
            item
            for item in self.requests
            if item["method"] == "PATCH"
            and item["path"].startswith(f"/repos/{REPO}/issues/comments/")
        ]


def _api(
    fake: FakeGitHub,
    *,
    clock: FakeClock | None = None,
    sleeps: list[float] | None = None,
    **kwargs,
):
    clock = clock or FakeClock()
    sleeps = sleeps if sleeps is not None else []
    client = httpx.Client(transport=httpx.MockTransport(fake.handler))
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


# --------------------------------------------------------------------------- 正常发布与去重
def test_publisher_posts_summary_and_selected_inline_comments_then_rerun_is_idempotent():
    fake = FakeGitHub()
    clock = FakeClock()
    api, client, sleeps = _api(fake, clock=clock)
    state = InMemoryPublicationState(clock=clock)
    try:
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        findings = [
            _finding("TX-201", severity="HIGH", confidence=0.95, line_start=21, evidence="ev-1"),
            _finding("TX-101", severity="CRITICAL", confidence=0.90, line_start=19, evidence="ev-2"),
            _finding("TX-102", severity="HIGH", confidence=0.99, line_start=20, evidence="ev-3"),
            _finding("TX-103", severity="HIGH", confidence=0.85, line_start=22, evidence="ev-4"),
            _finding("TX-104", severity="MEDIUM", confidence=0.99, line_start=23, evidence="ev-5"),
            _finding("TX-105", severity="HIGH", confidence=0.79, line_start=24, evidence="ev-6"),
            _finding("TX-106", severity="HIGH", confidence=0.95, line_start=99, evidence="ev-7"),
            _finding("TX-107", severity="HIGH", confidence=0.95, path="src/Other.java", evidence="ev-8"),
            _finding("TX-108", severity="HIGH", confidence=0.95, status="resolved", evidence="ev-9"),
            _finding("TX-109", severity="HIGH", confidence=0.80, line_start=25, line_end=26, evidence="ev-10"),
            # 重复 fingerprint 不应重复计入候选。
            _finding("TX-101", severity="CRITICAL", confidence=0.90, line_start=19, evidence="ev-2"),
        ]
        report = _report(findings)
        result = publisher.publish(_job(), report)

        assert result.status == "published"
        assert result.summary_action == "created"
        assert result.reason is None
        assert result.summary_comment_id is not None
        assert result.inline_comment_ids and len(result.inline_comment_ids) == 3
        assert result.fallback_fingerprints == ()

        inline_posts = fake.inline_posts()
        assert len(inline_posts) == 3
        posted_positions = [item["json"]["line"] for item in inline_posts]
        # CRITICAL 优先，其次 HIGH 按置信度降序；最多 3 条。
        assert posted_positions == [19, 20, 21]
        assert [item["json"]["path"] for item in inline_posts] == [PATH, PATH, PATH]
        for item in inline_posts:
            assert item["json"]["side"] == "RIGHT"
            assert item["json"]["commit_id"] == HEAD_SHA
            assert "repoguard:inline" in item["json"]["body"]
            assert SECRET_EVIDENCE not in item["json"]["body"]
            assert item["auth"] == f"Bearer {TOKEN}"

        issue_posts = fake.issue_posts()
        assert len(issue_posts) == 1
        summary_body = issue_posts[0]["json"]["body"]
        assert summary_body.splitlines()[0] == summary_marker(REPO, 7)
        assert "`completed`" in summary_body
        assert "degraded=`false`" in summary_body
        counts = report["summary"]["counts_by_severity"]
        assert f"CRITICAL: {counts['CRITICAL']}" in summary_body
        assert f"HIGH: {counts['HIGH']}" in summary_body
        assert f"MEDIUM: {counts['MEDIUM']}" in summary_body
        assert "LOW: 0" in summary_body
        assert "Top 3" in summary_body
        assert "不上传私有源码" in summary_body
        assert "完整 JSON/Markdown 报告与运行日志" in summary_body
        assert fake.issue_comments[0]["id"] == result.summary_comment_id
        assert len(fake.review_comments) == 3

        summary_record = state.get(REPO, 7, "summary", SUMMARY_FINGERPRINT)
        assert summary_record is not None
        assert summary_record.status == "published"
        assert summary_record.comment_id == result.summary_comment_id
        assert summary_record.head_sha == HEAD_SHA
        for comment in fake.review_comments:
            fingerprint = next(
                fp for fp in (
                    finding_fingerprint(item)
                    for item in findings
                )
                if inline_marker(REPO, 7, HEAD_SHA, fp) in comment["body"]
            )
            record = state.get(REPO, 7, "inline", fingerprint)
            assert record is not None and record.status == "published"
            assert record.comment_id == comment["id"]

        # 同一 head/run 重跑：不重复创建行内评论，只更新摘要评论。
        asks_before = len(fake.inline_posts())
        writes_before = len(fake.writes())
        rerun = publisher.publish(_job(), report)
        assert rerun.status == "published"
        assert rerun.summary_action == "updated"
        assert rerun.summary_comment_id == result.summary_comment_id
        assert rerun.inline_comment_ids == ()
        assert len(fake.inline_posts()) == asks_before
        assert len(fake.issue_comments) == 1
        assert len(fake.issue_patches()) == 1
        assert len(fake.review_comments) == 3
        assert len(fake.writes()) == writes_before + 1
        assert fake.issue_comments[0]["body"].splitlines()[0] == summary_marker(REPO, 7)
        assert sleeps == []
    finally:
        client.close()


def test_publisher_upserts_existing_markers_and_records_state_without_duplicates():
    fake = FakeGitHub()
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    state = InMemoryPublicationState(clock=clock)
    try:
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        existing_summary = {"id": 501, "body": summary_marker(REPO, 7) + "\nold summary"}
        fake.issue_comments.append(existing_summary)
        selected_finding = _finding("TX-101", severity="CRITICAL", confidence=0.95, line_start=19, evidence="ev-a")
        other_finding = _finding("TX-102", severity="HIGH", confidence=0.90, line_start=20, evidence="ev-b")
        existing_inline_marker = inline_marker(REPO, 7, HEAD_SHA, finding_fingerprint(selected_finding))
        fake.review_comments.append(
            {"id": 777, "body": existing_inline_marker + "\nold inline"}
        )

        result = publisher.publish(_job(), _report([selected_finding, other_finding]))

        assert result.summary_action == "updated"
        assert result.summary_comment_id == 501
        assert result.inline_comment_ids and len(result.inline_comment_ids) == 1
        assert len(fake.inline_posts()) == 1
        assert fake.inline_posts()[0]["json"]["line"] == 20
        assert len(fake.issue_posts()) == 0
        assert len(fake.issue_patches()) == 1
        assert fake.issue_patches()[0]["path"].endswith("/issues/comments/501")
        skipped_fp = finding_fingerprint(selected_finding)
        assert skipped_fp in result.skipped_fingerprints
        record = state.get(REPO, 7, "inline", skipped_fp)
        assert record is not None
        assert record.status == "published" and record.comment_id == 777
        assert len(fake.review_comments) == 2
    finally:
        client.close()


# --------------------------------------------------------------------------- 过期保护
def test_publisher_head_moved_posts_no_comments_and_worker_marks_superseded(tmp_path):
    # 第一次 HEAD 复核即不一致。
    fake = FakeGitHub(head=NEXT_HEAD_SHA)
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    state = InMemoryPublicationState(clock=clock)
    try:
        fake.issue_comments.append({"id": 333, "body": summary_marker(REPO, 7) + "\nold"})
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        result = publisher.publish(_job(), _report([_finding()]))
        assert result.status == "superseded"
        assert result.reason == "head_changed"
        assert fake.writes() == []
        assert len(fake.issue_patches()) == 0
        assert state.list_for_pr(REPO, 7) == []
        assert all(item["accept"].find("vnd.github.v3.diff") < 0 for item in fake.requests)
    finally:
        client.close()

    # diff 拉取完成后、写入评论前 HEAD 推进：仍不发任何评论。
    fake2 = FakeGitHub()
    fake2.head_sequence = [HEAD_SHA, NEXT_HEAD_SHA]
    api2, client2, _ = _api(fake2, clock=clock)
    state2 = InMemoryPublicationState(clock=clock)
    try:
        fake2.issue_comments.append({"id": 334, "body": summary_marker(REPO, 7) + "\nold"})
        publisher2 = GitHubPublisher(api=api2, state_store=state2, clock=clock)
        result2 = publisher2.publish(_job(), _report([_finding()]))
        assert result2.status == "superseded"
        assert result2.reason == "head_changed"
        assert fake2.meta_requests == 2
        assert fake2.writes() == []
        assert state2.list_for_pr(REPO, 7) == []
    finally:
        client2.close()

    # Worker 集成：发布器判定 superseded 后任务标记 superseded 且不重试。
    fake3 = FakeGitHub(head=NEXT_HEAD_SHA)
    api3, client3, _ = _api(fake3, clock=clock)
    db_path = tmp_path / "superseded.db"
    store = SqliteReviewStore(db_path)
    queue = SqliteJobQueue(store.repository.database, max_attempts=2, lease_timeout_s=10, clock=clock)
    try:
        state3 = InMemoryPublicationState(clock=clock)
        publisher3 = GitHubPublisher(api=api3, state_store=state3, clock=clock)
        worker = ReviewWorker(
            queue=queue,
            api=api3,
            review_store=store,
            backend_factory=OfflineStubBackend,
            publisher=publisher3,
            clock=clock,
        )
        queue.record(_webhook_job())
        result3 = worker.run_once()
        assert result3 is not None
        assert result3.status == "superseded"
        assert result3.error == "head_changed"
        assert result3.run_id is None
        record = queue.get_job(result3.job_id)
        assert record is not None and record.status == "superseded" and record.attempts == 1
        assert fake3.writes() == []
    finally:
        queue.close()
        store.close()
        client3.close()


# --------------------------------------------------------------------------- 422 降级
def test_publisher_inline_422_falls_back_into_summary_and_is_not_retried():
    fake = FakeGitHub()
    fake.reject_inline_positions.add((PATH, 20))
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    state = InMemoryPublicationState(clock=clock)
    try:
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        rejected = _finding("TX-102", severity="HIGH", confidence=0.91, line_start=20, title="Rejected finding", evidence="ev-rej")
        first = _finding("TX-101", severity="CRITICAL", confidence=0.95, line_start=19, evidence="ev-1")
        third = _finding("TX-103", severity="HIGH", confidence=0.85, line_start=21, evidence="ev-3")
        report = _report([first, rejected, third])

        result = publisher.publish(_job(), report)
        assert result.status == "published"
        assert result.reason == "inline_422_fallback"
        assert len(result.inline_comment_ids) == 2
        rejected_fp = finding_fingerprint(rejected)
        assert result.fallback_fingerprints == (rejected_fp,)
        inline_posts = fake.inline_posts()
        assert len(inline_posts) == 3  # 被 422 拒绝的位置只尝试一次，不重试。
        assert [item["json"]["line"] for item in inline_posts] == [19, 20, 21]
        fallback_record = state.get(REPO, 7, "inline", rejected_fp)
        assert fallback_record is not None
        assert fallback_record.status == "fallback"
        assert fallback_record.comment_id is None
        assert fallback_record.reason == "github_api:UNPROCESSABLE status=422 retryable=0"
        summary_body = fake.issue_comments[0]["body"]
        assert "行内评论降级" in summary_body
        assert "Rejected finding" in summary_body
        assert f"{PATH}:20" in summary_body
        assert "不再重试该位置" in summary_body
        assert len(fake.review_comments) == 2

        # 同一 head 重跑：不重复尝试 422 位置，摘要更新仍包含合并条目。
        rerun = publisher.publish(_job(), report)
        assert rerun.status == "published"
        assert rerun.summary_action == "updated"
        assert rerun.inline_comment_ids == ()
        assert rejected_fp in rerun.fallback_fingerprints
        assert rejected_fp in rerun.skipped_fingerprints
        assert len(fake.inline_posts()) == 3
        assert len(fake.review_comments) == 2
        assert "Rejected finding" in fake.issue_comments[0]["body"]
    finally:
        client.close()


# --------------------------------------------------------------------------- 429/403/5xx
def test_publisher_retries_429_and_403_rate_limit_and_5xx_with_backoff():
    clock = FakeClock()
    # 429 带 Retry-After 数字：客户端按指示等待后成功。
    fake = FakeGitHub()
    fake.fail_next("review_post", 429, {"Retry-After": "2"})
    api, client, sleeps = _api(fake, clock=clock)
    try:
        state = InMemoryPublicationState(clock=clock)
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        result = publisher.publish(_job(), _report([_finding(evidence="ev-429")]))
        assert result.status == "published"
        assert len(fake.inline_posts()) == 2
        assert sleeps == [2.0]
        record = state.get(REPO, 7, "inline", finding_fingerprint(_finding(evidence="ev-429")))
        assert record is not None and record.status == "published"
    finally:
        client.close()

    # 403 rate limit（X-RateLimit-Remaining: 0 + Retry-After）：同样退避重试。
    fake403 = FakeGitHub()
    fake403.fail_next(
        "issue_post",
        403,
        {"X-RateLimit-Remaining": "0", "Retry-After": "1"},
    )
    api403, client403, sleeps403 = _api(fake403, clock=clock)
    try:
        publisher403 = GitHubPublisher(
            api=api403,
            state_store=InMemoryPublicationState(clock=clock),
            clock=clock,
        )
        result403 = publisher403.publish(_job(), _report([_finding(evidence="ev-403")]))
        assert result403.status == "published"
        assert len(fake403.issue_posts()) == 2
        assert sleeps403 == [1.0]
        assert len(fake403.issue_comments) == 1
    finally:
        client403.close()

    # 5xx 连续失败耗尽后用户可安全重试；失败状态记录安全摘要且不创建摘要。
    fake5xx = FakeGitHub()
    fake5xx.fail_next("review_post", 500)
    fake5xx.fail_next("review_post", 502)
    fake5xx.fail_next("review_post", 503)
    api5, client5, sleeps5 = _api(fake5xx, clock=clock, max_attempts=3)
    state5 = InMemoryPublicationState(clock=clock)
    try:
        publisher5 = GitHubPublisher(api=api5, state_store=state5, clock=clock)
        with pytest.raises(GitHubAPIError) as excinfo:
            publisher5.publish(_job(), _report([_finding(evidence="ev-5xx")]))
        assert excinfo.value.retryable is True
        assert excinfo.value.safe_summary() == "github_api:HTTP_ERROR status=503 retryable=1"
        assert "SECRET_GITHUB_ERROR_BODY" not in excinfo.value.safe_summary()
        assert sleeps5 == [1.0, 2.0]
        assert len(fake5xx.inline_posts()) == 3
        assert fake5xx.issue_posts() == []
        failed_record = state5.get(REPO, 7, "inline", finding_fingerprint(_finding(evidence="ev-5xx")))
        assert failed_record is not None and failed_record.status == "failed"
        assert failed_record.reason == "github_api:HTTP_ERROR status=503 retryable=1"

        # 下一次重试允许成功，不会因 failed 状态被永久跳过。
        result_retry = publisher5.publish(_job(), _report([_finding(evidence="ev-5xx")]))
        assert result_retry.status == "published"
        assert len(result_retry.inline_comment_ids) == 1
        assert len(fake5xx.issue_comments) == 1
        assert len(fake5xx.review_comments) == 1
        retried = state5.get(REPO, 7, "inline", finding_fingerprint(_finding(evidence="ev-5xx")))
        assert retried is not None and retried.status == "published"
    finally:
        client5.close()


def test_publisher_403_forbidden_is_permanent_and_worker_fails_without_infinite_retry(tmp_path):
    fake = FakeGitHub()
    fake.fail_next("review_post", 403)  # 无 rate-limit 标记 => 永久失败，不重试。
    clock = FakeClock()
    api, client, sleeps = _api(fake, clock=clock, max_attempts=3)
    store = SqliteReviewStore(tmp_path / "perm403.db")
    queue = SqliteJobQueue(store.repository.database, max_attempts=3, lease_timeout_s=10, retry_base_delay_s=0, clock=clock)
    try:
        state = InMemoryPublicationState(clock=clock)
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        worker = ReviewWorker(
            queue=queue,
            api=api,
            review_store=store,
            backend_factory=OfflineStubBackend,
            publisher=publisher,
            clock=clock,
        )
        queue.record(_webhook_job())
        result = worker.run_once()
        assert result is not None
        assert result.status == "failed"
        assert result.error == "github_api:FORBIDDEN status=403 retryable=0"
        record = queue.get_job(result.job_id)
        assert record is not None and record.status == "failed" and record.attempts == 1
        assert len(fake.inline_posts()) == 1  # 只有一次调用，无内部/任务级重试
        assert sleeps == []
        assert fake.issue_posts() == []
        # 即使行内评论失败，报告已经保存，可后续从本地报告查看。
        assert store.repository.count_runs() == 1
    finally:
        queue.close()
        store.close()
        client.close()


def test_publisher_transient_failure_retries_job_bounded_then_fails(tmp_path):
    fake = FakeGitHub()
    for _ in range(10):
        fake.fail_next("review_post", 503)
    clock = FakeClock()
    api, client, sleeps = _api(fake, clock=clock, max_attempts=1)
    store = SqliteReviewStore(tmp_path / "bounded.db")
    queue = SqliteJobQueue(
        store.repository.database,
        max_attempts=2,
        lease_timeout_s=10,
        retry_base_delay_s=0,
        clock=clock,
    )
    try:
        state = InMemoryPublicationState(clock=clock)
        publisher = GitHubPublisher(api=api, state_store=state, clock=clock)
        worker = ReviewWorker(
            queue=queue,
            api=api,
            review_store=store,
            backend_factory=OfflineStubBackend,
            publisher=publisher,
            clock=clock,
        )
        queue.record(_webhook_job())
        first = worker.run_once()
        assert first is not None and first.status == "queued"
        assert first.error == "github_api:HTTP_ERROR status=503 retryable=1"
        second = worker.run_once()
        assert second is not None and second.status == "failed"
        assert second.error == "github_api:HTTP_ERROR status=503 retryable=1"
        record = queue.get_job(first.job_id)
        assert record is not None and record.attempts == 2 and record.status == "failed"
        assert worker.run_once() is None
        assert len(fake.inline_posts()) == 2
        assert fake.issue_posts() == []
        assert sleeps == []
        assert store.repository.count_runs() == 2
    finally:
        queue.close()
        store.close()
        client.close()


# --------------------------------------------------------------------------- 摘要/永久错误/构造校验
def test_publisher_summary_renders_degraded_empty_and_never_leaks_source():
    fake = FakeGitHub()
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    try:
        publisher = GitHubPublisher(
            api=api,
            state_store=InMemoryPublicationState(clock=clock),
            clock=clock,
        )
        report = _report(
            [],
            status="degraded",
            degraded=True,
            degrade_reason="llm_timeout: Reviewer 超时，已降级为规则结果",
            run_id="rg-degraded-1",
        )
        result = publisher.publish(_job(), report)
        assert result.status == "published"
        assert result.inline_comment_ids == ()
        body = fake.issue_comments[0]["body"]
        assert "`degraded`" in body
        assert "degraded=`true`" in body
        assert "llm_timeout" in body
        assert "无已校验发现" in body
        assert "rg-degraded-1" in body
        assert "CRITICAL: 0" in body
        assert "<!-- repoguard:summary repo=octo-org/shop pr=7 -->" == body.splitlines()[0]
        assert fake.review_comments == []
    finally:
        client.close()


def test_publisher_permanent_diff_error_validation_and_worker_mark_failed(tmp_path):
    fake = FakeGitHub(diff_text="this is not a valid unified diff\n@@ broken @@\n")
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    try:
        publisher = GitHubPublisher(
            api=api,
            state_store=InMemoryPublicationState(clock=clock),
            clock=clock,
        )
        with pytest.raises(PublicationPermanentError) as excinfo:
            publisher.publish(_job(), _report([_finding()]))
        assert str(excinfo.value).startswith("diff_rejected:")
        assert fake.writes() == []

        # 构造参数、marker、状态存储校验。
        with pytest.raises(TypeError):
            GitHubPublisher(api="not-api")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            GitHubPublisher(api=api, state_store=object())  # type: ignore[arg-type]
        for bad in (0, 4, True, "3"):
            with pytest.raises(ValueError):
                GitHubPublisher(api=api, max_inline_comments=bad)  # type: ignore[arg-type]
        for bad_conf in (-0.1, 1.1, float("nan"), True):
            with pytest.raises(ValueError):
                GitHubPublisher(api=api, min_inline_confidence=bad_conf)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            GitHubPublisher(api=api, max_diff_bytes=0)
        with pytest.raises(ValueError):
            GitHubPublisher(api=api, max_files=0)
        with pytest.raises(ValueError):
            summary_marker("bad repo", 7)
        with pytest.raises(ValueError):
            summary_marker(REPO, 0)
        with pytest.raises(ValueError):
            inline_marker(REPO, 7, "", "fp")
        with pytest.raises(ValueError):
            inline_marker(REPO, 7, HEAD_SHA, "")
        with pytest.raises(ValueError):
            inline_marker(REPO, 0, HEAD_SHA, "fp")
        assert DEFAULT_MAX_INLINE_COMMENTS == 3
        assert DEFAULT_MIN_INLINE_CONFIDENCE == 0.80
    finally:
        client.close()

    # Worker 将发布阶段永久错误标记 failed，不重试。
    fake2 = FakeGitHub(diff_text=SAMPLE_DIFF)
    # 让发布阶段拉到的第二次 diff 非法：第一次 worker 审查 diff 合法，第二次 publisher diff 非法。
    original_handler = fake2.handler
    diff_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "GET"
            and request.url.path == f"/repos/{REPO}/pulls/7"
            and "preview" not in request.headers.get("accept", "")
            and "vnd.github.v3.diff" in request.headers.get("accept", "")
        ):
            diff_calls["n"] += 1
            if diff_calls["n"] == 2:
                return httpx.Response(200, content=b"not a unified diff\n")
        return original_handler(request)

    client2 = httpx.Client(transport=httpx.MockTransport(handler))
    api2 = GitHubAPIClient(StaticAuth(), client=client2, clock=clock, sleep=lambda _: None)
    store = SqliteReviewStore(tmp_path / "permdiff.db")
    queue = SqliteJobQueue(store.repository.database, max_attempts=3, lease_timeout_s=10, retry_base_delay_s=0, clock=clock)
    try:
        publisher2 = GitHubPublisher(
            api=api2,
            state_store=InMemoryPublicationState(clock=clock),
            clock=clock,
        )
        worker = ReviewWorker(
            queue=queue,
            api=api2,
            review_store=store,
            backend_factory=OfflineStubBackend,
            publisher=publisher2,
            clock=clock,
        )
        queue.record(_webhook_job())
        result = worker.run_once()
        assert result is not None
        assert result.status == "failed"
        assert result.error.startswith("diff_rejected:")
        record = queue.get_job(result.job_id)
        assert record is not None and record.status == "failed" and record.attempts == 1
        assert fake2.issue_posts() == []
        assert fake2.inline_posts() == []
    finally:
        queue.close()
        store.close()
        client2.close()


def test_publisher_inline_confidence_boundary_and_added_line_range_selection():
    nl = chr(10)
    diff = nl.join([
        'diff --git a/src/A.java b/src/A.java',
        'new file mode 100644',
        '--- /dev/null',
        '+++ b/src/A.java',
        '@@ -0,0 +1,3 @@',
        '+line one',
        '+line two',
        '+line three',
        '',
    ])
    fake = FakeGitHub(diff_text=diff)
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    try:
        publisher = GitHubPublisher(
            api=api,
            state_store=InMemoryPublicationState(clock=clock),
            clock=clock,
        )
        findings = [
            _finding("TX-1", severity="HIGH", confidence=0.80, path="src/A.java", line_start=2, line_end=3, evidence="e1"),
            _finding("TX-2", severity="HIGH", confidence=0.799, path="src/A.java", line_start=1, evidence="e2"),
            _finding("TX-3", severity="CRITICAL", confidence=0.99, path="src/A.java", line_start=10, line_end=12, evidence="e3"),
            _finding("TX-4", severity="LOW", confidence=0.99, path="src/A.java", line_start=1, evidence="e4"),
            _finding("TX-5", severity="HIGH", confidence=0.90, path="src/Missing.java", line_start=1, evidence="e5"),
        ]
        result = publisher.publish(_job(), _report(findings))
        assert result.status == "published"
        assert len(result.inline_comment_ids) == 1
        posts = fake.inline_posts()
        assert len(posts) == 1
        assert posts[0]["json"]["path"] == "src/A.java"
        assert posts[0]["json"]["line"] == 2
        assert posts[0]["json"]["side"] == "RIGHT"
        assert "TX-1" in posts[0]["json"]["body"]
        assert "TX-2" not in posts[0]["json"]["body"]
    finally:
        client.close()


# --------------------------------------------------------------------------- 发布状态 SQLite 与 E2E
def test_sqlite_publication_state_roundtrip_upsert_validation_and_clear(tmp_path):
    db_path = tmp_path / "state.db"
    state1 = SqlitePublicationState(db_path, clock=FakeClock())
    state2 = SqlitePublicationState(db_path, clock=FakeClock(FIXED_NOW + 10))
    try:
        assert state1.available is True
        assert state1.get(REPO, 7, "summary", SUMMARY_FINGERPRINT) is None
        created = state1.put(
            repo=REPO.upper(),
            pr_number=7,
            kind="summary",
            fingerprint=SUMMARY_FINGERPRINT,
            marker=summary_marker(REPO, 7),
            head_sha=HEAD_SHA,
            comment_id=123,
            status="published",
            run_id="rg-1",
        )
        assert created.id is not None
        assert created.repo == REPO
        assert created.comment_id == 123
        assert created.status == "published"
        assert created.created_at == created.updated_at

        loaded = state2.get(REPO, 7, "summary", SUMMARY_FINGERPRINT)
        assert loaded is not None and loaded.comment_id == 123 and loaded.created_at == created.created_at

        # upsert 保留 created_at 并更新状态/评论 ID。
        updated = state2.put(
            repo=REPO,
            pr_number=7,
            kind="summary",
            fingerprint=SUMMARY_FINGERPRINT,
            marker=summary_marker(REPO, 7),
            head_sha=NEXT_HEAD_SHA,
            comment_id=456,
            status="published",
            reason="updated",
            run_id="rg-2",
        )
        assert updated.id == created.id
        assert updated.created_at == created.created_at
        assert updated.updated_at != created.updated_at
        assert updated.comment_id == 456
        assert updated.head_sha == NEXT_HEAD_SHA

        inline = state1.put(
            repo=REPO,
            pr_number=7,
            kind="inline",
            fingerprint="fp-1",
            marker=inline_marker(REPO, 7, NEXT_HEAD_SHA, "fp-1"),
            head_sha=NEXT_HEAD_SHA,
            comment_id=None,
            status="fallback",
            reason="inline_422",
        )
        assert inline.status == "fallback"
        listed = state1.list_for_pr(REPO, 7)
        assert [item.kind for item in listed] == ["inline", "summary"]
        assert state1.list_for_pr(REPO, 8) == []

        with pytest.raises(ValueError):
            state1.get(REPO, 0, "summary", "fp")
        with pytest.raises(ValueError):
            state1.get("bad repo", 7, "summary", "fp")
        with pytest.raises(ValueError):
            state1.get(REPO, 7, "bad", "fp")
        with pytest.raises(ValueError):
            state1.get(REPO, 7, "summary", "")
        with pytest.raises(ValueError):
            state1.put(
                repo=REPO, pr_number=7, kind="bad", fingerprint="fp", marker="m",
                head_sha=HEAD_SHA, comment_id=None, status="published",
            )
        with pytest.raises(ValueError):
            state1.put(
                repo=REPO, pr_number=7, kind="inline", fingerprint="fp", marker="m",
                head_sha=HEAD_SHA, comment_id=None, status="bad",
            )
        with pytest.raises(ValueError):
            state1.put(
                repo=REPO, pr_number=7, kind="inline", fingerprint="fp", marker="m",
                head_sha=HEAD_SHA, comment_id=0, status="published",
            )
        with pytest.raises(ValueError):
            state1.put(
                repo=REPO, pr_number=7, kind="inline", fingerprint="fp", marker="m",
                head_sha="", comment_id=None, status="published",
            )
        with pytest.raises(ValueError):
            state1.list_for_pr(REPO, -1)

        state1.clear()
        assert state1.list_for_pr(REPO, 7) == []
        assert state2.get(REPO, 7, "summary", SUMMARY_FINGERPRINT) is None
        assert PUBLICATION_KINDS == ("summary", "inline")
        assert PUBLICATION_STATUSES == ("published", "fallback", "failed")
    finally:
        state1.close()
        state2.close()

    # 共享 Database 时 close 不关闭底层数据库连接。
    database = Database(tmp_path / "shared.db")
    shared = SqlitePublicationState(database, clock=FakeClock())
    shared.close()
    assert database.ping() is True
    database.close()

    # 使用未初始化 schema 的数据库时转换为 StorageError。
    bad_database = Database(tmp_path / "broken.db")
    with bad_database.connection() as connection:
        connection.execute("DROP TABLE publication_comments")
        connection.commit()
    broken = SqlitePublicationState(bad_database)
    try:
        with pytest.raises(StorageError):
            broken.get(REPO, 7, "summary", SUMMARY_FINGERPRINT)
        with pytest.raises(StorageError):
            broken.put(
                repo=REPO, pr_number=7, kind="summary", fingerprint=SUMMARY_FINGERPRINT,
                marker=summary_marker(REPO, 7), head_sha=HEAD_SHA, comment_id=1,
                status="published",
            )
        with pytest.raises(StorageError):
            broken.list_for_pr(REPO, 7)
        with pytest.raises(StorageError):
            broken.clear()
    finally:
        bad_database.close()


def test_worker_with_sqlite_publisher_posts_once_and_persists_state(tmp_path):
    fake = FakeGitHub()
    clock = FakeClock()
    api, client, _ = _api(fake, clock=clock)
    review_store = SqliteReviewStore(tmp_path / "e2e.db")
    queue = SqliteJobQueue(
        review_store.repository.database,
        max_attempts=2,
        lease_timeout_s=10,
        retry_base_delay_s=0,
        clock=clock,
    )
    publication_state = SqlitePublicationState(review_store.repository.database, clock=clock)
    try:
        publisher = GitHubPublisher(
            api=api,
            state_store=publication_state,
            max_diff_bytes=5 * 1024 * 1024,
            max_files=300,
            clock=clock,
        )
        worker = ReviewWorker(
            queue=queue,
            api=api,
            review_store=review_store,
            backend_factory=OfflineStubBackend,
            publisher=publisher,
            clock=clock,
        )
        queue.record(_webhook_job())
        result = worker.run_once()
        assert result is not None
        assert result.status == "succeeded"
        assert result.run_id is not None
        assert result.publication is not None
        assert result.publication.status == "published"
        assert result.publication.summary_comment_id is not None
        assert len(result.publication.inline_comment_ids) == 1
        assert fake.issue_posts() and len(fake.issue_comments) == 1
        assert len(fake.review_comments) == 1
        assert "TX-001" in fake.review_comments[0]["body"]
        assert SECRET_EVIDENCE not in json.dumps(fake.review_comments, ensure_ascii=False)
        summary_body = fake.issue_comments[0]["body"]
        assert summary_body.splitlines()[0] == summary_marker(REPO, 7)
        assert "degraded=" in summary_body

        states = publication_state.list_for_pr(REPO, 7)
        assert sorted(item.kind for item in states) == ["inline", "summary"]
        assert all(item.status == "published" and item.comment_id for item in states)
        record = queue.get_job(result.job_id)
        assert record is not None and record.status == "succeeded" and record.attempts == 1
        assert record.run_id == result.run_id
        report = review_store.repository.get_report(result.run_id)
        assert report is not None and report["run_id"] == result.run_id
    finally:
        queue.close()
        review_store.close()
        client.close()
