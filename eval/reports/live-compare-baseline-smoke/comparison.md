# RepoGuard Live 评测对比报告（规则基线 vs 规则 + Agent 真实 LLM）

- 生成时间：`2026-12-29T02:54:53Z`
- 数据集：`eval\cases_v1.jsonl` · split：`val` · 样本数：`2`
- 模型：`openai-compatible` / `glm-4.7-flash` · 档位：`free_api` · 端点主机：`open.bigmodel.cn`
- API Key 已配置：`True`

## 1. 同口径对比（with_synthetic）

| 指标 | 规则基线（rules） | 规则 + Agent（live） | 变化 |
|---|---:|---:|---:|
| TP / FP / FN | 0 / 0 / 0 | 0 / 0 / 0 | +0 / +0 / +0 |
| Precision | N/A | N/A | N/A |
| Recall | N/A | N/A | N/A |
| F1 | N/A | N/A | N/A |
| Severe Recall | N/A | N/A | N/A |
| FP Ratio | N/A | N/A | N/A |
| Negative Trigger Rate | 0.0000 | 0.0000 | N/A |
| Failed Cases | 0 | 0 | N/A |
| Latency P50 (ms) | 0.59 | 168.80 | N/A |
| Latency P95 (ms) | 1.34 | 194.33 | +192.99 |
| LLM Calls | 0 | 0 | +0 |
| Token In / Out | 0 / 0 | 0 / 0 | N/A |
| Cost (CNY) | 0.000000 | 0.000000 | +0.000000 |
| Schema 首次 / 最终合法率 | N/A | N/A / N/A | N/A |
| 结构化任务数（首次/最终/失败） | N/A | 0 / 0 / 0 | N/A |
| 降级 Runs / 比例 | N/A | 0 / 0.0000 | N/A |
| Planner 降级 / 规则兜底 / Verifier 丢弃 | N/A | 0 / 0 / 0 | N/A |
| Harness 失败 Cases | N/A | 0 | N/A |

## 2. 结论与解读

- 同一 split 共 2 个 case；规则基线模式为 rules，Agent 模式为 agent + live。
- live Agent 本次无降级 case。

## 3. 已知局限与口径声明

- 本对比基于受控评测集（val split，24 条 Java/Spring 场景，含合成补丁与 hard-negative），样本量小，不能直接外推为真实仓库泛化效果。
- 规则基线不调用 LLM；实时 Agent 结果受模型版本、思考/推理参数、限流（429）、网络与温度影响，复现时需同时记录模型名与配置档位。
- 若 Agent 出现 degraded/降级，其指标包含规则兜底，不代表真实 LLM 复核收益；应结合 schema 失败率、降级率与错误分布解读。
- 命中数过少或全为满分时不可用于对外宣称“准确率 100%”，应以 live 结果与失败案例为准并保留原始报告。

## 4. 复现命令

```bash
repoguard eval-compare --dataset eval/cases_v1.jsonl --split val --output-dir eval/reports/live-compare
```

> 报告中的每个指标均可追溯到 `reports.rules` 与 `reports.agent_live` 原始子报告；不会把离线 stub 或降级兜底结果标记为真实模型提升。
