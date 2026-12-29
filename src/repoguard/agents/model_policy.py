"""模型适配策略：按付费 API / 免费 API / 本地模型生成可见、可复现的调用决策。

设计目标：
- 付费 API（OpenAI、DeepSeek、通义、Kimi 等）：标准 OpenAI-compatible JSON 模式，
  对 o-series 使用 ``max_completion_tokens`` 并省略不支持的 temperature。
- 免费 API（校验免费档，如智谱 GLM-4.7-Flash 思考模型）：默认关闭 thinking 参数，
  避免 reasoning_content 耗尽 max_tokens 导致正文为空；启用 429 退避重试、
  降低并发、并在输出截断时自动扩大 max_tokens 重试一次。
- 本地模型（Ollama）：走本地 OpenAI-compatible 端点，不发送云端专属参数。
- 离线 stub：保持零网络调用。

该模块不读取任何密钥，只依赖模型名、Provider、Base URL 与非敏感环境变量。
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit


def classify_model_tier(
    name: str | None,
    base_url: str | None = None,
    provider: str | None = None,
) -> str:
    """粗粒度模型档位：free_api / paid_api / local / offline_stub / unknown。"""
    model = (name or "").strip().lower()
    base = (base_url or "").strip().lower()
    prov = (provider or "").strip().lower()
    host = ""
    try:
        host = (urlsplit(base).hostname or "").lower() if base else ""
    except ValueError:
        host = ""
    if prov in ("offline-stub", "offline") or model.startswith("deterministic-offline"):
        return "offline_stub"
    if not model and not base:
        return "offline_stub"
    if not model:
        return "unknown"
    if prov in ("ollama",) or host in ("127.0.0.1", "localhost", "::1") or "ollama" in base:
        return "local"
    if any(token in model for token in ("flash", ":free", "-free", "free-")):
        return "free_api"
    return "paid_api"


@dataclass(frozen=True)
class ModelAdaptationPolicy:
    tier: str
    adapter: str
    thinking_disabled: bool
    send_thinking_param: bool
    json_mode: bool
    token_param: str
    send_temperature: bool
    max_retries: int
    retry_backoff_s: float
    max_backoff_s: float
    concurrency_limit: int | None
    expand_on_truncate: bool
    max_tokens_cap: int
    decision_reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _env_int(env: Mapping[str, str], key: str, default: int, *, lo: int, hi: int) -> int:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    return max(lo, min(hi, value))


def _env_float(env: Mapping[str, str], key: str, default: float, *, lo: float, hi: float) -> float:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except ValueError:
        return default
    if value != value or value in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, value))


def _host_of(base_url: str | None) -> str:
    try:
        return (urlsplit((base_url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def decide_model_policy(
    model: str | None,
    *,
    provider: str | None = "openai-compatible",
    base_url: str | None = "",
    environ: Mapping[str, str] | None = None,
) -> ModelAdaptationPolicy:
    """根据模型档位生成适配策略；环境变量可覆盖重试/思考/并发/token 上限。"""
    env = os.environ if environ is None else environ
    model_name = (model or "").strip()
    low = model_name.lower()
    prov = (provider or "openai-compatible").strip().lower()
    host = _host_of(base_url)
    tier = classify_model_tier(model_name, base_url, prov)
    thinking_mode = str(env.get("REPOGUARD_LLM_THINKING") or "auto").strip().lower()
    if thinking_mode not in ("auto", "disabled", "enabled"):
        thinking_mode = "auto"
    max_tokens_cap = _env_int(env, "REPOGUARD_LLM_MAX_TOKENS_CAP", 4096, lo=512, hi=16384)

    if tier in ("offline_stub", "unknown"):
        return ModelAdaptationPolicy(
            tier=tier,
            adapter="offline_stub",
            thinking_disabled=False,
            send_thinking_param=False,
            json_mode=False,
            token_param="max_tokens",
            send_temperature=False,
            max_retries=0,
            retry_backoff_s=0.0,
            max_backoff_s=0.0,
            concurrency_limit=None,
            expand_on_truncate=False,
            max_tokens_cap=max_tokens_cap,
            decision_reason="离线 stub 或未知模型：不发起网络请求，使用确定性输出。",
        )

    is_zhipu = host.endswith("bigmodel.cn") or host.endswith("z.ai") or low.startswith("glm-")
    is_glm_thinking_model = is_zhipu and any(
        token in low for token in ("glm-4.5", "glm-4.7", "glm-5", "glm-6")
    )
    is_deepseek_reasoner = low.startswith("deepseek-reasoner")
    is_openai_o_series = low.startswith(("o1", "o3", "o4"))

    default_retries = 3 if tier == "free_api" else (2 if is_deepseek_reasoner else 1)
    default_backoff = 1.0 if tier == "free_api" else 0.5
    retries = _env_int(env, "REPOGUARD_LLM_MAX_RETRIES", default_retries, lo=0, hi=5)
    backoff = _env_float(env, "REPOGUARD_LLM_RETRY_BACKOFF_S", default_backoff, lo=0.0, hi=10.0)
    max_backoff = _env_float(env, "REPOGUARD_LLM_MAX_BACKOFF_S", 20.0, lo=0.0, hi=120.0)
    default_concurrency = 1 if tier == "free_api" else 0
    concurrency_raw = _env_int(env, "REPOGUARD_LLM_CONCURRENCY", default_concurrency, lo=0, hi=4)
    concurrency_limit = concurrency_raw if concurrency_raw > 0 else None

    # 默认策略
    device_reason: list[str] = []
    if tier == "free_api":
        device_reason.append("免费档模型：启用 429 退避重试与低并发限制")
    else:
        device_reason.append("付费 API 模型：使用标准 OpenAI-compatible 调用与有限重试")
    if tier == "local":
        device_reason.append("本地模型（Ollama/回环端点）：不发送云端专属参数")

    thinking_policy = thinking_mode
    if thinking_policy == "auto":
        thinking_policy = "disabled" if is_glm_thinking_model else "off"

    thinking_disabled = False
    send_thinking_param = False
    if is_zhipu and thinking_policy == "disabled":
        thinking_disabled = True
        send_thinking_param = True
        device_reason.append("检测到智谱 GLM 思考模型：默认关闭 thinking，避免 reasoning 占满 max_tokens 导致正文为空或 JSON 截断")
    elif is_zhipu and thinking_policy == "enabled":
        send_thinking_param = True
        device_reason.append("检测到智谱 GLM 模型：按配置启用 thinking（可能显著增加输出 token 与耗时）")

    send_json_object = True
    json_reason = "启用 response_format=json_object 以稳定结构化输出"
    if is_deepseek_reasoner:
        send_json_object = False
        json_reason = "DeepSeek reasoner 不强制 json_object，改用严格 JSON 解析与截断扩容重试"
    elif is_openai_o_series:
        send_json_object = True
        json_reason = "OpenAI o-series：使用 JSON 输出约束并省略不支持的 temperature"

    token_param = "max_completion_tokens" if is_openai_o_series else "max_tokens"
    send_temperature = not is_openai_o_series
    if tier == "local":
        adapter = "ollama_local_json"
    elif is_zhipu:
        adapter = "zhipu_glm_json_no_thinking" if thinking_disabled else "zhipu_glm_json"
    elif is_deepseek_reasoner:
        adapter = "deepseek_reasoner_json_repair"
    elif is_openai_o_series:
        adapter = "openai_o_series_json"
    elif low.startswith("deepseek"):
        adapter = "deepseek_openai_json"
    else:
        adapter = "openai_compatible_json"

    reason = "；".join([*device_reason, json_reason]) + "。"
    return ModelAdaptationPolicy(
        tier=tier,
        adapter=adapter,
        thinking_disabled=thinking_disabled,
        send_thinking_param=send_thinking_param,
        json_mode=send_json_object,
        token_param=token_param,
        send_temperature=send_temperature,
        max_retries=retries,
        retry_backoff_s=backoff,
        max_backoff_s=max_backoff,
        concurrency_limit=concurrency_limit,
        expand_on_truncate=True,
        max_tokens_cap=max_tokens_cap,
        decision_reason=reason,
    )


def policy_summary(policy: ModelAdaptationPolicy) -> dict[str, Any]:
    """供状态接口/UI 展示的安全摘要（不含任何密钥）。"""
    return {
        "tier": policy.tier,
        "adapter": policy.adapter,
        "thinking_disabled": policy.thinking_disabled,
        "json_mode": policy.json_mode,
        "token_param": policy.token_param,
        "max_retries": policy.max_retries,
        "retry_backoff_s": policy.retry_backoff_s,
        "concurrency_limit": policy.concurrency_limit,
        "expand_on_truncate": policy.expand_on_truncate,
        "max_tokens_cap": policy.max_tokens_cap,
        "decision_reason": policy.decision_reason,
    }
