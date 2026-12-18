# RepoGuard 评测目录

本目录用于存放评测数据集与报告；口径唯一来源是 [`docs/eval-rubric.md`](../docs/eval-rubric.md) v0.1。

## 当前进度（Phase 1 T1-2 / T1-3）

已实现评测底座（T1-2）：

- `src/repoguard/eval/dataset.py`：JSONL case 加载与严格校验（字段、枚举、标签、diff hash、split 泄漏、manifest hash）。
- `src/repoguard/eval/matcher.py`：finding 归一化、fingerprint/结构去重、±2 行扩展一对一贪心匹配。
- `src/repoguard/eval/metrics.py`：micro/macro F1、严重问题召回、误报占比、负样本触发率、nearest-rank P50/P95。
- `src/repoguard/eval/runner.py`、`report.py`：`rules` 模式 runner 与 JSON/Markdown 报告。
- `src/repoguard/cli.py`：`repoguard eval` 命令。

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
- 规则引擎与 12 条规则（T1-5）当前状态见下文更新；`tests/fixtures/eval` 仍是验证匹配器/指标口径的最小 fixture，**不是基准集**。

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

# 4) 运行规则基线（T1-5 接入规则引擎后；--split 用 val 做日常评估）
repoguard eval --dataset eval/cases.jsonl --split val --mode rules \
  --output eval/reports/rules-v0-val.json \
  --markdown-output eval/reports/rules-v0-val.md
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

# 不提供预测：规则引擎接入后使用规则候选（T1-5 前为 empty）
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
