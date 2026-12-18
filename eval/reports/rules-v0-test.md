# RepoGuard 评测报告

- run_id: `20261218T095727Z-test-rules-6f73ffbe`
- 生成时间: `2026-12-18T09:57:27Z`
- schema_version: `eval-report-0.1`
- 主口径目标核对: `real-only`

## 1. 元信息

| 字段 | 值 |
|---|---|
| 代码版本 | d617c78a195b294c045b96905a1118bb6e326d62+dirty |
| 评测模式 | rules |
| 预测来源 | rules |
| 模型 / temperature | N/A / N/A |
| Prompt hash | N/A |
| 规则版本 | v0.1 |
| 评分口径版本 | eval-rubric-v0.1 |
| annotation_version | benchmark-v0.1 |
| 数据集路径 | eval\cases.jsonl |
| 数据集 hash | sha256:a35ebe9100a847a0788d6b293d9c46276fcd99ee729e7177ed88c34c30f4ad11 |
| split | test |
| split_manifest_hash | sha256:54bf3d58731041a1032bb9e879954c4a91f62f3861719674d576be88f66da429 |
| 价格表版本 | N/A |

## 2. 数据说明

- 本 split 共 10 条 case：正样本 6 条、负样本 4 条、标签 10 条；synthetic 样本 6 条。
- source 分布: {"hard-negative": 4, "synthetic": 6}
- tag 分布: {"check-then-insert": 1, "custom-checked-exception": 1, "executors-factory": 1, "final-private": 1, "global-long-to-string": 1, "hard-negative": 4, "long-id-json": 1, "lua-safe-unlock": 1, "natural-idempotent": 1, "rule:CC-001": 2, "rule:CC-002": 1, "rule:LK-001": 1, "rule:MB-002": 1, "rule:MQ-001": 1, "rule:SE-001": 2, "rule:TX-001": 1, "rule:TX-002": 1, "virtual-thread-injected-bean": 1, "xml-multiple-injections": 1}
- 留出说明: split=test：按 rubric 应为未参与调参的留出仓库/样本；本报告不自动验证留出仓库清单。

## 3. 主表（real-only 与 with-synthetic）

### real-only（主口径）

| 指标 | 数值 |
|---|---|
| TP / FP / FN | 0 / 0 / 0 |
| Precision | N/A |
| Recall | N/A |
| F1 (micro) | N/A |
| Macro F1 | N/A |
| 严重问题召回 | N/A |
| 误报占比 FP/(TP+FP) | N/A |
| 负样本触发率 | 0.0000 (0.00%) |
| Hard-negative 触发率 | 0.0000 (0.00%) |
| 无效预测 invalid_predictions | 0 |
| 去重丢弃 dedup_dropped | 0 |
| 失败 case 数 / 总 case 数 | 0 / 4 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 0.558 / 1.300 |
| 单 case 平均成本 (CNY) | 0.0000 |

### with-synthetic（全量口径）

| 指标 | 数值 |
|---|---|
| TP / FP / FN | 10 / 0 / 0 |
| Precision | 1.0000 |
| Recall | 1.0000 |
| F1 (micro) | 1.0000 |
| Macro F1 | 1.0000 |
| 严重问题召回 | 1.0000 |
| 误报占比 FP/(TP+FP) | 0.0000 |
| 负样本触发率 | 0.0000 (0.00%) |
| Hard-negative 触发率 | 0.0000 (0.00%) |
| 无效预测 invalid_predictions | 0 |
| 去重丢弃 dedup_dropped | 0 |
| 失败 case 数 / 总 case 数 | 0 / 10 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 0.558 / 1.300 |
| 单 case 平均成本 (CNY) | 0.0000 |

### 目标核对（主口径 real-only）

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8000 | N/A | N/A |
| F1（micro，主指标） | ≥ 0.6500 | N/A | N/A |
| 误报占比 FP/(TP+FP) | ≤ 0.2000 | N/A | N/A |
| P95 延迟 (ms) | ≤ 60000 | 1.3001 | 达标 |
| 单 case 平均成本 (CNY) | ≤ 0.5 | 0.0000 | 达标 |
| Schema 最终合法率 | ≥ 0.9800 | N/A | N/A |

> 目标值仅为验收目标，不是已取得成绩；N/A 不参与达标判定。

## 4. 逐规则明细

### real-only

| rule_id | 类别 | 默认级别 | 标签数 | TP | FP | FN | Precision | Recall | F1 | Macro 计入 | 严重标签召回 | 负样本 FP 数 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TX-001 | transaction | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| TX-002 | transaction | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| MB-001 | persistence | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| MB-002 | persistence | CRITICAL | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CA-001 | cache | MEDIUM | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CA-002 | cache | MEDIUM | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CA-003 | cache | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| LK-001 | lock | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| MQ-001 | messaging | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CC-001 | concurrency | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CC-002 | concurrency | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| SE-001 | serialization | MEDIUM | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |

### with-synthetic

| rule_id | 类别 | 默认级别 | 标签数 | TP | FP | FN | Precision | Recall | F1 | Macro 计入 | 严重标签召回 | 负样本 FP 数 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| TX-001 | transaction | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| TX-002 | transaction | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-001 | persistence | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| MB-002 | persistence | CRITICAL | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CA-001 | cache | MEDIUM | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CA-002 | cache | MEDIUM | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CA-003 | cache | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| LK-001 | lock | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| MQ-001 | messaging | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CC-001 | concurrency | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-002 | concurrency | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| SE-001 | serialization | MEDIUM | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |

## 5. 失败与校验诊断

- 失败 case 数: 0（[]）
- 降级 run 数: 0（rules/回放模式为确定性执行，无降级）
- dropped_by_verifier: 0（rules 模式未经过 Verifier，记 N/A/0）
- invalid_predictions: 0（违规 finding 不丢弃、计 FP）
- dedup_dropped: 0，原因分布 {}
- Schema 合法率（首次/最终）: N/A / N/A（rules/回放模式无 LLM 结构化输出，Schema 合法率记 N/A。）

## 6. 延迟与成本

- 计时范围: 逐 case 计时（规则产出/回放 + 归一化 + 去重 + 匹配），不含数据集加载与报告写出。
- P50 / P95: 0.558 ms / 1.300 ms（nearest-rank）
- 延迟原始样本 (ms): [1.3001, 0.5985, 0.1001, 0.3642, 0.558, 0.7534, 0.75, 0.3059, 0.2833, 0.7901]
- 失败 case 耗时 (ms): []；失败率: 0.0000
- 失败率 >5% 幸存者偏差提示: 否
- 墙钟耗时: 5.808 ms
- 总成本: 0.0000 CNY；单 case 均值: 0.0000 CNY；单 case 最大: 0.0000 CNY
- token_in / token_out / LLM calls: 0 / 0 / 0
- 价格表版本: N/A；说明: rules/回放模式不调用 LLM，成本按 0 计；null 表示不适用或未测量。

## 7. 失败案例分析

- 漏报（FN）按规则: {}
- 误报（FP）按原因: {}
- 无效预测原因: {}
- 典型 FN case: []
- 典型 FP case: []
- 典型无效预测 case: []
- 标注归因（真实缺陷/标注问题/规则边界）需在人工复核后填写；本自动报告不臆测归因。

## 8. 人工采纳率

- 尚未进行人工采纳率抽样（≥30 条盲评），记 N/A。

## 9. 已知局限与污染声明

- 本次为 rules 模式纯确定性规则基线（T1-5 12 条规则，无 LLM 参与）；基准集 v0 全部为受控合成补丁，不包含真实 PR 正例，`real-only` 口径无正例标签，指标仅反映 synthetic 口径下的规则行为，不等同于真实仓库泛化效果。
- `rules` / 回放模式不涉及 LLM 结构化输出：Schema 合法率、首次通过率、dropped_by_verifier、token 与 LLM 成本均记 N/A 或 0，不按 100% 填充。
- 延迟仅统计本地逐 case 处理耗时，未包含数据集加载、报告落盘与真实 LLM 网络延迟。
- 当前为 Phase 1 规则基线对照结果，不得作为最终 Agent 验收结论写入简历或对外宣传。
- 主口径目标核对使用 `real-only`；`with-synthetic` 同时展示供对照。
- 本次在 `test` split 上运行；按 rubric，test 仅允许在候选版本冻结后按预算评估，若尚未冻结/编号留档则结果仅作探索性参考。
- 本 split 含 6 条 synthetic 样本；`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。

## 10. 附录

- run_id: `20261218T095727Z-test-rules-6f73ffbe`；每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。
- 复现说明: 规则/回放模式为本地确定性运行；可用 CLI 参数 --dataset/--split/--mode 及相同预测文件复现。
- 逐 case 摘要:

| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| t-pos-01 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 1.300 |
| t-pos-02 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.599 |
| t-pos-03 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.100 |
| t-pos-04 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.364 |
| t-pos-05 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.558 |
| t-pos-06 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.753 |
| t-neg-01 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.750 |
| t-neg-02 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.306 |
| t-neg-03 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.283 |
| t-neg-04 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.790 |
