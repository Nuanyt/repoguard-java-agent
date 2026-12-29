# RepoGuard 评测目录

本目录用于存放评测数据集与报告；口径唯一来源是 [`docs/eval-rubric.md`](../docs/eval-rubric.md) v0.1。

## 基准集 v1.0（T5-6，2026-12-21，120 条）/ 报告 v2

- 主文件：`eval/cases_v1.jsonl`、`eval/freeze_v1.json`、`eval/annotations/double_annotation_v1.jsonl`；新增 diff 在 `eval/diffs/v1/`，v0 既有 diff 沿用。
- 规模：**120 条**（70 正 / 50 负，82 个标签），6:2:2 切分为 **dev 72 / val 24 / test 24**；**5 个仓库**、**60 个合成 PR 切片组**；12 条规则在三个 split 均有标签覆盖；双标 24 条（20%）。
- test 24 条来自 2 个留出仓库（RuoYi-Vue / SpringBoot-Shiro-Vue，各 12 条），其中 10 条继承 v0 冻结 test 的 diff/标签/来源，14 条为 v1 新增；test 在运行评估前冻结于 `eval/freeze_v1.json`（hash 与 manifest 见该文件）。
- 规则基线与离线 Agent（dev/val/test，`with_synthetic`，冻结 test 后评估）：

| split | 模式 | TP / FP / FN | F1 / Severe Recall | Schema 首次 / 最终 | 结构化任务 | 降级 / 丢弃 / 超时 | P95 (ms) |
|---|---|---:|---:|---:|---:|---|---:|
| dev (72) | rules | 46 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / N/A / 0 | 1.18 |
| dev (72) | agent-offline-stub | 46 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 84 | 0 / 0 / 0 | 148.75 |
| val (24) | rules | 17 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / N/A / 0 | 1.39 |
| val (24) | agent-offline-stub | 17 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 28 | 0 / 0 / 0 | 147.48 |
| test (24) | rules | 19 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / N/A / 0 | 2.20 |
| test (24) | agent-offline-stub | 19 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 28 | 0 / 0 / 0 | 146.08 |

- 报告落盘：`eval/reports/rules-v1-{dev,val,test}.{json,md}`、`eval/reports/agent-offline-v1-{dev,val,test}.{json,md}`；完整分析与 V1 目标线核对见 [`docs/eval-report-v2.md`](../docs/eval-report-v2.md)。
- **重要限制（如实说明）**：v1 的 70 条正样本仍全部是按 `docs/rules.md` v0.1 构造的**受控合成 diff**（`source="synthetic"`），`pr` 是 2 条/组的合成切片编号而非真实 GitHub PR；`real_only` 主口径仍无正例标签（正向指标 N/A）。Agent 运行使用确定性离线 stub（`prediction_source=agent_offline_stub`，0 token/0 成本），不是真实 LLM 指标；当前未配置真实 LLM Key，V1 真实模型目标线仍未验证。离线 100% 只说明规则引擎、Agent 链路、Schema 契约与评测聚合在受控分布上可复现，不能外推真实 PR 效果。
- 复现 v1（Git Bash）：

```bash
# 校验 v1 数据集 + 冻结清单 + 双标记录（离线单测）
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/unit/test_eval_benchmark_v1.py -q

# 规则基线 / 离线 agent（test 已冻结，开发期只跑 dev/val）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases_v1.jsonl --split val --mode rules \
  --output eval/reports/rules-v1-val.json --markdown-output eval/reports/rules-v1-val.md
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases_v1.jsonl --split val --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v1-val.json --markdown-output eval/reports/agent-offline-v1-val.md

# Live 对比：同一 split 依次跑规则基线与真实 LLM Agent（需要 .env 中配置真实模型与 API Key）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval-compare \
  --dataset eval/cases_v1.jsonl --split val --max-findings 10 \
  --max-cost-cny 1 --output-dir eval/reports/live-compare
```

- Live 报告与口径说明见 [`docs/live-eval-v1.md`](../docs/live-eval-v1.md)；`eval-compare` 同时输出 `comparison.{json,md}`、`rules-report.json` 与 `agent-live-report.json`，所有指标可追溯到原始子报告。

## v0 历史记录（T1-2 ~ T1-5，Phase 2 T2-1 ~ T2-4，Phase 3 T3-1 ~ T3-6，T5-5 前）

已实现评测底座（T1-2）：

- `src/repoguard/eval/dataset.py`：JSONL case 加载与严格校验（字段、枚举、标签、diff hash、split 泄漏、manifest hash）。
- `src/repoguard/eval/matcher.py`：finding 归一化、fingerprint/结构去重、±2 行扩展一对一贪心匹配。
- `src/repoguard/eval/metrics.py`：micro/macro F1、严重问题召回、误报占比、负样本触发率、nearest-rank P50/P95。
- `src/repoguard/eval/runner.py`、`report.py`：`rules` 模式 runner 与 JSON/Markdown 报告。
- `src/repoguard/cli.py`：`repoguard eval` 命令；未传 `--predictions` 时默认使用内置 T1-5 规则引擎，传入时优先按文件回放。

已实现最小 Java AST 工具（T1-4）：

- `src/repoguard/index/java_ast.py`：基于 tree-sitter-java 的容错 AST 解析，提取类型/字段/方法/注解/调用/循环/try-catch-throw，解析失败降级为空结构并保留诊断，不执行用户代码。
- `fixtures/java-fixture-repo/`：最小 Spring Boot 风格 fixture 仓库，已覆盖 12 条规则各至少 1 个正例；`tests/snapshots/java_ast/` 保存 3 个基础文件快照。

已实现 12 条纯规则引擎（T1-5）：

- `src/repoguard/rules/`：`base.py`（Candidate/FileContext/RuleContext 与 head 侧重构）、`transaction.py`（TX-001/TX-002）、`mybatis.py`（MB-001/MB-002）、`cache.py`（CA-001/CA-002/CA-003）、`lock_mq.py`（LK-001/MQ-001）、`concurrency.py`（CC-001/CC-002）、`serialization.py`（SE-001）、`engine.py`（注册、排序、确定性去重与 Prediction 转换）。
- 规则为纯确定性函数：不调用 LLM、不访问网络；候选主区间严格落在 head 侧新增/修改行。
- `tests/unit/test_rules.py`：每条规则至少 3 正例 + 3 反例，覆盖 hard negative 模式、跨文件上下文、fixture 仓库 12 条规则全覆盖、输出契约与确定性。

基准集 v0 已建立（T1-3，2026-12-18 冻结）：

| 项目 | 数量 |
|---|---:|
| 总 case | 50 |
| 正样本 / 负样本 | 30 / 20 |
| 标签总数 | 37（12 条规则全部覆盖） |
| dev / val / test | 30 / 10 / 10 |
| 正样本分布 | dev 18 / val 6 / test 6 |
| 负样本分布 | dev 12 / val 4 / test 4 |
| 双标记录 | 10 条（20%） |

- 主文件：`eval/cases.jsonl`、`eval/diffs/*.diff`、`eval/freeze_v0.json`。
- 双标记录：`eval/annotations/double_annotation_v0.jsonl`。
- **重要限制（如实说明）**：v0 的 30 条正样本均为按 `docs/rules.md` v0.1 构造的受控合成 diff（`source="synthetic"`），负样本为 19 条 hard negative + 1 条 synthetic-negative；没有真实 `bugfix-revert` / `real-pr` 正样本。因此 `real_only` 主口径在 v0 上只有负样本、没有正标签，正指标应看 `with_synthetic`，且不能把 v0 数字写成真实 PR 泛化能力。test 10 条使用留出仓库（RuoYi-Vue / SpringBoot-Shiro-Vue）来源与固定 commit 归属记录，但同样是合成受控补丁，冻结前未用于规则调参。
- 双标由两遍独立 AI 标注完成（`ai-assistant-pass-a` 与 `ai-rubric-crosscheck-pass-b`），尚无人工复核；对外引用前应做人工抽检。
- `tests/fixtures/eval` 仍是验证匹配器/指标口径的最小 fixture，**不是基准集**。

### Rules 模式基线结果（T1-5，2026-12-18）

使用同一冻结基准集与匹配口径运行 `--mode rules`（无 LLM、无人工后处理）：

| split | scope | TP / FP / FN | Precision | Recall | F1 | Severe Recall | 负样本触发率 |
|---|---|---|---:|---:|---:|---:|---:|
| dev | with_synthetic | 19 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 |
| val | with_synthetic | 8 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 |
| test（冻结后一次性评估） | with_synthetic | 10 / 0 / 0 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.0000 |

- `real_only` 口径在这三个 split 上均只有负样本、没有正例标签，因此 Precision/Recall/F1/Severe Recall 为 `N/A`，负样本触发率为 0。
- **结论边界**：以上 100% 结果来自 v0 的 50 条受控合成补丁（规则与样本均按 `docs/rules.md` v0.1 构造，分布高度匹配），只用于验证规则引擎、评测 harness 与匹配口径可跑通，**不能代表真实 PR 泛化能力，不可作为简历/对外声称的最终效果**；真实效果需要后续真实 PR 样本与 Agent/Reviewer 消融验证。
- 报告落盘：`eval/reports/rules-v0-dev.{json,md}`、`eval/reports/rules-v0-val.{json,md}`、`eval/reports/rules-v0-test.{json,md}`。

### BM25 检索对照记录（T2-3，val）

T2-3 在 val split（10 cases：6 正 / 4 负，8 个正样本标签）上建立 BM25 检索基线；**未使用 test split 调参**。语料由每个 case diff 的 head 侧重构为隔离的小型仓库，按 35 行 / overlap 8 切块（方法、类型、XML statement、XML 片段、脱敏配置），查询词为 `rule_id + tags + rule category + label evidence`（候选 evidence 代理）。

| 变体 | Recall@1 | Recall@3 | Recall@5 | MRR |
|---|---:|---:|---:|---:|
| `bm25_global` | 0.8750 | 1.0000 | 1.0000 | 0.9375 |
| `bm25_metadata_path`（限定到候选所在文件） | 0.8750 | 1.0000 | 1.0000 | 0.9375 |

- 向量检索保持关闭：`vector_retrieval_status()` 返回 `enabled=false, implemented=false, decision="disabled_pending_val_evaluation"`，接口 `VectorBackend` 保留在 `src/repoguard/retrieval/vector.py`；在 BM25 基线证明有增益前不引入 embedding 后端。
- 配置切块只使用脱敏后的 `ConfigEntry`（例如 `[REDACTED]`），检索语料不包含配置原文中的凭据值。
- **结论边界**：val v0 为合成受控补丁，语料仅含 diff head 重建文件，查询使用 label evidence 代理；该记录只验证检索/打包链路与 BM25 基线，不代表完整真实仓库或 Phase 3 真实候选 evidence 的泛化效果。
- 报告落盘：`eval/reports/retrieval-bm25-val.{json,md}`。

### Agent 模式端到端（T3-6，2026-12-20，offline stub）

Phase 2/3 已接入 AST 索引/关系/BM25/只读 MCP 工具（T2-1~T2-4）与 LLM 适配、Planner、Reviewer、Verifier/降级、Reporter、端到端编排（T3-1~T3-6）。本次在 dev（30 条）+ val（10 条）运行 `--mode agent --agent-backend offline`，由**确定性离线 stub** 驱动（`prediction_source=agent_offline_stub`，不调用真实 LLM/网络，token/成本恒为 0）；**未运行 test 10 条**。

| split | 模式 | TP / FP / FN（with_synthetic） | F1 / Severe Recall | Schema 首次 / 最终 | 结构化任务 | 降级 / 丢弃 / 超时 | LLM calls | P95 延迟 |
|---|---|---|---:|---:|---:|---|---:|---:|
| dev | rules-only | 19 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / N/A / 0 | 0 | 1.20 ms |
| dev | agent-offline-stub | 19 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 36 | 0 / 0 / 0 | 36 | 164.09 ms |
| val | rules-only | 8 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / N/A / 0 | 0 | 2.15 ms |
| val | agent-offline-stub | 8 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 12 | 0 / 0 / 0 | 12 | 141.53 ms |

- 报告落盘：`eval/reports/agent-offline-v0-dev.{json,md}`、`eval/reports/agent-offline-v0-val.{json,md}`；错误分析与消融详见 [`eval/reports/agent-offline-v0-ablation.md`](reports/agent-offline-v0-ablation.md)。
- **结论边界**：这是链路/契约/评测聚合的离线联调，不是真实 LLM 指标。v0 正样本全部是按规则构造的受控合成补丁，离线 stub 直接消费规则候选并从上下文取引文，因此质量指标与 rules-only 相同，不能外推真实模型效果、成本或幻觉率；`real_only` 口径在 v0 上仍无真实正例（N/A）。真实模型验证需配置 `REPOGUARD_LLM_*` / `LLM_*` 后使用 `--agent-backend live`，按错误类型迭代。
- 50-case 门槛中 test 10 条按冻结规则在开发期未运行，需候选冻结后一次性评估（最多 2 次）；
- 单测覆盖报告 Schema/快照、去重/截断/降级可见、Planner/Reviewer 超时降级、Verifier 伪造引文丢弃披露、工具循环在隔离 workspace 上的执行。

## 基准集 v0 复现与校验

所有命令在仓库根目录、`.venv` 下执行（Git Bash 可加 `PYTHONUTF8=1`）：

```bash
# 1) 加载 50 条 case，校验字段、diff 解析、标签行号、diff_hash、split 泄漏与 manifest hash
PYTHONUTF8=1 .venv/Scripts/python.exe - <<'PY'
from repoguard.eval.dataset import load_dataset
d = load_dataset("eval/cases.jsonl")
print("cases:", len(d.cases), "dataset_hash:", d.dataset_hash)
for split in ("dev", "val", "test"):
    cases = d.cases_for_split(split)
    print(split, len(cases), "manifest:", d.manifest_hash(split))
PY

# 2) 对照冻结清单（eval/freeze_v0.json）检查数据集 hash、split manifest hash 与 test case 列表
PYTHONUTF8=1 .venv/Scripts/python.exe - <<'PY'
import json
from pathlib import Path
from repoguard.eval.dataset import load_dataset
freeze = json.loads(Path("eval/freeze_v0.json").read_text(encoding="utf-8"))
d = load_dataset("eval/cases.jsonl")
assert d.dataset_hash == freeze["dataset_hash"]
for split, expected in freeze["split_manifest_hashes"].items():
    assert d.manifest_hash(split) == expected, split
assert [c.id for c in d.cases_for_split("test")] == freeze["test_case_ids"]
print("freeze manifest OK")
PY

# 3) 检查双标记录数量（20% = 10/50）
PYTHONUTF8=1 .venv/Scripts/python.exe - <<'PY'
from pathlib import Path
rows = [line for line in Path("eval/annotations/double_annotation_v0.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
print("double-annotated cases:", len(rows), "ratio:", len(rows) / 50)
PY

# 4) 运行规则基线（T1-5 已接入内置规则引擎；日常调参只看 dev/val，test 冻结后一次性评估）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode rules \
  --output eval/reports/rules-v0-val.json \
  --markdown-output eval/reports/rules-v0-val.md

# 5) 生成 BM25 检索 val 对照记录（T2-3；不触碰 test）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard.retrieval.benchmark \
  --dataset eval/cases.jsonl --split val --k 5 \
  --code-version "<commit-or-dirty>" \
  --output eval/reports/retrieval-bm25-val.json \
  --markdown-output eval/reports/retrieval-bm25-val.md

# 6) 运行 agent 全链路（T3-6；offline 为确定性 stub 联调，live 需配置真实 LLM 环境变量）
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode agent --agent-backend offline \
  --output eval/reports/agent-offline-v0-val.json \
  --markdown-output eval/reports/agent-offline-v0-val.md

PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode agent --agent-backend live \
  --output <live-report.json> --markdown-output <live-report.md>
```

### 基准集数据约定与冻结

- 数据集字段、标签位置、`diff_hash`、split 泄漏与 `split_manifest_hash` 定义见下文“数据集约定”；`eval/freeze_v0.json` 记录 2026-12-18 冻结时的 dataset hash、三个 split 的 manifest hash 和 test case id 列表。
- 固定 test 在规则基线结果产出前冻结；调参/改规则只看 dev/val，不根据 test 错题逐条打补丁。改动任何 test case、diff 或标签都必须解除冻结并记录版本变更，不能继续沿用 `freeze_v0.json` 的 hash。
- 来源归属：正样本与负样本均为受控合成补丁，provenance 在每条 `notes` 与 `docs/dataset.md` / `THIRD_PARTY_NOTICES.md` 中记录固定 commit；不包含完整仓库或真实凭据。
- 双标流程：`eval/annotations/double_annotation_v0.jsonl` 保存 10 条双标记录的 A/B 两遍标签、是否一致、分歧与仲裁说明；`d-pos-10` 记录了一次 CA-001/CA-002 分歧及按 rubric 的仲裁结果。

## 使用方式（fixture 回放）

```bash
# 运行最小 fixture（合成回放，手算结果 TP/FP/FN = 2/2/1，P=0.5，R=2/3，F1=4/7）
repoguard eval \
  --dataset tests/fixtures/eval/cases.jsonl \
  --split dev \
  --mode rules \
  --predictions tests/fixtures/eval/predictions.jsonl \
  --output eval/reports/rules-fixture-dev.json \
  --markdown-output eval/reports/rules-fixture-dev.md

# 不提供预测：rules 模式使用内置 T1-5 规则引擎产出候选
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
- `agent` 模式以最终 `report.findings` 评分，新增/填充：`metadata.model`、`prompt_hash`（Planner+Reviewer 合成）、`price_table_version`；`diagnostics` 中的任务级 Schema 首次/最终合法率与失败原因分布（Planner + 每批 Reviewer，最多 1 次重试）、`degraded_runs`/原因、`dropped_by_verifier` 数量/原因/典型 case（不计 FP）、`timeout_or_budget`、`planner_sources`；`cost` 汇总 Planner+Reviewer+重试 token/成本；`cases[*].agent_stats` 保留逐 case 规划/结构化/丢弃/降级/审计明细；`failure_analysis` 增加 `verifier_dropped_typical`、`timeout_or_budget_typical`、`degraded_typical`。离线 stub 的 `prediction_source=agent_offline_stub` 会在 `limitations` 中显著标注「不是真实模型指标」。
- `cases` 保存每个 case 的原始预测、去重丢弃记录、finding 结果、label 结果与匹配明细，可追溯到原始输入。
