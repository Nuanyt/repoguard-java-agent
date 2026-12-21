"""V1 端到端离线联调：签名 Webhook → SQLite 队列 → Worker 审查/发布 → 评论指令反馈 → 统计 API。"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from repoguard.agents import OfflineStubBackend
from repoguard.api import ApiSettings, SqliteReviewStore, create_app
from repoguard.webhook import (
    GitHubAPIClient,
    GitHubAppAuth,
    GitHubPublisher,
    ReviewWorker,
    SqliteJobQueue,
    SqlitePublicationState,
    summary_marker,
)

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
FIXED_NOW = 1_800_000_000.0
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
REPO = "octo-org/shop"
WEBHOOK_SECRET = "whsec_v1_e2e_test_secret_123456"
API_KEY = "v1-e2e-api-key-test-123456"
TOKEN = "ghs_v1_e2e_test_secret_token_123"


class FakeClock:
    def __init__(self, now: float = FIXED_NOW) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now


class StaticAuth(GitHubAppAuth):
    def __init__(self, base_url: str = "https://api.github.test") -> None:
        self._config = SimpleNamespace(api_base_url=base_url, http_timeout_s=5.0)

    def get_installation_token(self, installation_id: int) -> str:
        return TOKEN


class FakeGitHub:
    """最小内存 GitHub API：PR HEAD/diff 与 issue/review comments。"""

    def __init__(self, *, head: str = HEAD_SHA, diff_text: str = SAMPLE_DIFF) -> None:
        self.head = head
        self.diff_text = diff_text
        self.issue_comments: list[dict] = []
        self.review_comments: list[dict] = []
        self.next_id = 1000

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path
        accept = request.headers.get("accept", "")
        body = json.loads(request.content.decode("utf-8")) if request.content else None

        if method == "GET" and path == f"/repos/{REPO}/pulls/7":
            if "application/vnd.github.v3.diff" in accept:
                return httpx.Response(200, content=self.diff_text.encode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "number": 7,
                    "state": "open",
                    "draft": False,
                    "head": {"sha": self.head},
                    "base": {"sha": BASE_SHA},
                },
            )
        if method == "GET" and path == f"/repos/{REPO}/issues/7/comments":
            return httpx.Response(200, json=self.issue_comments)
        if method == "POST" and path == f"/repos/{REPO}/issues/7/comments":
            self.next_id += 1
            comment = {"id": self.next_id, "body": body["body"]}
            self.issue_comments.append(comment)
            return httpx.Response(201, json=comment)
        if method == "PATCH" and path.startswith(f"/repos/{REPO}/issues/comments/"):
            comment_id = int(path.rsplit("/", 1)[1])
            for comment in self.issue_comments:
                if comment["id"] == comment_id:
                    comment["body"] = body["body"]
                    return httpx.Response(200, json=comment)
            return httpx.Response(404, json={"message": "not found"})
        if method == "GET" and path == f"/repos/{REPO}/pulls/7/comments":
            return httpx.Response(200, json=self.review_comments)
        if method == "POST" and path == f"/repos/{REPO}/pulls/7/comments":
            if body.get("commit_id") != self.head:
                return httpx.Response(422, json={"message": "stale position"})
            self.next_id += 1
            comment = {
                "id": self.next_id,
                "body": body["body"],
                "path": body.get("path"),
                "line": body.get("line"),
            }
            self.review_comments.append(comment)
            return httpx.Response(201, json=comment)
        return httpx.Response(404, json={"message": "unknown endpoint"})


def _signed(payload: dict, *, event: str, delivery: str) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = "sha256=" + hmac.new(WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": signature,
    }
    return body, headers


def _pr_payload() -> dict:
    return {
        "action": "opened",
        "number": 7,
        "pull_request": {
            "number": 7,
            "draft": False,
            "head": {"sha": HEAD_SHA},
            "base": {"sha": BASE_SHA},
        },
        "repository": {"full_name": REPO},
        "installation": {"id": 99},
        "sender": {"login": "alice"},
    }


def _comment_payload(body: str, *, comment_id: int, association: str = "OWNER") -> dict:
    return {
        "action": "created",
        "issue": {
            "number": 7,
            "pull_request": {"url": f"https://api.github.com/repos/{REPO}/pulls/7"},
        },
        "comment": {
            "id": comment_id,
            "body": body,
            "user": {"login": "alice"},
            "author_association": association,
        },
        "repository": {"full_name": REPO},
        "installation": {"id": 99},
    }


def test_v1_end_to_end_webhook_worker_publish_feedback_and_stats(tmp_path):
    db_path = tmp_path / "v1-e2e.db"
    settings = ApiSettings(
        db_path=str(db_path),
        api_key=API_KEY,
        github_webhook_secret=WEBHOOK_SECRET,
        github_allowed_repos=(REPO,),
    )
    app = create_app(settings)
    fake = FakeGitHub()
    clock = FakeClock()
    http_client = httpx.Client(transport=httpx.MockTransport(fake.handler))
    api = GitHubAPIClient(StaticAuth(), client=http_client, clock=clock, sleep=lambda _: None)
    queue = SqliteJobQueue(
        db_path,
        max_attempts=2,
        lease_timeout_s=10,
        retry_base_delay_s=0,
        clock=clock,
    )
    review_store = SqliteReviewStore(db_path)
    publication_state = SqlitePublicationState(review_store.repository.database, clock=clock)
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

    try:
        with TestClient(app) as client:
            # 1) 签名 Webhook 入队；同 delivery / 同 payload 重放不重复建任务。
            body, headers = _signed(_pr_payload(), event="pull_request", delivery="delivery-v1-1")
            accepted = client.post("/webhooks/github", content=body, headers=headers)
            assert accepted.status_code == 202, accepted.text
            replay = client.post("/webhooks/github", content=body, headers=headers)
            assert replay.status_code == 200
            assert replay.json()["status"] == "duplicate"
            assert queue.count("queued") == 1

            # 2) Worker 消费任务：审查 → 持久化报告 → 发布摘要/行内评论。
            result = worker.run_once()
            assert result is not None
            assert result.status == "succeeded", result.error
            assert result.run_id is not None
            assert result.publication is not None
            assert result.publication.status == "published"
            assert result.publication.summary_comment_id is not None
            assert fake.issue_comments and len(fake.issue_comments) == 1
            assert fake.issue_comments[0]["body"].splitlines()[0] == summary_marker(REPO, 7)
            assert len(fake.review_comments) <= 3
            assert any("TX-001" in comment["body"] for comment in fake.review_comments)

            # 3) 队列已空：再次轮询不会重复评论；重放 Webhook 也不会新建任务。
            assert worker.run_once() is None
            assert len(fake.issue_comments) == 1
            assert len(fake.review_comments) <= 3
            replay_again = client.post("/webhooks/github", content=body, headers=headers)
            assert replay_again.status_code == 200
            assert queue.count("queued") == 0

            findings = review_store.repository.list_findings(result.run_id)
            assert findings
            finding = findings[0]
            stats_without_key = client.get("/feedback/stats")
            assert stats_without_key.status_code == 401

            # 4) 签名 issue_comment 反馈指令（OWNER）写入，重放幂等。
            comment_payload = _comment_payload(
                f"/rg accept {finding['id']} confirmed-in-e2e",
                comment_id=501,
            )
            comment_body, comment_headers = _signed(
                comment_payload,
                event="issue_comment",
                delivery="delivery-v1-comment-1",
            )
            feedback = client.post("/webhooks/github", content=comment_body, headers=comment_headers)
            assert feedback.status_code == 202, feedback.text
            assert feedback.json()["status"] == "accepted"
            assert "confirmed-in-e2e" not in feedback.text
            feedback_replay = client.post(
                "/webhooks/github",
                content=comment_body,
                headers={**comment_headers, "X-GitHub-Delivery": "delivery-v1-comment-replay"},
            )
            assert feedback_replay.status_code == 200
            assert feedback_replay.json()["status"] == "duplicate"

            # 5) 鉴权统计 API 返回规则计数，且声明不自动改规则。
            stats = client.get("/feedback/stats", headers={"X-API-Key": API_KEY})
            assert stats.status_code == 200, stats.text
            report = stats.json()
            assert report["auto_rule_changes"] is False
            assert report["total_feedback"] == 1
            rules = {row["rule_id"]: row for row in report["rules"]}
            assert rules[finding["rule_id"]]["accepted"] == 1
            assert API_KEY not in stats.text and WEBHOOK_SECRET not in stats.text
            assert TOKEN not in stats.text
    finally:
        queue.close()
        review_store.close()
        publication_state.close()
        http_client.close()
