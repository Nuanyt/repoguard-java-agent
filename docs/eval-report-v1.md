# RepoGuard 评测报告 v1（数据集 v0，2026-12-20）

- 报告版本：`eval-report-v1`（汇总现有评测留档，不新增实验）
- 评测数据集：基准集 v0（`eval/cases.jsonl`，50 条，6:2:2 划分）
- dataset hash：`sha256:a35ebe9100a847a0788d6b293d9c46276fcd99ee729e7177ed88c34c30f4ad11`
- 唯一口径来源：[`docs/eval-rubric.md`](eval-rubric.md) v0.1（`eval-rubric-v0.1`）/ 标注版本 `benchmark-v0.1` / 规则版本 `v0.1`
- 原始报告：`eval/reports/` 下的 `rules-v0-{dev,val,test}.{json,md}`、`agent-offline-v0-{dev,val}.{json,md}`、`agent-offline-v0-ablation.md`、`retrieval-bm25-val.{json,md}`

> **阅读本报告前必须知道的三条边界**
>
> 1. v0 的 30 条正样本全部是按规则 v0.1 构造的受控合成 diff，没有真实 PR 正例标签；主口径 `real_only` 的正向指标（Precision / Recall / F1 / Severe Recall）为 **N/A**，正指标只能看 `with_synthetic`。
> 2. agent 模式留档由**确定性离线 stub** 驱动（`prediction_source=agent_offline_stub`），不是真实 LLM 指标；它只验证 Planner → Reviewer/工具 → Verifier → Reporter → 评测聚合链路与契约。
> 3. v0 数字不能作为真实 PR 泛化能力或简历效果声明；真实模型评估需在配置 live 后端后另行运行并留档。

## 1. 基准集与口径

| 项目 | 数值 |
|---|---:|
| 总 case | 50 |
| 正样本 / 负样本 | 30 / 20（19 条 hard-negative + 1 条 synthetic-negative） |
| 标注标签总数 | 37（覆盖全部 12 条规则） |
| dev / val / test | 30 / 10 / 10 |
| 正样本分布 | dev 18 / val 6 / test 6 |
| 标签分布 | dev 19 / val 8 / test 10 |
| 双标注 case | 10 / 50（20%，两遍独立 AI 标注，**尚无人工复核**） |

- `real_only` 主口径：排除 synthetic 正样本；v0 上只有负样本与 hard-negative，没有真实正例，因此正向指标为 N/A，负样本触发率可统计。
- `with_synthetic` 全量口径：包含受控合成正样本，用于验证规则/匹配/metrics/链路；由于样本按规则构造，存在明显的分布饱和。
- 匹配口径：finding 归一化/去重后与标签按 ±2 行扩展做一对一贪心匹配；指标定义与目标值以 `docs/eval-rubric.md` 为准。

## 2. 纯规则基线（rules-only，确定性）

来源：`eval/reports/rules-v0-dev.md`、`rules-v0-val.md`、`rules-v0-test.md`（无 LLM、无人工后处理）。

| split | 口径 | TP / FP / FN | Precision | Recall | F1 (micro) | Severe Recall | FP 占比 | 负样本 / hard-negative 触发率 | 失败 case | P50 / P95 (ms) | 成本 (CNY) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| dev (30) | with_synthetic | 19 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 / 0.0000 | 0 / 30 | 0.510 / 1.199 | 0.0000 |
| val (10) | with_synthetic | 8 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 / 0.0000 | 0 / 10 | 0.699 / 2.152 | 0.0000 |
| test (10) | with_synthetic | 10 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 / 0.0000 | 0 / 10 | 0.558 / 1.300 | 0.0000 |
| dev (11 负样本) | real_only | 0 / 0 / 0 | N/A | N/A | N/A | N/A | N/A | 0.0000 / 0.0000 | 0 / 11 | 0.510 / 1.199 | 0.0000 |
| val (4 负样本) | real_only | 0 / 0 / 0 | N/A | N/A | N/A | N/A | N/A | 0.0000 / 0.0000 | 0 / 4 | 0.699 / 2.152 | 0.0000 |
| test (4 负样本) | real_only | 0 / 0 / 0 | N/A | N/A | N/A | N/A | N/A | 0.0000 / 0.0000 | 0 / 4 | 0.558 / 1.300 | 0.0000 |

补充事实：

- 三个 split 的 `invalid_predictions=0`、`dedup_dropped=0`、`dropped_by_verifier=0`（rules 模式无 Verifier）；Schema 合法率为 N/A（无 LLM 结构化输出）。
- 墙钟耗时：dev 20.303 ms、val 9.94 ms（规则单条毫秒级）。
- test split 在 2026-12-18 冻结后一次性评估 10 条；开发调参期未使用 test。冻结清单见 `eval/freeze_v0.json`。
- 逐规则明细见原报告 §4；CC-001/CC-002/SE-001 在 dev 的 synthetic 标签数为 0（覆盖在 val/test 中出现）。

## 3. Agent 离线全链路与消融（agent-offline-stub）

来源：[`eval/reports/agent-offline-v0-ablation.md`](../eval/reports/agent-offline-v0-ablation.md) 与 `agent-offline-v0-{dev,val}.{json,md}`。

运行配置：

- 模式：`--mode agent --agent-backend offline`；`prediction_source=agent_offline_stub`
- 模型标注：`offline-stub / deterministic-offline-stub`，`temperature=0.0`，stub 不访问网络、不调用真实 LLM、不执行仓库代码，token/成本恒为 0
- Prompt hash（Planner+Reviewer 合成）：`sha256:64098db10d7ab6371b4cd0bd544f8e72f50c1e2aa7b48a3023def2266acda45b`
- 运行 split：dev 30 + val 10；**test 10 条在开发期未运行（0 次）**
- 报告上限：`max_findings=10`，Top 3 摘要

| 指标 | dev rules-only | dev agent-offline | val rules-only | val agent-offline |
|---|---:|---:|---:|---:|
| TP / FP / FN（with_synthetic） | 19 / 0 / 0 | 19 / 0 / 0 | 8 / 0 / 0 | 8 / 0 / 0 |
| Precision / Recall / F1 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 |
| Severe Recall | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| FP 占比 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| 负样本 / hard-negative 触发率 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| 失败 case / 降级 run | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Schema 首次 / 最终合法率 | N/A | 1.0000 / 1.0000（36 任务） | N/A | 1.0000 / 1.0000（12 任务） |
| 重试后合法 / 最终仍非法 | N/A | 0 / 0 | N/A | 0 / 0 |
| Verifier 丢弃 findings | N/A | 0 | N/A | 0 |
| 结构化任务数 | N/A | 36 | N/A | 12 |
| Planner 来源 | N/A | llm(stub) 18 / empty 12 | N/A | llm(stub) 6 / empty 4 |
| LLM calls / token / 成本 | 0 / 0 / 0 | 36 / 0 / 0 CNY | 0 / 0 / 0 | 12 / 0 / 0 CNY |
| P50 / P95 延迟 (ms) | 0.51 / 1.20 | 123.19 / 164.09 | 0.70 / 2.15 | 116.36 / 141.53 |
| 墙钟耗时 | 20.30 ms | 3.735 s | 9.94 ms | 1.198 s |

**消融结论（严格限定在 v0 离线联调范围）**：

- agent-offline 相对 rules-only **没有质量增益**：v0 正样本按规则构造，离线 stub 直接消费规则候选并复制上下文引文，Verifier 校验通过，因此质量指标与 rules-only 同为满分；增加的是链路开销（dev P95 +162.9 ms，val P95 +139.4 ms，均远低于 60 s 目标）。
- 这证明完整链路可跑通、报告 Schema/Verifier/Reporter/评测聚合契约正确；**不能证明真实 LLM 的审查能力、幻觉率、成本或稳定性**。
- 本轮未依据离线结果修改规则、检索或 Prompt；无证据时不盲目调参，也不针对 test 打补丁。

## 4. BM25 检索基线（val）

来源：[`eval/reports/retrieval-bm25-val.md`](../eval/reports/retrieval-bm25-val.md)。

- 数据集：val 10 case（6 正 / 4 负，8 个正标签）；语料由每条 diff head 重建，35 行/overlap 8 分块
- 查询：`rule_id + tags + rule category + label evidence`（label evidence 作为候选 evidence 代理）
- k = 5

| 变体 | Recall@1 | Recall@3 | Recall@5 | MRR |
|---|---:|---:|---:|---:|
| `bm25_global` | 0.8750 | 1.0000 | 1.0000 | 0.9375 |
| `bm25_metadata_path` | 0.8750 | 1.0000 | 1.0000 | 0.9375 |

- 向量检索状态：`enabled=False`、`implemented=False`，决策 `disabled_pending_val_evaluation`；在 BM25 基线证明有增益前不引入 embedding 后端。
- 边界：val v0 为合成受控 diff，语料仅含 diff head 重建文件；查询使用 label evidence 代理，并非完整真实仓库上下文。

## 5. 目标核对（诚实口径）

目标值来自 `docs/eval-rubric.md`，**目标值不是已取得成绩**；N/A 不参与达标判定。

| 指标 | 目标 | 当前实测 | 结论/边界 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8000 | `real_only` N/A；`with_synthetic` 1.0000 | 仅合成口径满分，不能宣称真实 PR 达标 |
| F1（micro，主指标） | ≥ 0.6500 | `real_only` N/A；`with_synthetic` 1.0000 | 同上 |
| 误报占比 FP/(TP+FP) | ≤ 0.2000 | `with_synthetic` 0.0000；负样本触发率 0 | `real_only` 无正标签，FP 占比为 N/A |
| P95 延迟 (ms) | ≤ 60000 | rules：1.199 / 2.152 / 1.300（dev/val/test）；agent-offline：164.09 / 141.53（dev/val） | 达标；agent 为本地离线 stub，不含真实网络延迟 |
| 单 case 平均成本 (CNY) | ≤ 0.5 | rules/agent-offline 均 0.0000 | 真实 LLM 成本待 live 运行测量 |
| Schema 最终合法率 | ≥ 0.9800 | agent-offline 1.0000（36/36 dev，12/12 val） | 仅验证契约，不代表真实模型 |

## 6. 错误分析（按类型）

| 类型 | dev + val 观测 | 单元/集成测试覆盖（非运行观测） |
|---|---|---|
| 漏报 FN | 0 / 27 个正标签 | 规则正/反例与 fixture 覆盖 12 条规则 |
| 误报 FP | 0（16 个负样本零触发） | hard-negative / 安全变体反例测试 |
| 编造引文 | 已发布运行 `dropped_by_verifier=0` | 伪造引文后端单测验证 Verifier 丢弃并在评测披露 `evidence_quote_mismatch` |
| 超时 / 预算 / 降级 | 0 failed、0 degraded、0 timeout_or_budget、0 fallback | 超时后端单测验证 Planner 降级、Reviewer 重试失败后回退规则 finding 且报告降级原因可见 |
| 报告截断 | 0（每条 case ≤2 findings，未触及 `max_findings=10`） | 单测覆盖超限时 `degraded=true`、`report_truncated` 与 Markdown 提示 |
| Schema 坏输出 | 0（stub 输出合法） | Planner/Reviewer 坏 JSON 单测：降级/重试/回退，最终报告仍符合 Schema |

## 7. 已知局限与下一步

1. **无真实 PR 正例**：v0 正样本全为合成补丁，`real_only` 正向指标 N/A；对外声明效果前需补充真实的 `real-pr` / `bugfix-revert` 样本并人工抽检标签。
2. **无真实 LLM 指标**：agent-offline 为确定性 stub；配置 `REPOGUARD_LLM_*` 后先跑 dev/val 并留档 `agent_live` 报告，按漏报/误报/编造/超时/成本迭代。
3. **test 冻结协议**：rules 模式 test 已冻结后一次性运行；agent 模式 test 开发期 0 次，候选版本冻结后再一次性运行（协议预算上限 2 次），不依据 test 错题针对性修改。
4. **双标与盲评**：双标注为两遍独立 AI，尚未人工复核；人工采纳率需 ≥30 条盲评后才有数据。
5. **检索边界**：BM25 仅使用 diff head 重建语料与 label evidence 代理查询，未接真实仓库全量上下文；向量检索未启用。
6. **未在本机验证**：Docker daemon 不可用，容器构建/运行仅有静态测试；真实 LLM live 运行需另行配置并留档。

## 8. 复现命令

以下在仓库根目录执行（Git Bash 可加 `PYTHONUTF8=1`；Windows 使用 `.venv/Scripts/python.exe`，Linux/macOS 使用 `.venv/bin/python`）。

```bash
# 纯规则基线（示例：val；dev/test 同理，test 仅在候选冻结后运行）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode rules \
  --output eval/reports/rules-v0-val.json \
  --markdown-output eval/reports/rules-v0-val.md

# BM25 检索 val 对照
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard.retrieval.benchmark \
  --dataset eval/cases.jsonl --split val --k 5 \
  --code-version "<commit-or-dirty>" \
  --output eval/reports/retrieval-bm25-val.json \
  --markdown-output eval/reports/retrieval-bm25-val.md

# Agent 离线全链路（仅 dev/val；不触碰 test）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split dev --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v0-dev.json \
  --markdown-output eval/reports/agent-offline-v0-dev.md

PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v0-val.json \
  --markdown-output eval/reports/agent-offline-v0-val.md

# 真实 LLM（需配置 REPOGUARD_LLM_* / LLM_* 环境变量；缺少配置时退出码 2）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode agent --agent-backend live \
  --output <live-report.json> --markdown-output <live-report.md>
```
