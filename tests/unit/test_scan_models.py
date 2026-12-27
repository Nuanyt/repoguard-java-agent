"""P1 扫描领域模型：快照元数据、逐行状态、限制与统计不泄漏源码。"""

from __future__ import annotations

import pytest

from repoguard.scan.models import (
    FileProgress,
    LineState,
    ScanError,
    ScanLimits,
    ScanSnapshot,
    ScanStats,
    SnapshotFile,
    compute_stats,
    iso_after,
    normalize_text,
    parse_line_range,
    ranges_from_lines,
    sha256_text,
    split_source_lines,
)


def test_text_helpers_normalize_split_hash_and_ranges():
    assert normalize_text("a\r\nb\rc\n") == "a\nb\nc\n"
    assert split_source_lines("") == ()
    assert split_source_lines("a\r\nb\r\n") == ("a", "b")
    assert sha256_text("a\r\nb") == sha256_text("a\nb")
    assert len(sha256_text("a\nb")) == 64
    assert ranges_from_lines([3, 1, 2, 7, 7, 0, -1, "x"]) == [[1, 3], [7, 7]]
    assert ranges_from_lines([]) == []
    assert parse_line_range(1, 3) == (1, 3)
    assert parse_line_range(2, 2, max_line=2) == (2, 2)
    for start, end, max_line in (
        (0, 1, None),
        (3, 2, None),
        (True, 2, None),
        (1, "2", None),
        (1, 5, 3),
    ):
        with pytest.raises(ValueError):
            parse_line_range(start, end, max_line=max_line)
    assert iso_after(1).endswith("Z")


def test_scan_limits_validate_positive_values():
    limits = ScanLimits(max_files=5, max_file_bytes=100, max_total_lines=10, source_cache_ttl_s=0.5)
    assert limits.max_files == 5
    with pytest.raises(ValueError):
        ScanLimits(max_files=0)
    with pytest.raises(ValueError):
        ScanLimits(max_candidates=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ScanLimits(source_cache_ttl_s=0)
    with pytest.raises(ValueError):
        ScanLimits(max_archive_bytes=-1)


def test_snapshot_metadata_never_contains_source_lines():
    secret_line = "String password = 'super-secret-value';"
    java = SnapshotFile(
        file_path="src/OrderService.java",
        lines=(secret_line, "class OrderService {}"),
        content_hash="h1",
        language="java",
        supported=True,
        target_lines=frozenset({1, 2}),
        size_bytes=42,
    )
    skipped = SnapshotFile(
        file_path=".env",
        supported=False,
        skip_reason="sensitive",
        language="unsupported",
    )
    snapshot = ScanSnapshot(
        scan_id="scan-1",
        source="local_folder",
        repo="demo",
        project_root="demo",
        revision="working-tree",
        scope="folder",
        target_scope="folder",
        files=(java, skipped),
        primary_file=java.file_path,
        content_hash=java.content_hash,
        limits=ScanLimits(max_files=2),
        warnings=("w",),
    )
    meta = snapshot.to_metadata()
    assert meta["supported_file_count"] == 1
    assert meta["skipped_file_count"] == 1
    assert meta["manifest_hash"] == snapshot.manifest_hash()
    assert len(meta["manifest_hash"]) == 64
    assert meta["limits"]["max_files"] == 2
    assert snapshot.supported_files() == (java,)
    assert snapshot.skipped_files() == (skipped,)
    assert snapshot.file_map()["src/OrderService.java"] is java
    rendered = str(meta)
    assert secret_line not in rendered
    assert "super-secret-value" not in rendered
    java_meta = meta["files"][0]
    assert java_meta["target_ranges"] == [[1, 2]]
    assert java_meta["total_lines"] == 2
    assert java_meta["skip_reason_label"] == ""
    skipped_meta = meta["files"][1]
    assert skipped_meta["is_skipped"] is True
    assert skipped_meta["skip_reason_label"]
    assert skipped_meta["total_lines"] == 0
    context = java.to_rule_context()
    assert context.path == java.file_path
    assert context.added_lines == frozenset({1, 2})
    assert context.max_new_line == 2


def test_line_state_progress_and_stats_serialization():
    progress = FileProgress(
        file_path="A.java",
        language="java",
        supported=True,
        total_lines=4,
        target_lines=4,
        checked_lines=4,
        candidate_count=1,
        confirmed_count=1,
        status="completed",
        line_states={
            1: LineState("clean"),
            2: LineState("confirmed", "TX-001"),
            3: LineState("pending"),
        },
    )
    skipped = FileProgress(
        file_path=".env",
        supported=False,
        skip_reason="sensitive",
        status="skipped",
    )
    payload = progress.to_dict()
    assert payload["line_states"] == {
        "1": {"state": "clean"},
        "2": {"state": "confirmed", "reason": "TX-001"},
    }
    assert "line_states" not in progress.to_dict(include_line_states=False)
    assert skipped.to_dict()["skip_reason_label"]
    stats = compute_stats([progress, skipped])
    assert stats.total_files == 2
    assert stats.supported_files == 1
    assert stats.skipped_files == 1
    assert stats.confirmed == 1
    assert stats.to_dict()["total_lines"] == 4
    assert ScanStats().to_dict()["confirmed"] == 0


def test_scan_error_carries_stable_code_status_and_details():
    error = ScanError("CODE", "message", status_code=410, details={"k": 1})
    assert error.code == "CODE"
    assert error.message == "message"
    assert error.status_code == 410
    assert error.details == {"k": 1}
    assert str(error) == "message"
