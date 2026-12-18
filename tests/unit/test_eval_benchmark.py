"""基准集 v0（T1-3）的加载、切分、冻结清单与双标记录校验。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from repoguard.eval.dataset import load_dataset

ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = ROOT / "eval"
CASES = EVAL_DIR / "cases.jsonl"
FREEZE = EVAL_DIR / "freeze_v0.json"
DOUBLE = EVAL_DIR / "annotations" / "double_annotation_v0.jsonl"


def test_benchmark_v0_loads_with_expected_counts_and_rule_coverage():
    dataset = load_dataset(CASES)
    assert len(dataset.cases) == 50
    assert Counter(case.split for case in dataset.cases) == {"dev": 30, "val": 10, "test": 10}
    assert Counter(case.kind for case in dataset.cases) == {"positive": 30, "negative": 20}
    assert sum(len(case.labels) for case in dataset.cases) == 37
    assert all(1 <= len(case.labels) <= 2 for case in dataset.cases if case.kind == "positive")
    assert all(len(case.labels) == 0 for case in dataset.cases if case.kind == "negative")

    rule_counts = Counter(label.rule_id for case in dataset.cases for label in case.labels)
    assert set(rule_counts) == {
        "TX-001", "TX-002", "MB-001", "MB-002", "CA-001", "CA-002", "CA-003",
        "LK-001", "MQ-001", "CC-001", "CC-002", "SE-001",
    }
    assert all(count >= 2 for count in rule_counts.values())

    dev_val_repos = {case.repo_url for case in dataset.cases if case.split != "test"}
    test_repos = {case.repo_url for case in dataset.cases if case.split == "test"}
    assert dev_val_repos.isdisjoint(test_repos)
    assert test_repos == {
        "https://github.com/yangzongzhuan/RuoYi-Vue",
        "https://github.com/Heeexy/SpringBoot-Shiro-Vue",
    }


def test_benchmark_v0_freeze_manifest_matches_loaded_dataset():
    freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
    dataset = load_dataset(CASES)

    assert freeze["dataset_version"] == "benchmark-v0.1"
    assert freeze["test_frozen"] is True
    assert freeze["total_cases"] == len(dataset.cases) == 50
    assert freeze["counts"] == {"positive": 30, "negative": 20, "labels": 37}
    assert freeze["dataset_hash"] == dataset.dataset_hash
    for split in ("dev", "val", "test"):
        assert freeze["split_manifest_hashes"][split] == dataset.manifest_hash(split)
        assert freeze["split_counts"][split]["total"] == len(dataset.cases_for_split(split))
    assert [case.id for case in dataset.cases_for_split("test")] == freeze["test_case_ids"]
    assert len(freeze["test_case_ids"]) == 10


def test_benchmark_v0_double_annotation_covers_twenty_percent():
    rows = [
        json.loads(line)
        for line in DOUBLE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    dataset = load_dataset(CASES)
    by_id = {case.id: case for case in dataset.cases}
    assert len(rows) == 10
    assert len({row["case_id"] for row in rows}) == 10
    for row in rows:
        assert row["case_id"] in by_id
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
