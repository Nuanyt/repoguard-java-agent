# Live 评测报告（v1）：规则基线 vs 规则 + Agent 真实 LLM

- 统计日期：2026-12-29
- 评测集：`eval/cases_v1.jsonl` 的 `val` split（24 条 Java/Spring 场景，含合成正样本与 hard-negative；`test` 保持冻结未使用）
- 规则基线：`rules`（12 条确定性规则，不调用 LLM）
- Live Agent：`agent_live`（规则候选 → Planner → Reviewer/Verifier → Reporter，真实模型调用）
- 当前模型：`openai-compatible / glm-4.7-flash`（免费 API，端点 `open.bigmodel.cn`，温度 0，免费单价 0）
- 复现命令：

```bash
.venv/Scripts/python.exe -m repoguard eval-compare \
  --dataset eval/cases_v1.jsonl --split val --max-findings 10 \
  --max-cost-cny 1 --output-dir eval/reports/live-compare-baseline
```

## 1. 同口径对比结果（with_synthetic）

| 指标 | 规则基线（rules） | 规则 + Agent（live） |
|---|---:|---:|
| TP / FP / FN | 17 / 0 / 0 | 17 / 0 / 0 |
| Precision / Recall / F1 | 1.0000 / 1.0000 / 1.0000 | 1.0000 / 1.0000 / 1.0000 |
| Severe Recall | 1.0000 | 1.0000 |
| FP Ratio | 0.0000 | 0.0000 |
| Negative Trigger Rate | 0.0000 | 0.0000 |
| Failed Cases | 0 | 0 |
| Latency P50 / P95 (ms) | 0.50 / 1.18 | 14723.04 / 41723.96 |
| LLM Calls | 0 | 52 |
| Token In / Out | 0 / 0 | 41335 / 37778 |
| Cost (CNY) | 0.000000 | 0.000000 |
| Schema 首次 / 最终合法率 | N/A | 0.2143 / 0.2143 |
| 结构化任务（总计 / 最终合法 / 失败） | N/A | 28 / 6 / 22 |
| 降级 Runs / 比例 | N/A | 14 / 0.5833 |
| Planner 降级 / 规则兜底 / Verifier 丢弃 | N/A | 8 / 14 / 0 |
| Harness 失败 Cases | N/A | 0 |

Schema 失败原因：`schema_or_parse` × 10、`transport_error` × 12；降级类别：`batch_failed` × 14、`llm_error` × 7、`invalid_planner_output` × 1。

原始报告：`eval/reports/live-compare-baseline/comparison.{json,md}`、`rules-report.json`、`agent-live-report.json`。

## 2. 结论（如实披露）

1. **规则基线在受控 val 集上仍为 TP=17/FP=0/FN=0（F1=1.0）**，但这是按规则文档构造的合成补丁，不能外推为真实仓库泛化效果。
2. **适配前基线（GLM-4.7-Flash 免费模型）Agent 真实调用链路已打通但尚不可用**：52 次 LLM 调用、约 4.1 万输入 / 3.8 万输出 token，但 24 个 case 中有 14 个降级（58.3%），Schema 最终合法率仅 21.4%（28 个结构化任务中 22 个失败），指标主要来自规则兜底，**不能算作真实 LLM 复核收益**。
3. 失败根因与模型适配直接相关：
   - GLM-4.7-Flash 默认开启思考（reasoning），`max_tokens`（Planner 1200 / Reviewer 1500）被 reasoning token 耗尽，`finish_reason=length` 且 `content` 为空 → `schema_or_parse` 失败 10 次；
   - 免费通道并发/访问量受限触发 HTTP 429 → `transport_error` 12 次，现有仅 1 次立即重试不足。
4. 该基线证明了两点：一是 live 评测流程可复现且能真实暴露模型问题；二是必须进行模型适配（免费推理模型关闭思考/提高输出预算、429 退避与并发限制、付费模型原生适配）后再重跑对比。

## 2.1 模型适配后复测（同一 24 条 val 集、同一模型 `glm-4.7-flash`）

适配策略（详见 [`model-adaptation.md`](model-adaptation.md)）：免费推理模型默认关闭 `thinking`、JSON 模式、429 指数退避（含 Retry-After）、并发限制 1、输出截断时自动扩容 max_tokens 重试。
报告：`eval/reports/live-compare/comparison.{json,md}`。

| 指标 | 规则基线 | 适配前 live（基线） | 适配后 live |
|---|---:|---:|---:|
| TP / FP / FN | 17 / 0 / 0 | 17 / 0 / 0 | 16 / 0 / 1 |
| Precision / Recall / F1 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 0.9412 / 0.9697 |
| Severe Recall | 1.0 | 1.0 | 0.9167 |
| Schema 最终合法率 | N/A | 0.2143 | **0.9286** |
| 结构化任务（最终合法 / 失败） | N/A | 6 / 22 | **26 / 2** |
| 降级 Runs / 比例 | N/A | 14 / 0.5833 | **5 / 0.2083** |
| LLM 调用 / Token In / Out | 0 / 0 / 0 | 52 / 41335 / 37778 | 48 / 39095 / 8298 |
| 延迟 P50 / P95 (ms) | 0.70 / 1.48 | 14723 / 41724 | 4552 / 16702 |
| 成本 (CNY，免费单价 0) | 0.0 | 0.0 | 0.0 |

**适配后解读**：

- 关闭 thinking 后输出 token 从 37778 降到 8298（约 -78%），Schema 最终合法率从 21.4% 提升到 92.9%，降级率从 58.3% 降到 20.8%，P95 从 41.7s 降到 16.7s。
- 适配后相对规则基线 Recall/F1 略降（1 个漏报、4 个 finding 被 Verifier 丢弃），说明 Agent 复核引入了真实判断（并非所有规则候选都被保留），且 5 个降级中仍有 2 个 `transport_error`（免费通道 429 拥堵）和 3 个 `batch_failed`；因此不能宣称“准确率提升”，但证明链路真实工作且代价可控。
- 免费模型高峰期限流仍是外部不可控因素；选择付费模型（如 `deepseek-chat`、`glm-4.7`）或本地 Ollama 可规避。
- 后续接入索引/检索上下文后的同口径复测见 [`retrieval-ablation.md`](retrieval-ablation.md)：召回/F1 不变，输入 token 约 +34%（62091 vs 46246），LLM 调用 41 vs 44；`eval/reports/live-compare/` 为开启检索后的最新报告，`eval/reports/live-compare-no-retrieval/` 为无检索对照。

## 3. 口径与局限

- 样本量 24，来自受控基准集（正样本为合成 diff），不是真实 GitHub PR 抽样；仅能作为回归对比基线。
- Live 结果受模型版本、思考/推理参数、限流、网络与时间影响；需同时记录模型名、档位与 Prompt hash。
- 出现降级时报告指标包含规则兜底，不能把整体指标全部归因为 LLM 复核收益。
- 免费模型单价按 0 计，成本 0 不代表生产 API 免费；付费模型需在设置页配置真实单价后再评估成本。
