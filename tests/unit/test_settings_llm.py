"""P2 设置页与 LLM 测试连接：来源/脱敏/保留注释/原子保存/错误分类/安全边界。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app, load_api_settings
from repoguard.ui.settings import SettingsError, SettingsManager, normalize_settings_updates

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SECRET_KEY = "sk-settings-hidden-secret-value-123456"
SECRET_PAT = "ghp_settings_hidden_pat_value_abcdef123456"


def _write_env(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8", newline="\n")


def _manager(tmp_path: Path, environ: dict[str, str] | None = None) -> SettingsManager:
    env = {} if environ is None else environ
    return SettingsManager(
        tmp_path,
        environ=env,
        app_settings=load_api_settings(env={}),
    )


def test_settings_snapshot_sources_masking_and_readiness(tmp_path):
    _write_env(
        tmp_path / ".env",
        "# local config comment\n"
        "REPOGUARD_LLM_PROVIDER=openai-compatible\n"
        "REPOGUARD_LLM_MODEL=file-model\n"
        f"REPOGUARD_LLM_API_KEY={SECRET_KEY}\n"
        "UNRELATED_ENTRY=keep-me\n",
    )
    manager = _manager(
        tmp_path,
        {
            "REPOGUARD_LLM_MODEL": "env-model",
            "REPOGUARD_LLM_TIMEOUT": "12",
        },
    )
    snapshot = manager.snapshot()

    assert snapshot["env_file"] == str(tmp_path / ".env")
    assert snapshot["env_file_exists"] is True
    assert snapshot["secrets_masked"] is True
    fields = snapshot["fields"]

    provider = fields["REPOGUARD_LLM_PROVIDER"]
    assert provider["source"] == "env_file"
    assert provider["value"] == "openai-compatible"

    model = fields["REPOGUARD_LLM_MODEL"]
    assert model["source"] == "process_env"
    assert model["value"] == "env-model"

    timeout = fields["REPOGUARD_LLM_TIMEOUT"]
    assert timeout["source"] == "process_env"
    assert timeout["value"] == "12"

    default_field = fields["REPOGUARD_MAX_FILES"]
    assert default_field["source"] == "default"
    assert default_field["value"] == default_field["default"]

    secret = fields["REPOGUARD_LLM_API_KEY"]
    assert secret["secret"] is True
    assert secret["configured"] is True
    assert secret["value"] == ""
    assert secret["masked_value"] == "已配置（******）"
    assert snapshot["values"]["REPOGUARD_LLM_API_KEY"] == ""

    llm = snapshot["readiness"]["llm"]
    assert llm["ready"] is False
    assert llm["provider"] == "openai-compatible"
    assert llm["model"] == "env-model"
    assert llm["api_key_configured"] is True
    assert llm["missing"] == ["REPOGUARD_LLM_BASE_URL"]
    assert snapshot["sections"]["llm"]["ready"] is False
    assert snapshot["sections"]["github"]["requires_restart"] is True
    assert snapshot["restart_required"] is False

    serialized = json.dumps(snapshot, ensure_ascii=False)
    assert SECRET_KEY not in serialized
    assert "UNRELATED_ENTRY" not in serialized


def test_settings_save_preserves_comments_entries_and_blank_secret(tmp_path):
    env_path = tmp_path / ".env"
    original = (
        "# keep this comment\n"
        "UNRELATED_ENTRY=abc=def\n"
        "REPOGUARD_LLM_API_KEY=" + SECRET_KEY + "\n"
        "# custom footer comment\n"
    )
    _write_env(env_path, original)
    manager = _manager(
        tmp_path,
        {
            "REPOGUARD_GITHUB_PAT": SECRET_PAT,
        },
    )
    result = manager.save(
        {
            "llm": {
                "provider": "openai-compatible",
                "model": "demo-model",
                "base_url": "https://llm.example.invalid/v1",
                "api_key": "",  # 留空保留已有密钥
                "timeout": "7.5",
            },
            "github": {
                "allowed_repos": "demo/private-a, demo/private-b",
                "pat": "",  # 进程环境中的 PAT 保持不变
            },
            "service": {"max_files": 15},
        }
    )
    assert result["saved"] is True
    assert result["restart_required"] is True
    assert "REPOGUARD_LLM_API_KEY" in result["kept_secret_keys"]
    assert "REPOGUARD_GITHUB_PAT" in result["kept_secret_keys"]
    assert "REPOGUARD_LLM_API_KEY" not in result["updated_keys"]
    assert "REPOGUARD_LLM_MODEL" in result["updated_keys"]
    assert SECRET_KEY not in json.dumps(result, ensure_ascii=False)
    assert SECRET_PAT not in json.dumps(result, ensure_ascii=False)

    content = env_path.read_text(encoding="utf-8")
    assert "# keep this comment" in content
    assert "UNRELATED_ENTRY=abc=def" in content
    assert "# custom footer comment" in content
    assert f"REPOGUARD_LLM_API_KEY={SECRET_KEY}" in content
    assert "REPOGUARD_LLM_PROVIDER=openai-compatible" in content
    assert "REPOGUARD_LLM_MODEL=demo-model" in content
    assert "REPOGUARD_LLM_BASE_URL=https://llm.example.invalid/v1" in content
    assert "REPOGUARD_LLM_TIMEOUT=7.5" in content
    assert 'REPOGUARD_GITHUB_ALLOWED_REPOS="demo/private-a, demo/private-b"' in content
    assert "REPOGUARD_MAX_FILES=15" in content
    assert SECRET_PAT not in content
    assert not list(tmp_path.glob(".env.*.tmp"))

    snapshot = manager.snapshot()
    assert snapshot["restart_required"] is True
    assert set(snapshot["last_saved_keys"]) == set(result["updated_keys"]) | set(result["kept_secret_keys"])
    assert snapshot["fields"]["REPOGUARD_LLM_API_KEY"]["configured"] is True
    assert snapshot["fields"]["REPOGUARD_LLM_API_KEY"]["value"] == ""
    assert snapshot["readiness"]["llm"]["ready"] is True
    assert snapshot["readiness"]["llm"]["missing"] == []

    # 空白非密钥字段会移除 .env 中对应条目，同时保留其他内容。
    manager.save({"llm": {"timeout": ""}})
    after_clear = env_path.read_text(encoding="utf-8")
    assert "REPOGUARD_LLM_TIMEOUT=" not in after_clear
    assert "REPOGUARD_LLM_MODEL=demo-model" in after_clear

    # 特殊字符/空白值使用 JSON 引号安全编码且可正确读回。
    manager.save({"github": {"allowed_repos": "demo/a,demo/b"}})
    assert "REPOGUARD_GITHUB_ALLOWED_REPOS=demo/a,demo/b" in env_path.read_text(encoding="utf-8")


def test_settings_save_validation_errors_never_leak_secret(tmp_path, monkeypatch):
    _write_env(
        tmp_path / ".env",
        f"REPOGUARD_LLM_API_KEY={SECRET_KEY}\n"
        "REPOGUARD_API_KEY=ui-api-secret-existing\n",
    )
    manager = _manager(tmp_path)
    with pytest.raises(SettingsError) as unknown:
        manager.save({"llm": {"provider": "x", "not_a_field": "1"}})
    assert unknown.value.code == "UNKNOWN_SETTINGS_FIELD"
    assert SECRET_KEY not in str(unknown.value)

    with pytest.raises(SettingsError) as empty:
        manager.save({})
    assert empty.value.code == "EMPTY_SETTINGS"

    with pytest.raises(SettingsError) as invalid:
        manager.save({"service": {"max_files": "not-a-number"}})
    assert invalid.value.code == "SETTINGS_INVALID"
    assert SECRET_KEY not in str(invalid.value)

    with pytest.raises(SettingsError) as newline:
        manager.save({"service": {"review_timeout_s": "1\nINJECT=1"}})
    assert newline.value.code == "INVALID_SETTING_VALUE"

    with pytest.raises(SettingsError):
        normalize_settings_updates({"bad key!": "1"})
    with pytest.raises(SettingsError):
        normalize_settings_updates(["not-a-mapping"])

    def failing_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("repoguard.ui.settings.os.replace", failing_replace)
    with pytest.raises(SettingsError) as write_error:
        manager.save({"service": {"max_files": 21}})
    assert write_error.value.code == "SETTINGS_WRITE_FAILED"
    assert SECRET_KEY not in str(write_error.value)
    assert not list(tmp_path.glob(".env.*.tmp"))
    assert SECRET_KEY in (tmp_path / ".env").read_text(encoding="utf-8")


def test_settings_routes_auth_masking_and_no_persistence(tmp_path):
    secret = "unit-test-llm-secret-value-xyz"
    env_file = tmp_path / ".env"
    _write_env(
        env_file,
        f"REPOGUARD_LLM_API_KEY={secret}\n"
        "REPOGUARD_LLM_PROVIDER=openai-compatible\n"
        "REPOGUARD_LLM_MODEL=demo-model\n"
        "REPOGUARD_LLM_BASE_URL=https://llm.example.invalid/v1\n",
    )
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-secret-key",
        db_path=str(tmp_path / "settings.db"),
    )
    app = create_app(
        settings,
        store=InMemoryReviewStore(),
        enable_ui=True,
        project_root=tmp_path,
        environ={},
    )
    client = TestClient(app, base_url=UI_BASE)
    try:
        assert client.get("/ui/api/settings").status_code in (401, 403)
        assert client.put("/ui/api/settings", json={"service": {"max_files": 3}}).status_code in (401, 403)
        assert client.post("/ui/api/config/llm/test", json={}).status_code in (401, 403)

        assert client.get("/").status_code == 200
        response = client.get("/ui/api/settings", headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert secret not in response.text
        body = response.json()
        assert body["fields"]["REPOGUARD_LLM_API_KEY"]["configured"] is True
        assert body["fields"]["REPOGUARD_LLM_API_KEY"]["value"] == ""

        saved = client.put(
            "/ui/api/settings",
            headers=UI_HEADERS,
            json={
                "llm": {"model": "demo-model-2", "api_key": ""},
                "github": {"allowed_repos": "demo/private", "pat": "ghp_route_secret_pat_123456"},
            },
        )
        assert saved.status_code == 200, saved.text
        assert secret not in saved.text
        assert "ghp_route_secret_pat_123456" not in saved.text
        assert saved.json()["saved"] is True
        assert saved.json()["settings"]["fields"]["REPOGUARD_GITHUB_PAT"]["configured"] is True
        assert saved.json()["settings"]["readiness"]["llm"]["ready"] is True
        raw_env = env_file.read_text(encoding="utf-8")
        assert f"REPOGUARD_LLM_API_KEY={secret}" in raw_env
        assert "REPOGUARD_LLM_MODEL=demo-model-2" in raw_env

        # 密钥仅存在于 .env；不写入 UI 日志或 SQLite 文件。
        log_path = tmp_path / ".repoguard" / "logs" / "ui.log"
        if log_path.is_file():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            assert secret not in log_text
            assert "ghp_route_secret_pat_123456" not in log_text
        db_path = tmp_path / "settings.db"
        if db_path.is_file():
            db_bytes = db_path.read_bytes()
            assert secret.encode() not in db_bytes
            assert b"ghp_route_secret_pat_123456" not in db_bytes

        missing = client.post(
            "/ui/api/config/llm/test",
            headers=UI_HEADERS,
            json={"llm": {"provider": "openai-compatible", "model": "", "base_url": ""}},
        )
        assert missing.status_code == 400, missing.text
        assert missing.json()["category"] == "missing_config"
        assert "REPOGUARD_LLM_MODEL" in missing.json()["missing"]
        assert secret not in missing.text
    finally:
        client.close()


def _llm_manager(tmp_path: Path, extra_env: dict[str, str] | None = None) -> SettingsManager:
    env = {
        "REPOGUARD_LLM_PROVIDER": "openai-compatible",
        "REPOGUARD_LLM_MODEL": "demo-model",
        "REPOGUARD_LLM_API_KEY": SECRET_KEY,
        "REPOGUARD_LLM_BASE_URL": "https://llm.example.invalid/v1",
        "REPOGUARD_LLM_TIMEOUT": "3",
    }
    if extra_env:
        env.update(extra_env)
    return _manager(tmp_path, env)


def test_llm_test_connection_success_and_error_classification(tmp_path):
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "model": "demo-model",
                "choices": [{"message": {"role": "assistant", "content": "pong"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
            },
        )

    manager = _llm_manager(tmp_path)
    status, body = manager.test_llm_connection(transport=httpx.MockTransport(ok_handler))
    assert status == 200
    assert body["success"] is True
    assert body["provider"] == "openai-compatible"
    assert body["model"] == "demo-model"
    assert body["stats"]["total_tokens"] == 5
    assert body["stats"]["response_chars"] == 4
    assert seen and seen[0].url.path == "/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {SECRET_KEY}"
    assert json.loads(seen[0].content)["max_tokens"] == 5
    assert SECRET_KEY not in json.dumps(body, ensure_ascii=False)

    def status_handler(code: int, payload: dict | None = None, text: str | None = None):
        def handle(request: httpx.Request) -> httpx.Response:
            if text is not None:
                return httpx.Response(code, text=text)
            return httpx.Response(code, json=payload or {})

        return handle

    cases = [
        (status_handler(401, {"error": "unauthorized"}), 502, "auth_failed", "LLM_AUTH_FAILED"),
        (status_handler(403, {"error": "forbidden"}), 502, "auth_failed", "LLM_AUTH_FAILED"),
        (status_handler(429, {"error": "slow down"}), 502, "rate_limited", "LLM_RATE_LIMITED"),
        (status_handler(500, {"error": "boom"}), 502, "request_failed", "LLM_REQUEST_FAILED"),
        (status_handler(200, text="<html>not json</html>"), 502, "unexpected_response", "LLM_UNEXPECTED_RESPONSE"),
        (status_handler(200, {"choices": []}), 502, "unexpected_response", "LLM_UNEXPECTED_RESPONSE"),
        (status_handler(200, {"unexpected": True}), 502, "unexpected_response", "LLM_UNEXPECTED_RESPONSE"),
    ]
    for handler, expected_status, category, code in cases:
        result_status, result_body = manager.test_llm_connection(transport=httpx.MockTransport(handler))
        assert result_status == expected_status, result_body
        assert result_body["success"] is False
        assert result_body["category"] == category
        assert result_body["error"]["code"] == code
        assert SECRET_KEY not in json.dumps(result_body, ensure_ascii=False)
        assert "boom" not in result_body["message"]

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    status, body = manager.test_llm_connection(transport=httpx.MockTransport(timeout_handler))
    assert status == 504
    assert body["category"] == "timeout"
    assert body["error"]["code"] == "LLM_TIMEOUT"

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    status, body = manager.test_llm_connection(transport=httpx.MockTransport(network_handler))
    assert status == 502
    assert body["category"] == "network_error"
    assert body["error"]["code"] == "LLM_NETWORK_ERROR"
    assert SECRET_KEY not in json.dumps(body, ensure_ascii=False)


def test_llm_test_connection_missing_unsupported_and_override_keeps_saved_secret(tmp_path):
    _write_env(
        tmp_path / ".env",
        "REPOGUARD_LLM_PROVIDER=openai-compatible\n"
        "REPOGUARD_LLM_MODEL=demo-model\n"
        "REPOGUARD_LLM_BASE_URL=https://llm.example.invalid/v1\n"
        f"REPOGUARD_LLM_API_KEY={SECRET_KEY}\n",
    )
    manager = _manager(tmp_path, {})

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    # 留空密钥沿用 .env 中的已保存值。
    status, body = manager.test_llm_connection(
        {"llm": {"api_key": ""}},
        transport=httpx.MockTransport(handler),
    )
    assert status == 200, body
    assert seen[0].headers["authorization"] == f"Bearer {SECRET_KEY}"

    # 缺失字段返回分类错误与 missing 列表。
    status, body = manager.test_llm_connection({"llm": {"api_key": "", "base_url": ""}})
    assert status == 400
    assert body["category"] == "missing_config"
    assert body["error"]["code"] == "LLM_CONFIG_MISSING"
    assert "REPOGUARD_LLM_BASE_URL" in body["missing"]

    # 非 openai-compatible 不做本地测试。
    status, body = manager.test_llm_connection(
        {"llm": {"provider": "helloagents", "api_key": ""}},
    )
    assert status == 400
    assert body["category"] == "unsupported_provider"
    assert body["error"]["code"] == "LLM_CONNECTION_UNSUPPORTED"

    # 非法 base URL 返回 config invalid，不包含密钥。
    status, body = manager.test_llm_connection(
        {"llm": {"base_url": "ftp://bad.example"}},
    )
    assert status == 400
    assert body["category"] == "missing_config"
    assert body["error"]["code"] == "LLM_CONFIG_INVALID"
    assert SECRET_KEY not in json.dumps(body, ensure_ascii=False)


def test_live_llm_configured_requires_credentials_for_openai_compatible(tmp_path):
    provider_only = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
        }
    )
    assert provider_only.live_llm_configured is False
    assert provider_only.llm_ready() is False
    assert set(provider_only.llm_missing_fields) == {
        "REPOGUARD_LLM_API_KEY",
        "REPOGUARD_LLM_BASE_URL",
    }

    ready = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
            "REPOGUARD_LLM_API_KEY": "dummy-not-real",
            "REPOGUARD_LLM_BASE_URL": "https://llm.example.invalid/v1",
        }
    )
    assert ready.live_llm_configured is True
    assert ready.llm_missing_fields == ()
    assert ready.llm_missing() == []
    assert ready.llm_base_url == "https://llm.example.invalid/v1"

    hello = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "helloagents",
            "REPOGUARD_LLM_MODEL": "local-model",
        }
    )
    assert hello.live_llm_configured is True
    assert hello.llm_ready() is True

    unknown = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "unknown-provider",
            "REPOGUARD_LLM_MODEL": "demo-model",
        }
    )
    assert unknown.live_llm_configured is False
    assert "REPOGUARD_LLM_PROVIDER" in unknown.llm_missing_fields

    empty = load_api_settings(env={})
    assert empty.live_llm_configured is False
    assert set(empty.llm_missing_fields) == {
        "REPOGUARD_LLM_PROVIDER",
        "REPOGUARD_LLM_MODEL",
    }

    manager = _manager(
        tmp_path,
        {
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
            "REPOGUARD_LLM_API_KEY": SECRET_KEY,
        },
    )
    llm = manager.snapshot()["readiness"]["llm"]
    assert llm["ready"] is False
    assert llm["missing"] == ["REPOGUARD_LLM_BASE_URL"]
