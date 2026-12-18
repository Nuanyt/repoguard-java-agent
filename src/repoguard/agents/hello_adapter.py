"""HelloAgents 适配器（T3-1）。

只有本文件可以 import hello_agents；通过依赖使用 HelloAgents 1.0.1，不复制其源码。
对上层暴露统一的 ``LLMBackend`` 接口（complete / structured / 用量统计 / 缓存 / 重试）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .llm import (
    BaseLLMBackend,
    LLMConfigError,
    LLMProviderError,
    LLMTimeoutError,
    LLMTransientError,
    RawCompletion,
    TokenPricing,
    LLMResponseCache,
    _coerce_int,
    _sanitize_error_message,
)


class HelloAgentsBackend(BaseLLMBackend):
    """HelloAgents 1.0.1 ``HelloAgentsLLM.invoke`` 适配器。"""

    provider = "helloagents"

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        client: Any | None = None,
        client_factory: Callable[..., Any] | None = None,
        owns_client: bool | None = None,
        timeout: float = 30.0,
        max_retries: int = 1,
        retry_backoff: float = 0.5,
        sleep: Callable[[float], None] | None = None,
        temperature: float = 0.0,
        cache: LLMResponseCache | None = None,
        pricing: TokenPricing | None = None,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise LLMConfigError("model is required for HelloAgents backend")
        created_client = client is None
        if created_client:
            factory = client_factory
            if factory is None:
                # 延迟导入：仅本适配器依赖 hello_agents 包。
                from hello_agents import HelloAgentsLLM

                factory = HelloAgentsLLM
            try:
                client = factory(
                    model=model,
                    api_key=api_key,
                    base_url=base_url,
                    temperature=temperature,
                    timeout=timeout,
                )
            except Exception as exc:
                # 不把潜在密钥或底层请求细节写入异常信息。
                raise LLMConfigError(
                    "failed to initialize HelloAgents backend; check model/api_key/base_url configuration"
                ) from exc
        super().__init__(
            model=model,
            provider=self.provider,
            cache=cache,
            pricing=pricing,
            timeout=timeout,
            max_retries=max_retries,
            retry_backoff=retry_backoff,
            sleep=sleep,
            temperature=temperature,
        )
        self._client = client
        self._owns_client = created_client if owns_client is None else owns_client

    def _invoke_provider(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: Mapping[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        timeout: float,
    ) -> RawCompletion:
        kwargs: dict[str, Any] = {"temperature": temperature, "timeout": timeout}
        if response_format is not None:
            kwargs["response_format"] = dict(response_format)
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        try:
            response = self._client.invoke(messages, **kwargs)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            message = _sanitize_error_message(str(exc), limit=180)
            lowered = message.lower()
            if isinstance(exc, TimeoutError) or "timeout" in lowered or "timed out" in lowered:
                raise LLMTimeoutError(f"HelloAgents request timed out after {timeout:g}s") from exc
            transient_status = isinstance(status, int) and (status == 429 or status >= 500)
            transient_text = any(
                marker in lowered
                for marker in ("429", "rate limit", "500", "502", "503", "504", "server error", "temporarily unavailable")
            )
            if transient_status or transient_text:
                raise LLMTransientError(
                    f"HelloAgents transient error: {type(exc).__name__}",
                    status_code=status if isinstance(status, int) else None,
                ) from exc
            raise LLMProviderError(
                f"HelloAgents call failed: {type(exc).__name__}",
                status_code=status if isinstance(status, int) else None,
            ) from exc

        if isinstance(response, Mapping):
            content = response.get("content", "")
            usage = response.get("usage")
            model = response.get("model")
            finish_reason = response.get("finish_reason")
        else:
            content = getattr(response, "content", "")
            usage = getattr(response, "usage", None)
            model = getattr(response, "model", None)
            finish_reason = getattr(response, "finish_reason", None)
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)
        usage_dict = usage if isinstance(usage, Mapping) else {}
        token_in = _coerce_int(usage_dict.get("prompt_tokens", usage_dict.get("input_tokens")))
        token_out = _coerce_int(usage_dict.get("completion_tokens", usage_dict.get("output_tokens")))
        return RawCompletion(
            text=content,
            token_in=token_in,
            token_out=token_out,
            finish_reason=str(finish_reason or ""),
            model=str(model or self.model),
        )

    def close(self) -> None:
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()
