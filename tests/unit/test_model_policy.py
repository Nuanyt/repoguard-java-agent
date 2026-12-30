"""付费/免费/本地模型适配策略与调用行为测试（全部离线，不访问真实网络）。"""

from __future__ import annotations

import json

import httpx
import pytest

from repoguard.agents import TokenPricing, create_llm_backend_from_env
from repoguard.agents.llm import OpenAICompatibleBackend
from repoguard.agents.model_policy import decide_model_policy
from repoguard.ui.settings import SettingsManager


def _ok_response(content: str = '{"ok": true}', *, model: str = "mock", usage: dict | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 4},
        },
    )


def test_free_glm_policy_disables_thinking_and_adds_rate_limit_guards():
    policy = decide_model_policy(
        "glm-4.7-flash",
        provider="openai-compatible",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        environ={},
    )
    assert policy.tier == "free_api"
    assert policy.adapter == "zhipu_glm_json_no_thinking"
    assert policy.thinking_disabled is True and policy.send_thinking_param is True
    assert policy.json_mode is True
    assert policy.max_retries == 3
    assert policy.retry_backoff_s == 1.0
    assert policy.concurrency_limit == 1
    assert policy.expand_on_truncate is True
    assert "关闭 thinking" in policy.decision_reason


def test_paid_policy_is_standard_json_without_cloud_thinking_param():
    policy = decide_model_policy(
        "deepseek-chat",
        provider="openai-compatible",
        base_url="https://api.deepseek.com/v1",
        environ={},
    )
    assert policy.tier == "paid_api"
    assert policy.adapter == "deepseek_openai_json"
    assert policy.thinking_disabled is False
    assert policy.send_thinking_param is False
    assert policy.json_mode is True
    assert policy.max_retries == 1
    assert policy.concurrency_limit is None
    assert "付费 API" in policy.decision_reason


def test_local_and_openai_o_series_policies():
    local = decide_model_policy(
        "qwen2.5-coder:7b",
        provider="openai-compatible",
        base_url="http://127.0.0.1:11434/v1",
        environ={},
    )
    assert local.tier == "local"
    assert local.adapter == "ollama_local_json"
    assert local.send_thinking_param is False

    o_series = decide_model_policy(
        "o3-mini",
        provider="openai-compatible",
        base_url="https://api.openai.com/v1",
        environ={},
    )
    assert o_series.tier == "paid_api"
    assert o_series.adapter == "openai_o_series_json"
    assert o_series.token_param == "max_completion_tokens"
    assert o_series.send_temperature is False


def test_policy_env_overrides_are_clamped_and_invalid_values_fall_back():
    policy = decide_model_policy(
        "glm-4.7-flash",
        provider="openai-compatible",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        environ={
            "REPOGUARD_LLM_THINKING": "enabled",
            "REPOGUARD_LLM_MAX_RETRIES": "9",
            "REPOGUARD_LLM_RETRY_BACKOFF_S": "0.1",
            "REPOGUARD_LLM_CONCURRENCY": "2",
            "REPOGUARD_LLM_MAX_TOKENS_CAP": "999999",
        },
    )
    assert policy.thinking_disabled is False
    assert policy.max_retries == 5
    assert policy.retry_backoff_s == 0.1
    assert policy.concurrency_limit == 2
    assert policy.max_tokens_cap == 16384


def test_glm_free_payload_disables_thinking_and_uses_json_mode():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return _ok_response('{"ok": true}', model="glm-4.7-flash")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = OpenAICompatibleBackend(
        model="glm-4.7-flash",
        api_key="free-key",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        http_client=client,
        sleep=lambda _: None,
    )
    try:
        response = backend.structured(
            [{"role": "user", "content": "return json"}],
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            max_tokens=1500,
        )
        assert response.parsed == {"ok": True}
        assert backend.adaptation_policy()["adapter"] == "zhipu_glm_json_no_thinking"
    finally:
        backend.close()
        client.close()
    assert len(seen) == 1
    payload = seen[0]
    assert payload["model"] == "glm-4.7-flash"
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["max_tokens"] == 1500
    assert payload["temperature"] == 0.0


def test_paid_deepseek_payload_has_no_thinking_field_and_uses_max_tokens():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return _ok_response('{"ok": true}', model="deepseek-chat")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = OpenAICompatibleBackend(
        model="deepseek-chat",
        api_key="paid-key",
        base_url="https://api.deepseek.com/v1",
        http_client=client,
        sleep=lambda _: None,
    )
    try:
        backend.structured(
            [{"role": "user", "content": "return json"}],
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            max_tokens=300,
        )
    finally:
        backend.close()
        client.close()
    assert seen[0]["max_tokens"] == 300
    assert "thinking" not in seen[0]
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert backend.policy.tier == "paid_api"


def test_truncated_thinking_response_expands_max_tokens_and_sums_usage():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        seen.append(payload)
        if len(seen) == 1:
            return httpx.Response(
                200,
                json={
                    "model": "glm-4.7-flash",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "", "reasoning_content": "thinking..."},
                            "finish_reason": "length",
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 1500},
                },
            )
        return _ok_response('{"ok": true}', model="glm-4.7-flash", usage={"prompt_tokens": 110, "completion_tokens": 30})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = OpenAICompatibleBackend(
        model="glm-4.7-flash",
        api_key="free-key",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        http_client=client,
        sleep=lambda _: None,
        pricing=TokenPricing(0.0, 0.0),
    )
    try:
        response = backend.structured(
            [{"role": "user", "content": "return json"}],
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            max_tokens=1000,
        )
    finally:
        backend.close()
        client.close()
    assert response.parsed == {"ok": True}
    assert len(seen) == 2
    assert seen[0]["max_tokens"] == 1000
    assert seen[1]["max_tokens"] == 2000
    assert response.token_in == 210
    assert response.token_out == 1530


def test_free_model_429_respects_retry_after_and_retries():
    attempts: list[int] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"code": "1305"}})
        return _ok_response('{"ok": true}', model="glm-4.7-flash")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = OpenAICompatibleBackend(
        model="glm-4.7-flash",
        api_key="free-key",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        http_client=client,
        sleep=sleeps.append,
    )
    try:
        result = backend.complete([{"role": "user", "content": "hi"}], max_tokens=20)
    finally:
        backend.close()
        client.close()
    assert result.text == '{"ok": true}'
    assert result.attempts == 2
    assert len(attempts) == 2
    assert sleeps and sleeps[0] == 2.0


def test_backend_from_env_switches_between_free_and_paid_profiles():
    base = {
        "REPOGUARD_LLM_PROVIDER": "openai-compatible",
        "REPOGUARD_LLM_API_KEY": "test-key",
    }
    free_backend = create_llm_backend_from_env(
        {**base, "REPOGUARD_LLM_MODEL": "glm-4.7-flash", "REPOGUARD_LLM_BASE_URL": "https://open.bigmodel.cn/api/paas/v4"}
    )
    paid_backend = create_llm_backend_from_env(
        {**base, "REPOGUARD_LLM_MODEL": "deepseek-chat", "REPOGUARD_LLM_BASE_URL": "https://api.deepseek.com/v1"}
    )
    try:
        assert isinstance(free_backend, OpenAICompatibleBackend)
        assert isinstance(paid_backend, OpenAICompatibleBackend)
        assert free_backend.adaptation_policy()["tier"] == "free_api"
        assert free_backend.adaptation_policy()["thinking_disabled"] is True
        assert paid_backend.adaptation_policy()["tier"] == "paid_api"
        assert paid_backend.adaptation_policy()["thinking_disabled"] is False
    finally:
        free_backend.close()
        paid_backend.close()


def test_settings_connection_test_adapts_glm_free_request(tmp_path):
    manager = SettingsManager(tmp_path, environ={})
    manager.save(
        {
            "llm": {
                "provider": "openai-compatible",
                "model": "glm-4.7-flash",
                "base_url": "https://open.bigmodel.cn/api/paas/v4",
                "api_key": "sk-test-free",
            }
        }
    )
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return _ok_response("pong", model="glm-4.7-flash")

    status, body = manager.test_llm_connection({}, transport=httpx.MockTransport(handler))
    assert status == 200 and body["success"] is True
    assert body["adapter"]["tier"] == "free_api"
    assert seen[0]["thinking"] == {"type": "disabled"}
    assert seen[0]["max_tokens"] == 16
    assert "response_format" not in seen[0]
    assert manager.snapshot()["readiness"]["llm"]["adapter"]["adapter"] == "zhipu_glm_json_no_thinking"
    assert "sk-test-free" not in json.dumps(body, ensure_ascii=False)


@pytest.mark.parametrize("model", ["glm-4-flash"])
def test_non_reasoning_glm_does_not_send_thinking_param(model):
    policy = decide_model_policy(
        model,
        provider="openai-compatible",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        environ={},
    )
    assert policy.thinking_disabled is False
    assert policy.send_thinking_param is False

def test_settings_manager_passes_through_llm_adaptation_overrides_from_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "REPOGUARD_LLM_PROVIDER=openai-compatible",
                "REPOGUARD_LLM_MODEL=deepseek-chat",
                "REPOGUARD_LLM_API_KEY=sk-local-override",
                "REPOGUARD_LLM_BASE_URL=https://api.deepseek.com/v1",
                "REPOGUARD_LLM_THINKING=disabled",
                "REPOGUARD_LLM_MAX_RETRIES=5",
                "REPOGUARD_LLM_RETRY_BACKOFF_S=2.5",
                "REPOGUARD_LLM_MAX_BACKOFF_S=30",
                "REPOGUARD_LLM_CONCURRENCY=2",
                "REPOGUARD_LLM_MAX_TOKENS_CAP=8192",
                "REPOGUARD_LLM_CACHE_PATH=.repoguard/llm-cache.jsonl",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    manager = SettingsManager(tmp_path, environ={})
    effective = manager.effective_env()
    assert effective["REPOGUARD_LLM_MAX_RETRIES"] == "5"
    assert effective["REPOGUARD_LLM_THINKING"] == "disabled"
    assert effective["REPOGUARD_LLM_MAX_TOKENS_CAP"] == "8192"

    backend = create_llm_backend_from_env(effective)
    try:
        policy = backend.adaptation_policy()
        assert policy["max_retries"] == 5
        assert policy["retry_backoff_s"] == 2.5
        assert backend.policy.max_backoff_s == 30.0
        assert policy["concurrency_limit"] == 2
        assert policy["max_tokens_cap"] == 8192
    finally:
        backend.close()
