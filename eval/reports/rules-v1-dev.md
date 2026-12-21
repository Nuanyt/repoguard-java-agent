# RepoGuard 评测报告

- run_id: `20261221T014329Z-dev-rules-6f88e842`
- 生成时间: `2026-12-21T01:43:29Z`
- schema_version: `eval-report-0.1`
- 主口径目标核对: `real-only`

## 1. 元信息

| 字段 | 值 |
|---|---|
| 代码版本 | 10d28510cf9e3a14dd381dcbd0c1afa0ac9a30f3+dirty |
| 评测模式 | rules |
| 预测来源 | rules |
| 模型 / temperature | N/A / N/A |
| Prompt hash | N/A |
| 规则版本 | v0.1 |
| 评分口径版本 | eval-rubric-v0.1 |
| annotation_version | benchmark-v1.0 |
| 数据集路径 | eval\cases_v1.jsonl |
| 数据集 hash | sha256:256e92090215a5c86018f57a9d21abb2cf0dc2fde5a4220d4ca97cfcd715ae52 |
| split | dev |
| split_manifest_hash | sha256:1e23b8978b97e401028ea571bf6ecadc40ea46283c20d2e17c4335bbf579d81a |
| 价格表版本 | N/A |

## 2. 数据说明

- 本 split 共 72 条 case：正样本 42 条、负样本 30 条、标签 46 条；synthetic 样本 43 条。
- source 分布: {"hard-negative": 29, "synthetic": 42, "synthetic-negative": 1}
- tag 分布: {"after-commit-evict": 2, "annotation": 1, "annotation-injection": 1, "annotation-sort-interpolation": 1, "atomic-update": 2, "batch-query": 2, "bloom-and-singleflight": 1, "bounded-pool": 2, "cache-aside": 4, "cache-aside-penetration-breakdown": 1, "cache-breakdown": 1, "cache-consistency": 2, "cache-db-inconsistency": 1, "cache-evict": 1, "cache-write-before-db": 1, "cacheable-missing-evict": 1, "check-then-act": 2, "check-then-insert-race": 1, "check-then-update-race": 1, "checked-exception": 3, "checked-exception-escape": 1, "checked-exception-rethrow": 1, "comment-only": 1, "controller-vo-long-id": 1, "controller-vo-long-id-second": 1, "dedup-table": 2, "executors": 1, "executors-fixed-pool": 1, "final": 1, "final-tx-method": 1, "fixed-owner": 2, "forEach-n+1": 1, "foreach": 1, "foreach-n-plus-one": 1, "global-long-to-string": 1, "hard-negative": 29, "hot-cache-breakdown": 1, "kafka": 1, "kafka-listener": 1, "kafka-listener-no-idempotency": 1, "locked-rebuild-penetration": 1, "long-precision": 2, "loop": 1, "loop-n+1": 1, "loop-n-plus-one": 1, "lua-safe-unlock": 1, "mq-idempotency": 2, "multi-file": 2, "mybatis-nested-select": 1, "n-plus-one": 2, "natural-idempotent": 1, "no-ttl": 2, "null-sentinel-and-lock": 2, "order-by-injection": 1, "private": 1, "private-method": 1, "private-tx-multi-file": 1, "rabbit": 1, "rabbit-listener": 1, "rabbit-listener-no-idempotency": 1, "race-condition": 2, "redis-lock": 2, "redis-lock-fixed-owner": 1, "redis-lock-no-ttl": 1, "redisson-lock": 1, "redisson-rlock": 2, "rethrow": 1, "rethrow-checked": 1, "rule:CA-001": 6, "rule:CA-002": 7, "rule:CA-003": 7, "rule:CC-001": 5, "rule:CC-002": 4, "rule:LK-001": 8, "rule:MB-001": 7, "rule:MB-002": 6, "rule:MQ-001": 7, "rule:SE-001": 4, "rule:TX-001": 8, "rule:TX-002": 7, "safe-rollback-for": 2, "same-tx-semantics": 1, "self-invocation": 3, "self-invocation-requires-new": 1, "self-proxy": 2, "sql-injection": 2, "string-serialized-long": 1, "swallowed-checked": 1, "synthetic-negative": 1, "thread-pool": 2, "unbounded-queue": 1, "unbounded-thread-pool": 1, "unlock-not-finally": 1, "virtual-thread-injected-bean": 1, "whitelist-parameter": 1, "write-before-db": 1, "write-cache-before-db": 1, "xml": 1, "xml-comment": 1, "xml-sort-interpolation": 1}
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
| 失败 case 数 / 总 case 数 | 0 / 29 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 0.539 / 1.184 |
| 单 case 平均成本 (CNY) | 0.0000 |

### with-synthetic（全量口径）

| 指标 | 数值 |
|---|---|
| TP / FP / FN | 46 / 0 / 0 |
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
| 失败 case 数 / 总 case 数 | 0 / 72 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 0.539 / 1.184 |
| 单 case 平均成本 (CNY) | 0.0000 |

### 目标核对（主口径 real-only）

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8500 | N/A | N/A |
| F1（micro，主指标） | ≥ 0.7000 | N/A | N/A |
| 误报占比 FP/(TP+FP) | ≤ 0.1500 | N/A | N/A |
| P95 延迟 (ms) | ≤ 30000 | 1.1837 | 达标 |
| 单 case 平均成本 (CNY) | ≤ 0.2 | 0.0000 | 达标 |
| Schema 最终合法率 | ≥ 0.9900 | N/A | N/A |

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
| TX-001 | transaction | HIGH | 5 | 5 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| TX-002 | transaction | HIGH | 4 | 4 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-001 | persistence | HIGH | 5 | 5 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-002 | persistence | CRITICAL | 4 | 4 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CA-001 | cache | MEDIUM | 3 | 3 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-002 | cache | MEDIUM | 4 | 4 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-003 | cache | HIGH | 4 | 4 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| LK-001 | lock | HIGH | 5 | 5 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MQ-001 | messaging | HIGH | 4 | 4 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-001 | concurrency | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-002 | concurrency | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| SE-001 | serialization | MEDIUM | 4 | 4 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |

## 5. 失败与校验诊断

- 失败 case 数: 0（[]）
- 降级 run 数: 0（rules/回放模式为确定性执行，无降级）
- dropped_by_verifier: 0（rules 模式未经过 Verifier，记 N/A/0）
- invalid_predictions: 0（违规 finding 不丢弃、计 FP）
- dedup_dropped: 0，原因分布 {}
- Schema 合法率（首次/最终）: N/A / N/A（rules/回放模式无 LLM 结构化输出，Schema 合法率记 N/A。）

## 6. 延迟与成本

- 计时范围: 逐 case 计时（规则产出/回放 + 归一化 + 去重 + 匹配），不含数据集加载与报告写出。
- P50 / P95: 0.539 ms / 1.184 ms（nearest-rank）
- 延迟原始样本 (ms): [1.3581, 0.4964, 0.3543, 0.8767, 1.1692, 0.6697, 0.641, 1.083, 0.6566, 0.5939, 1.1837, 0.2055, 0.5053, 0.3471, 0.5923, 0.8403, 0.6522, 0.0542, 1.6566, 0.6139, 0.6794, 0.4687, 0.3808, 0.7121, 0.4536, 0.2951, 0.6015, 0.3013, 0.3289, 0.6272, 0.649, 0.3287, 0.3719, 0.4933, 0.686, 0.4939, 0.0641, 0.0589, 0.3391, 0.9407, 1.5627, 0.6322, 0.485, 0.5385, 0.4767, 0.4808, 0.5683, 0.3726, 0.4555, 0.431, 0.5852, 0.6339, 0.6044, 0.4235, 0.0725, 0.2422, 0.8173, 0.9312, 0.6267, 0.4735, 0.4633, 0.5499, 0.4926, 1.0515, 0.4307, 0.3638, 0.5476, 0.5106, 0.596, 0.8154, 0.7159, 0.3043]
- 失败 case 耗时 (ms): []；失败率: 0.0000
- 失败率 >5% 幸存者偏差提示: 否
- 墙钟耗时: 42.142 ms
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

- 本次为 rules 模式纯确定性规则基线（T1-5 12 条规则，无 LLM 参与）；受控基准集正样本为合成补丁，不包含真实 PR 正例，`real-only` 口径无正例标签，指标仅反映 synthetic 口径下的规则行为，不等同于真实仓库泛化效果。
- `rules` / 回放模式不涉及 LLM 结构化输出：Schema 合法率、首次通过率、dropped_by_verifier、token 与 LLM 成本均记 N/A 或 0，不按 100% 填充。
- 延迟仅统计本地逐 case 处理耗时，未包含数据集加载、报告落盘与真实 LLM 网络延迟。
- 当前为 Phase 1 规则基线对照结果，不得作为最终 Agent 验收结论写入简历或对外宣传。
- 主口径目标核对使用 `real-only`；`with-synthetic` 同时展示供对照。
- 本 split 含 43 条 synthetic 样本；`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。

## 10. 附录

- run_id: `20261221T014329Z-dev-rules-6f88e842`；每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。
- 复现说明: 规则/回放模式为本地确定性运行；可用 CLI 参数 --dataset/--split/--mode 及相同预测文件复现。
- 逐 case 摘要:

| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| d-neg-01 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.358 |
| d-neg-02 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.496 |
| d-neg-03 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.354 |
| d-neg-04 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.877 |
| d-neg-05 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.169 |
| d-neg-06 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.670 |
| d-neg-07 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.641 |
| d-neg-08 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.083 |
| d-neg-09 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.657 |
| d-neg-10 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.594 |
| d-neg-11 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.184 |
| d-neg-12 | negative | synthetic-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.206 |
| d-neg-13 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.505 |
| d-neg-14 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.347 |
| d-neg-15 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.592 |
| d-neg-16 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.840 |
| d-neg-17 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.652 |
| d-neg-18 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.054 |
| d-neg-19 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 1.657 |
| d-neg-20 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.614 |
| d-neg-21 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.679 |
| d-neg-22 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.469 |
| d-neg-23 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.381 |
| d-neg-24 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.712 |
| d-neg-25 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.454 |
| d-neg-26 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.295 |
| d-neg-27 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.602 |
| d-neg-28 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.301 |
| d-neg-29 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.329 |
| d-neg-30 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 0.627 |
| d-pos-01 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.649 |
| d-pos-02 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.329 |
| d-pos-03 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.372 |
| d-pos-04 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.493 |
| d-pos-05 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.686 |
| d-pos-06 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.494 |
| d-pos-07 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.064 |
| d-pos-08 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.059 |
| d-pos-09 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.339 |
| d-pos-10 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.941 |
| d-pos-11 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 1.563 |
| d-pos-12 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.632 |
| d-pos-13 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.485 |
| d-pos-14 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.539 |
| d-pos-15 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.477 |
| d-pos-16 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.481 |
| d-pos-17 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.568 |
| d-pos-18 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.373 |
| d-pos-19 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.455 |
| d-pos-20 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.431 |
| d-pos-21 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.585 |
| d-pos-22 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.634 |
| d-pos-23 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.604 |
| d-pos-24 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.424 |
| d-pos-25 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.072 |
| d-pos-26 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.242 |
| d-pos-27 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.817 |
| d-pos-28 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.931 |
| d-pos-29 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.627 |
| d-pos-30 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.473 |
| d-pos-31 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.463 |
| d-pos-32 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.550 |
| d-pos-33 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.493 |
| d-pos-34 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 1.051 |
| d-pos-35 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.431 |
| d-pos-36 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.364 |
| d-pos-37 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.548 |
| d-pos-38 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.511 |
| d-pos-39 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.596 |
| d-pos-40 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.815 |
| d-pos-41 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 0.716 |
| d-pos-42 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 0.304 |
