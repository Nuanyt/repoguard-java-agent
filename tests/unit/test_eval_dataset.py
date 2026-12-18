"""T1-2：评测数据集加载与校验单测。"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from repoguard.eval.dataset import DatasetError, load_dataset

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "eval"


def _copy_fixture(tmp_path):
    dest = tmp_path / "eval"
    shutil.copytree(FIXTURE_DIR, dest)
    return dest


def _read_records(eval_dir):
    return [
        json.loads(line)
        for line in (eval_dir / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_records(eval_dir, records):
    payload = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    (eval_dir / "cases.jsonl").write_text(payload, encoding="utf-8", newline="\n")


def _mutate(tmp_path, mutator):
    eval_dir = _copy_fixture(tmp_path)
    records = _read_records(eval_dir)
    result = mutator(records)
    if result is not None:
        records = result
    _write_records(eval_dir, records)
    return load_dataset(eval_dir / "cases.jsonl")


def test_load_fixture_dataset_and_hashes():
    path = FIXTURE_DIR / "cases.jsonl"
    dataset = load_dataset(path)
    assert dataset.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert dataset.dataset_hash == f"sha256:{dataset.sha256}"
    assert [case.id for case in dataset.cases] == ["c1", "c2", "c3"]

    c1, c2, c3 = dataset.cases
    assert (c1.split, c1.kind, c1.source) == ("dev", "positive", "real-pr")
    assert [label.label_id for label in c1.labels] == ["c1:L001", "c1:L002"]
    assert (c1.labels[0].rule_id, c1.labels[0].severity, c1.labels[0].line_start, c1.labels[0].line_end) == (
        "TX-001",
        "HIGH",
        120,
        126,
    )
    assert (c1.labels[1].rule_id, c1.labels[1].line_start, c1.labels[1].line_end) == ("MB-001", 140, 140)
    assert c1.added_lines_for("src/main/java/com/example/OrderServiceImpl.java") == frozenset(
        {120, 121, 122, 123, 124, 125, 126, 140}
    )
    assert c2.labels[0].rule_id == "CA-003"
    assert c3.labels == ()
    assert (c3.kind, c3.source, c3.tags) == ("negative", "hard-negative", ("hard-negative",))
    assert c3.notes.strip()

    # 独立重算 split manifest hash：按 id 排序的 canonical JSON 行 + \n
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    dev_records = sorted((r for r in records if r["split"] == "dev"), key=lambda r: r["id"])
    canonical = "".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for r in dev_records
    )
    expected = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert dataset.manifest_hash("dev") == expected
    assert dataset.manifest_hash("test") == "sha256:" + hashlib.sha256(b"").hexdigest()
    assert dataset.cases_for_split("test") == ()
    with pytest.raises(ValueError):
        dataset.cases_for_split("unknown")


def test_missing_and_extra_fields_and_duplicate_id(tmp_path):
    with pytest.raises(DatasetError):
        load_dataset(tmp_path / "does-not-exist.jsonl")

    def drop_notes(records):
        del records[0]["notes"]

    with pytest.raises(DatasetError, match="missing"):
        _mutate(tmp_path / "a", drop_notes)

    def add_extra(records):
        records[0]["extra"] = 1

    with pytest.raises(DatasetError, match="unexpected"):
        _mutate(tmp_path / "b", add_extra)

    def duplicate_id(records):
        records.append(dict(records[0]))

    with pytest.raises(DatasetError, match="duplicate case id"):
        _mutate(tmp_path / "c", duplicate_id)


@pytest.mark.parametrize(
    "mutator, match",
    [
        (lambda r: r[0].__setitem__("kind", "weird"), "kind must be"),
        (lambda r: r[0].__setitem__("source", "real-negative"), "source"),
        (lambda r: r[0].__setitem__("split", "train"), "split must be"),
        (lambda r: r[0].__setitem__("base_sha", "xyz"), "base_sha"),
        (lambda r: r[0].__setitem__("diff_hash", "md5:" + "0" * 32), "diff_hash must be"),
        (lambda r: r[0].__setitem__("pr", 0), "positive integer"),
        (lambda r: r[0].__setitem__("id", "bad id!"), "must match"),
        (lambda r: r[0].__setitem__("tags", ["hard-negative"]), "only valid for source"),
    ],
)
def test_invalid_case_fields(tmp_path, mutator, match):
    with pytest.raises(DatasetError, match=match):
        _mutate(tmp_path, mutator)


def test_label_count_and_negative_constraints(tmp_path):
    def positive_no_labels(records):
        records[0]["labels"] = []

    with pytest.raises(DatasetError, match="1-2 labels"):
        _mutate(tmp_path / "a", positive_no_labels)

    def positive_three_labels(records):
        records[0]["labels"].append({"dummy": True})

    with pytest.raises(DatasetError, match="1-2 labels"):
        _mutate(tmp_path / "b", positive_three_labels)

    def negative_with_label(records):
        records[2]["labels"] = [records[0]["labels"][0]]

    with pytest.raises(DatasetError, match="labels=\\[\\]"):
        _mutate(tmp_path / "c", negative_with_label)

    def hard_negative_missing_tag(records):
        records[2]["tags"] = []

    with pytest.raises(DatasetError, match="hard-negative"):
        _mutate(tmp_path / "d", hard_negative_missing_tag)

    def hard_negative_empty_notes(records):
        records[2]["notes"] = "   "

    with pytest.raises(DatasetError, match="safety basis"):
        _mutate(tmp_path / "e", hard_negative_empty_notes)


@pytest.mark.parametrize(
    "label_mutator, match",
    [
        (lambda label: label.__setitem__("severity", "MEDIUM"), "does not match default severity"),
        (lambda label: label.__setitem__("rule_id", "XX-001"), "unknown rule_id"),
        (lambda label: label.__setitem__("source", "bugfix-revert"), "must equal case source"),
        (lambda label: label.update({"line_start": 127, "line_end": 128}), "not an added/modified line"),
        (lambda label: label.__setitem__("line_end", 999), "beyond the diff new-side range"),
        (lambda label: label.update({"line_start": 141, "line_end": 141}), "not an added/modified line"),
        (lambda label: label.__setitem__("file_path", "src/Other.java"), "not a head-side changed file"),
        (lambda label: label.__setitem__("file_path", "../evil.java"), "invalid file_path"),
        (lambda label: label.__setitem__("line_start", 120), "duplicate label"),
        (lambda label: label.__setitem__("line_end", 119), "invalid line range"),
    ],
)
def test_invalid_labels(tmp_path, label_mutator, match):
    def mutate(records):
        if match == "duplicate label":
            label_mutator(records[0]["labels"][0])
            # 复制成与 L1 完全相同的重复标签
            records[0]["labels"][1] = dict(records[0]["labels"][0])
        else:
            label_mutator(records[0]["labels"][0])

    with pytest.raises(DatasetError, match=match):
        _mutate(tmp_path, mutate)


def test_label_on_deleted_file_is_rejected(tmp_path):
    eval_dir = _copy_fixture(tmp_path)
    records = _read_records(eval_dir)
    deleted_diff = """\
diff --git a/src/Deleted.java b/src/Deleted.java
deleted file mode 100644
index 1111111..0000000
--- a/src/Deleted.java
+++ /dev/null
@@ -1 +0,0 @@
-class Deleted {}
"""
    diff_path = eval_dir / "diffs" / "deleted.diff"
    diff_path.write_text(deleted_diff, encoding="utf-8", newline="\n")
    records[0]["diff_path"] = "diffs/deleted.diff"
    records[0]["diff_hash"] = "sha256:" + hashlib.sha256(deleted_diff.encode("utf-8")).hexdigest()
    records[0]["labels"] = [
        {
            "rule_id": "TX-001",
            "severity": "HIGH",
            "file_path": "src/Deleted.java",
            "line_start": 1,
            "line_end": 1,
            "evidence": "deleted file cannot carry a label",
            "source": "real-pr",
        }
    ]
    _write_records(eval_dir, records)
    with pytest.raises(DatasetError, match="not a head-side changed file"):
        load_dataset(eval_dir / "cases.jsonl")


def test_diff_hash_mismatch_and_path_traversal_and_bad_json(tmp_path):
    def bad_hash(records):
        records[0]["diff_hash"] = "sha256:" + "0" * 64

    with pytest.raises(DatasetError, match="diff_hash mismatch"):
        _mutate(tmp_path / "a", bad_hash)

    def traversal(records):
        records[0]["diff_path"] = "../outside.diff"

    with pytest.raises(DatasetError, match="invalid diff_path"):
        _mutate(tmp_path / "b", traversal)

    def missing_file(records):
        records[0]["diff_path"] = "diffs/missing.diff"

    with pytest.raises(DatasetError, match="diff file not found"):
        _mutate(tmp_path / "c", missing_file)

    eval_dir = _copy_fixture(tmp_path / "d")
    (eval_dir / "cases.jsonl").write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(DatasetError, match="invalid JSON"):
        load_dataset(eval_dir / "cases.jsonl")


def test_split_leakage_checks(tmp_path):
    # 同 PR 跨 split
    def same_pr(records):
        duplicate = dict(records[0])
        duplicate["id"] = "c1-copy"
        duplicate["split"] = "test"
        records.append(duplicate)

    with pytest.raises(DatasetError, match="same PR"):
        _mutate(tmp_path / "pr", same_pr)

    # 无 PR 时同 repo/base/head 跨 split
    def same_commit(records):
        records[0]["pr"] = None
        duplicate = dict(records[0])
        duplicate["id"] = "c1-copy"
        duplicate["split"] = "val"
        records.append(duplicate)

    with pytest.raises(DatasetError, match="same repo/commit range"):
        _mutate(tmp_path / "commit", same_commit)

    # 同 diff_hash 跨 split
    def same_diff_hash(records):
        records[0]["pr"] = None
        duplicate = dict(records[0])
        duplicate["id"] = "c1-copy"
        duplicate["split"] = "test"
        duplicate["pr"] = None
        duplicate["base_sha"] = "1234567"
        duplicate["head_sha"] = "abcdef0"
        records.append(duplicate)

    with pytest.raises(DatasetError, match="identical diff_hash"):
        _mutate(tmp_path / "hash", same_diff_hash)
