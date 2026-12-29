"""真实大模型接入链路、LLM 连接状态记录与 GitHub 自定义 CA / TLS 错误分类。"""

from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from repoguard.agents.llm import OpenAICompatibleBackend, create_llm_backend_from_env
from repoguard.api import ApiSettings, create_app
from repoguard.integrations.github_repo import load_github_source
from repoguard.scan.models import SourceFetchError
from repoguard.tls import CA_BUNDLE_ENV, resolve_ca_bundle
from repoguard.ui.settings import SettingsManager

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}


def _ui_client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-secret-value",
        db_path=str(tmp_path / "ui.db"),
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def test_settings_save_into_empty_env_template_rows_takes_effect(tmp_path):
    """回归：.env 模板中 KEY= 空值行保存后必须写入正确行（不能被换行错位吞掉）。"""
    (tmp_path / ".env").write_text(
        "REPOGUARD_LLM_PROVIDER=\nREPOGUARD_LLM_MODEL=\nREPOGUARD_LLM_API_KEY=\nREPOGUARD_LLM_BASE_URL=\n",
        encoding="utf-8",
    )
    manager = SettingsManager(tmp_path, environ={})
    manager.save(
        {
            "llm": {
                "provider": "openai-compatible",
                "model": "gpt-4o-mock",
                "base_url": "https://llm.example.invalid/v1",
                "api_key": "sk-mock",
            }
        }
    )
    content = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "REPOGUARD_LLM_PROVIDER=openai-compatible\n" in content
    assert "REPOGUARD_LLM_MODEL=gpt-4o-mock\n" in content
    assert "REPOGUARD_LLM_BASE_URL=https://llm.example.invalid/v1\n" in content
    assert "REPOGUARD_LLM_API_KEY=sk-mock\n" in content
    assert manager.snapshot()["readiness"]["llm"]["ready"] is True


def test_settings_save_activates_live_llm_backend_and_status_exposes_model(tmp_path):
    client, app = _ui_client(tmp_path)
    payload = {
        "llm": {
            "provider": "openai-compatible",
            "model": "deepseek-chat",
            "base_url": "https://llm.example.invalid/v1",
            "api_key": "sk-test-secret",
        }
    }
    saved = client.put("/ui/api/settings", headers=UI_HEADERS, json=payload)
    assert saved.status_code == 200, saved.text
    assert "sk-test-secret" not in saved.text
    assert saved.json()["settings"]["readiness"]["llm"]["ready"] is True

    status = client.get("/ui/api/status", headers=UI_HEADERS)
    assert status.status_code == 200, status.text
    model = status.json()["model"]
    assert model["name"] == "deepseek-chat"
    assert model["provider"] == "openai-compatible"
    assert model["live_configured"] is True
    assert model["configured"] is True
    assert model["connection"] == "untested"
    assert model["connection_label"] == "已配置 · 待测试"
    assert model["base_url_configured"] is True
    assert model["missing"] == []
    assert "sk-test-secret" not in status.text

    # 保存后的 .env 配置可动态构建真实 OpenAI-compatible 后端（无需重启工作台）。
    backend = app.state.backend_factory(True)
    assert isinstance(backend, OpenAICompatibleBackend)
    backend.close()

    health = client.get("/health").json()
    assert health["model"]["name"] == "deepseek-chat"
    assert health["model"]["live_configured"] is True
    assert "sk-test-secret" not in json.dumps(health)


def test_llm_connection_records_status_and_classifies_tls_error(tmp_path):
    manager = SettingsManager(tmp_path, environ={})
    manager.save(
        {
            "llm": {
                "provider": "openai-compatible",
                "model": "demo-model",
                "base_url": "https://llm.example.invalid/v1",
                "api_key": "sk-test",
            }
        }
    )
    ok_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={
                "model": "demo-model",
                "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )
    )
    status_code, body = manager.test_llm_connection({}, transport=ok_transport)
    assert status_code == 200 and body["success"] is True
    snapshot = manager.snapshot()
    assert snapshot["llm_test"]["connection"] == "ok"
    assert snapshot["llm_test"]["connection_label"] == "连接正常"
    assert snapshot["llm_test"]["model"] == "demo-model"

    def _raise_tls(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")

    status_code, body = manager.test_llm_connection({}, transport=httpx.MockTransport(_raise_tls))
    assert status_code == 502
    assert body["error"]["code"] == "LLM_TLS_ERROR"
    assert body["category"] == "tls_error"
    assert "证书" in body["message"]
    snapshot = manager.snapshot()
    assert snapshot["llm_test"]["connection"] == "error"
    assert snapshot["llm_test"]["code"] == "LLM_TLS_ERROR"
    assert "sk-test" not in json.dumps(snapshot)


def test_real_local_openai_compatible_connection_and_live_backend(tmp_path):
    calls: list[tuple[str, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            calls.append((self.path, f"{payload.get('model')}|{self.headers.get('Authorization')}"))
            body = json.dumps(
                {
                    "model": "local-demo",
                    "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        manager = SettingsManager(tmp_path, environ={})
        manager.save(
            {
                "llm": {
                    "provider": "openai-compatible",
                    "model": "local-demo",
                    "base_url": base_url,
                    "api_key": "sk-local-test",
                }
            }
        )
        status_code, body = manager.test_llm_connection({})
        assert status_code == 200, body
        assert body["success"] is True and body["model"] == "local-demo"
        assert calls == [("/v1/chat/completions", "local-demo|Bearer sk-local-test")]

        backend = create_llm_backend_from_env(manager.effective_env())
        assert isinstance(backend, OpenAICompatibleBackend)
        try:
            response = backend.complete([{"role": "user", "content": "ping"}])
            assert response.text == "pong"
        finally:
            backend.close()
        assert len(calls) == 2
        assert manager.snapshot()["llm_test"]["connection"] == "ok"
    finally:
        server.shutdown()
        server.server_close()


def test_github_tls_and_proxy_errors_are_classified():
    def _raise_tls(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")

    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=httpx.MockTransport(_raise_tls))
    assert exc_info.value.code == "GITHUB_TLS_ERROR"
    assert "CA 证书" in exc_info.value.message

    def _raise_proxy(request):
        raise httpx.ProxyError("proxy connection failed")

    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=httpx.MockTransport(_raise_proxy))
    assert exc_info.value.code == "GITHUB_PROXY_ERROR"

    def _raise_network(request):
        raise httpx.ConnectError("connection reset by peer")

    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=httpx.MockTransport(_raise_network))
    assert exc_info.value.code == "GITHUB_FETCH_FAILED"


def test_ca_bundle_resolution_prefers_repoguard_env(tmp_path, monkeypatch):
    bundle = tmp_path / "ca-bundle.pem"
    bundle.write_text("dummy", encoding="utf-8")
    monkeypatch.setenv(CA_BUNDLE_ENV, str(bundle))
    assert resolve_ca_bundle() == str(bundle)
    monkeypatch.delenv(CA_BUNDLE_ENV, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
    assert resolve_ca_bundle() == str(bundle)
