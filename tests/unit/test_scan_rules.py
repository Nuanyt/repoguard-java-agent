"""P1 统一扫描器：规则快扫、逐行状态、跳过原因与取消/预算边界。"""

from __future__ import annotations

import pytest

from repoguard.scan.models import ScanCancelled, ScanError, ScanLimits, ScanSnapshot, SnapshotFile
from repoguard.scan.scanner import scan_snapshot

JAVA_WITH_TX = """package com.demo;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
@Service
public class OrderServiceImpl {
    @Transactional(rollbackFor = Exception.class)
    public void createOrder() {
        this.saveOrderItem();
    }
    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public void saveOrderItem() {
        this.update();
    }
}
"""

JAVA_CLEAN = """package com.demo;
public class CleanService {
    public int add(int a, int b) {
        return a + b;
    }
}
"""


def _snapshot(
    *,
    files: tuple[SnapshotFile, ...] | None = None,
    source: str = "local_folder",
    limits: ScanLimits | None = None,
    target_lines: frozenset[int] | None = None,
) -> ScanSnapshot:
    if files is None:
        lines = tuple(JAVA_WITH_TX.splitlines())
        files = (
            SnapshotFile(
                file_path="src/main/java/com/demo/OrderServiceImpl.java",
                lines=lines,
                content_hash="abc",
                language="java",
                supported=True,
                target_lines=target_lines or frozenset(range(1, len(lines) + 1)),
            ),
        )
    return ScanSnapshot(
        scan_id="scan-test",
        source=source,
        repo="demo",
        project_root="demo",
        revision="working-tree",
        scope="file",
        target_scope="whole_file",
        files=files,
        primary_file=files[0].file_path if files else "",
        content_hash=files[0].content_hash if files else "",
        limits=limits or ScanLimits(),
        warnings=("w-existing",),
    )


def _collect():
    events: list[tuple[str, dict]] = []

    def emit(name, data):
        events.append((name, dict(data)))

    return events, emit


def test_rules_fast_scan_reports_confirmed_line_and_never_calls_llm():
    events, emit = _collect()
    result = scan_snapshot(_snapshot(), allowed_rules=["TX-001"], mode="rules_fast", emit=emit)
    assert result.mode == "rules_fast"
    assert result.backend_kind == "rules"
    assert result.llm_called is False
    assert result.model == {"provider": "rules", "name": "deterministic-rules-engine", "temperature": 0.0}
    assert result.report["status"] == "completed"
    assert result.run_result.findings
    finding = result.report["findings"][0]
    assert finding["rule_id"] == "TX-001"
    assert finding["source"] == "rule"
    assert finding["file_path"] == "src/main/java/com/demo/OrderServiceImpl.java"
    assert result.stats.confirmed == 1
    assert result.stats.candidates >= 1
    progress = result.progress[0]
    assert progress.status == "completed"
    assert progress.total_lines == 14
    assert progress.checked_lines == 14
    confirmed = [line for line, state in progress.line_states.items() if state.state == "confirmed"]
    assert confirmed
    assert all(progress.line_states[line].reason == "TX-001" for line in confirmed)
    assert progress.line_states[1].state == "clean"
    steps = [item["step"] for item in result.timeline]
    assert steps == ["rules", "verifier", "reporter"]
    assert result.timeline[0]["message"] == "仅规则扫描/未调用 LLM"
    names = [name for name, _ in events]
    assert names[0] == "scan_started"
    assert "candidate_found" in names
    assert "finding_verified" in names
    assert names[-1] == "file_completed"
    assert "agent_step" in names
    assert all("text" not in data for _, data in events)


def test_rules_fast_filters_allowed_rules_and_maps_clean_lines():
    events, emit = _collect()
    lines = tuple(JAVA_CLEAN.splitlines())
    clean_file = SnapshotFile(
        file_path="CleanService.java",
        lines=lines,
        content_hash="h",
        language="java",
        supported=True,
        target_lines=frozenset({2, 3}),
    )
    result = scan_snapshot(_snapshot(files=(clean_file,)), allowed_rules=["TX-001"], emit=emit)
    assert result.report["findings"] == []
    assert result.stats.confirmed == 0
    progress = result.progress[0]
    assert 1 not in progress.line_states
    assert progress.line_states[2].state == "clean"
    assert progress.line_states[3].state == "clean"
    assert progress.checked_lines == 2
    assert any(name == "file_completed" for name, _ in events)


def test_rules_fast_marks_parse_error_skipped_and_reports_skipped_files():
    broken = SnapshotFile(
        file_path="Broken.java",
        lines=("class Broken {", "  void x( {"),
        content_hash="bad",
        language="java",
        supported=True,
        target_lines=frozenset({1, 2}),
    )
    sensitive = SnapshotFile(
        file_path=".env",
        supported=False,
        skip_reason="sensitive",
        language="unsupported",
    )
    events, emit = _collect()
    result = scan_snapshot(_snapshot(files=(broken, sensitive)), allowed_rules=["TX-001"], emit=emit)
    assert result.stats.total_files == 2
    assert result.stats.skipped_files == 2
    progress = {item.file_path: item for item in result.progress}
    assert progress["Broken.java"].skip_reason == "parse_error"
    assert progress["Broken.java"].status == "skipped"
    assert all(state.state == "skipped" for state in progress["Broken.java"].line_states.values())
    assert progress[".env"].skip_reason == "sensitive"
    assert any(name == "file_completed" for name, _ in events)


def test_rules_fast_candidate_limit_degrades_and_warns():
    lines = tuple(JAVA_WITH_TX.splitlines())
    files = tuple(
        SnapshotFile(
            file_path=f"Service{i}.java",
            lines=lines,
            content_hash=f"h{i}",
            language="java",
            supported=True,
            target_lines=frozenset(range(1, len(lines) + 1)),
        )
        for i in range(2)
    )
    result = scan_snapshot(
        _snapshot(files=files, limits=ScanLimits(max_candidates=1)),
        allowed_rules=["TX-001"],
    )
    assert result.run_result.status == "degraded"
    assert result.report["degraded"] is True
    assert "scan_candidate_limit" in str(result.report.get("degrade_reason"))
    assert any("candidate_limit_omitted" in warning for warning in result.warnings)
    assert "w-existing" in result.warnings


def test_scan_snapshot_validates_mode_findings_and_cancellation():
    snapshot = _snapshot()
    with pytest.raises(ScanError) as exc_info:
        scan_snapshot(snapshot, mode="bad")
    assert exc_info.value.code == "INVALID_SCAN_MODE"
    for value in (0, -1, True, "2"):
        with pytest.raises(ScanError) as error:
            scan_snapshot(snapshot, max_findings=value)  # type: ignore[arg-type]
        assert error.value.code == "INVALID_MAX_FINDINGS"

    calls = {"n": 0}

    def cancel_after_events():
        calls["n"] += 1
        if calls["n"] >= 2:
            raise ScanCancelled()

    with pytest.raises(ScanCancelled):
        scan_snapshot(snapshot, allowed_rules=["TX-001"], cancel_check=cancel_after_events)


def test_agent_review_without_candidates_does_not_call_backend():
    lines = tuple(JAVA_CLEAN.splitlines())
    clean_file = SnapshotFile(
        file_path="CleanService.java",
        lines=lines,
        content_hash="h",
        language="java",
        supported=True,
        target_lines=frozenset(range(1, len(lines) + 1)),
    )
    events, emit = _collect()
    result = scan_snapshot(
        _snapshot(files=(clean_file,)),
        allowed_rules=["TX-001"],
        mode="agent_review",
        backend=None,
        emit=emit,
    )
    assert result.mode == "agent_review"
    assert result.llm_called is False
    assert result.report["status"] == "completed"
    steps = {item["step"]: item for item in result.timeline}
    assert steps["planner"]["status"] == "skipped"
    assert "未调用 LLM" in steps["planner"]["message"]
    assert "未调用 LLM" in steps["reviewer_batch"]["message"]
    assert any(name == "agent_step" for name, _ in events)


def test_agent_review_requires_backend_when_candidates_exist():
    with pytest.raises(ScanError) as exc_info:
        scan_snapshot(_snapshot(), allowed_rules=["TX-001"], mode="agent_review", backend=None)
    assert exc_info.value.code == "LLM_NOT_CONFIGURED"
    assert exc_info.value.status_code == 503


def test_target_line_selection_only_marks_selected_range():
    snapshot = _snapshot(target_lines=frozenset({1}))
    result = scan_snapshot(snapshot, allowed_rules=["TX-001"], mode="rules_fast")
    progress = result.progress[0]
    assert progress.target_lines == 1
    assert progress.checked_lines == 1
    assert progress.line_states[1].state == "clean"
    assert result.report["findings"] == []
