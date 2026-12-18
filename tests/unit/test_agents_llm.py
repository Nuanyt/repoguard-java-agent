"""T3-1 LLM 适配层测试：不访问网络，使用假后端 / 录制响应 / MockTransport。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from repoguard.agents import (
    BaseLLMBackend,
    LLMConfigError,
    LLMProviderError,
    LLMResponseCache,
    LLMSchemaError,
    LLMTimeoutError,
    LLMTransientError,
    OpenAICompatibleBackend,
    RawCompletion,
    TokenPricing,
    build_cache_key,
    compute_cost_cny,
    compute_input_hash,
    compute_prompt_hash,
    create_llm_backend,
    create_llm_backend_from_env,
    load_prompt_template,
    normalize_messages,
)
from repoguard.agents.hello_adapter import HelloAgentsBackend

ROOT = Path(__file__).resolve().parents[2]
OK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ok"],
    "properties": {"ok": {"type": "boolean"}},
}


class ScriptedBackend(BaseLLMBackend):
    provider = "fake"

    def __init__(self, script, **kwargs):
        self.script = list(script)
        self.calls = []
        kwargs.setdefault("model", "fake-model")
        kwargs.setdefault("sleep", lambda _: None)
        super().__init__(**kwargs)

    def _invoke_provider(self, messages, *, response_format, temperature, max_tokens, timeout):
        index = len(self.calls)
        self.calls.append(
            {
                "messages": messages,
                "response_format": response_format,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "timeout": timeout,
            }
        )
        if index >= len(self.script):
            raise AssertionError("unexpected provider call")
        item = self.script[index]
        if isinstance(item, BaseException):
            raise item
        return item


def _messages():
    return [
        {"role": "system", "content": "You are a strict JSON planner."},
        {"role": "user", "content": "Return JSON."},
    ]


def test_prompt_hash_is_reproducible_and_template_is_versioned():
    h1 = compute_prompt_hash("line1\r\nline2  \r\n")
    h2 = compute_prompt_hash("line1\nline2\n")
    assert h1 == h2
    assert h1.startswith("sha256:") and len(h1) == len("sha256:") + 64

    template = load_prompt_template()
    assert template.name == "planner_v1"
    assert template.version == "v1"
    assert template.hash == compute_prompt_hash(template.text)
    assert load_prompt_template().hash == template.hash
    assert "Planner" in template.text and "findings" in template.text
    assert "<untrusted_data>" in template.text

    with pytest.raises(ValueError):
        load_prompt_template("../planner_v1.md")
    with pytest.raises(FileNotFoundError):
        load_prompt_template("missing_v1.md")


def test_cache_key_depends_on_provider_model_prompt_and_input_hash():
    base = build_cache_key("p", "m", "prompt-a", "input-a")
    assert base == build_cache_key("p", "m", "prompt-a", "input-a")
    assert base.startswith("sha256:")
    variants = {
        base,
        build_cache_key("q", "m", "prompt-a", "input-a"),
        build_cache_key("p", "m2", "prompt-a", "input-a"),
        build_cache_key("p", "m", "prompt-b", "input-a"),
        build_cache_key("p", "m", "prompt-a", "input-b"),
    }
    assert len(variants) == 5
    input_a = compute_input_hash(_messages(), temperature=0.0, max_tokens=None)
    input_b = compute_input_hash(_messages(), temperature=0.5, max_tokens=None)
    assert input_a != input_b
    assert input_a == compute_input_hash(_messages(), temperature=0.0, max_tokens=None)


def test_complete_records_usage_latency_model_and_cost():
    pricing = TokenPricing(input_cny_per_1k=0.002, output_cny_per_1k=0.006)
    backend = ScriptedBackend(
        [RawCompletion("answer", token_in=100, token_out=20, finish_reason="stop", model="actual-model")],
        pricing=pricing,
    )
    response = backend.complete(_messages(), prompt_hash="sha256:prompt")

    assert response.text == "answer"
    assert response.provider == "fake"
    assert response.model == "actual-model"
    assert response.token_in == 100 and response.token_out == 20 and response.total_tokens == 120
    assert response.cost_cny == pytest.approx(0.00032)
    assert response.cost_cny == compute_cost_cny(response.usage, pricing)
    assert response.latency_ms >= 0
    assert response.prompt_hash == "sha256:prompt"
    assert response.input_hash.startswith("sha256:")
    assert response.cache_key == build_cache_key(
        "fake", "fake-model", "sha256:prompt", response.input_hash
    )
    assert response.cache_hit is False and response.attempts == 1
    assert response.finish_reason == "stop"

    assert len(backend.records) == 1
    record = backend.records[0]
    assert record.provider == "fake" and record.model == "fake-model"
    assert record.token_in == 100 and record.token_out == 20
    assert record.latency_ms == response.latency_ms
    assert record.cost_cny == pytest.approx(0.00032)
    assert record.status == "ok" and record.error_code is None
    assert backend.calls[0]["response_format"] is None
    assert backend.calls[0]["temperature"] == 0.0
    assert backend.calls[0]["messages"] == normalize_messages(_messages())

    summary = backend.usage_summary()
    assert summary.requests == 1 and summary.llm_calls == 1 and summary.cache_hits == 0
    assert summary.token_in == 100 and summary.token_out == 20
    assert summary.cost_cny == pytest.approx(0.00032)
    payload = response.to_dict()
    assert json.loads(json.dumps(payload, ensure_ascii=False)) == payload


def test_cache_hit_skips_provider_and_persistent_cache_survives_restart(tmp_path):
    backend = ScriptedBackend(
        [RawCompletion("first", token_in=10, token_out=5)],
        pricing=TokenPricing(0.001, 0.002),
    )
    first = backend.complete(_messages(), prompt_hash="prompt-v1")
    second = backend.complete(_messages(), prompt_hash="prompt-v1")
    assert first.cache_hit is False and second.cache_hit is True
    assert second.text == "first"
    assert second.token_in == 0 and second.token_out == 0 and second.cost_cny == 0.0
    assert second.attempts == 0
    assert len(backend.calls) == 1
    assert backend.usage_summary().requests == 2
    assert backend.usage_summary().llm_calls == 1
    assert backend.usage_summary().cache_hits == 1
    assert backend.usage_summary().token_in == 10
    assert backend.records[1].status == "cache_hit"

    # 不同 prompt_hash 不能命中同一个缓存；use_cache=False 强制调用。
    backend2 = ScriptedBackend(
        [RawCompletion("a", 1, 1), RawCompletion("b", 2, 2), RawCompletion("c", 3, 3)]
    )
    assert backend2.complete(_messages(), prompt_hash="p1").text == "a"
    assert backend2.complete(_messages(), prompt_hash="p2").text == "b"
    assert backend2.complete(_messages(), prompt_hash="p1", use_cache=False).text == "c"
    assert len(backend2.calls) == 3

    cache_path = tmp_path / "llm-cache.json"
    writer = ScriptedBackend(
        [RawCompletion("persisted", token_in=7, token_out=3)],
        cache=LLMResponseCache(cache_path),
    )
    writer.complete(_messages(), prompt_hash="persist")
    assert cache_path.is_file()
    reader = ScriptedBackend([], cache=LLMResponseCache(cache_path))
    cached = reader.complete(_messages(), prompt_hash="persist")
    assert cached.cache_hit is True and cached.text == "persisted"
    assert reader.calls == []


def test_retry_timeout_and_non_retryable_error_paths():
    sleeps: list[float] = []
    backend = ScriptedBackend(
        [LLMTransientError("HTTP 429"), RawCompletion("recovered", 5, 6)],
        max_retries=1,
        retry_backoff=0.25,
        sleep=sleeps.append,
    )
    response = backend.complete(_messages(), prompt_hash="p")
    assert response.text == "recovered" and response.attempts == 2
    assert sleeps == [0.25]
    assert len(backend.calls) == 2
    assert len(backend.records) == 1 and backend.records[0].attempts == 2
    assert backend.records[0].status == "ok"

    sleeps.clear()
    failing = ScriptedBackend(
        [LLMTimeoutError("timed out once"), LLMTimeoutError("timed out twice")],
        max_retries=1,
        retry_backoff=0.1,
        sleep=sleeps.append,
    )
    with pytest.raises(LLMTimeoutError):
        failing.complete(_messages(), prompt_hash="p")
    assert len(failing.calls) == 2 and sleeps == [0.1]
    record = failing.records[-1]
    assert record.status == "error" and record.error_code == "LLM_TIMEOUT"
    assert record.attempts == 2 and "timed out" in record.error_message
    summary = failing.usage_summary()
    assert summary.failures == 1 and summary.llm_calls == 2

    no_retry = ScriptedBackend([LLMProviderError("bad request")], max_retries=2, sleep=sleeps.append)
    with pytest.raises(LLMProviderError):
        no_retry.complete(_messages(), prompt_hash="p")
    assert len(no_retry.calls) == 1
    assert no_retry.records[-1].error_code == "LLM_PROVIDER_ERROR"

    wrapped = ScriptedBackend([RuntimeError("boom")], max_retries=2)
    with pytest.raises(LLMProviderError):
        wrapped.complete(_messages(), prompt_hash="p")
    assert len(wrapped.calls) == 1
    assert wrapped.records[-1].error_code == "LLM_PROVIDER_ERROR"


def test_structured_valid_invalid_and_schema_retry_behavior():
    backend = ScriptedBackend([RawCompletion('{"ok": true}', 10, 5)])
    response = backend.structured(_messages(), OK_SCHEMA, prompt_hash="p")
    assert response.parsed == {"ok": True}
    assert backend.calls[0]["response_format"] == {"type": "json_object"}
    assert backend.schema_failures == 0
    assert response.prompt_hash == "p"

    # 允许被代码块包裹的 JSON，但仍按 Schema 严格校验。
    fenced = ScriptedBackend([RawCompletion('```json\n{"ok": false}\n```', 1, 1)])
    assert fenced.structured(_messages(), OK_SCHEMA, prompt_hash="p").parsed == {"ok": False}

    bad_json = ScriptedBackend([RawCompletion("not json", 1, 1)])
    with pytest.raises(LLMSchemaError) as exc_info:
        bad_json.structured(_messages(), OK_SCHEMA, prompt_hash="p")
    assert exc_info.value.response.text == "not json"
    assert bad_json.schema_failures == 1
    assert len(bad_json.cache) == 0

    extra_field = ScriptedBackend([RawCompletion('{"ok": true, "extra": 1}', 1, 1)])
    with pytest.raises(LLMSchemaError) as extra_info:
        extra_field.structured(_messages(), OK_SCHEMA, prompt_hash="p")
    assert extra_info.value.errors
    assert extra_field.schema_failures == 1
    assert len(extra_field.cache) == 0

    retried = ScriptedBackend(
        [RawCompletion("broken", 1, 1), RawCompletion('{"ok": true}', 2, 2)]
    )
    result = retried.structured(_messages(), OK_SCHEMA, prompt_hash="p", schema_retries=1)
    assert result.parsed == {"ok": True}
    assert len(retried.calls) == 2
    assert retried.schema_failures == 1
    assert len(retried.records) == 2
    assert retried.usage_summary().token_in == 3

    with pytest.raises(LLMConfigError):
        ScriptedBackend([RawCompletion("{}")]).structured(_messages(), {"type": "not-a-type"})
    with pytest.raises(ValueError):
        normalize_messages([])


def test_openai_compatible_backend_uses_mock_transport_without_network():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        seen.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "payload": payload,
            }
        )
        return httpx.Response(
            200,
            json={
                "model": "mock-model-v2",
                "choices": [
                    {"message": {"role": "assistant", "content": '{"ok": true}'}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = OpenAICompatibleBackend(
        model="mock-model",
        api_key="test-key-not-real",
        base_url="https://mock.example/v1/",
        http_client=client,
        pricing=TokenPricing(0.001, 0.002),
        sleep=lambda _: None,
    )
    response = backend.structured(_messages(), OK_SCHEMA, prompt_hash="p")
    assert response.provider == "openai-compatible"
    assert response.model == "mock-model-v2"
    assert response.parsed == {"ok": True}
    assert response.token_in == 12 and response.token_out == 3
    assert response.cost_cny == pytest.approx(12 / 1000 * 0.001 + 3 / 1000 * 0.002)
    assert len(seen) == 1
    assert seen[0]["url"] == "https://mock.example/v1/chat/completions"
    assert seen[0]["auth"] == "Bearer test-key-not-real"
    assert seen[0]["payload"]["model"] == "mock-model"
    assert seen[0]["payload"]["messages"] == normalize_messages(_messages())
    assert seen[0]["payload"]["response_format"] == {"type": "json_object"}
    assert seen[0]["payload"]["temperature"] == 0.0
    # 注入的 client 由调用方管理，适配器 close 不应关闭它。
    backend.close()
    assert not client.is_closed
    client.close()

    with pytest.raises(LLMConfigError):
        OpenAICompatibleBackend(model="m", api_key="", base_url="https://x/v1")
    with pytest.raises(LLMConfigError):
        OpenAICompatibleBackend(model="m", api_key="k", base_url="ftp://x")
    with pytest.raises(LLMConfigError):
        OpenAICompatibleBackend(model="", api_key="k", base_url="https://x/v1")


def test_openai_compatible_retries_429_5xx_timeout_and_rejects_400():
    attempts: list[int] = []

    def retry_handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(
            200,
            json={
                "model": "mock",
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(retry_handler))
    backend = OpenAICompatibleBackend(
        model="mock",
        api_key="k",
        base_url="https://mock.example/v1",
        http_client=client,
        max_retries=1,
        retry_backoff=0.0,
        sleep=lambda _: None,
    )
    response = backend.complete(_messages(), prompt_hash="p")
    assert response.text == "ok" and response.attempts == 2
    assert len(attempts) == 2

    timeout_attempts: list[int] = []

    def timeout_then_ok(request: httpx.Request) -> httpx.Response:
        timeout_attempts.append(1)
        if len(timeout_attempts) == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(
            200,
            json={
                "model": "mock",
                "choices": [{"message": {"content": "ok after timeout"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2},
            },
        )

    timeout_client = httpx.Client(transport=httpx.MockTransport(timeout_then_ok))
    timeout_backend = OpenAICompatibleBackend(
        model="mock",
        api_key="k",
        base_url="https://mock.example/v1",
        http_client=timeout_client,
        max_retries=1,
        retry_backoff=0.0,
        sleep=lambda _: None,
    )
    assert timeout_backend.complete(_messages(), prompt_hash="p").text == "ok after timeout"
    assert len(timeout_attempts) == 2

    bad_requests: list[int] = []

    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        bad_requests.append(1)
        return httpx.Response(400, json={"error": "bad request"})

    bad_client = httpx.Client(transport=httpx.MockTransport(bad_request_handler))
    bad_backend = OpenAICompatibleBackend(
        model="mock",
        api_key="k",
        base_url="https://mock.example/v1",
        http_client=bad_client,
        max_retries=2,
        sleep=lambda _: None,
    )
    with pytest.raises(LLMProviderError) as error_info:
        bad_backend.complete(_messages(), prompt_hash="p")
    assert error_info.value.status_code == 400
    assert len(bad_requests) == 1

    def server_error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    error_client = httpx.Client(transport=httpx.MockTransport(server_error_handler))
    error_backend = OpenAICompatibleBackend(
        model="mock",
        api_key="k",
        base_url="https://mock.example/v1",
        http_client=error_client,
        max_retries=1,
        sleep=lambda _: None,
    )
    with pytest.raises(LLMTransientError):
        error_backend.complete(_messages(), prompt_hash="p")
    assert len(error_backend.records) == 1
    assert error_backend.records[0].attempts == 2
    for client_to_close in (client, timeout_client, bad_client, error_client):
        client_to_close.close()


def test_hello_agents_adapter_uses_injected_client_and_maps_usage_and_errors():
    class FakeHelloClient:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = []
            self.closed = False

        def invoke(self, messages, **kwargs):
            self.calls.append({"messages": messages, **kwargs})
            item = self.responses.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        def close(self):
            self.closed = True

    hello_response = SimpleNamespace(
        content='{"ok": true}',
        model="hello-model",
        usage={"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
        latency_ms=77,
        finish_reason="stop",
    )
    client = FakeHelloClient([hello_response])
    backend = HelloAgentsBackend(
        model="hello-model",
        client=client,
        pricing=TokenPricing(0.001, 0.003),
        sleep=lambda _: None,
    )
    response = backend.structured(_messages(), OK_SCHEMA, prompt_hash="p")
    assert response.provider == "helloagents"
    assert response.model == "hello-model"
    assert response.parsed == {"ok": True}
    assert response.token_in == 9 and response.token_out == 4
    assert response.cost_cny == pytest.approx(9 / 1000 * 0.001 + 4 / 1000 * 0.003)
    assert client.calls[0]["messages"] == normalize_messages(_messages())
    assert client.calls[0]["response_format"] == {"type": "json_object"}
    assert client.calls[0]["temperature"] == 0.0
    assert client.calls[0]["timeout"] == 30.0
    backend.close()
    assert client.closed is False

    timeout_client = FakeHelloClient([RuntimeError("Request timed out"), hello_response])
    timeout_backend = HelloAgentsBackend(
        model="hello-model",
        client=timeout_client,
        max_retries=1,
        sleep=lambda _: None,
    )
    recovered = timeout_backend.complete(_messages(), prompt_hash="p")
    assert recovered.attempts == 2 and len(timeout_client.calls) == 2

    transient_client = FakeHelloClient([RuntimeError("Error code: 429 - rate limit"), hello_response])
    transient_backend = HelloAgentsBackend(
        model="hello-model",
        client=transient_client,
        max_retries=1,
        sleep=lambda _: None,
    )
    assert transient_backend.complete(_messages(), prompt_hash="p").attempts == 2

    failed_client = FakeHelloClient([RuntimeError("invalid request")])
    failed_backend = HelloAgentsBackend(
        model="hello-model",
        client=failed_client,
        max_retries=1,
        sleep=lambda _: None,
    )
    with pytest.raises(LLMProviderError):
        failed_backend.complete(_messages(), prompt_hash="p")
    assert len(failed_client.calls) == 1


def test_backend_factory_and_env_config_errors_do_not_require_network(monkeypatch):
    for key in ("LLM_MODEL_ID", "LLM_API_KEY", "LLM_BASE_URL", "REPOGUARD_LLM_PROVIDER", "REPOGUARD_LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(LLMConfigError):
        HelloAgentsBackend(model="m")

    openai_backend = create_llm_backend(
        "openai-compatible",
        model="m",
        api_key="k",
        base_url="https://mock.example/v1",
        sleep=lambda _: None,
    )
    assert isinstance(openai_backend, OpenAICompatibleBackend)
    with pytest.raises(LLMConfigError):
        create_llm_backend("unsupported", model="m")
    with pytest.raises(LLMConfigError):
        create_llm_backend("openai-compatible", model="m", api_key="", base_url="https://x/v1")

    with pytest.raises(LLMConfigError):
        create_llm_backend_from_env({"REPOGUARD_LLM_PROVIDER": "openai-compatible"})
    with pytest.raises(LLMConfigError):
        create_llm_backend_from_env(
            {"REPOGUARD_LLM_PROVIDER": "openai-compatible", "REPOGUARD_LLM_MODEL": "m"}
        )
    configured = create_llm_backend_from_env(
        {
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "m",
            "REPOGUARD_LLM_API_KEY": "k",
            "REPOGUARD_LLM_BASE_URL": "https://mock.example/v1",
            "REPOGUARD_LLM_TIMEOUT": "12.5",
            "REPOGUARD_LLM_TEMPERATURE": "0",
            "REPOGUARD_LLM_INPUT_CNY_PER_1K": "0.002",
            "REPOGUARD_LLM_OUTPUT_CNY_PER_1K": "0.006",
        }
    )
    assert isinstance(configured, OpenAICompatibleBackend)
    assert configured.timeout == 12.5
    assert configured.pricing == TokenPricing(0.002, 0.006)
    configured.close()


def test_core_modules_do_not_import_hello_agents():
    for path in (ROOT / "src" / "repoguard").rglob("*.py"):
        if path.name == "hello_adapter.py":
            continue
        source = path.read_text(encoding="utf-8")
        assert "hello_agents" not in source, f"unexpected HelloAgents reference in {path}"

    code = (
        "import sys\n"
        "import repoguard.agents\n"
        "assert 'hello_agents' not in sys.modules\n"
        "print('isolated')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "isolated"
