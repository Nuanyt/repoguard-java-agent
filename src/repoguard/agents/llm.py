"""LLM 适配层核心（T3-1）：结构化输出、缓存、重试/超时、用量与成本统计。

本模块不依赖任何特定 Agent 框架；OpenAI-compatible 适配器直接使用 httpx，
HelloAgents 适配器隔离在 ``agents/hello_adapter.py``，核心模块不 import 第三方 Agent 框架。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import httpx
from jsonschema import Draft202012Validator, SchemaError

from .model_policy import ModelAdaptationPolicy, decide_model_policy, policy_summary
from .prompts import compute_prompt_hash


def _canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


_SECRET_PATTERN = re.compile(
    r"(sk-[A-Za-z0-9_\-]{6,}|bearer\s+[A-Za-z0-9._\-]{4,}|api[_-]?key\s*[=:]\s*\S+)",
    re.IGNORECASE,
)


def _sanitize_error_message(message: str, *, limit: int = 240) -> str:
    text = " ".join(str(message).split())
    text = _SECRET_PATTERN.sub("[REDACTED]", text)
    return text if len(text) <= limit else text[: limit - 3] + "..."


class LLMError(RuntimeError):
    """LLM 适配层异常基类。"""

    code = "LLM_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        super().__init__(_sanitize_error_message(message))


class LLMConfigError(LLMError):
    code = "LLM_CONFIG_ERROR"


class LLMTransientError(LLMError):
    code = "LLM_TRANSIENT_ERROR"


class LLMTimeoutError(LLMTransientError):
    code = "LLM_TIMEOUT"


class LLMProviderError(LLMError):
    code = "LLM_PROVIDER_ERROR"


class LLMSchemaError(LLMError):
    code = "LLM_SCHEMA_ERROR"

    def __init__(
        self,
        message: str,
        *,
        errors: Sequence[str] = (),
        response: Any | None = None,
    ) -> None:
        super().__init__(message, code=self.code)
        self.errors = tuple(str(item) for item in errors)
        self.response = response


@dataclass(frozen=True)
class LLMMessage:
    role: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


def normalize_messages(messages: Sequence[Mapping[str, Any] | LLMMessage]) -> list[dict[str, str]]:
    """把消息规范化为 OpenAI-compatible 的 ``[{"role", "content"}]`` 列表。"""
    normalized: list[dict[str, str]] = []
    for item in messages:
        if isinstance(item, LLMMessage):
            role, content = item.role, item.content
        elif isinstance(item, Mapping):
            role, content = item.get("role"), item.get("content")
        else:
            raise ValueError("each message must be a mapping or LLMMessage")
        if not isinstance(role, str) or not role.strip():
            raise ValueError("message role must be a non-empty string")
        if not isinstance(content, str):
            raise ValueError("message content must be a string")
        normalized.append({"role": role.strip(), "content": content})
    if not normalized:
        raise ValueError("messages must not be empty")
    return normalized


@dataclass(frozen=True)
class TokenUsage:
    token_in: int = 0
    token_out: int = 0

    def __post_init__(self) -> None:
        for value in (self.token_in, self.token_out):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("token counts must be non-negative integers")

    @property
    def total_tokens(self) -> int:
        return self.token_in + self.token_out

    def to_dict(self) -> dict[str, int]:
        return {
            "token_in": self.token_in,
            "token_out": self.token_out,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class TokenPricing:
    """按 1k tokens 计价的成本配置，单位：人民币元。"""

    input_cny_per_1k: float = 0.0
    output_cny_per_1k: float = 0.0

    def __post_init__(self) -> None:
        for value in (self.input_cny_per_1k, self.output_cny_per_1k):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("pricing must be numeric")
            if value < 0 or value != value or value == float("inf"):
                raise ValueError("pricing must be finite and non-negative")


def compute_cost_cny(usage: TokenUsage, pricing: TokenPricing) -> float:
    cost = (
        usage.token_in / 1000.0 * pricing.input_cny_per_1k
        + usage.token_out / 1000.0 * pricing.output_cny_per_1k
    )
    return round(cost, 8)


@dataclass(frozen=True)
class RawCompletion:
    text: str
    token_in: int = 0
    token_out: int = 0
    finish_reason: str = ""
    model: str = ""


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    usage: TokenUsage
    latency_ms: int
    cost_cny: float
    prompt_hash: str
    input_hash: str
    cache_key: str
    cache_hit: bool = False
    attempts: int = 1
    finish_reason: str = ""
    parsed: Any = None

    @property
    def token_in(self) -> int:
        return self.usage.token_in

    @property
    def token_out(self) -> int:
        return self.usage.token_out

    @property
    def total_tokens(self) -> int:
        return self.usage.total_tokens

    def to_dict(self, *, include_parsed: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "usage": self.usage.to_dict(),
            "latency_ms": self.latency_ms,
            "cost_cny": self.cost_cny,
            "prompt_hash": self.prompt_hash,
            "input_hash": self.input_hash,
            "cache_key": self.cache_key,
            "cache_hit": self.cache_hit,
            "attempts": self.attempts,
            "finish_reason": self.finish_reason,
        }
        if self.parsed is not None:
            payload["parsed"] = self.parsed if include_parsed else None
        return payload


@dataclass(frozen=True)
class LLMCallRecord:
    provider: str
    model: str
    prompt_hash: str
    input_hash: str
    cache_key: str
    status: str
    token_in: int
    token_out: int
    latency_ms: int
    cost_cny: float
    cache_hit: bool
    attempts: int
    error_code: str | None = None
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "prompt_hash": self.prompt_hash,
            "input_hash": self.input_hash,
            "cache_key": self.cache_key,
            "status": self.status,
            "token_in": self.token_in,
            "token_out": self.token_out,
            "latency_ms": self.latency_ms,
            "cost_cny": self.cost_cny,
            "cache_hit": self.cache_hit,
            "attempts": self.attempts,
            "error_code": self.error_code,
            "error_message": self.error_message,
        }


@dataclass(frozen=True)
class LLMUsageSummary:
    requests: int = 0
    llm_calls: int = 0
    cache_hits: int = 0
    failures: int = 0
    token_in: int = 0
    token_out: int = 0
    cost_cny: float = 0.0
    latency_ms: int = 0
    schema_failures: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "llm_calls": self.llm_calls,
            "cache_hits": self.cache_hits,
            "failures": self.failures,
            "token_in": self.token_in,
            "token_out": self.token_out,
            "cost_cny": self.cost_cny,
            "latency_ms": self.latency_ms,
            "schema_failures": self.schema_failures,
        }


def compute_input_hash(
    messages: Sequence[Mapping[str, Any] | LLMMessage],
    *,
    response_format: Mapping[str, Any] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    schema_digest: str = "",
) -> str:
    normalized = normalize_messages(messages)
    payload = {
        "messages": normalized,
        "response_format": dict(response_format) if response_format is not None else None,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "schema_digest": schema_digest,
    }
    return "sha256:" + hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def build_cache_key(provider: str, model: str, prompt_hash: str, input_hash: str) -> str:
    """缓存 key 由 provider + model + prompt_hash + 输入 hash 共同决定。"""
    payload = {
        "provider": provider,
        "model": model,
        "prompt_hash": prompt_hash,
        "input_hash": input_hash,
    }
    return "sha256:" + hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


class LLMResponseCache:
    """线程安全的响应缓存；可选 JSON 文件持久化（不存储请求头或凭证）。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        if self.path is not None and self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = {}
            if isinstance(loaded, dict):
                for key, value in loaded.items():
                    if isinstance(key, str) and isinstance(value, dict) and isinstance(value.get("text"), str):
                        self._entries[key] = value

    def get(self, key: str) -> RawCompletion | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            return RawCompletion(
                text=str(entry.get("text", "")),
                token_in=_coerce_int(entry.get("token_in")),
                token_out=_coerce_int(entry.get("token_out")),
                finish_reason=str(entry.get("finish_reason", "") or ""),
                model=str(entry.get("model", "") or ""),
            )

    def put(self, key: str, raw: RawCompletion) -> None:
        with self._lock:
            self._entries[key] = {
                "text": raw.text,
                "token_in": raw.token_in,
                "token_out": raw.token_out,
                "finish_reason": raw.finish_reason,
                "model": raw.model,
            }
            self._persist_locked()

    def delete(self, key: str) -> None:
        with self._lock:
            if key in self._entries:
                del self._entries[key]
                self._persist_locked()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._persist_locked()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def _persist_locked(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(
                json.dumps(self._entries, ensure_ascii=False, sort_keys=True, indent=2),
                encoding="utf-8",
                newline="\n",
            )
            tmp.replace(self.path)
        except OSError:
            # 缓存写入失败不应阻塞模型调用。
            pass


def _coerce_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _parse_json_text(text: str) -> Any:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return json.loads(cleaned)


class BaseLLMBackend(ABC):
    """统一封装重试、超时、缓存、用量统计、成本与结构化校验的后端基类。"""

    provider: str = "base"

    def __init__(
        self,
        *,
        model: str,
        provider: str | None = None,
        cache: LLMResponseCache | None = None,
        pricing: TokenPricing | None = None,
        timeout: float = 30.0,
        max_retries: int = 1,
        retry_backoff: float = 0.5,
        sleep: Callable[[float], None] | None = None,
        temperature: float = 0.0,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise LLMConfigError("model must be a non-empty string")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0 or timeout != timeout:
            raise LLMConfigError("timeout must be a finite positive number")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise LLMConfigError("max_retries must be a non-negative integer")
        if isinstance(retry_backoff, bool) or not isinstance(retry_backoff, (int, float)) or retry_backoff < 0:
            raise LLMConfigError("retry_backoff must be non-negative")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or temperature != temperature:
            raise LLMConfigError("temperature must be numeric")
        self.provider = provider or type(self).provider
        self.model = model.strip()
        self.cache = cache if cache is not None else LLMResponseCache()
        self.pricing = pricing if pricing is not None else TokenPricing()
        self.timeout = float(timeout)
        self.max_retries = max_retries
        self.retry_backoff = float(retry_backoff)
        self.temperature = float(temperature)
        self._sleep = sleep or time.sleep
        self.max_backoff_s = 30.0
        self._records: list[LLMCallRecord] = []
        self._schema_failures = 0
        self._lock = threading.RLock()

    @abstractmethod
    def _invoke_provider(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: Mapping[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        timeout: float,
    ) -> RawCompletion:
        """由具体适配器实现的单次模型调用；不得访问网络以外的本地仓库文件。"""

    def complete(
        self,
        messages: Sequence[Mapping[str, Any] | LLMMessage],
        *,
        prompt_hash: str = "",
        response_format: Mapping[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        use_cache: bool = True,
        _schema_digest: str = "",
    ) -> LLMResponse:
        normalized = normalize_messages(messages)
        effective_prompt_hash = prompt_hash or compute_prompt_hash(
            "\n".join(item["content"] for item in normalized if item["role"] == "system")
        )
        effective_temperature = self.temperature if temperature is None else float(temperature)
        if effective_temperature != effective_temperature:
            raise LLMConfigError("temperature must be numeric")
        effective_timeout = self.timeout if timeout is None else float(timeout)
        if effective_timeout <= 0 or effective_timeout != effective_timeout:
            raise LLMConfigError("timeout must be a finite positive number")
        if max_tokens is not None and (isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0):
            raise LLMConfigError("max_tokens must be a positive integer")

        input_hash = compute_input_hash(
            normalized,
            response_format=response_format,
            temperature=effective_temperature,
            max_tokens=max_tokens,
            schema_digest=_schema_digest,
        )
        cache_key = build_cache_key(self.provider, self.model, effective_prompt_hash, input_hash)
        started = time.perf_counter()

        if use_cache:
            cached = self.cache.get(cache_key)
            if cached is not None:
                latency_ms = self._elapsed_ms(started)
                response = LLMResponse(
                    text=cached.text,
                    provider=self.provider,
                    model=cached.model or self.model,
                    usage=TokenUsage(0, 0),
                    latency_ms=latency_ms,
                    cost_cny=0.0,
                    prompt_hash=effective_prompt_hash,
                    input_hash=input_hash,
                    cache_key=cache_key,
                    cache_hit=True,
                    attempts=0,
                    finish_reason=cached.finish_reason,
                )
                self._append_record(
                    LLMCallRecord(
                        provider=self.provider,
                        model=self.model,
                        prompt_hash=effective_prompt_hash,
                        input_hash=input_hash,
                        cache_key=cache_key,
                        status="cache_hit",
                        token_in=0,
                        token_out=0,
                        latency_ms=latency_ms,
                        cost_cny=0.0,
                        cache_hit=True,
                        attempts=0,
                    )
                )
                return response

        attempts = 0
        raw: RawCompletion | None = None
        while attempts <= self.max_retries:
            attempts += 1
            try:
                raw = self._invoke_provider(
                    normalized,
                    response_format=response_format,
                    temperature=effective_temperature,
                    max_tokens=max_tokens,
                    timeout=effective_timeout,
                )
                break
            except LLMTransientError as exc:
                if attempts <= self.max_retries:
                    self._sleep(self._retry_delay(exc, attempts))
                    continue
                self._record_error(
                    started,
                    prompt_hash=effective_prompt_hash,
                    input_hash=input_hash,
                    cache_key=cache_key,
                    attempts=attempts,
                    error=exc,
                )
                raise
            except TimeoutError as exc:
                timeout_error = LLMTimeoutError(f"provider call timed out after {effective_timeout:g}s")
                if attempts <= self.max_retries:
                    self._sleep(self._retry_delay(timeout_error, attempts))
                    continue
                self._record_error(
                    started,
                    prompt_hash=effective_prompt_hash,
                    input_hash=input_hash,
                    cache_key=cache_key,
                    attempts=attempts,
                    error=timeout_error,
                )
                raise timeout_error from exc
            except LLMError as exc:
                self._record_error(
                    started,
                    prompt_hash=effective_prompt_hash,
                    input_hash=input_hash,
                    cache_key=cache_key,
                    attempts=attempts,
                    error=exc,
                )
                raise
            except Exception as exc:  # 防御性包装：未知异常不重试，避免隐藏配置/实现错误
                wrapped = LLMProviderError(f"provider call failed: {type(exc).__name__}")
                self._record_error(
                    started,
                    prompt_hash=effective_prompt_hash,
                    input_hash=input_hash,
                    cache_key=cache_key,
                    attempts=attempts,
                    error=wrapped,
                )
                raise wrapped from exc

        assert raw is not None
        latency_ms = self._elapsed_ms(started)
        usage = TokenUsage(_coerce_int(raw.token_in), _coerce_int(raw.token_out))
        cost = compute_cost_cny(usage, self.pricing)
        model_name = raw.model or self.model
        response = LLMResponse(
            text=raw.text,
            provider=self.provider,
            model=model_name,
            usage=usage,
            latency_ms=latency_ms,
            cost_cny=cost,
            prompt_hash=effective_prompt_hash,
            input_hash=input_hash,
            cache_key=cache_key,
            cache_hit=False,
            attempts=attempts,
            finish_reason=raw.finish_reason,
        )
        if use_cache:
            self.cache.put(cache_key, raw)
        self._append_record(
            LLMCallRecord(
                provider=self.provider,
                model=self.model,
                prompt_hash=effective_prompt_hash,
                input_hash=input_hash,
                cache_key=cache_key,
                status="ok",
                token_in=usage.token_in,
                token_out=usage.token_out,
                latency_ms=latency_ms,
                cost_cny=cost,
                cache_hit=False,
                attempts=attempts,
            )
        )
        return response

    def structured(
        self,
        messages: Sequence[Mapping[str, Any] | LLMMessage],
        schema: Mapping[str, Any],
        *,
        prompt_hash: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        use_cache: bool = True,
        schema_retries: int = 0,
    ) -> LLMResponse:
        """请求 JSON 输出并按 JSON Schema (Draft 2020-12) 严格校验。"""
        if not isinstance(schema, Mapping):
            raise LLMConfigError("schema must be a mapping")
        schema_dict = dict(schema)
        try:
            Draft202012Validator.check_schema(schema_dict)
        except SchemaError as exc:
            raise LLMConfigError(f"invalid JSON schema: {exc.message}") from exc
        validator = Draft202012Validator(schema_dict)
        if isinstance(schema_retries, bool) or not isinstance(schema_retries, int) or schema_retries < 0:
            raise LLMConfigError("schema_retries must be a non-negative integer")
        schema_digest = "sha256:" + hashlib.sha256(_canonical_json(schema_dict).encode("utf-8")).hexdigest()

        for attempt in range(schema_retries + 1):
            response = self.complete(
                messages,
                prompt_hash=prompt_hash,
                response_format={"type": "json_object"},
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                use_cache=use_cache,
                _schema_digest=schema_digest,
            )
            try:
                parsed = _parse_json_text(response.text)
                errors = sorted(
                    validator.iter_errors(parsed),
                    key=lambda item: [str(part) for part in item.absolute_path],
                )
                if errors:
                    details = tuple(
                        _sanitize_error_message(
                            f"{'/'.join(str(part) for part in error.absolute_path) or '$'}: {error.message}",
                            limit=200,
                        )
                        for error in errors[:5]
                    )
                    raise LLMSchemaError(
                        f"structured output failed schema validation ({len(errors)} error(s))",
                        errors=details,
                    )
            except LLMSchemaError as exc:
                # 无效输出不应留在缓存中，避免重复命中坏结果。
                self.cache.delete(response.cache_key)
                with self._lock:
                    self._schema_failures += 1
                if attempt < schema_retries:
                    continue
                exc.response = response
                raise
            except json.JSONDecodeError as exc:
                self.cache.delete(response.cache_key)
                with self._lock:
                    self._schema_failures += 1
                if attempt < schema_retries:
                    continue
                raise LLMSchemaError(
                    f"structured output is not valid JSON: {exc.msg}",
                    errors=(f"json: {exc.msg} at line {exc.lineno} column {exc.colno}",),
                    response=response,
                ) from exc
            return replace(response, parsed=parsed)
        raise AssertionError("unreachable")

    @property
    def records(self) -> tuple[LLMCallRecord, ...]:
        with self._lock:
            return tuple(self._records)

    @property
    def schema_failures(self) -> int:
        with self._lock:
            return self._schema_failures

    def usage_summary(self) -> LLMUsageSummary:
        with self._lock:
            records = tuple(self._records)
            schema_failures = self._schema_failures
        return LLMUsageSummary(
            requests=len(records),
            llm_calls=sum(record.attempts for record in records if not record.cache_hit),
            cache_hits=sum(1 for record in records if record.cache_hit),
            failures=sum(1 for record in records if record.status == "error"),
            token_in=sum(record.token_in for record in records),
            token_out=sum(record.token_out for record in records),
            cost_cny=round(sum(record.cost_cny for record in records), 8),
            latency_ms=sum(record.latency_ms for record in records),
            schema_failures=schema_failures,
        )

    def reset_stats(self) -> None:
        with self._lock:
            self._records.clear()
            self._schema_failures = 0

    def _retry_delay(self, exc: LLMError, attempts: int) -> float:
        """指数退避；若服务端返回 Retry-After 则取较大值并受 max_backoff_s 限制。"""
        delay = self.retry_backoff * (2 ** max(0, attempts - 1))
        retry_after = getattr(exc, "retry_after_s", None)
        if isinstance(retry_after, (int, float)) and retry_after == retry_after and retry_after > 0:
            delay = max(delay, float(retry_after))
        if self.max_backoff_s > 0:
            delay = min(delay, self.max_backoff_s)
        return max(0.0, delay)

    def close(self) -> None:
        """释放底层客户端；默认无操作。"""

    def __enter__(self) -> "BaseLLMBackend":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _append_record(self, record: LLMCallRecord) -> None:
        with self._lock:
            self._records.append(record)

    def _record_error(
        self,
        started: float,
        *,
        prompt_hash: str,
        input_hash: str,
        cache_key: str,
        attempts: int,
        error: LLMError,
    ) -> None:
        self._append_record(
            LLMCallRecord(
                provider=self.provider,
                model=self.model,
                prompt_hash=prompt_hash,
                input_hash=input_hash,
                cache_key=cache_key,
                status="error",
                token_in=0,
                token_out=0,
                latency_ms=self._elapsed_ms(started),
                cost_cny=0.0,
                cache_hit=False,
                attempts=attempts,
                error_code=error.code,
                error_message=_sanitize_error_message(str(error)),
            )
        )

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return max(0, int(round((time.perf_counter() - started) * 1000)))


_MODEL_SEMAPHORE_LOCK = threading.Lock()
_MODEL_SEMAPHORES: dict[str, threading.Semaphore] = {}


def _model_semaphore(base_url: str, model: str, limit: int | None) -> threading.Semaphore | None:
    if not limit or limit <= 0:
        return None
    key = f"{base_url}|{model}"
    with _MODEL_SEMAPHORE_LOCK:
        semaphore = _MODEL_SEMAPHORES.get(key)
        if semaphore is None:
            semaphore = threading.Semaphore(int(limit))
            _MODEL_SEMAPHORES[key] = semaphore
        return semaphore


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    try:
        seconds = float(text)
        return max(0.0, seconds) if seconds == seconds else None
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone

        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = (parsed - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    except Exception:  # noqa: BLE001 - 无法解析的 Retry-After 按无提供处理
        return None


class OpenAICompatibleBackend(BaseLLMBackend):
    """OpenAI-compatible ``/chat/completions`` 适配器（付费/免费/本地策略由 ModelAdaptationPolicy 决定）。"""

    provider = "openai-compatible"

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str,
        http_client: httpx.Client | None = None,
        owns_client: bool | None = None,
        trust_env: bool = False,
        verify: Any | None = None,
        timeout: float = 30.0,
        max_retries: int | None = None,
        retry_backoff: float | None = None,
        sleep: Callable[[float], None] | None = None,
        temperature: float = 0.0,
        cache: LLMResponseCache | None = None,
        pricing: TokenPricing | None = None,
        policy: ModelAdaptationPolicy | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise LLMConfigError("api_key is required for openai-compatible backend")
        if not isinstance(base_url, str) or not base_url.strip().startswith(("http://", "https://")):
            raise LLMConfigError("base_url must be an http(s) URL for openai-compatible backend")
        resolved_policy = policy or decide_model_policy(
            model, provider="openai-compatible", base_url=base_url
        )
        self.policy = resolved_policy
        super().__init__(
            model=model,
            provider=self.provider,
            cache=cache,
            pricing=pricing,
            timeout=timeout,
            max_retries=resolved_policy.max_retries if max_retries is None else max_retries,
            retry_backoff=resolved_policy.retry_backoff_s if retry_backoff is None else retry_backoff,
            sleep=sleep,
            temperature=temperature,
        )
        self.max_backoff_s = resolved_policy.max_backoff_s
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._owns_client = (http_client is None) if owns_client is None else owns_client
        self._client = http_client or httpx.Client(
            timeout=self.timeout,
            follow_redirects=False,
            trust_env=trust_env,
            verify=verify if verify is not None else True,
        )

    @property
    def endpoint(self) -> str:
        if self._base_url.endswith("/chat/completions"):
            return self._base_url
        return self._base_url + "/chat/completions"

    def adaptation_policy(self) -> dict[str, Any]:
        return policy_summary(self.policy)

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: Mapping[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
        }
        if self.policy.send_temperature:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload[self.policy.token_param] = max_tokens
        if response_format is not None and self.policy.json_mode:
            payload["response_format"] = dict(response_format)
        if self.policy.send_thinking_param and self.model:
            payload["thinking"] = {"type": "disabled" if self.policy.thinking_disabled else "enabled"}
        return payload

    def _invoke_provider(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: Mapping[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        timeout: float,
    ) -> RawCompletion:
        effective_max_tokens = max_tokens
        inner_attempt = 0
        total_in = 0
        total_out = 0
        while True:
            payload = self._build_payload(
                messages,
                response_format=response_format,
                temperature=temperature,
                max_tokens=effective_max_tokens,
            )
            headers = {
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            semaphore = _model_semaphore(self._base_url, self.model, self.policy.concurrency_limit)
            try:
                if semaphore is not None:
                    with semaphore:
                        response = self._client.post(
                            self.endpoint, json=payload, headers=headers, timeout=timeout
                        )
                else:
                    response = self._client.post(
                        self.endpoint, json=payload, headers=headers, timeout=timeout
                    )
            except httpx.TimeoutException as exc:
                raise LLMTimeoutError(f"openai-compatible request timed out after {timeout:g}s") from exc
            except httpx.HTTPError as exc:
                raise LLMTransientError(
                    f"openai-compatible transport error: {type(exc).__name__}",
                    retry_after_s=self.policy.retry_backoff_s or None,
                ) from exc

            status = response.status_code
            if status == 429:
                retry_after = _parse_retry_after(response.headers.get("retry-after"))
                raise LLMTransientError(
                    "openai-compatible HTTP 429",
                    status_code=status,
                    retry_after_s=retry_after if retry_after is not None else self.policy.retry_backoff_s,
                )
            if status >= 500:
                raise LLMTransientError(f"openai-compatible HTTP {status}", status_code=status)
            if status >= 400:
                raise LLMProviderError(f"openai-compatible HTTP {status}", status_code=status)
            try:
                data = response.json()
            except ValueError as exc:
                raise LLMProviderError("provider returned invalid JSON", code="LLM_INVALID_RESPONSE") from exc
            if not isinstance(data, dict):
                raise LLMProviderError("provider response must be a JSON object", code="LLM_INVALID_RESPONSE")
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise LLMProviderError("provider response missing choices", code="LLM_INVALID_RESPONSE")
            choice = choices[0]
            message = choice.get("message")
            if not isinstance(message, dict):
                raise LLMProviderError("provider response missing message", code="LLM_INVALID_RESPONSE")
            content = message.get("content")
            if content is None:
                content = ""
            if not isinstance(content, str):
                raise LLMProviderError("provider message content must be text", code="LLM_INVALID_RESPONSE")
            reasoning = message.get("reasoning_content") or message.get("reasoning")
            reasoning_text = reasoning if isinstance(reasoning, str) else ""
            usage = data.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            token_in = _coerce_int(usage.get("prompt_tokens", usage.get("input_tokens")))
            token_out = _coerce_int(usage.get("completion_tokens", usage.get("output_tokens")))
            total_in += token_in
            total_out += token_out
            finish_reason = str(choice.get("finish_reason") or "")
            model_name = str(data.get("model") or self.model)

            truncated_json = False
            if response_format is not None:
                if not content.strip():
                    truncated_json = True
                elif finish_reason == "length":
                    try:
                        _parse_json_text(content)
                    except Exception:  # noqa: BLE001 - 截断内容无法解析
                        truncated_json = True
            if truncated_json and self.policy.expand_on_truncate and effective_max_tokens is not None and inner_attempt < 1:
                expanded = min(self.policy.max_tokens_cap, max(effective_max_tokens * 2, 256))
                if expanded > effective_max_tokens:
                    effective_max_tokens = expanded
                    inner_attempt += 1
                    continue
            if not content.strip() and reasoning_text:
                raise LLMTransientError(
                    "openai-compatible returned empty content (reasoning only)",
                    status_code=status,
                )
            return RawCompletion(
                text=content,
                token_in=total_in,
                token_out=total_out,
                finish_reason=finish_reason,
                model=model_name,
            )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def create_llm_backend(
    provider: str,
    *,
    model: str,
    api_key: str | None = None,
    base_url: str | None = None,
    **kwargs: Any,
) -> BaseLLMBackend:
    """按 provider 创建适配器；HelloAgents 适配器采用延迟导入保持核心隔离。"""
    normalized = (provider or "").strip().lower()
    if normalized in {"openai-compatible", "openai_compatible", "openai"}:
        return OpenAICompatibleBackend(
            model=model,
            api_key=api_key or "",
            base_url=base_url or "",
            **kwargs,
        )
    if normalized in {"helloagents", "hello-agents"}:
        from .hello_adapter import HelloAgentsBackend

        return HelloAgentsBackend(
            model=model,
            api_key=api_key,
            base_url=base_url,
            **kwargs,
        )
    raise LLMConfigError(f"unsupported LLM provider: {provider!r}")


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise LLMConfigError(f"environment variable {key} must be numeric") from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise LLMConfigError(f"environment variable {key} must be finite")
    return value


def create_llm_backend_from_env(env: Mapping[str, str] | None = None) -> BaseLLMBackend:
    """从环境变量构建适配器；缺失必填配置时抛出 ``LLMConfigError``。"""
    from ..tls import resolve_ca_bundle

    source = os.environ if env is None else env
    provider = (source.get("REPOGUARD_LLM_PROVIDER") or source.get("LLM_PROVIDER") or "helloagents").strip()
    model = (source.get("REPOGUARD_LLM_MODEL") or source.get("LLM_MODEL_ID") or "").strip()
    if not model:
        raise LLMConfigError("LLM model is not configured (REPOGUARD_LLM_MODEL / LLM_MODEL_ID)")
    api_key = source.get("REPOGUARD_LLM_API_KEY") or source.get("LLM_API_KEY")
    base_url = source.get("REPOGUARD_LLM_BASE_URL") or source.get("LLM_BASE_URL")
    timeout = _env_float(source, "REPOGUARD_LLM_TIMEOUT", 30.0)
    temperature = _env_float(source, "REPOGUARD_LLM_TEMPERATURE", 0.0)
    input_price = _env_float(source, "REPOGUARD_LLM_INPUT_CNY_PER_1K", 0.0)
    output_price = _env_float(source, "REPOGUARD_LLM_OUTPUT_CNY_PER_1K", 0.0)
    cache_path = source.get("REPOGUARD_LLM_CACHE_PATH") or None
    cache = LLMResponseCache(path=cache_path) if cache_path else None
    policy = decide_model_policy(
        model,
        provider=provider,
        base_url=base_url or "",
        environ=source,
    )
    extra_kwargs: dict[str, Any] = {}
    if provider.strip().lower() in {"openai-compatible", "openai_compatible", "openai"}:
        ca_bundle = resolve_ca_bundle(source)
        if ca_bundle:
            extra_kwargs["verify"] = ca_bundle
        extra_kwargs["policy"] = policy
    return create_llm_backend(
        provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        temperature=temperature,
        cache=cache,
        pricing=TokenPricing(input_price, output_price),
        **extra_kwargs,
    )


# ADR 0002 使用 ``LLMBackend`` 作为适配器接口名，这里保留为基类别名。
LLMBackend = BaseLLMBackend
