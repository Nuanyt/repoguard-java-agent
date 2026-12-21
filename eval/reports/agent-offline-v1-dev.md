# RepoGuard 评测报告

- run_id: `20261221T014332Z-dev-agent-6865fed6`
- 生成时间: `2026-12-21T01:43:32Z`
- schema_version: `eval-report-0.1`
- 主口径目标核对: `real-only`

## 1. 元信息

| 字段 | 值 |
|---|---|
| 代码版本 | 10d28510cf9e3a14dd381dcbd0c1afa0ac9a30f3+dirty |
| 评测模式 | agent |
| 预测来源 | agent_offline_stub |
| 模型 / temperature | deterministic-offline-stub / 0.0 |
| Prompt hash | sha256:64098db10d7ab6371b4cd0bd544f8e72f50c1e2aa7b48a3023def2266acda45b |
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
| P50 / P95 延迟 (ms) | 130.141 / 148.753 |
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
| Schema 最终合法率 | 1.0000 |
| P50 / P95 延迟 (ms) | 130.141 / 148.753 |
| 单 case 平均成本 (CNY) | 0.0000 |

### 目标核对（主口径 real-only）

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8500 | N/A | N/A |
| F1（micro，主指标） | ≥ 0.7000 | N/A | N/A |
| 误报占比 FP/(TP+FP) | ≤ 0.1500 | N/A | N/A |
| P95 延迟 (ms) | ≤ 30000 | 148.7530 | 达标 |
| 单 case 平均成本 (CNY) | ≤ 0.2 | 0.0000 | 达标 |
| Schema 最终合法率 | ≥ 0.9900 | 1.0000 | 达标 |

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
- harness 失败 case 数: 0
- 降级 run 数: 0；原因类别分布 {}
- 降级原始原因分布: {}
- Planner 降级 run 数: 0；Planner source 分布: {"empty": 30, "llm": 42}；规则 fallback run 数: 0
- dropped_by_verifier: 0；原因分布 {}（Verifier 丢弃的 finding 不计 FP，仅披露）
- timeout_or_budget: 0；原因分布 {}
- invalid_predictions: 0（违规 finding 不丢弃、计 FP）
- dedup_dropped: 0，原因分布 {}
- Schema 结构化任务数: 84；首次合法: 84；最终合法: 84；重试后合法: 0；最终仍非法: 0
- Schema 合法率（首次/最终）: 1.0000 / 1.0000（本次 agent 模式由离线确定性 stub 驱动，结果仅验证端到端链路，不代表真实模型表现。 Schema 合法率按任务级统计（Planner 与每个 Reviewer 批次各计 1 个任务，最多 1 次重试）。）
- Schema 失败原因分布: {}；Top: []

## 6. 延迟与成本

- 计时范围: 逐 case 计时（agent 全链路：规则候选 + Planner + Reviewer/Verifier + Reporter，含结构化重试；不含数据集加载与报告写出）。
- P50 / P95: 130.141 ms / 148.753 ms（nearest-rank）
- 延迟原始样本 (ms): [133.5283, 117.766, 118.6154, 128.9863, 117.1058, 126.1806, 138.1358, 121.0048, 133.8566, 128.1993, 121.9214, 134.0209, 140.4031, 139.1613, 144.0571, 124.3522, 136.8259, 107.0162, 128.0624, 155.5623, 130.1551, 125.9986, 140.248, 133.6579, 129.6672, 142.5375, 134.283, 135.8822, 128.0207, 152.0425, 131.6497, 129.4727, 142.3975, 141.8199, 142.1635, 134.898, 133.7218, 129.8535, 130.5328, 134.2029, 130.0818, 126.012, 135.4626, 122.0638, 126.6715, 130.6351, 148.753, 139.1781, 133.4315, 124.3678, 127.8812, 127.8401, 125.8305, 130.9108, 127.4783, 126.7904, 131.8923, 130.1407, 127.4268, 129.0331, 124.2146, 122.3388, 128.0748, 137.0356, 130.9311, 127.8188, 131.2951, 129.3595, 125.5016, 139.848, 152.8442, 129.3967]
- 失败 case 耗时 (ms): []；失败率: 0.0000
- 失败率 >5% 幸存者偏差提示: 否
- 墙钟耗时: 9478.630 ms
- 总成本: 0.0000 CNY；单 case 均值: 0.0000 CNY；单 case 最大: 0.0000 CNY
- token_in / token_out / LLM calls: 0 / 0 / 84
- 价格表版本: N/A；说明: 离线确定性 stub 不调用真实 LLM，token 与成本恒为 0；价格表不适用。

## 7. 失败案例分析

- 漏报（FN）按规则: {}
- 误报（FP）按原因: {}
- 无效预测原因: {}
- 典型 FN case: []
- 典型 FP case: []
- 典型无效预测 case: []
- 典型 verifier dropped case: []
- 典型超时/预算 case: []
- 典型降级 case: []
- 标注归因（真实缺陷/标注问题/规则边界）需在人工复核后填写；本自动报告不臆测归因。

## 8. 人工采纳率

- 尚未进行人工采纳率抽样（≥30 条盲评），记 N/A。

## 9. 已知局限与污染声明

- 本次 agent 模式由离线确定性 stub 驱动（Planner/Reviewer 输出均由 stub 生成，不访问网络/不调用真实 LLM/不执行仓库代码）；仅用于验证端到端链路、Schema 契约与评测聚合，不是真实模型指标，不得对外引用为模型效果或最终验收结论。
- agent 模式 Schema 合法率按任务级统计（Planner 与每个 Reviewer 批次分别计 1 个结构化任务，最多 1 次重试）；本次任务数=84，首次合法=84，最终合法=84。`dropped_by_verifier` 的 finding 不计 FP，但在 diagnostics 中披露数量与原因分布。
- 受控基准集正样本为合成补丁，不包含真实 PR 正例；agent 模式在该基准集上的指标只反映受控分布，不等同于真实仓库泛化效果。
- 延迟统计覆盖完整 agent 流水线（规则候选 + Planner + Reviewer/Verifier 重试 + Reporter）的本地逐 case 耗时；离线 stub 不包含真实网络调用耗时，真实 LLM 运行还会受网络与模型排队影响。
- 当前为 Phase 3 agent 端到端联调/迭代结果；离线 stub 仅验证管线与契约，不替代真实模型验收结论。
- 主口径目标核对使用 `real-only`；`with-synthetic` 同时展示供对照。Schema 最终合法率目标按全部结构化任务（all_structured_tasks）核对。
- 本 split 含 43 条 synthetic 样本；`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。

## 10. 附录

- run_id: `20261221T014332Z-dev-agent-6865fed6`；每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。
- 复现说明: agent 模式可用 CLI `eval --mode agent --agent-backend offline|live` 及相同数据集/split 复现；离线 stub 不调用真实模型；test split 仅在候选冻结后按预算运行。
- 逐 case 摘要:

| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| d-neg-01 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 133.528 |
| d-neg-02 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 117.766 |
| d-neg-03 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 118.615 |
| d-neg-04 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 128.986 |
| d-neg-05 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 117.106 |
| d-neg-06 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 126.181 |
| d-neg-07 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 138.136 |
| d-neg-08 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 121.005 |
| d-neg-09 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 133.857 |
| d-neg-10 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 128.199 |
| d-neg-11 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 121.921 |
| d-neg-12 | negative | synthetic-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 134.021 |
| d-neg-13 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 140.403 |
| d-neg-14 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 139.161 |
| d-neg-15 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 144.057 |
| d-neg-16 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 124.352 |
| d-neg-17 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 136.826 |
| d-neg-18 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 107.016 |
| d-neg-19 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 128.062 |
| d-neg-20 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 155.562 |
| d-neg-21 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 130.155 |
| d-neg-22 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 125.999 |
| d-neg-23 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 140.248 |
| d-neg-24 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 133.658 |
| d-neg-25 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 129.667 |
| d-neg-26 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 142.538 |
| d-neg-27 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 134.283 |
| d-neg-28 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 135.882 |
| d-neg-29 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 128.021 |
| d-neg-30 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 152.042 |
| d-pos-01 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 131.650 |
| d-pos-02 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.473 |
| d-pos-03 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 142.397 |
| d-pos-04 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 141.820 |
| d-pos-05 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 142.163 |
| d-pos-06 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 134.898 |
| d-pos-07 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 133.722 |
| d-pos-08 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.853 |
| d-pos-09 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.533 |
| d-pos-10 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 134.203 |
| d-pos-11 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.082 |
| d-pos-12 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 126.012 |
| d-pos-13 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 135.463 |
| d-pos-14 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 122.064 |
| d-pos-15 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 126.671 |
| d-pos-16 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.635 |
| d-pos-17 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 148.753 |
| d-pos-18 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 139.178 |
| d-pos-19 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 133.431 |
| d-pos-20 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 124.368 |
| d-pos-21 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 127.881 |
| d-pos-22 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 127.840 |
| d-pos-23 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 125.831 |
| d-pos-24 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.911 |
| d-pos-25 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 127.478 |
| d-pos-26 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 126.790 |
| d-pos-27 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 131.892 |
| d-pos-28 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.141 |
| d-pos-29 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 127.427 |
| d-pos-30 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.033 |
| d-pos-31 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 124.215 |
| d-pos-32 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 122.339 |
| d-pos-33 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 128.075 |
| d-pos-34 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 137.036 |
| d-pos-35 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.931 |
| d-pos-36 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 127.819 |
| d-pos-37 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 131.295 |
| d-pos-38 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.360 |
| d-pos-39 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 125.502 |
| d-pos-40 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 139.848 |
| d-pos-41 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 152.844 |
| d-pos-42 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.397 |
