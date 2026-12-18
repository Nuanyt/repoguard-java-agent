# RepoGuard 评测目录

本目录用于存放评测数据集与报告；口径唯一来源是 [`docs/eval-rubric.md`](../docs/eval-rubric.md) v0.1。

## 当前进度（Phase 1 T1-2）

已实现评测底座：

- `src/repoguard/eval/dataset.py`：JSONL case 加载与严格校验（字段、枚举、标签、diff hash、split 泄漏、manifest hash）。
- `src/repoguard/eval/matcher.py`：finding 归一化、fingerprint/结构去重、±2 行扩展一对一贪心匹配。
- `src/repoguard/eval/metrics.py`：micro/macro F1、严重问题召回、误报占比、负样本触发率、nearest-rank P50/P95。
- `src/repoguard/eval/runner.py`、`report.py`：`rules` 模式 runner 与 JSON/Markdown 报告。
- `src/repoguard/cli.py`：`repoguard eval` 命令。

尚未完成（后续任务）：

- 规则引擎与 12 条规则实现（T1-5）尚未接入；当前 `eval --mode rules` 默认预测为空集合（`prediction_source="empty"`），仅用于验证 harness 可运行。
- 50 条基准集（T1-3）尚未建立；`tests/fixtures/eval` 是用于验证匹配器/指标口径的最小合成 fixture，**不是基准集，数字不得对外引用**。
- `--predictions` 是离线回放/fixture 校验入口，用于在规则引擎完成前验证手算结果，不代表真实规则或 Agent 表现。

## 使用方式

```bash
# 运行最小 fixture（合成回放，手算结果 TP/FP/FN = 2/2/1，P=0.5，R=2/3，F1=4/7）
repoguard eval \
  --dataset tests/fixtures/eval/cases.jsonl \
  --split dev \
  --mode rules \
  --predictions tests/fixtures/eval/predictions.jsonl \
  --output eval/reports/rules-fixture-dev.json \
  --markdown-output eval/reports/rules-fixture-dev.md

# 不提供预测：验证 rules 模式空预测可运行（prediction_source="empty"）
repoguard eval --dataset tests/fixtures/eval/cases.jsonl --split dev --mode rules
```

省略 `--output` 时，JSON 报告打印到 stdout（stdout 不混入日志；stderr 只输出错误或写文件提示）。参数错误退出码 2，处理错误退出码 1。

## 数据集约定

- `cases.jsonl` 每行一个 case，字段严格为：
  `id, repo_url, pr, base_sha, head_sha, diff_path, diff_hash, split, kind, source, tags, annotation_version, annotator, reviewer, labels, notes`。
- `kind=positive` 需 1–2 条 label；`kind=negative` 必须 `labels=[]`。
- `source=hard-negative` 必须带 `tags` 中的 `"hard-negative"` 且 `notes` 写明安全依据。
- `diff_path` 相对数据集目录，复用 `ingest.guards.canonical_repo_path` 做防穿越校验；`diff_hash` 必须等于 `sha256:<文件字节 sha256>`。
- label 的 `line_start` 必须落在 diff 的新增/修改行（`+` 行），`line_end <= 该文件 diff 新侧最大行号`，severity 等于规则默认级别，source 等于 case.source。
- 同一 `(repo_url, pr)`、同一 `(repo_url, base_sha, head_sha)`、同一 `diff_hash` 不允许跨 split 出现。

### split_manifest_hash

- 取该 split 所有 case，按 `id` 升序排序。
- 每条 case 用 canonical JSON 序列化：键按字典序排序、UTF-8、无多余空白（`json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`），每行以 `\n` 结尾；空 split 为 0 字节。
- 对该字节串取 sha256，格式为 `sha256:<64hex>`；报告 `metadata.split_manifest_hash` 记录该值。

## 去重与匹配摘要

- 去重（匹配前）：
  1. 相同 fingerprint（显式 `fingerprint`，或 `sha256(rule_id|file_path|start-end|归一化 evidence)`）只保留优先级最高者。
  2. 位置合法的 finding 中，同 `(file_path, rule_id)` 行区间闭区间精确相交只保留优先级最高者；不同 rule_id 不去重。
  - 优先级：confidence 降序 → severity 降序 → file_path 升序 → line_start 升序 → line_end 升序 → fingerprint 升序。
  - 被去重掉的 finding 不计 FP，在报告 `diagnostics.dedup_dropped` 中保留原因。
- 位置非法 finding（非法路径、文件不在 diff、行区间非法/越界、主区间不含新增行、schema 非法）**不丢弃**：计 FP 且计入 `invalid_predictions`。
- 匹配条件：file_path 规范化后大小写敏感相同、rule_id 相同、severity 等于规则默认级别、finding 扩展区间 `[line_start-2, line_end+2]` 与 label 有交集，且 finding 原始主区间与新增行有交集。
- 一对一贪心：finding 按优先级排序后，选择未匹配 label 中扩展重叠行数最多 → `|f.line_start - l.line_start|` 最小 → label.line_start 最小 → label_id 字典序最小。
- `rules` 模式：finding 由规则候选直接转换（`source="rule"`、`confidence=1.0`、severity 为规则默认级别、`status="open"`）。

## 报告结构（JSON）

顶层：`schema_version="eval-report-0.1"`、`run_id`、`created_at`、`metadata`、`data_summary`、`scopes`、`targets`、`diagnostics`、`latency`、`cost`、`failure_analysis`、`cases`、`limitations`、`human_adoption`、`appendix`。

- `scopes` 同时给出 `real_only`（主口径）与 `with_synthetic`（全量口径），各含 `summary` 与 12 条规则的 `by_rule` 明细。
- 无标签规则在逐规则明细中 Precision/Recall/F1 记 `null`（Markdown 显示 `N/A`），不参与 Macro F1；仍保留 FP 与负样本 FP 计数。
- `rules` 模式 Schema 合法率、`dropped_by_verifier`、token/LLM 成本记 `null`/0，不按 100% 填充。
- `cases` 保存每个 case 的原始预测、去重丢弃记录、finding 结果、label 结果与匹配明细，可追溯到原始输入。
