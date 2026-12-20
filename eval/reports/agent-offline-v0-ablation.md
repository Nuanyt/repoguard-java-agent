# Agent 端到端离线联调与消融记录（agent-offline-v0，2026-12-20）

本记录对应 T3-5/T3-6：Reporter 报告链路与 agent 模式端到端评测。**本次运行由确定性离线 stub 驱动，不是真实 LLM 指标**，只用于验证：

- 规则候选 → Planner → Reviewer（工具/校验）→ Evidence Verifier → Reporter 的完整链路；
- 最终报告 `report.json` / `report.md` 严格 Schema、去重/排序/Top 3、降级与截断可见；
- agent 模式评测聚合：任务级 Schema 合法率（首次/最终）、降级原因、Verifier 丢弃原因、token/成本与延迟。

## 1. 运行配置

| 配置项 | 值 |
|---|---|
| 数据集 | `eval/cases.jsonl`（基准集 v0，50 条：dev 30 / val 10 / test 10） |
| dataset_hash | `sha256:a35ebe9100a847a0788d6b293d9c46276fcd99ee729e7177ed88c34c30f4ad11` |
| 本次运行 split | `dev`（30 条）+ `val`（10 条）；**未运行 test 10 条** |
| 代码版本 | `0d4f46020e5dabdd3df64982414d1cc2c55c836c+dirty`（T3-6 代码提交后生成，工作区含未提交留档文件） |
| 模式 / 后端 | `--mode agent --agent-backend offline` |
| prediction_source | `agent_offline_stub`（确定性离线 stub，不访问网络、不调用真实 LLM、不执行仓库代码） |
| 模型标注 | `offline-stub / deterministic-offline-stub`（temperature=0.0） |
| Prompt hash（Planner+Reviewer 合成） | `sha256:64098db10d7ab6371b4cd0bd544f8e72f50c1e2aa7b48a3023def2266acda45b` |
| 报告上限 | `max_findings=10`（Reporter 默认），Top 3 摘要 |
| 价格 / token | stub 恒为 0 token / 0 CNY；价格表不适用 |

留档报告：

- `eval/reports/agent-offline-v0-dev.json` / `.md`（run_id `20261220T110954Z-dev-agent-f83c09f8`）
- `eval/reports/agent-offline-v0-val.json` / `.md`（run_id `20261220T110951Z-val-agent-a86fa3ea`）

人工采纳率仍为 N/A（尚未进行 ≥30 条盲评）；`real_only` 主口径在 v0 上没有真实正例标签，Precision/Recall/F1/Severe Recall 均为 N/A，正指标看 `with_synthetic`。

## 2. 规则-only 与 agent-offline 消融

对照基线：`eval/reports/rules-v0-dev.{json,md}`、`eval/reports/rules-v0-val.{json,md}`（T1-5 纯规则）。

### dev（30 cases：18 正 / 12 负；19 个正标签）

| 指标 | rules-only | agent-offline-stub |
|---|---:|---:|
| TP / FP / FN（with_synthetic） | 19 / 0 / 0 | 19 / 0 / 0 |
| Precision / Recall / F1 | 1.0000 / 1.0000 / 1.0000 | 1.0000 / 1.0000 / 1.0000 |
| Severe Recall | 1.0000 | 1.0000 |
| FP ratio | 0.0000 | 0.0000 |
| 负样本 / hard-negative 触发率 | 0.0000 / 0.0000 | 0.0000 / 0.0000 |
| 失败 case / 降级 run | 0 / 0 | 0 / 0 |
| Schema 首次 / 最终合法率 | N/A | 1.0000 / 1.0000（36 个结构化任务） |
| 重试后合法 / 最终仍非法 | N/A | 0 / 0 |
| Verifier 丢弃 findings | N/A | 0 |
| Planner 来源 | N/A | `llm`(stub) 18 / `empty` 12 |
| LLM calls | 0 | 36 |
| token_in / token_out / 成本 | 0 / 0 / 0 CNY | 0 / 0 / 0 CNY（stub） |
| P50 / P95 延迟 | 0.51 / 1.20 ms | 123.19 / 164.09 ms |
| 墙钟耗时 | 20.30 ms | 3.735 s |

### val（10 cases：6 正 / 4 负；8 个正标签）

| 指标 | rules-only | agent-offline-stub |
|---|---:|---:|
| TP / FP / FN（with_synthetic） | 8 / 0 / 0 | 8 / 0 / 0 |
| Precision / Recall / F1 | 1.0000 / 1.0000 / 1.0000 | 1.0000 / 1.0000 / 1.0000 |
| Severe Recall | 1.0000 | 1.0000 |
| FP ratio | 0.0000 | 0.0000 |
| 负样本 / hard-negative 触发率 | 0.0000 / 0.0000 | 0.0000 / 0.0000 |
| 失败 case / 降级 run | 0 / 0 | 0 / 0 |
| Schema 首次 / 最终合法率 | N/A | 1.0000 / 1.0000（12 个结构化任务） |
| 重试后合法 / 最终仍非法 | N/A | 0 / 0 |
| Verifier 丢弃 findings | N/A | 0 |
| Planner 来源 | N/A | `llm`(stub) 6 / `empty` 4 |
| LLM calls | 0 | 12 |
| token_in / token_out / 成本 | 0 / 0 / 0 CNY | 0 / 0 / 0 CNY（stub） |
| P50 / P95 延迟 | 0.70 / 2.15 ms | 116.36 / 141.53 ms |
| 墙钟耗时 | 9.94 ms | 1.198 s |

**消融结论（严格限定在 v0 离线联调范围）**：

- agent-offline 在 v0 上相对 rules-only 没有质量增益：v0 的正样本完全按规则 v0.1 模式构造，且离线 stub 直接消费规则候选并复制上下文引文，Verifier 再校验通过，因此评测指标与 rules-only 同为满分；增加的只是 Planner/Reviewer/Reporter 链路开销（dev P95 +162.9 ms，val P95 +139.4 ms，均远低于 60 s 目标）。
- 该结果证明「链路可跑通、Schema/Verifier/Reporter/评测聚合契约正确」，**不能证明真实 LLM 的审查能力、幻觉率、成本或稳定性**。
- 未依据本轮结果修改任何规则、检索或 Prompt：本轮没有真实模型侧的漏报/误报/编造/超时证据，离线 stub 无法暴露真实模型 Prompt 的边界问题；按 rubric 不在没有证据时盲目调参或针对 test 打补丁。

## 3. 错误分析（按类型）

| 类型 | dev + val 观测 | 说明与已做的验证 |
|---|---|---|
| 漏报 FN | 0 / 27 个正标签 | 27 个标签全部命中；`real_only` 无真实正例，正指标仅来自 synthetic 口径 |
| 误报 FP | 0（16 个负样本零触发） | 负样本触发率 0，hard-negative 触发率 0，invalid_predictions=0，dedup_dropped=0 |
| 编造（无证据引用/伪造引文） | 已发布运行 dropped_by_verifier=0 | 离线 stub 的引文直接取自上下文窗口；单测用伪造引文后端验证 Verifier 会丢弃并在 eval 披露 `evidence_quote_mismatch` 与典型 case |
| 超时 / 预算 / 降级 | 0 failed，0 degraded，0 timeout_or_budget，0 fallback | 离线 stub 无网络；单测用超时后端验证 Planner 降级 + 批次重试失败回退规则 finding，报告降级原因与 Schema 0/2 统计均可见 |
| 报告截断 | 0（每个 case ≤2 findings，未触及 max_findings=10） | 单测覆盖超过 `max_findings` 时 `degraded=true`、`report_truncated` 原因与 Markdown 降级提示 |

## 4. 关键门槛现状（诚实口径）

| Gate G3 项 | 当前状态 |
|---|---|
| 50-case e2e 可运行 | dev+val 40/40 通过；test 10 条为冻结留出集，按规则未在开发期运行，需在发布候选/真实 LLM 评估时一次性运行 |
| Schema 最终合法率 ≥98%（首次单报） | 离线 stub 首次/最终均 100%（dev 36 任务、val 12 任务）；**仅验证契约，不代表真实模型** |
| severe recall ≥80% / F1 ≥65% / FP ratio ≤20% | `real_only` 在 v0 上为 N/A（无真实正例）；`with_synthetic` 均为满分，但为受控合成分布 |
| P95 ≤60s | dev 164.09 ms / val 141.53 ms（离线本地，不含真实网络延迟） |
| cost/PR ≤¥0.5 | 离线 stub 0 CNY；真实模型成本待 live 运行测量 |
| test 最多 2 次 | 开发期 0 次；待真实 LLM 配置与候选冻结后执行 |

## 5. 下一步（进入真实模型迭代所需）

1. 配置真实 LLM 后端后，先跑 dev/val（20 条起步，再到 40 条）并留档 `agent_live` 报告；按漏报/误报/编造/超时/成本逐类分析后再改规则、检索或 Prompt。
2. 真实模型运行需重点核对：Schema 首次/最终合法率与失败原因分布、Verifier 丢弃原因、降级/超时、token 成本与 P95 延迟。
3. v0 正样本全是合成补丁；对外声明效果前需补充真实 PR 正例（`real-pr` / `bugfix-revert`）并人工抽检标签。
4. 仅在候选版本冻结后运行一次 test（预算上限 2 次），不依据 test 错题做针对性修改。

## 6. 复现

```bash
# 离线 stub 全链路（可复现 dev/val；不触碰 test）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v0-val.json \
  --markdown-output eval/reports/agent-offline-v0-val.md

PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split dev --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v0-dev.json \
  --markdown-output eval/reports/agent-offline-v0-dev.md

# 真实 LLM（需配置 REPOGUARD_LLM_* / LLM_* 环境变量；缺少配置时退出码 2）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode agent --agent-backend live \
  --output <live-report.json> --markdown-output <live-report.md>
```
