# RepoGuard 评测报告

- run_id: `20261218T095726Z-dev-rules-3158a352`
- 生成时间: `2026-12-18T09:57:26Z`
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
| split | dev |
| split_manifest_hash | sha256:bd254b2fa975f2745566a796acd44015e511ddd5aa19092dbe0988442b9f8f88 |
| 价格表版本 | N/A |

## 2. 数据说明

- 本 split 共 30 条 case：正样本 18 条、负样本 12 条、标签 19 条；synthetic 样本 19 条。
- source 分布: {"hard-negative": 11, "synthetic": 18, "synthetic-negative": 1}
- tag 分布: {"after-commit-evict": 1, "annotation-injection": 1, "atomic-update": 1, "batch-query": 1, "bounded-pool": 1, "cache-aside": 1, "cache-breakdown": 1, "cache-db-inconsistency": 1, "cache-write-before-db": 1, "checked-exception": 1, "comment-only": 1, "dedup-table": 1, "fixed-owner": 1, "forEach-n+1": 1, "hard-negative": 11, "kafka-listener": 1, "loop-n+1": 1, "mybatis-nested-select": 1, "no-ttl": 1, "null-sentinel-and-lock": 1, "order-by-injection": 1, "private-method": 1, "rabbit-listener": 1, "redisson-rlock": 1, "rethrow-checked": 1, "rule:CA-001": 2, "rule:CA-002": 3, "rule:CA-003": 3, "rule:CC-001": 1, "rule:CC-002": 1, "rule:LK-001": 4, "rule:MB-001": 4, "rule:MB-002": 2, "rule:MQ-001": 3, "rule:SE-001": 1, "rule:TX-001": 4, "rule:TX-002": 3, "safe-rollback-for": 1, "same-tx-semantics": 1, "self-invocation": 1, "self-proxy": 1, "string-serialized-long": 1, "synthetic-negative": 1, "unlock-not-finally": 1}
- 留出说明: split∈{dev,val}：仅用于开发迭代与阈值/规则调参。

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
| 失败 case 数 / 总 case 数 | 0 / 11 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 0.510 / 1.199 |
| 单 case 平均成本 (CNY) | 0.0000 |

### with-synthetic（全量口径）

| 指标 | 数值 |
|---|---|
| TP / FP / FN | 19 / 0 / 0 |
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
| 失败 case 数 / 总 case 数 | 0 / 30 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 0.510 / 1.199 |
| 单 case 平均成本 (CNY) | 0.0000 |

### 目标核对（主口径 real-only）

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8000 | N/A | N/A |
| F1（micro，主指标） | ≥ 0.6500 | N/A | N/A |
| 误报占比 FP/(TP+FP) | ≤ 0.2000 | N/A | N/A |
| P95 延迟 (ms) | ≤ 60000 | 1.1988 | 达标 |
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
| TX-002 | transaction | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-001 | persistence | HIGH | 3 | 3 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-002 | persistence | CRITICAL | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CA-001 | cache | MEDIUM | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-002 | cache | MEDIUM | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-003 | cache | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| LK-001 | lock | HIGH | 3 | 3 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MQ-001 | messaging | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-001 | concurrency | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| CC-002 | concurrency | HIGH | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |
| SE-001 | serialization | MEDIUM | 0 | 0 | 0 | 0 | N/A | N/A | N/A | 否 (N/A) | N/A | 0 |

## 5. 失败与校验诊断

- 失败 case 数: 0（[]）
- 降级 run 数: 0（rules/回放模式为确定性执行，无降级）
- dropped_by_verifier: 0（rules 模式未经过 Verifier，记 N/A/0）
- invalid_predictions: 0（违规 finding 不丢弃、计 FP）
- dedup_dropped: 0，原因分布 {}
- Schema 合法率（首次/最终）: N/A / N/A（rules/回放模式无 LLM 结构化输出，Schema 合法率记 N/A。）

## 6. 延迟与成本

- 计时范围: 逐 case 计时（规则产出/回放 + 归一化 + 去重 + 匹配），不含数据集加载与报告写出。
- P50 / P95: 0.510 ms / 1.199 ms（nearest-rank）
- 延迟原始样本 (ms): [2.5237, 0.407, 0.389, 0.751, 0.8979, 1.0214, 0.0924, 0.0875, 0.6284, 1.1988, 0.8167, 0.9855, 1.0032, 0.7115, 0.5104, 0.4822, 0.5005, 0.3401, 0.4654, 0.3776, 0.3288, 1.1944, 0.7214, 0.3631, 0.4492, 0.809, 0.3509, 0.5759, 1.1215, 0.1828]
- 失败 case 耗时 (ms): []；失败率: 0.0000
- 失败率 >5% 幸存者偏差提示: 否
- 墙钟耗时: 20.303 ms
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
- 本 split 含 19 条 synthetic 样本；`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。

## 10. 附录

- run_id: `20261218T095726Z-dev-rules-3158a352`；每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。
- 复现说明: 规则/回放模式为本地确定性运行；可用 CLI 参数 --dataset/--split/--mode 及相同预测文件复现。
- 逐 case 摘要:

| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| d-pos-01 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 2.524 |
| d-pos-02 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.407 |
| d-pos-03 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.389 |
| d-pos-04 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.751 |
| d-pos-05 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.898 |
| d-pos-06 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 1.021 |
| d-pos-07 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.092 |
| d-pos-08 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.088 |
| d-pos-09 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.628 |
| d-pos-10 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 1.199 |
| d-pos-11 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.817 |
| d-pos-12 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.985 |
| d-pos-13 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 1.003 |
| d-pos-14 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.712 |
| d-pos-15 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.510 |
| d-pos-16 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.482 |
| d-pos-17 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.501 |
| d-pos-18 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.340 |
| d-neg-01 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.465 |
| d-neg-02 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.378 |
| d-neg-03 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.329 |
| d-neg-04 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.194 |
| d-neg-05 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.721 |
| d-neg-06 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.363 |
| d-neg-07 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.449 |
| d-neg-08 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.809 |
| d-neg-09 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.351 |
| d-neg-10 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.576 |
| d-neg-11 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.122 |
| d-neg-12 | negative | synthetic-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.183 |
