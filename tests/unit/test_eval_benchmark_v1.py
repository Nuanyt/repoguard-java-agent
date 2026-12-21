"""基准集 v1（T5-6，120 条扩容版）的加载、冻结清单、双标记录与回归校验。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from repoguard.eval.dataset import load_dataset
from repoguard.eval.report import render_markdown
from repoguard.eval.runner import run_rules_eval
from repoguard.rules import run_rules

ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = ROOT / "eval"
CASES = EVAL_DIR / "cases_v1.jsonl"
FREEZE = EVAL_DIR / "freeze_v1.json"
DOUBLE = EVAL_DIR / "annotations" / "double_annotation_v1.jsonl"

ALL_RULES = {
    "TX-001", "TX-002", "MB-001", "MB-002", "CA-001", "CA-002", "CA-003",
    "LK-001", "MQ-001", "CC-001", "CC-002", "SE-001",
}


def test_benchmark_v1_loads_with_expected_counts_splits_repos_and_rules():
    dataset = load_dataset(CASES)
    assert len(dataset.cases) == 120
    assert Counter(case.kind for case in dataset.cases) == {"positive": 70, "negative": 50}
    assert Counter(case.split for case in dataset.cases) == {"dev": 72, "val": 24, "test": 24}
    assert sum(len(case.labels) for case in dataset.cases) == 82
    assert all(1 <= len(case.labels) <= 2 for case in dataset.cases if case.kind == "positive")
    assert all(len(case.labels) == 0 for case in dataset.cases if case.kind == "negative")

    repos = {case.repo_url for case in dataset.cases}
    assert len(repos) == 5
    test_repos = {case.repo_url for case in dataset.cases if case.split == "test"}
    dev_val_repos = {case.repo_url for case in dataset.cases if case.split != "test"}
    assert test_repos == {
        "https://github.com/yangzongzhuan/RuoYi-Vue",
        "https://github.com/Heeexy/SpringBoot-Shiro-Vue",
    }
    assert dev_val_repos.isdisjoint(test_repos)
    assert len(dev_val_repos) == 3

    # ~60 个合成 PR 切片组；同一 (repo, pr) 不跨 split 已在加载器校验
    pr_groups = {(case.repo_url, case.pr) for case in dataset.cases}
    assert len(pr_groups) == 60
    assert all(case.pr is not None and case.pr >= 1 for case in dataset.cases)

    for split in ("dev", "val", "test"):
        split_cases = dataset.cases_for_split(split)
        rule_counts = Counter(label.rule_id for case in split_cases for label in case.labels)
        assert set(rule_counts) == ALL_RULES
    dev_val_rules = Counter(
        label.rule_id for case in dataset.cases if case.split != "test" for label in case.labels
    )
    assert set(dev_val_rules) == ALL_RULES
    assert all(count >= 2 for count in dev_val_rules.values())


def test_benchmark_v1_freeze_manifest_matches_loaded_dataset():
    freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
    dataset = load_dataset(CASES)

    assert freeze["dataset_version"] == "benchmark-v1.0"
    assert freeze["dataset_path"] == "cases_v1.jsonl"
    assert freeze["test_frozen"] is True
    assert freeze["frozen_before_rules_baseline"] is True
    assert freeze["total_cases"] == len(dataset.cases) == 120
    assert freeze["counts"] == {"positive": 70, "negative": 50, "labels": 82}
    assert freeze["dataset_hash"] == dataset.dataset_hash
    assert freeze["repository_count"] == 5
    assert len(freeze["repository_urls"]) == 5
    assert freeze["pr_group_count"] == 60
    assert freeze["repository_urls"] == sorted({case.repo_url for case in dataset.cases})
    for split in ("dev", "val", "test"):
        assert freeze["split_manifest_hashes"][split] == dataset.manifest_hash(split)
        assert freeze["split_counts"][split]["total"] == len(dataset.cases_for_split(split))
    test_ids = [case.id for case in dataset.cases_for_split("test")]
    assert test_ids == freeze["test_case_ids"]
    assert len(freeze["test_case_ids"]) == 24
    assert freeze["test_repo_urls"] == sorted(
        {case.repo_url for case in dataset.cases_for_split("test")}
    )
    assert freeze["source_counts"] == {"synthetic": 70, "hard-negative": 49, "synthetic-negative": 1}


def test_benchmark_v1_double_annotation_covers_twenty_percent():
    rows = [
        json.loads(line)
        for line in DOUBLE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    dataset = load_dataset(CASES)
    by_id = {case.id: case for case in dataset.cases}
    assert len(rows) == 24
    assert len({row["case_id"] for row in rows}) == 24
    assert Counter(row["split"] for row in rows) == {"dev": 8, "val": 8, "test": 8}
    for row in rows:
        assert row["case_id"] in by_id
        assert row["annotation_version"] == "benchmark-v1.0"
        assert row["annotator_a"] != row["annotator_b"]
        assert row["resolution"]
        final = [
            {k: label.canonical_record()[k] for k in ("rule_id", "file_path", "line_start", "line_end")}
            for label in by_id[row["case_id"]].labels
        ]
        assert row["pass_a_labels"] == final
        if row["agreement"]:
            assert row["pass_b_labels"] == final
        else:
            assert row["pass_b_labels"] != final
            assert row["disagreement"]


def test_benchmark_v1_dev_rules_reproducible_and_targets_use_v1_thresholds():
    dataset = load_dataset(CASES)
    report = run_rules_eval(
        dataset,
        "dev",
        rule_producer=lambda case: [candidate.to_prediction() for candidate in run_rules(case.diff)],
        run_id="run-v1-dev-test",
        created_at="2026-12-21T00:00:00Z",
        code_version="test",
    )
    summary = report["scopes"]["with_synthetic"]["summary"]
    assert (summary["tp"], summary["fp"], summary["fn"]) == (46, 0, 0)
    assert summary["failed_cases"] == 0
    real_summary = report["scopes"]["real_only"]["summary"]
    assert real_summary["tp"] == 0 and real_summary["negative_trigger_rate"] == 0.0
    targets = report["targets"]
    assert targets["severe_recall"]["threshold"] == pytest.approx(0.85)
    assert targets["f1"]["threshold"] == pytest.approx(0.70)
    assert targets["fp_ratio"]["threshold"] == pytest.approx(0.15)
    assert targets["p95_latency_ms"]["threshold"] == pytest.approx(30000)
    assert targets["avg_cost_per_case_cny"]["threshold"] == pytest.approx(0.2)
    assert targets["schema_valid_rate_final"]["threshold"] == pytest.approx(0.99)
    md = render_markdown(report)
    for needle in ["≥ 0.8500", "≥ 0.7000", "≤ 0.1500", "≤ 30000", "≤ 0.2", "≥ 0.9900"]:
        assert needle in md, needle
