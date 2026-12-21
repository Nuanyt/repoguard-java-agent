# RepoGuard 评测报告

- run_id: `20261221T014345Z-val-agent-85e70104`
- 生成时间: `2026-12-21T01:43:45Z`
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
| split | val |
| split_manifest_hash | sha256:0b7f9e89a216051f604151923c56c62bc530f342610dc6bd9e56040898621bbd |
| 价格表版本 | N/A |

## 2. 数据说明

- 本 split 共 24 条 case：正样本 14 条、负样本 10 条、标签 17 条；synthetic 样本 14 条。
- source 分布: {"hard-negative": 10, "synthetic": 14}
- tag 分布: {"after-commit-evict": 1, "annotation": 1, "annotation-interpolation": 1, "bounded-pool": 1, "cache-aside": 1, "cache-consistency": 1, "cache-penetration": 1, "check-then-act": 1, "checked-exception": 1, "cross-bean": 1, "dedup-table": 1, "executors-factory": 1, "fixed-owner": 1, "global-long-to-string": 1, "hard-negative": 10, "local-map-loop": 1, "long-id-json": 1, "loop": 1, "loop-n-plus-one": 1, "missing-evict": 1, "mq-idempotency": 1, "n-plus-one": 1, "null-sentinel-and-lock": 1, "private": 1, "private-tx": 1, "rabbit": 1, "rabbit-no-idempotency": 1, "redis-lock": 1, "redisson-rlock": 1, "rocketmq-listener": 1, "rule:CA-001": 3, "rule:CA-002": 2, "rule:CA-003": 2, "rule:CC-001": 3, "rule:CC-002": 1, "rule:LK-001": 2, "rule:MB-001": 2, "rule:MB-002": 2, "rule:MQ-001": 3, "rule:SE-001": 2, "rule:TX-001": 2, "rule:TX-002": 2, "self-invocation": 1, "sql-injection": 1, "swallowed-checked": 1, "unbounded-pool": 1, "whitelist-parameter": 1}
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
| 失败 case 数 / 总 case 数 | 0 / 10 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 126.322 / 147.476 |
| 单 case 平均成本 (CNY) | 0.0000 |

### with-synthetic（全量口径）

| 指标 | 数值 |
|---|---|
| TP / FP / FN | 17 / 0 / 0 |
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
| 失败 case 数 / 总 case 数 | 0 / 24 |
| Schema 最终合法率 | 1.0000 |
| P50 / P95 延迟 (ms) | 126.322 / 147.476 |
| 单 case 平均成本 (CNY) | 0.0000 |

### 目标核对（主口径 real-only）

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8500 | N/A | N/A |
| F1（micro，主指标） | ≥ 0.7000 | N/A | N/A |
| 误报占比 FP/(TP+FP) | ≤ 0.1500 | N/A | N/A |
| P95 延迟 (ms) | ≤ 30000 | 147.4763 | 达标 |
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
| TX-001 | transaction | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| TX-002 | transaction | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-001 | persistence | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-002 | persistence | CRITICAL | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CA-001 | cache | MEDIUM | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-002 | cache | MEDIUM | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-003 | cache | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| LK-001 | lock | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MQ-001 | messaging | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-001 | concurrency | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-002 | concurrency | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| SE-001 | serialization | MEDIUM | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |

## 5. 失败与校验诊断

- 失败 case 数: 0（[]）
- harness 失败 case 数: 0
- 降级 run 数: 0；原因类别分布 {}
- 降级原始原因分布: {}
- Planner 降级 run 数: 0；Planner source 分布: {"empty": 10, "llm": 14}；规则 fallback run 数: 0
- dropped_by_verifier: 0；原因分布 {}（Verifier 丢弃的 finding 不计 FP，仅披露）
- timeout_or_budget: 0；原因分布 {}
- invalid_predictions: 0（违规 finding 不丢弃、计 FP）
- dedup_dropped: 0，原因分布 {}
- Schema 结构化任务数: 28；首次合法: 28；最终合法: 28；重试后合法: 0；最终仍非法: 0
- Schema 合法率（首次/最终）: 1.0000 / 1.0000（本次 agent 模式由离线确定性 stub 驱动，结果仅验证端到端链路，不代表真实模型表现。 Schema 合法率按任务级统计（Planner 与每个 Reviewer 批次各计 1 个任务，最多 1 次重试）。）
- Schema 失败原因分布: {}；Top: []

## 6. 延迟与成本

- 计时范围: 逐 case 计时（agent 全链路：规则候选 + Planner + Reviewer/Verifier + Reporter，含结构化重试；不含数据集加载与报告写出）。
- P50 / P95: 126.322 ms / 147.476 ms（nearest-rank）
- 延迟原始样本 (ms): [139.5448, 119.1638, 120.1519, 137.3566, 123.3687, 119.552, 123.7421, 147.4763, 130.3451, 136.5935, 121.5766, 143.3473, 122.6831, 126.3222, 177.1481, 128.1755, 122.4557, 121.315, 125.1846, 133.9622, 141.9244, 133.5603, 129.5709, 126.2899]
- 失败 case 耗时 (ms): []；失败率: 0.0000
- 失败率 >5% 幸存者偏差提示: 否
- 墙钟耗时: 3150.852 ms
- 总成本: 0.0000 CNY；单 case 均值: 0.0000 CNY；单 case 最大: 0.0000 CNY
- token_in / token_out / LLM calls: 0 / 0 / 28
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
- agent 模式 Schema 合法率按任务级统计（Planner 与每个 Reviewer 批次分别计 1 个结构化任务，最多 1 次重试）；本次任务数=28，首次合法=28，最终合法=28。`dropped_by_verifier` 的 finding 不计 FP，但在 diagnostics 中披露数量与原因分布。
- 受控基准集正样本为合成补丁，不包含真实 PR 正例；agent 模式在该基准集上的指标只反映受控分布，不等同于真实仓库泛化效果。
- 延迟统计覆盖完整 agent 流水线（规则候选 + Planner + Reviewer/Verifier 重试 + Reporter）的本地逐 case 耗时；离线 stub 不包含真实网络调用耗时，真实 LLM 运行还会受网络与模型排队影响。
- 当前为 Phase 3 agent 端到端联调/迭代结果；离线 stub 仅验证管线与契约，不替代真实模型验收结论。
- 主口径目标核对使用 `real-only`；`with-synthetic` 同时展示供对照。Schema 最终合法率目标按全部结构化任务（all_structured_tasks）核对。
- 本 split 含 14 条 synthetic 样本；`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。

## 10. 附录

- run_id: `20261221T014345Z-val-agent-85e70104`；每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。
- 复现说明: agent 模式可用 CLI `eval --mode agent --agent-backend offline|live` 及相同数据集/split 复现；离线 stub 不调用真实模型；test split 仅在候选冻结后按预算运行。
- 逐 case 摘要:

| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| v-neg-01 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 139.545 |
| v-neg-02 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 119.164 |
| v-neg-03 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 120.152 |
| v-neg-04 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 137.357 |
| v-neg-05 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 123.369 |
| v-neg-06 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 119.552 |
| v-neg-07 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 123.742 |
| v-neg-08 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 147.476 |
| v-neg-09 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 130.345 |
| v-neg-10 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 136.594 |
| v-pos-01 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 121.577 |
| v-pos-02 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 143.347 |
| v-pos-03 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 122.683 |
| v-pos-04 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 126.322 |
| v-pos-05 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 177.148 |
| v-pos-06 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 128.176 |
| v-pos-07 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 122.456 |
| v-pos-08 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 121.315 |
| v-pos-09 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 125.185 |
| v-pos-10 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 133.962 |
| v-pos-11 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 141.924 |
| v-pos-12 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 133.560 |
| v-pos-13 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.571 |
| v-pos-14 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 126.290 |
