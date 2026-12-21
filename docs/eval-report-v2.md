# RepoGuard 评测报告 v2（T5-6：120 条基准集 v1）

> 口径唯一来源：[`docs/eval-rubric.md`](eval-rubric.md) v0.1；规则口径：[`docs/rules.md`](rules.md) v0.1。
> 报告日期：2026-12-21；代码版本：`10d28510cf9e3a14dd381dcbd0c1afa0ac9a30f3+dirty`（T5-5 提交 + T5-6 数据集/报告改动工作区）。
> 原始报告：`eval/reports/rules-v1-{dev,val,test}.{json,md}`、`eval/reports/agent-offline-v1-{dev,val,test}.{json,md}`。
> v0 历史报告保留在 [`docs/eval-report-v1.md`](eval-report-v1.md)，未被覆盖。

## 1. 结论摘要（先读边界）

1. **数据扩容完成**：基准集 v1.0 共 **120 条**（70 正 / 50 负，82 个标签），按 6:2:2 切分为 **dev 72 / val 24 / test 24**；共 **5 个仓库**、**60 个合成 PR 切片组**；12 条规则在 dev/val/test 三个 split 均有标签覆盖；test 24 条来自 2 个留出仓库并在评估前冻结（`eval/freeze_v1.json`）。
2. **纯规则基线与离线 Agent 链路在受控集上均为满分**：dev / val / test 的 `with_synthetic` 口径下，rules 与 `agent-offline-stub` 均为 Precision/Recall/F1 = 1.0000、Severe Recall = 1.0000、误报占比 = 0.0000、负样本触发率 = 0.0000；0 个失败 case、0 个降级、0 个 Verifier 丢弃、0 个超时。
3. **不能用上述 100% 声称真实 PR 效果或 V1 目标线真实达成**：
   - v1 的 70 条正样本仍全部是**按规则构造的受控合成 diff**（`source=synthetic`），**没有真实 `bugfix-revert` / `real-pr` 正例**，因此主口径 `real_only` 在三个 split 上依然只有负标签，Precision / Recall / F1 / Severe Recall / FP ratio 均为 **N/A**；
   - Agent 评估使用**确定性离线 stub**（`prediction_source=agent_offline_stub`，不调用真实 LLM/网络，token 与成本恒为 0），**不是真实模型指标**；
   - 本环境未配置真实 LLM API Key，**V1 目标线中依赖真实模型的 Severe Recall / F1 / FP ratio / 真实成本与延迟仍未验证**。P95 与 Schema 的“达标”仅代表离线 stub 链路可工作。
4. **失败案例**：三个 split 的 `with_synthetic` 评估均无 FN / FP / 失败 case；`failure_analysis` 各字段为空（`fn_by_rule={}`、`fp_by_reason={}`、`typical_fn_cases=[]`、`typical_fp_cases=[]`、`failed_cases=[]`、`verifier_dropped_typical=[]`、`degraded_typical=[]`、`timeout_or_budget_typical=[]`）。这不代表规则不会在真实代码上漏报/误报，只说明受控分布与规则设计高度匹配。

## 2. 数据集 v1.0 构成与冻结

- 数据集文件：`eval/cases_v1.jsonl`；diff 文件：`eval/diffs/`（v0 既有 diff 沿用）与 `eval/diffs/v1/*.diff`（新增 70 条）。
- 冻结清单：`eval/freeze_v1.json`（`dataset_version=benchmark-v1.0`、`test_frozen=true`、`frozen_before_rules_baseline=true`）。
- 双标记录：`eval/annotations/double_annotation_v1.jsonl`，24 条（120 的 20%，dev/val/test 各 8 条）；仍由两遍独立 AI 标注完成，尚无人工抽检。

| split | 总数 | 正例 | 负例 | 标签数 | 仓库 | 合成 PR 组 |
|---|---:|---:|---:|---:|---|---:|
| dev | 72 | 42 | 30 | 46 | 3（local-life-service 快照 26 / mall 26 / aurora 20） | 36 |
| val | 24 | 14 | 10 | 17 | 3（local-life-service 快照 8 / mall 8 / aurora 8） | 12 |
| test（冻结） | 24 | 14 | 10 | 19 | 2 留出（RuoYi-Vue 12 / SpringBoot-Shiro-Vue 12） | 12 |
| **合计** | **120** | **70** | **50** | **82** | **5** | **60** |

- 哈希：
  - `dataset_hash`：`sha256:256e92090215a5c86018f57a9d21abb2cf0dc2fde5a4220d4ca97cfcd715ae52`
  - dev manifest：`sha256:1e23b8978b97e401028ea571bf6ecadc40ea46283c20d2e17c4335bbf579d81a`
  - val manifest：`sha256:0b7f9e89a216051f604151923c56c62bc530f342610dc6bd9e56040898621bbd`
  - test manifest：`sha256:aa3909af7e6329f8610cfb515e2b71699b620df5bb2cce901e975a3aba257957`
- 来源字段：`synthetic` 70、`hard-negative` 49、`synthetic-negative` 1。
- 规则标签分布：TX-001 8、TX-002 6、MB-001 7、MB-002 7、CA-001 6、CA-002 6、CA-003 7、LK-001 8、MQ-001 8、CC-001 6、CC-002 5、SE-001 8。
- 场景覆盖：新增样本覆盖 12 条规则的正反例，包含多文件（VO + Controller、XML + Service 白名单）、配置保护（全局 `Long → String`、有界线程池、afterCommit 缓存失效、BloomFilter/singleflight）与 hard-negative 安全写法克隆变体。
- **如实说明的构造方式**：
  - 70 条正样本与 50 条负样本均为受控合成补丁，不复制第三方源码，也不声称是真实上游 PR/commit diff；5 个仓库的固定 commit 只作为 `notes` 中的 provenance inspiration 与许可归属记录。
  - `pr` 字段是 2 条/case 组的**合成 PR 切片编号**（dev 36 组、val 12 组、test 12 组），不是真实 GitHub PR 号；用于满足“同一 PR 切片不跨 split”的切分与完整性校验（加载器会校验 `(repo_url, pr)` 不跨 split）。
  - v0 中 `paicoding` / `mybatis-plus-samples` 来源的 dev/val 合成样本在 v1 中并入 3 个 dev/val 仓库（`local-life-service` 快照 / mall / aurora）的 provenance 归属，以把仓库口径收敛到 5 个；diff 内容与标签保持有效并通过加载校验。
  - test 24 条中，10 条继承 v0 冻结 test 的 diff/标签/来源说明，14 条为 v1 新增（8 正 / 6 负）；v1 test 在首次运行测试前冻结于 `eval/freeze_v1.json`，开发调参只使用 dev/val。
  - 数据切片继承与冻结期间，test 未用于规则、阈值或 Prompt 调参；仅在最终生成报告时发现报告模板中的 v0 免责声明措辞为硬编码，修正为通用“受控基准集”措辞后重生成报告，未改动任何样本、标签、规则或评分逻辑。

## 3. V1 目标线核对（按 rubric，主口径 `real_only`）

V1 目标线（开发计划 §10.5）：严重问题召回 ≥ 85%、F1 ≥ 0.70、误报占比 FP/(TP+FP) ≤ 15%、P95 ≤ 30s、单 PR/单 case 成本 ≤ ¥0.2、Schema 最终合法率 ≥ 99%。

| 指标 | V1 目标 | `real_only` 主口径实测 | 结论 | `with_synthetic` 对照（仅受控合成） | 说明 |
|---|---|---:|---|---:|---|
| 严重问题召回 | ≥ 0.8500 | N/A（无真实正标签） | 无法判定（未达成真实验证） | 1.0000 | rules 与 offline agent 相同；不能外推真实 PR |
| F1（micro，主指标） | ≥ 0.7000 | N/A（无真实正标签） | 无法判定（未达成真实验证） | 1.0000 | 同上 |
| 误报占比 FP/(TP+FP) | ≤ 0.1500 | N/A（无真实正标签/预测） | 无法判定（未达成真实验证） | 0.0000 | 负样本触发率 0.0000 |
| P95 延迟 | ≤ 30000 ms | rules dev/val/test 1.18 / 1.39 / 2.20 ms；offline agent 148.75 / 147.48 / 146.08 ms | 离线链路达标 | 同左 | 不含真实 LLM 网络/排队耗时 |
| 单 case/PR 平均成本 | ≤ ¥0.2 | ¥0.0（offline stub，0 token） | 离线口径达标，不代表真实成本 | ¥0.0 | 真实 LLM 成本尚未测量 |
| Schema 最终合法率 | ≥ 0.9900 | rules N/A；offline agent 1.0000（84 / 28 / 28 任务） | 离线 stub 达标 | 1.0000 | 全部结构化任务首次即合法，0 次重试 |

> 结论：可以写“在受控合成 v1 基准与离线 stub 链路上跑通并达到离线可测目标”，**不能写“V1 真实 Agent 已达到 F1/召回/成本目标”**。要在简历/对外材料中引用 V1 目标线，必须先配置 `REPOGUARD_LLM_*` / `LLM_*` 做 `--agent-backend live` 实测，并最好补充真实 PR 正样本。

## 4. 主表：纯规则基线与离线 Agent（`with_synthetic`）

### 4.1 纯规则基线（`--mode rules`，无 LLM）

| split | TP / FP / FN | Precision | Recall | F1 | Macro F1 | Severe Recall | FP ratio | 负样本触发率 | P50 / P95 (ms) | 失败 case |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| dev (72) | 46 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 0.54 / 1.18 | 0 |
| val (24) | 17 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 0.69 / 1.39 | 0 |
| test (24，冻结后) | 19 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 0.0000 | 0.51 / 2.20 | 0 |

- `real_only`：三个 split 的 TP/FP/FN = 0/0/0（只有负例、无正标签），Precision/Recall/F1/Severe Recall/FP ratio 为 N/A；negative / hard-negative trigger rate = 0.0000。
- `dedup_dropped_count = 0`、`invalid_predictions_count = 0`、失败 case = 0。

### 4.2 离线 Agent 全链路（`--mode agent --agent-backend offline`）

模型元数据：`provider=offline-stub`、`name=deterministic-offline-stub`、`temperature=0.0`、`prompt_hash=sha256:64098db10d7ab6371b4cd0bd544f8e72f50c1e2aa7b48a3023def2266acda45b`、`prediction_source=agent_offline_stub`。

| split | TP / FP / FN | F1 / Severe Recall | FP ratio | Schema 首次 / 最终 | 结构化任务 | 降级 / 丢弃 / 超时 | LLM calls（stub） | P50 / P95 (ms) | Wall (ms) |
|---|---|---:|---:|---:|---:|---|---:|---:|---:|
| dev (72) | 46 / 0 / 0 | 1.0000 / 1.0000 | 0.0000 | 1.0000 / 1.0000 | 84 | 0 / 0 / 0 | 84 | 130.14 / 148.75 | 9478.63 |
| val (24) | 17 / 0 / 0 | 1.0000 / 1.0000 | 0.0000 | 1.0000 / 1.0000 | 28 | 0 / 0 / 0 | 28 | 126.32 / 147.48 | 3150.85 |
| test (24，冻结后) | 19 / 0 / 0 | 1.0000 / 1.0000 | 0.0000 | 1.0000 / 1.0000 | 28 | 0 / 0 / 0 | 28 | 124.55 / 146.08 | 3044.94 |

- `cost.total_cost_cny = 0.0`，`token_in = token_out = 0`，`price_table_version = null`：离线 stub 不调用真实模型，`llm_calls` 只统计走 stub 的调用次数。
- `planner_sources`：dev `{empty: 30, llm: 42}`，val `{empty: 10, llm: 14}`，test `{empty: 10, llm: 14}`（负样本无规则候选时 Planner 为空计划；不是降级）。
- `degraded_runs = 0`、`dropped_by_verifier = 0`、`timeout_or_budget = null`、`invalid_predictions_count = 0`、`dedup_dropped_count = 0`。

## 5. 逐规则明细（`with_synthetic`，rules = offline agent）

下表中每个单元格为 `标签数 / TP / FP / FN`；两组模式数值一致，Precision/Recall/F1 在各 split 均为存在标签时的 1.0000。

| rule_id | severity | dev (46 labels) | val (17 labels) | test (19 labels) | 合计标签 |
|---|---|---:|---:|---:|---:|
| TX-001 | HIGH | 5 / 5 / 0 / 0 | 1 / 1 / 0 / 0 | 2 / 2 / 0 / 0 | 8 |
| TX-002 | HIGH | 4 / 4 / 0 / 0 | 1 / 1 / 0 / 0 | 1 / 1 / 0 / 0 | 6 |
| MB-001 | HIGH | 5 / 5 / 0 / 0 | 1 / 1 / 0 / 0 | 1 / 1 / 0 / 0 | 7 |
| MB-002 | HIGH | 4 / 4 / 0 / 0 | 1 / 1 / 0 / 0 | 2 / 2 / 0 / 0 | 7 |
| CA-001 | MEDIUM | 3 / 3 / 0 / 0 | 2 / 2 / 0 / 0 | 1 / 1 / 0 / 0 | 6 |
| CA-002 | MEDIUM | 4 / 4 / 0 / 0 | 1 / 1 / 0 / 0 | 1 / 1 / 0 / 0 | 6 |
| CA-003 | MEDIUM | 4 / 4 / 0 / 0 | 1 / 1 / 0 / 0 | 2 / 2 / 0 / 0 | 7 |
| LK-001 | HIGH | 5 / 5 / 0 / 0 | 1 / 1 / 0 / 0 | 2 / 2 / 0 / 0 | 8 |
| MQ-001 | HIGH | 4 / 4 / 0 / 0 | 2 / 2 / 0 / 0 | 2 / 2 / 0 / 0 | 8 |
| CC-001 | HIGH | 2 / 2 / 0 / 0 | 2 / 2 / 0 / 0 | 2 / 2 / 0 / 0 | 6 |
| CC-002 | MEDIUM | 2 / 2 / 0 / 0 | 2 / 2 / 0 / 0 | 1 / 1 / 0 / 0 | 5 |
| SE-001 | MEDIUM | 4 / 4 / 0 / 0 | 2 / 2 / 0 / 0 | 2 / 2 / 0 / 0 | 8 |

- 各规则 `negative_fp_findings = 0`；`macro_included = true`（每个 split 12 条规则均有标签）。
- 完整逐 case 明细（原始预测、去重、finding/label 匹配与 agent_stats）见对应 JSON 报告 `cases` 字段。

## 6. 失败案例与错误分析

- **失败案例数量**：dev / val / test 均为 0 个 FN、0 个 FP、0 个 failed case、0 个 `degraded`、0 个 `dropped_by_verifier`、0 个超时。
- **`failure_analysis` 字段**（三个 split、两种模式一致）：
  - `fn_by_rule = {}`、`fp_by_reason = {}`、`invalid_prediction_reasons = {}`
  - `typical_fn_cases = []`、`typical_fp_cases = []`、`typical_invalid_prediction_cases = []`、`failed_cases = []`
  - `verifier_dropped_typical = []`、`timeout_or_budget_typical = []`、`degraded_typical = []`、`degraded_reason_categories = {}`
  - `planner_degraded_runs = 0`、`used_fallback_runs = 0`、`schema_failure_reasons = {}`、`harness_failed_cases = 0`
- **为什么没有失败案例**：v1 正样本仍按 `docs/rules.md` v0.1 的触发条件构造，负样本覆盖对应安全写法（hard negative）；离线 stub 直接消费规则候选并复用确定性上下文引文，所以质量指标与 rules-only 相同。这是受控回归测试的结果，不是泛化能力证据。
- **主要失败风险（尚未在真实数据上量化）**：
  1. 真实 PR 的规则触发形态更复杂（跨文件注入、框架封装、动态 SQL 拼接、继承/代理、配置中心开关等），可能带来漏报/误报；
  2. 真实 LLM 可能出现 Schema 非法、工具调用超预算、上下文不足而弃权、引用不实被 Verifier 丢弃等情况，目前仅由单测与离线 stub 覆盖降级路径，缺少 live 统计；
  3. 真实成本与延迟取决于模型价格、网络和评审批次数，当前离线 0 成本/百毫秒级延迟不能替代。

## 7. 局限与后续验证清单

- 基准集 v1 仍是受控合成补丁（70 正均为 `synthetic`），`real_only` 无真实正例；下一步应从未含敏感信息、许可证清晰的公开仓库补充**真实 `bugfix-revert` / `real-pr` 正样本**，并按版本冻结，避免把合成集分数写进简历。
- 本环境无真实 LLM API Key：V1 真实模型指标（严重召回、F1、误报占比、真实成本、P95、降级率）待配置 `REPOGUARD_LLM_*` / `LLM_*` 后使用 `--agent-backend live` 在 dev/val 调参、冻结后在 test 评估一次。
- 双标 24 条由两遍 AI 标注完成，尚无人工抽检；对外引用前应人工复核。
- 冻结 test 后仅执行留出评估，不用 test 错题改规则/阈值/Prompt；若未来修改 test 任何 case/diff/标签，必须解除冻结并生成新版本清单（不能沿用 `freeze_v1.json` 的 hash）。

## 8. 复现命令

```bash
# 校验 v1 数据集与冻结清单（离线）
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/unit/test_eval_benchmark_v1.py -q

# 规则基线（开发期只建议跑 dev/val；test 冻结后评估）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases_v1.jsonl --split val --mode rules \
  --output eval/reports/rules-v1-val.json \
  --markdown-output eval/reports/rules-v1-val.md

# 离线 agent 全链路（确定性 stub，不是真实 LLM）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases_v1.jsonl --split val --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v1-val.json \
  --markdown-output eval/reports/agent-offline-v1-val.md

# 真实 LLM（当前环境未运行，需先配置 REPOGUARD_LLM_* / LLM_* 环境变量）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases_v1.jsonl --split val --mode agent --agent-backend live \
  --output <live-report.json> --markdown-output <live-report.md>
```
