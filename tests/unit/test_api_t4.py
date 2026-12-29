"""T4-2 FastAPI：/health、/review、/review/{id} 与安全/错误边界。"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker

from repoguard.agents import OfflineStubBackend, load_schema
from repoguard.api import (
    ApiSettings,
    ApiSettingsError,
    InMemoryReviewStore,
    ReviewRequest,
    create_app,
    is_loopback_host,
    load_api_settings,
)

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
REPORT_VALIDATOR = Draft202012Validator(
    load_schema("report.schema.json"), format_checker=FormatChecker()
)


def _payload(**overrides):
    body = {
        "repo": "github.com/demo/shop",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "diff": SAMPLE_DIFF,
    }
    body.update(overrides)
    return body


def _client(settings: ApiSettings | None = None, **kwargs) -> TestClient:
    if settings is None:
        settings = ApiSettings()
    if "store" not in kwargs:
        kwargs["store"] = InMemoryReviewStore()
    app = create_app(settings, **kwargs)
    return TestClient(app)


def _assert_error(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) >= {"code", "message"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


def _assert_report_schema(report: dict) -> None:
    errors = sorted(REPORT_VALIDATOR.iter_errors(report), key=lambda item: list(item.absolute_path))
    assert not errors, [error.message for error in errors]


def test_health_is_public_and_reports_model_database_without_secrets():
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="top-secret-value",
        llm_provider="openai-compatible",
        llm_model_name="demo-model",
        llm_api_key="test-key-not-real",
        llm_base_url="https://llm.example.invalid/v1",
        live_llm_configured=True,
    )
    client = _client(settings)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert body["model"]["adapter"]["tier"] == "paid_api"
    assert body["model"]["adapter"]["adapter"] == "openai_compatible_json"
    body["model"].pop("adapter")
    assert body["model"] == {
        "provider": "openai-compatible",
        "name": "demo-model",
        "live_configured": True,
        "configured": True,
        "connection": "untested",
        "connection_label": "已配置 · 待测试",
        "last_tested_at": None,
        "missing": [],
    }
    assert body["database"] == {"backend": "memory", "available": True}
    assert "top-secret-value" not in response.text
    assert "test-key-not-real" not in response.text

    default_health = _client(ApiSettings()).get("/health").json()
    assert default_health["model"]["adapter"]["tier"] == "offline_stub"
    default_health["model"].pop("adapter")
    assert default_health["model"] == {
        "provider": "offline-stub",
        "name": "deterministic-offline-stub",
        "live_configured": False,
        "configured": False,
        "connection": "offline",
        "connection_label": "未配置真实模型（离线 stub）",
        "last_tested_at": None,
        "missing": ["REPOGUARD_LLM_PROVIDER", "REPOGUARD_LLM_MODEL"],
    }


def test_post_review_returns_schema_valid_report_and_can_be_fetched_by_id():
    client = _client()
    response = client.post("/review", json=_payload())
    assert response.status_code == 200, response.text
    report = response.json()
    _assert_report_schema(report)
    assert report["status"] == "completed"
    assert report["degraded"] is False
    assert report["repo"] == "github.com/demo/shop"
    assert report["base_sha"] == "a" * 40
    assert report["head_sha"] == "b" * 40
    assert report["model"]["provider"] == "offline-stub"
    assert report["model"]["name"] == "deterministic-offline-stub"
    assert [item["rule_id"] for item in report["findings"]] == ["TX-001"]
    review_id = response.headers["X-Review-Id"]
    assert review_id == report["run_id"]

    fetched = client.get(f"/review/{review_id}")
    assert fetched.status_code == 200
    assert fetched.json() == report


def test_post_review_rejects_invalid_json_and_path_fields_without_echoing_input(tmp_path):
    secret_file = tmp_path / "server-secret.txt"
    secret_file.write_text("SERVER_SECRET_CONTENT", encoding="utf-8")
    client = _client()

    invalid_json = client.post(
        "/review",
        content="{bad json",
        headers={"content-type": "application/json"},
    )
    _assert_error(invalid_json, 422, "INVALID_REQUEST")
    assert "details" in invalid_json.json()["error"]
    assert "SERVER_SECRET_CONTENT" not in invalid_json.text

    for forbidden_field, forbidden_value in (
        ("path", str(secret_file)),
        ("repo_dir", str(tmp_path)),
        ("diff_file", str(secret_file)),
    ):
        response = client.post(
            "/review",
            json=_payload(**{forbidden_field: forbidden_value}),
        )
        error = _assert_error(response, 422, "INVALID_REQUEST")
        details = error["details"]
        assert any(
            item["loc"] == f"body.{forbidden_field}" and item["type"] == "extra_forbidden"
            for item in details
        )
        assert str(forbidden_value) not in response.text
        assert "SERVER_SECRET_CONTENT" not in response.text

    missing = client.post("/review", json={"repo": "r", "base_sha": "a", "head_sha": "b"})
    _assert_error(missing, 422, "INVALID_REQUEST")

    invalid_payloads = [
        _payload(max_findings="10"),
        _payload(max_findings=0),
        _payload(max_findings=101),
        _payload(use_llm="false"),
        _payload(rules=[]),
        _payload(rules=["NOT-A-RULE"]),
        _payload(repo="   "),
        _payload(repo="bad\x07name"),
        _payload(base_sha=""),
    ]
    for payload in invalid_payloads:
        response = client.post("/review", json=payload)
        _assert_error(response, 422, "INVALID_REQUEST")


def test_review_request_model_forbids_extra_fields_and_deduplicates_rules():
    model = ReviewRequest(**_payload(rules=["TX-001", "TX-001", "MB-001"]))
    assert model.rules == ["TX-001", "MB-001"]
    with pytest.raises(Exception):
        ReviewRequest(**_payload(path="/etc/passwd"))


def test_post_review_empty_and_malformed_diff_errors():
    client = _client()

    for empty in ("", "   \n\t "):
        response = client.post("/review", json=_payload(diff=empty))
        _assert_error(response, 422, "EMPTY_DIFF")

    malformed = client.post("/review", json=_payload(diff="not a unified diff\n"))
    _assert_error(malformed, 422, "INVALID_DIFF")
    assert "not a unified diff" not in malformed.text


def test_post_review_diff_size_and_file_count_limits_return_413():
    limited = _client(ApiSettings(max_diff_bytes=500, max_files=2))
    too_large = limited.post("/review", json=_payload())
    error = _assert_error(too_large, 413, "DIFF_TOO_LARGE")
    assert error["details"]["max_diff_bytes"] == 500
    assert error["details"]["actual_bytes"] > 500

    # 请求体在读取/解析前即超过 max_diff_bytes + 64KiB 时中间件直接拒绝。
    early = _client(ApiSettings(max_diff_bytes=100))
    huge = early.post("/review", json=_payload(diff="x" * 70_000))
    early_error = _assert_error(huge, 413, "DIFF_TOO_LARGE")
    assert early_error["details"] == {"max_diff_bytes": 100}

    two_files_diff = SAMPLE_DIFF + "\n" + SAMPLE_DIFF.replace(
        "OrderServiceImpl.java", "OtherServiceImpl.java"
    )
    too_many = _client(ApiSettings(max_files=1))
    many = too_many.post("/review", json=_payload(diff=two_files_diff))
    many_error = _assert_error(many, 413, "DIFF_TOO_MANY_FILES")
    assert many_error["details"] == {"max_files": 1, "actual_files": 2}


def test_api_key_authentication_protects_review_endpoints_but_not_health():
    client = _client(ApiSettings(api_key="secret-token"))
    payload = _payload()

    assert client.get("/health").status_code == 200

    missing = client.post("/review", json=payload)
    _assert_error(missing, 401, "UNAUTHORIZED")
    assert missing.headers.get("WWW-Authenticate") == "X-API-Key"
    assert "secret-token" not in missing.text

    wrong = client.post("/review", json=payload, headers={"X-API-Key": "wrong"})
    _assert_error(wrong, 401, "UNAUTHORIZED")

    created = client.post("/review", json=payload, headers={"X-API-Key": "secret-token"})
    assert created.status_code == 200, created.text
    review_id = created.headers["X-Review-Id"]

    assert client.get(f"/review/{review_id}").status_code == 401
    assert client.get(f"/review/{review_id}", headers={"X-API-Key": "wrong"}).status_code == 401
    fetched = client.get(f"/review/{review_id}", headers={"X-API-Key": "secret-token"})
    assert fetched.status_code == 200
    assert fetched.json()["run_id"] == review_id


def test_review_not_found_and_method_not_allowed_use_unified_errors():
    client = _client()
    missing = client.get("/review/does-not-exist")
    _assert_error(missing, 404, "NOT_FOUND")

    method = client.delete("/review/does-not-exist")
    _assert_error(method, 405, "METHOD_NOT_ALLOWED")

    unknown = client.get("/unknown-route")
    _assert_error(unknown, 404, "NOT_FOUND")


def test_live_backend_without_configuration_returns_503(monkeypatch):
    for key in (
        "REPOGUARD_LLM_PROVIDER",
        "LLM_PROVIDER",
        "REPOGUARD_LLM_MODEL",
        "LLM_MODEL_ID",
        "REPOGUARD_LLM_API_KEY",
        "LLM_API_KEY",
        "REPOGUARD_LLM_BASE_URL",
        "LLM_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    client = _client()
    response = client.post("/review", json=_payload(use_llm=True))
    _assert_error(response, 503, "LLM_NOT_CONFIGURED")
    assert "LLM" in response.json()["error"]["message"]

    offline = client.post("/review", json=_payload(use_llm=False))
    assert offline.status_code == 200


def test_review_timeout_returns_504_and_unexpected_failure_returns_500():
    class SlowBackend(OfflineStubBackend):
        def _invoke_provider(self, messages, **kwargs):
            time.sleep(0.3)
            return super()._invoke_provider(messages, **kwargs)

    seen_flags: list[bool] = []

    def slow_factory(use_llm: bool):
        seen_flags.append(use_llm)
        return SlowBackend()

    timeout_client = _client(
        ApiSettings(review_timeout_s=0.05),
        backend_factory=slow_factory,
    )
    timed_out = timeout_client.post("/review", json=_payload())
    _assert_error(timed_out, 504, "REVIEW_TIMEOUT")
    assert seen_flags == [False]

    def broken_factory(use_llm: bool):
        raise RuntimeError("boom /private/server/path secret-token")

    broken_client = _client(backend_factory=broken_factory)
    failed = broken_client.post("/review", json=_payload())
    error = _assert_error(failed, 500, "REVIEW_FAILED")
    assert error["message"] == "review 执行失败"
    assert "boom" not in failed.text
    assert "/private/server/path" not in failed.text
    assert "secret-token" not in failed.text


def test_review_store_lru_eviction_and_deep_copy():
    store = InMemoryReviewStore(max_entries=2)
    base_report = {"run_id": "r1", "findings": []}
    assert store.put(base_report) == "r1"
    assert store.put({"run_id": "r2", "findings": [{"rule_id": "TX-001"}]}) == "r2"
    fetched = store.get("r1")
    assert fetched == base_report
    fetched["findings"].append({"rule_id": "MUTATED"})
    assert store.get("r1")["findings"] == []

    assert store.put({"run_id": "r3", "findings": []}) == "r3"
    assert len(store) == 2
    assert store.get("r2") is None
    assert store.get("r1") is not None
    assert store.get("r3") is not None
    assert store.backend == "memory" and store.available is True
    with pytest.raises(ValueError):
        store.put({"findings": []})


def test_api_settings_loopback_rules_env_parsing_and_bind_safety():
    for host in ("localhost", "127.0.0.1", "127.8.9.10", "::1", "[::1]"):
        assert is_loopback_host(host), host
    for host in ("0.0.0.0", "::", "192.168.1.10", "example.com", ""):
        assert not is_loopback_host(host), host

    loopback = load_api_settings(env={"REPOGUARD_API_KEY": "  k  "})
    assert loopback.host == "127.0.0.1"
    assert loopback.api_key == "k"
    assert loopback.requires_auth is True
    loopback.ensure_serve_safe()

    exposed = load_api_settings(host="0.0.0.0", env={})
    assert exposed.requires_auth is True
    with pytest.raises(ApiSettingsError):
        exposed.ensure_serve_safe()

    safe = load_api_settings(host="0.0.0.0", env={"REPOGUARD_API_KEY": "token"})
    safe.ensure_serve_safe()
    assert safe.requires_auth is True

    configured = load_api_settings(
        env={
            "REPOGUARD_MAX_DIFF_BYTES": "4096",
            "REPOGUARD_MAX_FILES": "7",
            "REPOGUARD_REVIEW_TIMEOUT_S": "2.5",
            "REPOGUARD_MAX_STORED_REVIEWS": "3",
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
        }
    )
    assert configured.max_diff_bytes == 4096
    assert configured.max_files == 7
    assert configured.review_timeout_s == 2.5
    assert configured.max_stored_reviews == 3
    assert configured.llm_provider == "openai-compatible"
    assert configured.llm_model_name == "demo-model"
    # P2: live 模式要求 provider + model + openai-compatible 的 API Key 与 Base URL。
    assert configured.live_llm_configured is False
    assert "REPOGUARD_LLM_API_KEY" in configured.llm_missing_fields
    assert "REPOGUARD_LLM_BASE_URL" in configured.llm_missing_fields
    configured_with_credentials = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
            "REPOGUARD_LLM_API_KEY": "test-key-not-real",
            "REPOGUARD_LLM_BASE_URL": "https://llm.example.invalid/v1",
        }
    )
    assert configured_with_credentials.live_llm_configured is True

    for bad_env in (
        {"REPOGUARD_MAX_DIFF_BYTES": "0"},
        {"REPOGUARD_MAX_FILES": "abc"},
        {"REPOGUARD_REVIEW_TIMEOUT_S": "0"},
        {"REPOGUARD_REVIEW_TIMEOUT_S": "nan"},
        {"REPOGUARD_MAX_STORED_REVIEWS": "-1"},
    ):
        with pytest.raises(ApiSettingsError):
            load_api_settings(env=bad_env)
