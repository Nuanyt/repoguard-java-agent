# RepoGuard 评测报告

- run_id: `20261221T014353Z-test-agent-c04f7ed1`
- 生成时间: `2026-12-21T01:43:53Z`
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
| annotation_version | benchmark-v0.1, benchmark-v1.0 |
| 数据集路径 | eval\cases_v1.jsonl |
| 数据集 hash | sha256:256e92090215a5c86018f57a9d21abb2cf0dc2fde5a4220d4ca97cfcd715ae52 |
| split | test |
| split_manifest_hash | sha256:aa3909af7e6329f8610cfb515e2b71699b620df5bb2cce901e975a3aba257957 |
| 价格表版本 | N/A |

## 2. 数据说明

- 本 split 共 24 条 case：正样本 14 条、负样本 10 条、标签 19 条；synthetic 样本 14 条。
- source 分布: {"hard-negative": 10, "synthetic": 14}
- tag 分布: {"after-commit-evict": 1, "batch-query": 1, "cache-aside": 1, "cache-consistency": 2, "check-then-insert": 1, "custom-checked-exception": 1, "executors-factory": 1, "final-private": 1, "fixed-owner": 1, "global-long-to-string": 1, "hard-negative": 10, "kafka": 1, "kafka-no-idempotency": 1, "long-id-json": 1, "loop": 1, "loop-n-plus-one": 1, "lua-safe-unlock": 2, "missing-evict": 1, "mq-idempotency": 2, "n-plus-one": 1, "natural-idempotent": 2, "no-ttl": 1, "null-sentinel-and-lock": 1, "rabbit": 1, "rabbit-no-idempotency": 1, "redis-lock": 2, "rule:CA-001": 2, "rule:CA-002": 2, "rule:CA-003": 3, "rule:CC-001": 2, "rule:CC-002": 1, "rule:LK-001": 4, "rule:MB-001": 2, "rule:MB-002": 2, "rule:MQ-001": 4, "rule:SE-001": 2, "rule:TX-001": 1, "rule:TX-002": 1, "virtual-thread-injected-bean": 1, "whitelist-parameter": 1, "write-before-db": 1, "xml-multiple-injections": 1}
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
| 失败 case 数 / 总 case 数 | 0 / 10 |
| Schema 最终合法率 | N/A |
| P50 / P95 延迟 (ms) | 124.548 / 146.084 |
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
| 失败 case 数 / 总 case 数 | 0 / 24 |
| Schema 最终合法率 | 1.0000 |
| P50 / P95 延迟 (ms) | 124.548 / 146.084 |
| 单 case 平均成本 (CNY) | 0.0000 |

### 目标核对（主口径 real-only）

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| 严重问题召回 | ≥ 0.8500 | N/A | N/A |
| F1（micro，主指标） | ≥ 0.7000 | N/A | N/A |
| 误报占比 FP/(TP+FP) | ≤ 0.1500 | N/A | N/A |
| P95 延迟 (ms) | ≤ 30000 | 146.0843 | 达标 |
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
| TX-001 | transaction | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| TX-002 | transaction | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-001 | persistence | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MB-002 | persistence | CRITICAL | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CA-001 | cache | MEDIUM | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-002 | cache | MEDIUM | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | N/A | 0 |
| CA-003 | cache | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| LK-001 | lock | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| MQ-001 | messaging | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-001 | concurrency | HIGH | 2 | 2 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
| CC-002 | concurrency | HIGH | 1 | 1 | 0 | 0 | 1.0000 | 1.0000 | 1.0000 | 是 | 1.0000 | 0 |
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
- P50 / P95: 124.548 ms / 146.084 ms（nearest-rank）
- 延迟原始样本 (ms): [118.6595, 125.1697, 122.6406, 132.3272, 121.4506, 128.3225, 117.5388, 115.3936, 122.0727, 162.4701, 146.0843, 142.0523, 114.245, 124.5477, 125.6104, 129.7793, 130.1719, 123.5986, 123.9345, 125.7001, 129.1583, 126.9085, 121.7001, 115.3671]
- 失败 case 耗时 (ms): []；失败率: 0.0000
- 失败率 >5% 幸存者偏差提示: 否
- 墙钟耗时: 3044.941 ms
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
- 本次在 `test` split 上运行；按 rubric，test 仅允许在候选版本冻结后按预算评估，若尚未冻结/编号留档则结果仅作探索性参考。
- 本 split 含 14 条 synthetic 样本；`real-only` 与 `with-synthetic` 的差异仅来自 synthetic 样本。

## 10. 附录

- run_id: `20261221T014353Z-test-agent-c04f7ed1`；每次评测应独立编号留档；本 JSON 包含原始预测、去重记录与逐 case 匹配明细。
- 复现说明: agent 模式可用 CLI `eval --mode agent --agent-backend offline|live` 及相同数据集/split 复现；离线 stub 不调用真实模型；test split 仅在候选冻结后按预算运行。
- 逐 case 摘要:

| case_id | kind | source | 标签数 | TP | FP | FN | invalid | 负样本触发 | failed | latency_ms |
|---|---|---|---|---|---|---|---|---|---|---|
| t-neg-01 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 118.660 |
| t-neg-02 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 125.170 |
| t-neg-03 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 122.641 |
| t-neg-04 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 132.327 |
| t-neg-05 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 121.451 |
| t-neg-06 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 128.322 |
| t-neg-07 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 117.539 |
| t-neg-08 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 115.394 |
| t-neg-09 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 122.073 |
| t-neg-10 | negative | hard-negative | 0 | 0 | 0 | 0 | 0 | 否 | 否 | 162.470 |
| t-pos-01 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 146.084 |
| t-pos-02 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 142.052 |
| t-pos-03 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 114.245 |
| t-pos-04 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 124.548 |
| t-pos-05 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 125.610 |
| t-pos-06 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 129.779 |
| t-pos-07 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 130.172 |
| t-pos-08 | positive | synthetic | 2 | 2 | 0 | 0 | 0 | 否 | 否 | 123.599 |
| t-pos-09 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 123.934 |
| t-pos-10 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 125.700 |
| t-pos-11 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 129.158 |
| t-pos-12 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 126.908 |
| t-pos-13 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 121.700 |
| t-pos-14 | positive | synthetic | 1 | 1 | 0 | 0 | 0 | 否 | 否 | 115.367 |
