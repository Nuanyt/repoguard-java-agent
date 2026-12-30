# 付费 / 免费 / 本地大模型适配说明

- 实现模块：`src/repoguard/agents/model_policy.py`、`src/repoguard/agents/llm.py`、`src/repoguard/ui/settings.py`
- 目标：同一套扫描/复核/评测核心逻辑下，API 付费模型、免费 API 模型与本地模型均可正常调用、切换并保持核心功能一致；适配决策对用户可见。

## 1. 档位识别与策略矩阵

| 档位 | 识别示例 | 适配策略 | 关键参数 |
|---|---|---|---|
| `paid_api`（付费 API） | `deepseek-chat`、`qwen-plus`、`moonshot-v1-8k`、`gpt-4o-mini`、`glm-4.7` | 标准 OpenAI-compatible JSON 模式，有限重试；`o1/o3/o4` 使用 `max_completion_tokens` 且省略 `temperature`；`deepseek-reasoner` 不强制 `json_object`，依靠严格解析与截断扩容 | `max_tokens` / `max_completion_tokens`、`response_format=json_object`、重试 1 次（reasoner 2 次） |
| `free_api`（免费 API） | `glm-4.7-flash`、`glm-4.5-flash`、`*-free` | 智谱 GLM-4.5+/4.7 思考模型默认发送 `thinking: {"type":"disabled"}`；免费档启用 429 指数退避（支持 Retry-After）、并发限制 1；输出截断/正文为空时自动扩大 `max_tokens` 重试一次 | `thinking=disabled`、重试 3 次、基础退避 1s、并发 1、token 上限 4096 |
| `local`（本地模型） | `ollama` / `127.0.0.1` / `localhost` 端点 | 本地 OpenAI-compatible 端点，不发送云端专属字段（thinking 等） | 标准 JSON 模式、重试 1 次 |
| `offline_stub` | 未配置真实模型 | 零网络请求，保持原有离线规则/stub 链路 | 不调用 LLM |

> 提示：`glm-4-flash` 等非思考 GLM 模型不会被发送 `thinking` 字段，避免旧模型因未知字段报错。

## 2. 适配决策如何体现

- **设置页**：快捷模板标注 `付费 / 免费 / 本地`；当前生效模型卡片展示 Provider、档位、适配器名称、是否关闭思考、重试次数等；鼠标悬停可看完整决策原因。
- **状态接口**：`GET /ui/api/status`、`GET /health`、`GET /ui/api/settings` 的模型信息包含 `adapter` 摘要（`tier/adapter/thinking_disabled/json_mode/token_param/max_retries/concurrency_limit/expand_on_truncate/decision_reason`），不包含密钥。
- **顶栏 chip**：显示 `模型：<模型名> · <连接状态> · 免费/付费/本地`。
- **扫描与评测记录**：Agent 复核扫描的 `stats.model.adapter` 会记录真实使用的适配策略，评测报告的 Schema/降级/Token 指标可对照解读。
- **连接测试**：`POST /ui/api/config/llm/test` 与后端共用同一策略，免费思考模型测试请求同样关闭 thinking 并使用足够 max_tokens。

## 3. 可选环境变量覆盖

| 变量 | 默认 | 说明 |
|---|---|---|
| `REPOGUARD_LLM_THINKING` | `auto` | `auto / disabled / enabled`；仅智谱 GLM 模型发送 `thinking` 字段；`auto` 对 GLM-4.5+/4.7 关闭思考 |
| `REPOGUARD_LLM_MAX_RETRIES` | 免费 3 / 付费 1 | 0–5 次重试 |
| `REPOGUARD_LLM_RETRY_BACKOFF_S` | 免费 1.0 / 付费 0.5 | 指数退避基数（秒），0–10 |
| `REPOGUARD_LLM_MAX_BACKOFF_S` | 20.0 | 单次退避上限（含 Retry-After 截断），0–120 |
| `REPOGUARD_LLM_CONCURRENCY` | 免费 1 / 付费不限 | 同端点同模型并发上限 0–4，0 表示不限 |
| `REPOGUARD_LLM_MAX_TOKENS_CAP` | 4096 | 截断自动扩容上限 512–16384 |

## 4. 验证结果（2026-12-29）

- 自动化测试：`tests/unit/test_model_policy.py`（12 项）覆盖档位识别、智谱免费模型关闭思考、付费模型标准请求、o-series 参数、环境变量覆盖与夹取、截断扩容与 token 累加、429 Retry-After 退避、环境切换、连接测试适配以及 `.env`/进程环境覆盖透传。
- 真实结构化调用（同一 BigModel Key）：
  - 免费 `glm-4.7-flash`：返回 `{"ok": true, "msg": "pong"}`，耗时约 0.84s，适配器 `zhipu_glm_json_no_thinking`；
  - 免费 `glm-4-flash`：返回成功，耗时约 1.42s，适配器 `zhipu_glm_json`（不发送 thinking 字段）；
  - 付费 `glm-4.7`：返回成功，耗时约 1.44s，适配器 `zhipu_glm_json_no_thinking`。
- 真实 Live 评测（val 24 条，`glm-4.7-flash`）：Schema 最终合法率 21.4% → 92.9%，降级率 58.3% → 20.8%，输出 token 37778 → 8298，P95 41.7s → 16.7s；详见 [`live-eval-v1.md`](live-eval-v1.md)。
- 说明：免费通道在高峰期仍可能返回 `429 该模型当前访问量过大`（错误码 1305），已通过重试/退避缓解但仍属外部容量限制；可切换付费模板或本地 Ollama 保证稳定。
