"""P0 本地工作台 API、静态页面与安全边界测试。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker

from repoguard.agents import load_schema
from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.api.app import SERVICE_VERSION
from repoguard.ui.logging import append_ui_log
from repoguard.ui.paths import ui_log_path
from repoguard.ui.security import is_allowed_ui_host, is_allowed_ui_origin

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
REPORT_VALIDATOR = Draft202012Validator(
    load_schema("report.schema.json"), format_checker=FormatChecker()
)
UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {
    "X-RepoGuard-UI": "1",
    "Origin": UI_BASE,
}


def _assert_error(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


def _assert_report_schema(report: dict) -> None:
    errors = sorted(REPORT_VALIDATOR.iter_errors(report), key=lambda item: list(item.absolute_path))
    assert not errors, [error.message for error in errors]


def _payload(**overrides):
    body = {
        "repo": "github.com/demo/shop",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "diff": SAMPLE_DIFF,
    }
    body.update(overrides)
    return body


def _new_ui_client(tmp_path, *, use_sqlite: bool = False, settings: ApiSettings | None = None):
    if settings is None:
        settings = ApiSettings(
            host="127.0.0.1",
            api_key="ui-secret-api-key",
            db_path=str(tmp_path / "repoguard.db"),
        )
    store = None if use_sqlite else InMemoryReviewStore()
    app = create_app(settings, store=store, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    return client, app, app.state.store


def _login(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200, response.text


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _make_java_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "order-service"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "RepoGuard Test")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    java_path = repo / "src/main/java/com/repoguard/shop/order/OrderServiceImpl.java"
    java_path.parent.mkdir(parents=True, exist_ok=True)
    java_lines = [line[1:] for line in SAMPLE_DIFF.splitlines() if line.startswith("+") and not line.startswith("+++")]
    java_path.write_text("\n".join(java_lines) + "\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add order service")
    base_sha = _git(repo, "rev-parse", "HEAD~1").stdout.strip()
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, base_sha, head_sha


def test_ui_is_opt_in_and_default_api_surface_unchanged():
    app = create_app(ApiSettings(), store=InMemoryReviewStore())
    assert app.state.ui_enabled is False
    assert app.state.ui_session_token is None
    client = TestClient(app)
    _assert_error(client.get("/"), 404, "NOT_FOUND")
    _assert_error(client.get("/ui/api/status"), 404, "NOT_FOUND")
    assert client.get("/health").status_code == 200
    review = client.post("/review", json=_payload())
    assert review.status_code == 200, review.text
    assert review.headers["X-Review-Id"] == review.json()["run_id"]


def test_ui_index_sets_session_cookie_and_serves_local_assets():
    client, _app, _store = _new_ui_client(Path("."))
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "RepoGuard 本地工作台" in response.text
    assert "/ui/assets/app.js" in response.text
    assert "/ui/assets/styles.css" in response.text
    assert "/ui/assets/app.js?v=" in response.text
    assert "/ui/assets/styles.css?v=" in response.text
    assert "__ASSET_VERSION__" not in response.text
    assert response.headers.get("cache-control") == "no-store"
    assert "https://" not in response.text
    assert "http://" not in response.text

    set_cookie = response.headers.get("set-cookie", "")
    lowered = set_cookie.lower()
    assert "repoguard_ui_session=" in lowered
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert "path=/" in lowered
    cookie_value = client.cookies.get("repoguard_ui_session")
    assert cookie_value
    assert cookie_value != "ui-secret-api-key"
    assert len(cookie_value) >= 32

    second = client.get("/")
    assert second.status_code == 200
    assert "set-cookie" not in second.headers

    js = client.get("/ui/assets/app.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert js.headers.get("cache-control") == "no-store"
    assert "apiFetch" in js.text
    css = client.get("/ui/assets/styles.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert css.headers.get("cache-control") == "no-store"
    assert "--primary" in css.text


def test_ui_host_origin_header_and_cookie_security():
    for host in (
        "127.0.0.1",
        "127.0.0.1:8000",
        "localhost",
        "localhost:8000",
        "[::1]",
        "[::1]:8000",
        "127.1.2.3:5000",
    ):
        assert is_allowed_ui_host(host) is True, host
    for host in (
        "",
        "evil.example",
        "127.0.0.1.evil.example",
        "127.0.0.1@evil.example",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "127.0.0.1:abc",
        "http://127.0.0.1:8000",
        "::1",
        None,
    ):
        assert is_allowed_ui_host(host) is False, host

    assert is_allowed_ui_origin(None, "127.0.0.1:8000") is True
    assert is_allowed_ui_origin("http://127.0.0.1:8000", "127.0.0.1:8000") is True
    assert is_allowed_ui_origin("https://localhost:8000/", "localhost:8000") is True
    for origin in (
        "http://evil.example",
        "http://127.0.0.1:8001",
        "null",
        "file:///tmp/x",
        "http://user@127.0.0.1:8000",
        "http://127.0.0.1:8000/path",
        "javascript:alert(1)",
    ):
        assert is_allowed_ui_origin(origin, "127.0.0.1:8000") is False, origin

    client, _app, _store = _new_ui_client(Path("."))
    response = client.get("/ui/api/status", headers={"Origin": UI_BASE})
    _assert_error(response, 403, "UI_HEADER_REQUIRED")

    _login(client)
    _assert_error(client.get("/ui/api/status"), 403, "UI_HEADER_REQUIRED")
    _assert_error(
        client.get(
            "/ui/api/status",
            headers={"X-RepoGuard-UI": "1", "Origin": "http://evil.example"},
        ),
        403,
        "INVALID_ORIGIN",
    )
    _assert_error(
        client.get(
            "/ui/api/status",
            headers={"X-RepoGuard-UI": "1", "Origin": "http://127.0.0.1:9999"},
        ),
        403,
        "INVALID_ORIGIN",
    )
    assert client.get("/ui/api/status", headers=UI_HEADERS).status_code == 200

    client.cookies.clear()
    _assert_error(client.get("/ui/api/status", headers=UI_HEADERS), 401, "UI_SESSION_REQUIRED")

    _assert_error(client.get("/", headers={"host": "evil.example"}), 400, "INVALID_HOST")
    _assert_error(client.get("/ui/api/status", headers={"host": "evil.example"}), 400, "INVALID_HOST")
    # 原有 /health 等接口不受 UI Host 守卫影响
    assert client.get("/health", headers={"host": "evil.example"}).status_code == 200


def test_ui_status_exposes_capabilities_without_secrets(tmp_path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="api-secret-value",
        db_path=str(tmp_path / "ui.db"),
        llm_provider="openai-compatible",
        llm_model_name="demo-model",
        llm_base_url="https://llm.example.invalid/v1",
        llm_api_key="llm-secret-value",
        live_llm_configured=True,
        github_app_id="12345",
        github_private_key_path=str(tmp_path / "private-key.pem"),
        github_webhook_secret="webhook-secret-value",
        github_allowed_repos=("demo/shop",),
    )
    client, _app, _store = _new_ui_client(tmp_path, settings=settings)
    _login(client)
    response = client.get("/ui/api/status", headers=UI_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == SERVICE_VERSION
    assert body["service"] == {"host": "127.0.0.1", "port": 8000, "loopback_only": True}
    adapter = body["model"].pop("adapter")
    assert adapter["tier"] == "paid_api"
    assert adapter["adapter"] == "openai_compatible_json"
    assert adapter["thinking_disabled"] is False
    assert "付费 API" in adapter["decision_reason"]
    assert body["model"] == {
        "provider": "openai-compatible",
        "name": "demo-model",
        "live_configured": True,
        "configured": True,
        "connection": "untested",
        "connection_label": "已配置 · 待测试",
        "last_tested_at": None,
        "latency_ms": None,
        "base_url_configured": True,
        "missing": [],
    }
    assert body["llm"]["adapter"]["tier"] == "paid_api"
    assert body["database"] == {
        "backend": "memory",
        "available": True,
        "reviews": 0,
    }
    assert body["github"] == {
        "app_configured": True,
        "webhook_configured": True,
        "allowlist_size": 1,
        "configured": True,
        "missing": [],
    }
    assert body["worker"]["configured"] is True
    assert body["worker"]["managed_by_ui"] is True
    assert body["worker"]["queue"]["available"] is False
    assert body["worker"]["state"] == "stopped"
    assert body["features"] == {
        "ui": True,
        "diff_review": True,
        "git_range_review": True,
        "folder_scan": True,
        "ide_bridge": True,
        "github_repo_scan": True,
        "github_private_repo": True,
        "worker_control": True,
        "settings_edit": True,
        "eval_tasks": True,
        "index_tasks": True,
        "mcp_config": True,
        "skills": True,
        "deep_scan": False,
        "docker_page": True,
        "quality_dashboard": True,
    }
    assert [rule["id"] for rule in body["rules"]] == [
        "TX-001",
        "TX-002",
        "MB-001",
        "MB-002",
        "CA-001",
        "CA-002",
        "CA-003",
        "LK-001",
        "MQ-001",
        "CC-001",
        "CC-002",
        "SE-001",
    ]
    assert body["rules"][0] == {"id": "TX-001", "category": "transaction", "severity": "HIGH"}
    assert body["logs"]["available"] is True

    text = response.text
    for secret in (
        "api-secret-value",
        "webhook-secret-value",
        "private-key.pem",
        "12345",
        "llm-secret-value",
    ):
        assert secret not in text

    incomplete_client, _app2, _store2 = _new_ui_client(tmp_path / "incomplete")
    _login(incomplete_client)
    incomplete = incomplete_client.get("/ui/api/status", headers=UI_HEADERS).json()
    assert incomplete["github"]["configured"] is False
    assert incomplete["github"]["missing"] == [
        "REPOGUARD_GITHUB_APP_ID",
        "REPOGUARD_GITHUB_PRIVATE_KEY_PATH",
        "REPOGUARD_GITHUB_WEBHOOK_SECRET",
        "REPOGUARD_GITHUB_ALLOWED_REPOS",
    ]
    assert incomplete["worker"]["configured"] is False
    assert incomplete["model"]["live_configured"] is False


def test_ui_diff_review_history_detail_export_and_api_auth(tmp_path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="api-secret-key",
        db_path=str(tmp_path / "ui.db"),
    )
    client, app, _store = _new_ui_client(tmp_path, use_sqlite=True, settings=settings)
    try:
        _login(client)
        payload = _payload(rules=["TX-001"], max_findings=10, use_llm=False)
        response = client.post("/ui/api/reviews/diff", json=payload, headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        report = response.json()
        _assert_report_schema(report)
        assert report["status"] == "completed"
        assert report["repo"] == "github.com/demo/shop"
        assert [finding["rule_id"] for finding in report["findings"]] == ["TX-001"]
        run_id = response.headers["X-Review-Id"]
        assert run_id == report["run_id"]

        # 浏览器会话 Cookie 不能绕过原有 API Key 保护
        _assert_error(client.post("/review", json=payload), 401, "UNAUTHORIZED")

        listing_response = client.get("/ui/api/reviews", headers=UI_HEADERS)
        assert listing_response.status_code == 200
        listing = listing_response.json()
        assert listing["total"] == 1
        assert listing["limit"] == 20 and listing["offset"] == 0
        item = listing["items"][0]
        assert item["run_id"] == run_id
        assert item["repo"] == "github.com/demo/shop"
        assert item["status"] == "completed"
        assert item["degraded"] is False
        assert item["summary"]["counts_by_severity"]["HIGH"] == 1
        assert item["model"] == {"provider": "offline-stub", "name": "deterministic-offline-stub"}
        assert "findings" not in item
        assert "diff" not in item

        filtered = client.get(
            "/ui/api/reviews?repo=shop&status=completed&limit=1&offset=0",
            headers=UI_HEADERS,
        ).json()
        assert filtered["total"] == 1 and len(filtered["items"]) == 1
        empty = client.get("/ui/api/reviews?repo=other", headers=UI_HEADERS).json()
        assert empty["total"] == 0 and empty["items"] == []
        _assert_error(
            client.get("/ui/api/reviews?status=bogus", headers=UI_HEADERS),
            422,
            "INVALID_STATUS",
        )
        _assert_error(
            client.get("/ui/api/reviews?limit=0", headers=UI_HEADERS),
            422,
            "INVALID_REQUEST",
        )

        detail = client.get(f"/ui/api/reviews/{run_id}", headers=UI_HEADERS)
        assert detail.status_code == 200
        assert detail.json() == report
        _assert_error(
            client.get("/ui/api/reviews/missing-id", headers=UI_HEADERS),
            404,
            "NOT_FOUND",
        )

        json_export = client.get(f"/ui/api/reviews/{run_id}/export?format=json", headers=UI_HEADERS)
        assert json_export.status_code == 200
        assert "application/json" in json_export.headers["content-type"]
        assert f'filename="repoguard-{run_id}.json"' in json_export.headers["content-disposition"]
        assert json.loads(json_export.text) == report

        md_export = client.get(f"/ui/api/reviews/{run_id}/export?format=md", headers=UI_HEADERS)
        assert md_export.status_code == 200
        assert "text/markdown" in md_export.headers["content-type"]
        assert f'filename="repoguard-{run_id}.md"' in md_export.headers["content-disposition"]
        assert "# RepoGuard 审查报告" in md_export.text
        assert "TX-001" in md_export.text
        assert run_id in md_export.text

        _assert_error(
            client.get(f"/ui/api/reviews/{run_id}/export?format=pdf", headers=UI_HEADERS),
            422,
            "INVALID_REQUEST",
        )
        _assert_error(
            client.get("/ui/api/reviews/missing-id/export?format=json", headers=UI_HEADERS),
            404,
            "NOT_FOUND",
        )
        _assert_error(
            client.post(
                "/ui/api/reviews/diff",
                json=_payload(diff="   "),
                headers=UI_HEADERS,
            ),
            422,
            "EMPTY_DIFF",
        )
    finally:
        app.state.store.close()


def test_ui_git_review_success_and_safe_errors(tmp_path):
    repo, base_sha, head_sha = _make_java_repo(tmp_path)
    client, app, _store = _new_ui_client(tmp_path, use_sqlite=False)
    try:
        _login(client)
        payload = {
            "repo_path": str(repo),
            "base": base_sha,
            "head": head_sha,
            "repo": "local/order-service",
            "rules": ["TX-001"],
            "max_findings": 5,
            "use_llm": False,
        }
        response = client.post("/ui/api/reviews/git", json=payload, headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        report = response.json()
        _assert_report_schema(report)
        assert report["repo"] == "local/order-service"
        assert report["base_sha"] == base_sha
        assert report["head_sha"] == head_sha
        assert [finding["rule_id"] for finding in report["findings"]] == ["TX-001"]

        missing_path = tmp_path / "no-such-repo"
        missing = client.post(
            "/ui/api/reviews/git",
            json={"repo_path": str(missing_path), "base": "HEAD~1", "head": "HEAD"},
            headers=UI_HEADERS,
        )
        error = _assert_error(missing, 422, "INVALID_GIT_REPO")
        assert str(missing_path) not in error["message"]

        bad_ref = client.post(
            "/ui/api/reviews/git",
            json={"repo_path": str(repo), "base": "no-such-ref", "head": "HEAD"},
            headers=UI_HEADERS,
        )
        error = _assert_error(bad_ref, 422, "GIT_DIFF_FAILED")
        assert str(repo) not in error["message"]
        assert "no-such-ref" not in error["message"]

        _assert_error(
            client.post(
                "/ui/api/reviews/git",
                json={**payload, "diff": "unexpected"},
                headers=UI_HEADERS,
            ),
            422,
            "INVALID_REQUEST",
        )
        _assert_error(
            client.post(
                "/ui/api/reviews/git",
                json={**payload, "rules": []},
                headers=UI_HEADERS,
            ),
            422,
            "INVALID_REQUEST",
        )
        _assert_error(
            client.post(
                "/ui/api/reviews/git",
                json={**payload, "rules": ["UNKNOWN-1"]},
                headers=UI_HEADERS,
            ),
            422,
            "INVALID_REQUEST",
        )
        _assert_error(
            client.post(
                "/ui/api/reviews/git",
                json={**payload, "repo_path": "bad\npath"},
                headers=UI_HEADERS,
            ),
            422,
            "INVALID_REQUEST",
        )
    finally:
        app.state.store.close()


def test_ui_git_review_respects_diff_size_limit(tmp_path):
    repo, base_sha, head_sha = _make_java_repo(tmp_path)
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-secret-api-key",
        db_path=str(tmp_path / "ui.db"),
        max_diff_bytes=64,
    )
    client, app, _store = _new_ui_client(tmp_path, settings=settings)
    try:
        _login(client)
        response = client.post(
            "/ui/api/reviews/git",
            json={
                "repo_path": str(repo),
                "base": base_sha,
                "head": head_sha,
                "use_llm": False,
            },
            headers=UI_HEADERS,
        )
        error = _assert_error(response, 413, "DIFF_TOO_LARGE")
        assert error["details"]["max_diff_bytes"] == 64
        assert str(repo) not in response.text

        parsed_response = client.post(
            "/ui/api/reviews/diff",
            json=_payload(diff=SAMPLE_DIFF),
            headers=UI_HEADERS,
        )
        parsed_error = _assert_error(parsed_response, 413, "DIFF_TOO_LARGE")
        assert parsed_error["details"]["max_diff_bytes"] == 64
    finally:
        app.state.store.close()


def test_ui_diff_review_rejects_oversized_request_body_before_parsing(tmp_path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-secret-api-key",
        db_path=str(tmp_path / "ui.db"),
        max_diff_bytes=100,
    )
    client, app, _store = _new_ui_client(tmp_path, settings=settings)
    try:
        _login(client)
        response = client.post(
            "/ui/api/reviews/diff",
            json=_payload(diff="x" * 70_000),
            headers=UI_HEADERS,
        )
        error = _assert_error(response, 413, "DIFF_TOO_LARGE")
        assert error["details"] == {"max_diff_bytes": 100}
    finally:
        app.state.store.close()


def test_ui_logs_endpoint_sanitizes_and_validates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    append_ui_log("启动 api_key=log-secret-value ghp_1234567890abcdefghij")
    log_path = ui_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("2026-01-01T00:00:00Z raw token=raw-secret-value\n")

    client, _app, _store = _new_ui_client(tmp_path)
    _login(client)
    response = client.get("/ui/api/logs?lines=10", headers=UI_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["path"] == ".repoguard/logs/ui.log"
    text = "\n".join(body["lines"])
    assert "启动" in text
    assert "log-secret-value" not in text
    assert "ghp_1234567890abcdefghij" not in text
    assert "raw-secret-value" not in text
    assert "[redacted]" in text
    assert "[redacted]" in response.text
    _assert_error(
        client.get("/ui/api/logs?lines=0", headers=UI_HEADERS),
        422,
        "INVALID_REQUEST",
    )


def test_in_memory_store_list_reviews_filters_sorts_and_paginates():
    store = InMemoryReviewStore()
    rows = [
        ("run-0", "github.com/demo/shop", "completed", False, None, "2026-01-01T00:00:00Z"),
        ("run-1", "github.com/demo/shop", "degraded", True, "truncated", "2026-01-03T00:00:00Z"),
        ("run-2", "github.com/other/app", "completed", False, None, "2026-01-02T00:00:00Z"),
    ]
    for run_id, repo, status, degraded, reason, created_at in rows:
        store.put(
            {
                "run_id": run_id,
                "repo": repo,
                "base_sha": "a" * 40,
                "head_sha": "b" * 40,
                "status": status,
                "degraded": degraded,
                "degrade_reason": reason,
                "summary": {
                    "headline": "headline",
                    "counts_by_severity": {"HIGH": 1},
                    "top_findings": ["TX-001"],
                },
                "metrics": {"latency_ms": 12, "token_in": 3, "token_out": 4, "cost_cny": 0.0},
                "model": {"provider": "offline-stub", "name": "stub"},
                "created_at": created_at,
            }
        )

    items, total = store.list_reviews()
    assert total == 3
    assert [item["run_id"] for item in items] == ["run-1", "run-2", "run-0"]
    assert items[0]["degraded"] is True and items[0]["degrade_reason"] == "truncated"

    shop_items, shop_total = store.list_reviews(repo="SHOP")
    assert shop_total == 2
    assert {item["run_id"] for item in shop_items} == {"run-0", "run-1"}

    filtered, filtered_total = store.list_reviews(repo="demo/shop", status="completed")
    assert filtered_total == 1 and [item["run_id"] for item in filtered] == ["run-0"]

    page, page_total = store.list_reviews(limit=1, offset=1)
    assert page_total == 3 and [item["run_id"] for item in page] == ["run-2"]
    with pytest.raises(ValueError):
        store.list_reviews(limit=0)
    with pytest.raises(ValueError):
        store.list_reviews(offset=-1)
