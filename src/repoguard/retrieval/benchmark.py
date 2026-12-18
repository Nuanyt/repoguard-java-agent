"""val 上 BM25 检索对照记录（T2-3）。

用 val case 的 diff head 侧重构最小仓库，比较：
- ``bm25_global``：全语料 BM25 top-k；
- ``bm25_metadata_path``：带 metadata 过滤（限定到 label 所在文件）的 BM25 top-k。

本记录用于决定是否启用向量检索；当前不实现/不启用向量后端，避免无依据堆砌。
注意：v0 基准集为合成受控补丁，且语料仅由 diff head 重构，不代表真实仓库全量检索效果。
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..eval.dataset import Case, load_dataset
from ..index import build_index
from ..models import RULE_CATALOG
from .bm25 import BM25Retriever
from .vector import vector_retrieval_status

SCHEMA_VERSION = "retrieval-eval-0.1"
DEFAULT_K = 5


def _reconstruct_case_repo(case: Case, root: Path) -> None:
    for diff_file in case.diff.files:
        if diff_file.new_path is None:
            continue
        max_line = diff_file.max_new_line
        if max_line <= 0:
            continue
        lines = [""] * max_line
        for hunk in diff_file.hunks:
            for diff_line in hunk.lines:
                if diff_line.new_line is not None and 1 <= diff_line.new_line <= max_line:
                    lines[diff_line.new_line - 1] = diff_line.content
        target = root / Path(*diff_file.new_path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _label_query(case: Case, rule_id: str, evidence: str) -> str:
    spec = RULE_CATALOG.get(rule_id)
    tags = " ".join(tag for tag in case.tags if not tag.startswith("rule:"))
    parts = [rule_id]
    if spec is not None:
        parts.append(spec.category)
    if tags:
        parts.append(tags)
    if evidence:
        parts.append(evidence)
    return " ".join(parts)


def _first_hit_rank(hits, path: str, line_start: int, line_end: int) -> int | None:
    for hit in hits:
        chunk = hit.chunk
        if chunk.path == path and chunk.line_start <= line_end and line_start <= chunk.line_end:
            return hit.rank
    return None


def _metrics(ranks: list[int | None], k: int) -> dict[str, float]:
    total = len(ranks)
    if total == 0:
        return {"recall@1": 0.0, "recall@3": 0.0, f"recall@{k}": 0.0, "mrr": 0.0}
    recall_1 = sum(1 for rank in ranks if rank is not None and rank <= 1) / total
    recall_3 = sum(1 for rank in ranks if rank is not None and rank <= 3) / total
    recall_k = sum(1 for rank in ranks if rank is not None and rank <= k) / total
    mrr = sum((1.0 / rank) for rank in ranks if rank is not None) / total
    return {
        "recall@1": round(recall_1, 4),
        "recall@3": round(recall_3, 4),
        f"recall@{k}": round(recall_k, 4),
        "mrr": round(mrr, 4),
    }


def build_bm25_val_report(
    dataset_path: str | Path = "eval/cases.jsonl",
    *,
    split: str = "val",
    k: int = DEFAULT_K,
    code_version: str = "unknown",
    generated_at: str | None = None,
) -> dict[str, Any]:
    if not isinstance(k, int) or isinstance(k, bool) or not 1 <= k <= 20:
        raise ValueError("k must be an integer between 1 and 20")
    started = time.perf_counter()
    dataset = load_dataset(dataset_path)
    cases = dataset.cases_for_split(split)
    if not cases:
        raise ValueError(f"split {split!r} contains no cases")

    global_ranks: list[int | None] = []
    filtered_ranks: list[int | None] = []
    case_reports: list[dict[str, Any]] = []
    positive_cases = 0
    negative_cases = 0
    label_total = 0

    with tempfile.TemporaryDirectory(prefix="repoguard-retrieval-val-") as temp_dir:
        temp_root = Path(temp_dir)
        for case in cases:
            case_repo = temp_root / case.id
            case_repo.mkdir(parents=True, exist_ok=True)
            _reconstruct_case_repo(case, case_repo)
            index = build_index(case_repo, cache_dir=temp_root / f"{case.id}-cache")
            retriever = BM25Retriever.from_index(index)

            if case.kind == "positive":
                positive_cases += 1
            else:
                negative_cases += 1
            labels_report: list[dict[str, Any]] = []
            for label in case.labels:
                label_total += 1
                query = _label_query(case, label.rule_id, label.evidence)
                global_hits = retriever.search(query, k=k)
                filtered_hits = retriever.search(query, k=k, path=label.file_path)
                global_rank = _first_hit_rank(
                    global_hits, label.file_path, label.line_start, label.line_end
                )
                filtered_rank = _first_hit_rank(
                    filtered_hits, label.file_path, label.line_start, label.line_end
                )
                global_ranks.append(global_rank)
                filtered_ranks.append(filtered_rank)
                labels_report.append(
                    {
                        "rule_id": label.rule_id,
                        "file_path": label.file_path,
                        "line_start": label.line_start,
                        "line_end": label.line_end,
                        "query": query[:300],
                        "bm25_global_rank": global_rank,
                        "bm25_metadata_path_rank": filtered_rank,
                        "top_global_refs": [hit.ref for hit in global_hits[:k]],
                        "top_metadata_path_refs": [hit.ref for hit in filtered_hits[:k]],
                    }
                )
            case_reports.append(
                {
                    "case_id": case.id,
                    "kind": case.kind,
                    "source": case.source,
                    "tags": list(case.tags),
                    "chunk_count": len(retriever.chunks),
                    "labels": labels_report,
                }
            )

    report = {
        "schema_version": SCHEMA_VERSION,
        "metadata": {
            "split": split,
            "dataset_hash": dataset.dataset_hash,
            "split_manifest_hash": dataset.manifest_hash(split),
            "code_version": code_version,
            "generated_at": generated_at
            or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "retriever": "BM25Plus (rank-bm25) + metadata path filter",
            "chunking": {"max_chunk_lines": 35, "overlap": 8},
            "query_source": "rule_id + tags + rule category + label evidence (candidate evidence proxy)",
            "corpus": "head-side files reconstructed from each case diff into an isolated mini repo",
            "k": k,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
        },
        "summary": {
            "case_count": len(cases),
            "positive_case_count": positive_cases,
            "negative_case_count": negative_cases,
            "positive_label_count": label_total,
            "variants": {
                "bm25_global": _metrics(global_ranks, k),
                "bm25_metadata_path": _metrics(filtered_ranks, k),
            },
            "comparison_note": (
                "metadata path filter 将检索限定到候选所在文件；val v0 为合成受控补丁，"
                "该记录仅作为 BM25 基线，不构成真实仓库泛化结论。"
            ),
        },
        "vector_decision": {
            **vector_retrieval_status(),
            "baseline_variant": "bm25_global",
            "baseline_metrics": _metrics(global_ranks, k),
        },
        "cases": case_reports,
        "limitations": [
            "v0 val 为合成受控 diff；语料仅由 diff head 重构，没有完整真实仓库上下文。",
            "BM25 查询使用 label evidence 作为候选证据代理；Phase 3 将使用规则候选真实 evidence 复测。",
            "向量检索未启用：尚未接入 embedding 后端，也没有证据表明相对 BM25 有检索或最终 F1 增益。",
        ],
    }
    return report


def render_retrieval_markdown(report: dict[str, Any]) -> str:
    meta = report["metadata"]
    summary = report["summary"]
    variants = summary["variants"]
    k = meta["k"]
    lines = [
        f"# RepoGuard BM25 检索对照记录（{meta['split']}）",
        "",
        f"- 数据集：`{meta['split']}`，dataset hash `{meta['dataset_hash']}`",
        f"- 生成时间：{meta['generated_at']}",
        f"- 代码版本：`{meta['code_version']}`",
        f"- 检索器：{meta['retriever']}；chunk 切分 {meta['chunking']['max_chunk_lines']} 行 / overlap {meta['chunking']['overlap']}",
        f"- 查询来源：{meta['query_source']}",
        f"- 语料：{meta['corpus']}",
        "",
        "## 结果汇总",
        "",
        f"- case：{summary['case_count']}（正样本 {summary['positive_case_count']} / 负样本 {summary['negative_case_count']}），正样本标签 {summary['positive_label_count']}",
        f"- top-k：k = {k}",
        "",
        "| 变体 | Recall@1 | Recall@3 | Recall@k | MRR |",
        "|---|---:|---:|---:|---:|",
    ]
    for name in ("bm25_global", "bm25_metadata_path"):
        metrics = variants[name]
        lines.append(
            f"| {name} | {metrics['recall@1']:.4f} | {metrics['recall@3']:.4f} | "
            f"{metrics[f'recall@{k}']:.4f} | {metrics['mrr']:.4f} |"
        )
    decision = report["vector_decision"]
    lines.extend(
        [
            "",
            "## 向量检索决策",
            "",
            f"- 状态：`enabled={decision['enabled']}`，`implemented={decision['implemented']}`",
            f"- 决策：`{decision['decision']}`",
            f"- 原因：{decision['reason']}",
            "",
            "## 边界说明",
            "",
        ]
    )
    for item in report["limitations"]:
        lines.append(f"- {item}")
    lines.extend(["", "## 逐 case 明细", ""])
    for case in report["cases"]:
        lines.append(f"### {case['case_id']}（{case['kind']}，chunks={case['chunk_count']}）")
        lines.append("")
        if not case["labels"]:
            lines.append("- 负样本无标签；仅参与语料构建。")
        for label in case["labels"]:
            lines.append(
                f"- `{label['rule_id']}` `{label['file_path']}:{label['line_start']}-{label['line_end']}`："
                f"global rank={label['bm25_global_rank']}，metadata-path rank={label['bm25_metadata_path_rank']}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run RepoGuard BM25 retrieval evaluation on a split.")
    parser.add_argument("--dataset", default="eval/cases.jsonl")
    parser.add_argument("--split", default="val")
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    parser.add_argument("--code-version", default="unknown")
    parser.add_argument("--output", default=None)
    parser.add_argument("--markdown-output", default=None)
    args = parser.parse_args(argv)

    report = build_bm25_val_report(
        args.dataset,
        split=args.split,
        k=args.k,
        code_version=args.code_version,
    )
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json_text, encoding="utf-8", newline="\n")
    else:
        print(json_text, end="")
    if args.markdown_output:
        md_output = Path(args.markdown_output)
        md_output.parent.mkdir(parents=True, exist_ok=True)
        md_output.write_text(render_retrieval_markdown(report), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
