"""T5-5 反馈入口：验签评论指令、actor 权限、finding 归属、鉴权 API 与规则统计。"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.cli import app as cli_app
from repoguard.feedback import (
    FeedbackCommandError,
    parse_feedback_command,
    render_feedback_markdown,
)
from repoguard.storage import Database, ReviewRepository, StorageError

SECRET = "whsec_feedback_unit_test_secret_123456"
API_KEY = "feedback-api-key-unit-test-123456"
ALLOWED_REPO = "Octo-Org/Shop"
COMMENT_BODY_MARKER = "UNIQUE_FEEDBACK_COMMENT_BODY_MARKER_12345"


def _finding(index: int, *, rule_id: str = "TX-001", fingerprint: str | None = None) -> dict:
    item = {
        "rule_id": rule_id,
        "category": "transaction",
        "severity": "HIGH",
        "file_path": f"src/main/java/demo/Service{index}.java",
        "line_start": 10 + index,
        "line_end": 10 + index,
        "title": f"finding {index}",
        "evidence": f"evidence line {index}",
        "evidence_refs": [],
        "suggestion": "fix it",
        "confidence": 0.9,
        "source": "rule",
        "status": "open",
    }
    if fingerprint is not None:
        item["fingerprint"] = fingerprint
    return item


def _report(
    run_id: str,
    *,
    repo: str = "octo-org/shop",
    findings: list[dict] | None = None,
    created_at: str = "2026-12-21T00:00:00Z",
) -> dict:
    return {
        "schema_version": "0.1",
        "run_id": run_id,
        "repo": repo,
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "status": "completed",
        "degraded": False,
        "degrade_reason": None,
        "created_at": created_at,
        "prompt_hash": "sha256:" + "0" * 64,
        "model": {"provider": "offline-stub", "name": "deterministic-offline-stub"},
        "summary": {"headline": "test", "counts_by_severity": {}, "top_findings": []},
        "metrics": {"latency_ms": 1, "candidates": len(findings or [])},
        "findings": findings if findings is not None else [_finding(1)],
    }


def _save(
    repository: ReviewRepository,
    run_id: str,
    *,
    repo: str = "octo-org/shop",
    pr_number: int = 7,
    findings: list[dict] | None = None,
    created_at: str = "2026-12-21T00:00:00Z",
) -> list[dict]:
    repository.save_report(
        _report(run_id, repo=repo, findings=findings, created_at=created_at),
        pr_number=pr_number,
    )
    return repository.list_findings(run_id)


def _comment_payload(
    *,
    action: str = "created",
    repo: str = ALLOWED_REPO,
    pr_number: int = 7,
    comment_id: int = 501,
    body: str = "/rg accept 1",
    actor: str = "alice",
    association: str = "OWNER",
    is_pull_request: bool = True,
    note: str = COMMENT_BODY_MARKER,
) -> dict:
    issue: dict = {"number": pr_number}
    if is_pull_request:
        issue["pull_request"] = {"url": "https://api.github.com/repos/octo-org/shop/pulls/7"}
    return {
        "action": action,
        "issue": issue,
        "comment": {
            "id": comment_id,
            "body": body,
            "user": {"login": actor},
            "author_association": association,
        },
        "repository": {"full_name": repo},
        "installation": {"id": 99},
        "note": note,
    }


def _encode(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _headers(
    body: bytes,
    *,
    event: str = "issue_comment",
    delivery: str = "delivery-feedback-1",
    secret: str = SECRET,
) -> dict[str, str]:
    signature = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": signature,
    }


def _feedback_settings(db_path: Path, **overrides) -> ApiSettings:
    values = {
        "db_path": str(db_path),
        "github_webhook_secret": SECRET,
        "github_allowed_repos": (ALLOWED_REPO,),
    }
    values.update(overrides)
    return ApiSettings(**values)


# --------------------------------------------------------------------------- parser
def test_parse_feedback_command_supports_actions_targets_and_notes():
    cmd = parse_feedback_command("/rg accept 12  looks   right  ")
    assert cmd is not None
    assert (cmd.action, cmd.target_kind, cmd.target_value, cmd.note) == (
        "accepted",
        "finding_id",
        12,
        "looks right",
    )

    fp = "0123456789abcdef" * 4
    cases = [
        ("/rg false-positive #7", "false_positive", "finding_id", 7, None),
        ("/rg fp 8", "false_positive", "finding_id", 8, None),
        ("/rg ignore " + fp, "ignored", "fingerprint", fp, None),
        ("/rg accept sha256:" + fp + " ok", "accepted", "fingerprint", fp, "ok"),
        ("/rg false_positive fp:01234567", "false_positive", "fingerprint", "01234567", None),
        ("\n   \n/rg accept 3\nsecond line", "accepted", "finding_id", 3, None),
    ]
    for body, action, kind, value, note in cases:
        parsed = parse_feedback_command(body)
        assert parsed is not None, body
        assert parsed.action == action
        assert parsed.target_kind == kind
        assert parsed.target_value == value
        assert parsed.note == note


def test_parse_feedback_command_ignores_plain_comments_and_rejects_unknown():
    for body in ("", "   ", "LGTM", "please /rg accept 1", "/rgfoo accept 1"):
        assert parse_feedback_command(body) is None

    invalid = {
        "/rg": "unknown_command",
        "/rg approve 1": "unknown_command",
        "/rg accept": "missing_target",
        "/rg accept abc": "invalid_target",
        "/rg accept 0": "invalid_target",
        "/rg accept -1": "invalid_target",
        "/rg accept fp:xyz": "invalid_target",
        "/rg accept 0123456": "invalid_target",
        "/rg accept 1\n/rg ignore 2": None,
    }
    for body, reason in invalid.items():
        if reason is None:
            parsed = parse_feedback_command(body)
            assert parsed is not None and parsed.target_value == 1
            continue
        with pytest.raises(FeedbackCommandError) as exc_info:
            parse_feedback_command(body)
        assert exc_info.value.reason == reason

    long_note = parse_feedback_command("/rg accept 1 " + "x" * 600 + "\x00")
    assert long_note is not None and long_note.note is not None
    assert len(long_note.note) == 500


# --------------------------------------------------------------------------- repository
def test_repository_feedback_ownership_duplicate_and_rule_stats(tmp_path):
    repository = ReviewRepository(tmp_path / "fb.db")
    stale_findings = _save(
        repository, "run-old", created_at="2026-12-20T00:00:00Z", findings=[_finding(1)]
    )
    fingerprint_a = "aaaa0001" + "0" * 56
    fingerprint_b = "bbbb0002" + "0" * 56
    findings = _save(
        repository,
        "run-new",
        created_at="2026-12-21T00:00:00Z",
        findings=[
            _finding(1, fingerprint=fingerprint_a),
            _finding(2, rule_id="MB-002", fingerprint=fingerprint_b),
        ],
    )
    assert repository.resolve_finding_for_pr(
        "OCTO-ORG/SHOP", 7, finding_id=stale_findings[0]["id"]
    ) is None

    resolved = repository.resolve_finding_for_pr(
        "octo-org/shop", 7, finding_id=findings[0]["id"]
    )
    assert resolved is not None and resolved["run_id"] == "run-new"
    assert repository.resolve_finding_for_pr(
        "octo-org/shop", 7, fingerprint="aaaa0001"
    )["id"] == findings[0]["id"]
    assert repository.resolve_finding_for_pr(
        "octo-org/shop", 7, fingerprint="sha256:" + fingerprint_b.upper()
    )["id"] == findings[1]["id"]
    assert repository.resolve_finding_for_pr("octo-org/shop", 7, fingerprint="cccc0000") is None
    assert repository.resolve_finding_for_pr("other/repo", 7, finding_id=findings[0]["id"]) is None
    assert repository.resolve_finding_for_pr("octo-org/shop", 8, finding_id=findings[0]["id"]) is None

    recorded = repository.record_feedback(
        "accepted",
        finding_id=findings[0]["id"],
        run_id="run-new",
        actor="alice",
        comment="good catch",
        repo="Octo-Org/Shop",
        pr_number=7,
        source="api",
    )
    assert recorded["status"] == "recorded"
    assert recorded["finding_id"] == findings[0]["id"]

    duplicate = repository.record_feedback(
        "ignored",
        finding_id=findings[1]["id"],
        run_id="run-new",
        actor="bob",
        repo="octo-org/shop",
        pr_number=7,
        source="github_comment",
        external_id="octo-org/shop|7|comment:900",
    )
    assert duplicate["status"] == "recorded"
    replay = repository.record_feedback(
        "false_positive",
        finding_id=findings[0]["id"],
        run_id="run-new",
        actor="mallory",
        repo="octo-org/shop",
        pr_number=7,
        source="github_comment",
        external_id="octo-org/shop|7|comment:900",
    )
    assert replay["status"] == "duplicate"
    assert replay["feedback_id"] == duplicate["feedback_id"]
    assert replay["action"] == "ignored"
    assert len(repository.list_feedback()) == 2

    for kwargs, action in (
        ({"finding_id": findings[0]["id"], "run_id": "run-old"}, "accepted"),
        ({"finding_id": findings[0]["id"], "run_id": "run-new", "repo": "evil/repo", "pr_number": 7}, "accepted"),
        ({"finding_id": findings[0]["id"], "run_id": "run-new", "repo": "octo-org/shop", "pr_number": 8}, "accepted"),
        ({"finding_id": findings[0]["id"], "run_id": "run-new"}, "bad-action"),
        ({"finding_id": 99999, "run_id": "run-new"}, "accepted"),
    ):
        with pytest.raises(StorageError):
            repository.record_feedback(action, **kwargs)

    # 未关联 finding 的旧接口反馈会计入 unmapped_feedback，不影响规则统计。
    repository.add_feedback("ignored", run_id="run-new", actor="legacy")
    report = repository.feedback_report()
    assert report["schema_version"] == "feedback-report-0.1"
    assert report["auto_rule_changes"] is False
    assert report["total_feedback"] == 3
    assert report["unmapped_feedback"] == 1
    rules = {row["rule_id"]: row for row in report["rules"]}
    assert len(report["rules"]) == 13
    rules = {row["rule_id"]: row for row in report["rules"]}
    assert rules["unknown"]["total"] == 1
    assert rules["unknown"]["ignored"] == 1
    assert rules["TX-001"]["total"] == 1
    assert rules["TX-001"]["accepted"] == 1
    assert rules["TX-001"]["accepted_rate"] == 1.0
    assert rules["TX-001"]["false_positive_rate"] == 0.0
    assert rules["MB-002"]["ignored"] == 1
    assert rules["MB-002"]["ignored"] > 0 and rules["MB-002"]["accepted_rate"] == 0.0
    assert rules["CC-001"]["total"] == 0 and rules["CC-001"]["accepted_rate"] is None

    markdown = render_feedback_markdown(report)
    assert "# RepoGuard 规则反馈统计" in markdown
    assert "| TX-001 | 1 | 1 | 0 | 0 | 1.0000 | 0.0000 | 1 |" in markdown
    assert "不会自动禁用" in markdown

    with repository.database.connection() as connection:
        receipt_count = connection.execute("SELECT COUNT(*) FROM feedback_receipts").fetchone()[0]
    assert receipt_count == 1
    repository.clear()
    assert repository.list_feedback() == []
    with repository.database.connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM feedback_receipts").fetchone()[0] == 0


# --------------------------------------------------------------------------- webhook
def _webhook_client(tmp_path: Path):
    app = create_app(_feedback_settings(tmp_path / "webhook.db"))
    client = TestClient(app)
    repository = app.state.store.repository
    findings = _save(repository, "run-1", repo="octo-org/shop", pr_number=7)
    return client, repository, findings


def test_signed_issue_comment_feedback_requires_association_and_maps_finding(tmp_path, caplog):
    caplog.set_level("INFO", logger="repoguard.webhook")
    client, repository, findings = _webhook_client(tmp_path)
    finding_id = findings[0]["id"]

    # OWNER 指令：按 finding_id 写入 feedback。
    body = _encode(_comment_payload(body=f"/rg accept {finding_id} {COMMENT_BODY_MARKER}"))
    response = client.post("/webhooks/github", content=body, headers=_headers(body, delivery="d-1"))
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "accepted"
    assert response.json()["finding_id"] == finding_id
    assert COMMENT_BODY_MARKER not in response.text
    stored = repository.list_feedback()
    assert len(stored) == 1
    assert stored[0]["action"] == "accepted"
    assert stored[0]["actor"] == "alice"
    assert stored[0]["finding_id"] == finding_id
    assert COMMENT_BODY_MARKER not in caplog.text
    assert SECRET not in caplog.text and SECRET not in response.text

    # MEMBER 用 fingerprint 前缀映射；COLLABORATOR 用 false-positive。
    fingerprint = findings[0]["fingerprint"]
    body2 = _encode(
        _comment_payload(
            comment_id=502,
            actor="bob",
            association="MEMBER",
            body="/rg false-positive sha256:" + fingerprint,
        )
    )
    response2 = client.post("/webhooks/github", content=body2, headers=_headers(body2, delivery="d-2"))
    assert response2.status_code == 202, response2.text
    body3 = _encode(
        _comment_payload(
            comment_id=503,
            actor="carol",
            association="COLLABORATOR",
            body=f"/rg ignore {fingerprint[:10]}",
        )
    )
    response3 = client.post("/webhooks/github", content=body3, headers=_headers(body3, delivery="d-3"))
    assert response3.status_code == 202, response3.text
    assert [row["action"] for row in repository.list_feedback()] == [
        "accepted",
        "false_positive",
        "ignored",
    ]

    # 同一评论（同 comment_id）重放 -> 200 duplicate，不新增 feedback。
    replay = client.post("/webhooks/github", content=body, headers=_headers(body, delivery="d-replay"))
    assert replay.status_code == 200
    assert replay.json()["status"] == "duplicate"
    assert len(repository.list_feedback()) == 3

    # 外部用户（NONE / CONTRIBUTOR）不写入。
    for index, association in enumerate(("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR")):
        denied_body = _encode(
            _comment_payload(
                comment_id=600 + index,
                actor="mallory",
                association=association,
                body=f"/rg accept {finding_id}",
            )
        )
        denied = client.post(
            "/webhooks/github",
            content=denied_body,
            headers=_headers(denied_body, delivery=f"d-denied-{index}"),
        )
        assert denied.status_code == 204
        assert denied.text == ""
    assert "unauthorized_actor" in caplog.text
    assert "mallory" in caplog.text
    assert "NONE" in caplog.text
    assert COMMENT_BODY_MARKER not in caplog.text
    assert len(repository.list_feedback()) == 3


def test_issue_comment_rejects_forged_unknown_external_and_wrong_scope(tmp_path):
    client, repository, findings = _webhook_client(tmp_path)
    finding_id = findings[0]["id"]

    # 伪造签名 -> 401，验签先于 JSON 解析，不写反馈。
    body = _encode(_comment_payload(body=f"/rg accept {finding_id}"))
    forged = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, delivery="d-forged", secret="wrong-secret"),
    )
    assert forged.status_code == 401
    assert forged.json()["error"]["code"] == "INVALID_SIGNATURE"
    assert repository.list_feedback() == []

    # 未知指令、缺失目标、普通评论、非 created action、非 PR issue、非 allowlist 仓库 -> 204 不写入。
    rejected_payloads = [
        (_comment_payload(comment_id=701, body=f"/rg approve {finding_id}"), "issue_comment", "d-701", 204),
        (_comment_payload(comment_id=702, body="/rg accept"), "issue_comment", "d-702", 204),
        (_comment_payload(comment_id=703, body="LGTM"), "issue_comment", "d-703", 204),
        (_comment_payload(comment_id=704, body=f"/rg accept {finding_id}", action="edited"), "issue_comment", "d-704", 204),
        (_comment_payload(comment_id=705, body=f"/rg accept {finding_id}", is_pull_request=False), "issue_comment", "d-705", 204),
        (_comment_payload(comment_id=706, body=f"/rg accept {finding_id}", repo="evil-org/shop"), "issue_comment", "d-706", 204),
    ]
    for payload, event, delivery, expected_status in rejected_payloads:
        encoded = _encode(payload)
        response = client.post(
            "/webhooks/github",
            content=encoded,
            headers=_headers(encoded, event=event, delivery=delivery),
        )
        assert response.status_code == expected_status, (delivery, response.text)
    assert repository.list_feedback() == []

    # 目标 finding 属于其他 PR / 旧 run / 不存在 -> 204 不写入。
    _save(repository, "run-other-pr", repo="octo-org/shop", pr_number=99, findings=[_finding(1)])
    _save(
        repository,
        "run-older",
        repo="octo-org/shop",
        pr_number=7,
        created_at="2026-12-20T00:00:00Z",
        findings=[_finding(2)],
    )
    _save(
        repository,
        "run-latest",
        repo="octo-org/shop",
        pr_number=7,
        created_at="2026-12-22T00:00:00Z",
        findings=[_finding(3)],
    )
    latest_findings = repository.list_findings("run-latest")
    old_findings = repository.list_findings("run-older")
    other_findings = repository.list_findings("run-other-pr")
    for index, target in enumerate(
        (old_findings[0]["id"], other_findings[0]["id"], 999999)
    ):
        payload = _comment_payload(comment_id=800 + index, body=f"/rg accept {target}")
        encoded = _encode(payload)
        response = client.post(
            "/webhooks/github",
            content=encoded,
            headers=_headers(encoded, delivery=f"d-scope-{index}"),
        )
        assert response.status_code == 204
    assert repository.list_feedback() == []

    # 当前 run 的 finding 正常写入。
    current_payload = _comment_payload(comment_id=810, body=f"/rg accept {latest_findings[0]['id']}")
    encoded = _encode(current_payload)
    accepted = client.post(
        "/webhooks/github", content=encoded, headers=_headers(encoded, delivery="d-scope-ok")
    )
    assert accepted.status_code == 202
    assert len(repository.list_feedback()) == 1

    # 缺少 delivery header 的合法评论 -> 400，不写入。
    missing_delivery_payload = _comment_payload(comment_id=811, body=f"/rg ignore {latest_findings[0]['id']}")
    encoded = _encode(missing_delivery_payload)
    headers = _headers(encoded, delivery="d-unused")
    headers.pop("X-GitHub-Delivery")
    missing = client.post("/webhooks/github", content=encoded, headers=headers)
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "MISSING_DELIVERY"
    assert len(repository.list_feedback()) == 1


def test_issue_comment_with_memory_store_is_ignored_without_write(tmp_path):
    app = create_app(
        _feedback_settings(tmp_path / "mem.db"),
        store=InMemoryReviewStore(),
    )
    client = TestClient(app)
    body = _encode(_comment_payload(body="/rg accept 1"))
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 204
    assert response.text == ""


# --------------------------------------------------------------------------- authenticated API
def _api_client(tmp_path: Path, *, api_key: str | None = API_KEY):
    settings = ApiSettings(db_path=str(tmp_path / "api.db"), api_key=api_key)
    app = create_app(settings)
    client = TestClient(app)
    repository = app.state.store.repository
    findings = _save(repository, "run-api", repo="octo-org/shop", pr_number=7)
    return client, repository, findings


def test_feedback_api_requires_configured_api_key_and_validates_ownership(tmp_path):
    client, repository, findings = _api_client(tmp_path)
    finding_id = findings[0]["id"]
    payload = {
        "action": "accepted",
        "finding_id": finding_id,
        "repo": "Octo-Org/Shop",
        "pr_number": 7,
        "actor": "reviewer-1",
        "comment": "valid finding",
    }
    assert client.post("/feedback", json=payload).status_code == 401
    assert client.post("/feedback", json=payload, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/feedback/stats").status_code == 401
    assert repository.list_feedback() == []

    created = client.post("/feedback", json=payload, headers={"X-API-Key": API_KEY})
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["status"] == "recorded"
    assert data["finding_id"] == finding_id
    assert data["action"] == "accepted"
    assert "valid finding" not in created.text
    stored = repository.list_feedback()
    assert len(stored) == 1
    assert stored[0]["actor"] == "reviewer-1"
    assert stored[0]["comment"] == "valid finding"

    # 归属校验：错误 repo / pr / finding / 旧 run 都返回 404，不写入。
    _save(
        repository,
        "run-api-older",
        repo="octo-org/shop",
        pr_number=7,
        created_at="2026-12-20T00:00:00Z",
        findings=[_finding(2)],
    )
    old_finding = repository.list_findings("run-api-older")[0]
    _save(
        repository,
        "run-api-latest",
        repo="octo-org/shop",
        pr_number=7,
        created_at="2026-12-22T00:00:00Z",
        findings=[_finding(3)],
    )
    for bad in (
        dict(payload, finding_id=999999),
        dict(payload, repo="evil/repo"),
        dict(payload, pr_number=8),
        dict(payload, finding_id=old_finding["id"]),
        dict(payload, action="ignored", finding_id=findings[0]["id"]),
    ):
        response = client.post("/feedback", json=bad, headers={"X-API-Key": API_KEY})
        assert response.status_code == 404, (bad, response.text)
        assert response.json()["error"]["code"] == "FINDING_NOT_FOUND"
    assert len(repository.list_feedback()) == 1

    # 校验失败（多余字段 / 非法 action / 类型不符）-> 422，不写入。
    for bad in (
        dict(payload, extra_field="nope"),
        dict(payload, action="disable-rule"),
        dict(payload, finding_id="1"),
        dict(payload, comment="x" * 3000),
    ):
        response = client.post("/feedback", json=bad, headers={"X-API-Key": API_KEY})
        assert response.status_code == 422, (bad, response.text)
    assert len(repository.list_feedback()) == 1

    stats = client.get("/feedback/stats", headers={"X-API-Key": API_KEY})
    assert stats.status_code == 200, stats.text
    report = stats.json()
    assert report["auto_rule_changes"] is False
    assert report["total_feedback"] == 1
    rules = {row["rule_id"]: row for row in report["rules"]}
    assert rules["TX-001"]["accepted"] == 1
    assert rules["TX-001"]["accepted_rate"] == 1.0

    # 未配置 API Key 时即使本机访问也拒绝反馈入口。
    no_key_client, _, _ = _api_client(tmp_path / "nokey", api_key=None)
    denied = no_key_client.post("/feedback", json=payload)
    assert denied.status_code == 401
    assert "REPOGUARD_API_KEY" in denied.json()["error"]["message"]
    assert no_key_client.get("/feedback/stats").status_code == 401


def test_feedback_api_unavailable_for_in_memory_store(tmp_path):
    settings = ApiSettings(
        db_path=str(tmp_path / "unused.db"),
        api_key=API_KEY,
    )
    app = create_app(settings, store=InMemoryReviewStore())
    client = TestClient(app)
    response = client.post(
        "/feedback",
        json={
            "action": "ignored",
            "finding_id": 1,
            "repo": "octo-org/shop",
            "pr_number": 7,
            "actor": "reviewer",
        },
        headers={"X-API-Key": API_KEY},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "FEEDBACK_STORE_UNAVAILABLE"
    assert client.get("/feedback/stats", headers={"X-API-Key": API_KEY}).status_code == 503


# --------------------------------------------------------------------------- CLI stats
def test_cli_feedback_stats_outputs_json_and_markdown(tmp_path):
    db_path = tmp_path / "cli.db"
    repository = ReviewRepository(db_path)
    findings = _save(repository, "run-cli", repo="octo-org/shop", pr_number=7)
    repository.record_feedback(
        "false_positive",
        finding_id=findings[0]["id"],
        run_id="run-cli",
        actor="alice",
        comment="not a bug",
        repo="octo-org/shop",
        pr_number=7,
        source="api",
    )
    repository.close()

    runner = CliRunner()
    json_result = runner.invoke(cli_app, ["feedback", "stats", "--db", str(db_path), "--format", "json"])
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    assert payload["total_feedback"] == 1
    rule = {row["rule_id"]: row for row in payload["rules"]}["TX-001"]
    assert rule["false_positive"] == 1
    assert rule["false_positive_rate"] == 1.0

    md_out = tmp_path / "out" / "feedback.md"
    md_result = runner.invoke(
        cli_app,
        ["feedback", "stats", "--db", str(db_path), "--format", "md", "--output", str(md_out)],
    )
    assert md_result.exit_code == 0, md_result.output
    text = md_out.read_text(encoding="utf-8")
    assert "# RepoGuard 规则反馈统计" in text
    assert "不会自动禁用" in text
    assert "| TX-001 | 1 | 0 | 1 | 0 | 0.0000 | 1.0000 | 1 |" in text

    bad_format = runner.invoke(cli_app, ["feedback", "stats", "--db", str(db_path), "--format", "xml"])
    assert bad_format.exit_code == 2

    # 空库也能输出零统计（不回退读取/修改任何规则）。
    empty_db = tmp_path / "empty.db"
    empty_result = runner.invoke(cli_app, ["feedback", "stats", "--db", str(empty_db), "--format", "json"])
    assert empty_result.exit_code == 0, empty_result.output
    assert json.loads(empty_result.output)["total_feedback"] == 0
