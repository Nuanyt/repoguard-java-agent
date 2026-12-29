"""环境自检（端口/代理/TLS/模型）单元与 API 测试。"""

from __future__ import annotations

import json
import socket

from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.ui.diagnostics import collect_diagnostics, probe_tls
from repoguard.ui.settings import SettingsManager

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}


def test_collect_diagnostics_reports_port_proxy_tls_and_model_without_secrets(tmp_path):
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n", encoding="utf-8")
    env = {
        "REPOGUARD_LLM_PROVIDER": "openai-compatible",
        "REPOGUARD_LLM_MODEL": "glm-4.7-flash",
        "REPOGUARD_LLM_API_KEY": "sk-diagnostics-secret",
        "REPOGUARD_LLM_BASE_URL": "https://open.bigmodel.cn/api/paas/v4",
        "REPOGUARD_CA_BUNDLE": str(ca_file),
        "HTTPS_PROXY": "http://proxy-user:proxy-pass@proxy.local:8080",
        "NO_PROXY": "localhost,127.0.0.1",
    }
    manager = SettingsManager(tmp_path, environ=env)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        payload = collect_diagnostics(
            settings_manager=manager, port=port, environ=env, probe_network=False
        )
    assert payload["schema_version"] == "diagnostics-0.1"
    assert payload["secrets_masked"] is True
    rendered = json.dumps(payload, ensure_ascii=False)
    assert "sk-diagnostics-secret" not in rendered
    assert "proxy-user" not in rendered and "proxy-pass" not in rendered

    assert payload["service"]["runtime_port"] == port
    assert payload["service"]["port_open"] is True
    assert payload["service"]["loopback_only"] is True
    assert payload["proxy"]["active"] is True
    assert payload["proxy"]["variables"]["HTTPS_PROXY"]["host"] == "proxy.local"
    assert payload["proxy"]["variables"]["HTTPS_PROXY"]["port"] == 8080
    assert payload["proxy"]["variables"]["HTTPS_PROXY"]["has_credentials"] is True
    assert payload["tls"]["configured_source"] == "REPOGUARD_CA_BUNDLE"
    assert payload["tls"]["ca_bundle_exists"] is True
    assert payload["tls"]["ca_bundle_readable"] is True
    assert payload["model"]["model"] == "glm-4.7-flash"
    assert payload["model"]["tier"] == "free_api"
    assert payload["model"]["adapter"] == "zhipu_glm_json_no_thinking"
    assert payload["model"]["configured"] is True
    assert payload["tls_probe"] is None
    check_ids = {item["id"] for item in payload["checks"]}
    assert check_ids == {"port", "proxy", "tls", "model"}
    port_check = next(item for item in payload["checks"] if item["id"] == "port")
    assert port_check["status"] == "ok"


def test_collect_diagnostics_flags_missing_ca_bundle_and_offline_model(tmp_path):
    env = {"REPOGUARD_CA_BUNDLE": str(tmp_path / "missing-ca.pem")}
    manager = SettingsManager(tmp_path, environ=env)
    payload = collect_diagnostics(settings_manager=manager, port=None, environ=env, probe_network=False)
    assert payload["tls"]["ca_bundle_exists"] is False
    assert payload["tls"]["ca_bundle_readable"] is False
    tls_check = next(item for item in payload["checks"] if item["id"] == "tls")
    assert tls_check["status"] == "error"
    model_check = next(item for item in payload["checks"] if item["id"] == "model")
    assert model_check["status"] == "warn"
    assert payload["model"]["connection"] == "offline"
    assert payload["overall"] in ("warn", "error")


def test_probe_tls_reports_network_error_for_unreachable_port():
    result = probe_tls("127.0.0.1", 1, timeout_s=0.2)
    assert result["ok"] is False
    assert result["error_code"] in ("NETWORK_ERROR", "GITHUB_TIMEOUT")
    assert result["latency_ms"] >= 0


def test_diagnostics_api_requires_ui_session_and_returns_read_only_payload(tmp_path):
    settings = ApiSettings(host="127.0.0.1", api_key="test-api-key", db_path=str(tmp_path / "diag.db"))
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/ui/api/diagnostics").status_code in (401, 403)
    assert client.get("/").status_code == 200
    response = client.get("/ui/api/diagnostics", headers=UI_HEADERS)
    assert response.status_code == 200, response.text
    assert response.headers.get("cache-control") == "no-store"
    body = response.json()
    assert body["overall"] in ("ok", "warn", "error")
    assert body["service"]["loopback_only"] is True
    assert body["model"]["configured"] is False
    assert body["tls_probe"] is None
    assert len(body["checks"]) == 4
    assert "test-api-key" not in response.text
