"""索引/检索上下文接入扫描与 Reviewer 的测试（离线、确定性）。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from repoguard.agents import OfflineStubBackend, RawCompletion
from repoguard.agents.llm import BaseLLMBackend
from repoguard.agents.reviewer import Reviewer
from repoguard.index import build_index
from repoguard.retrieval.scan_context import (
    build_hybrid_retriever,
    collect_related_context,
    retrieval_context_enabled,
)
from repoguard.scan.models import ScanLimits, ScanSnapshot
from repoguard.scan.scanner import scan_snapshot
from repoguard.scan.sources.local import load_local_source
from repoguard.tools import InProcessToolGateway, RepoGuardTools

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"


class _CaptureBackend(BaseLLMBackend):
    provider = "capture-fake"

    def __init__(self) -> None:
        self.calls: list[dict] = []
        super().__init__(model="capture-model", sleep=lambda _: None)

    def _invoke_provider(self, messages, *, response_format, temperature, max_tokens, timeout):
        self.calls.append(
            {
                "messages": messages,
                "response_format": response_format,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        return RawCompletion(text=json.dumps({"findings": []}), token_in=20, token_out=5)


def _unwrap(message: dict) -> dict:
    content = message["content"]
    assert content.startswith("<untrusted_data>\n")
    assert content.endswith("\n</untrusted_data>")
    return json.loads(content.split("\n", 1)[1].rsplit("\n</untrusted_data>", 1)[0])


def test_retrieval_context_flag_defaults_true_and_can_be_disabled():
    assert retrieval_context_enabled({}) is True
    assert retrieval_context_enabled({"REPOGUARD_SCAN_RETRIEVAL_CONTEXT": "1"}) is True
    for value in ("0", "false", "off", "no", "disabled"):
        assert retrieval_context_enabled({"REPOGUARD_SCAN_RETRIEVAL_CONTEXT": value}) is False


def test_collect_related_context_packs_index_blocks_within_budget(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    retriever = build_hybrid_retriever(index)
    candidate = SimpleNamespace(
        rule_id="TX-001",
        file_path=ORDER_SERVICE,
        line_start=25,
        line_end=34,
        symbol="OrderService.createOrder",
        evidence="同类自调用绕过事务代理",
    )
    blocks, stats = collect_related_context(retriever, [candidate], budget_tokens=600, max_blocks=5)
    assert stats["enabled"] is True
    assert stats["blocks_injected"] == len(blocks) >= 1
    assert stats["blocks_injected"] <= 5
    assert stats["tokens_used"] > 0
    assert stats["tokens_used"] <= 600
    assert stats["candidates"] == 1
    assert all({"kind", "path", "line_start", "line_end", "text", "source"} <= set(block) for block in blocks)
    assert any(block["path"] == ORDER_SERVICE for block in blocks)
    assert stats["latency_ms"] >= 0
    assert stats["refs"] == [block["ref"] for block in blocks]


def test_reviewer_injects_related_context_and_wraps_it_as_untrusted_data(tmp_path):
    tools = RepoGuardTools(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    retriever = build_hybrid_retriever(tools.index)
    backend = _CaptureBackend()
    gateway = InProcessToolGateway(tools)
    reviewer = Reviewer(backend, gateway, retriever=retriever, retrieval_budget_tokens=800)
    from repoguard.rules.base import Candidate

    real_candidate = Candidate(
        rule_id="TX-001",
        file_path=ORDER_SERVICE,
        line_start=19,
        line_end=23,
        title="同类自调用绕过 Spring 事务代理",
        evidence="createOrder 通过 this 调用 saveOrderItem",
        suggestion="拆分到独立 Bean",
        symbol="OrderService.submit",
        confidence=0.9,
    )
    result = reviewer.review_batch(
        [real_candidate],
        batch_id="b1",
        file_lines={"src/main/java/com/repoguard/fixture/OrderService.java": ["// ..."] * 40},
        context_budget_tokens=2000,
    )
    assert result.status in ("completed", "empty")
    assert len(backend.calls) == 1
    payload = _unwrap(backend.calls[0]["messages"][1])
    assert payload["retrieval_meta"]["enabled"] is True
    assert payload["retrieval_meta"]["blocks_injected"] >= 1
    assert payload["related_context"], "expected related_context blocks from index/BM25"
    assert any("related_context" in payload and block["source"] in ("structured", "bm25") for block in payload["related_context"])
    assert reviewer.retrieval_stats["enabled"] is True
    assert reviewer.retrieval_stats["blocks_injected"] >= 1
    assert reviewer.retrieval_stats["batches"] == 1


def _fixture_snapshot(repo: Path = FIXTURE_REPO, index_cache_file: str = "") -> ScanSnapshot:
    source = load_local_source(str(repo), limits=ScanLimits(), selection=None)
    return ScanSnapshot(
        scan_id="scan-retrieval-test",
        source="local_folder",
        repo=source.repo,
        project_root=source.project_root,
        revision=source.revision,
        scope="folder",
        target_scope="folder",
        files=source.files,
        primary_file=source.primary_file,
        content_hash=source.content_hash,
        is_dirty=source.is_dirty,
        limits=ScanLimits(),
        warnings=source.warnings,
        index_cache_file=index_cache_file,
    )


def _single_file_repo(tmp_path: Path) -> Path:
    import shutil

    repo = tmp_path / "single-file-repo"
    target = repo / ORDER_SERVICE
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_REPO / ORDER_SERVICE, target)
    return repo


def test_scanner_timeline_reports_retrieval_context_and_reuses_index_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("REPOGUARD_SCAN_RETRIEVAL_CONTEXT", raising=False)
    repo = _single_file_repo(tmp_path)
    cache_dir = tmp_path / "prebuilt-index"
    build_index(repo, cache_dir=cache_dir)
    snapshot = _fixture_snapshot(repo, str(cache_dir / "index.json"))
    result = scan_snapshot(
        snapshot,
        mode="agent_review",
        backend=OfflineStubBackend(),
        max_findings=10,
    )
    retrieval_steps = [step for step in result.timeline if step.get("step") == "retrieval_context"]
    assert retrieval_steps, "timeline should expose retrieval_context step"
    ready = next(step for step in retrieval_steps if step.get("status") == "ready")
    assert ready["enabled"] is True
    assert ready["index"]["cache_reused"] is True
    assert ready["index"]["reused_files"] >= 1
    summaries = [step for step in retrieval_steps if step.get("phase") == "summary"]
    assert summaries and summaries[0]["blocks_injected"] >= 1
    assert summaries[0]["tokens_used"] > 0


def test_scanner_respects_retrieval_disable_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("REPOGUARD_SCAN_RETRIEVAL_CONTEXT", "0")
    repo = _single_file_repo(tmp_path)
    snapshot = _fixture_snapshot(repo)
    result = scan_snapshot(
        snapshot,
        mode="agent_review",
        backend=OfflineStubBackend(),
        max_findings=10,
    )
    retrieval_steps = [step for step in result.timeline if step.get("step") == "retrieval_context"]
    assert retrieval_steps
    ready = next(step for step in retrieval_steps if step.get("status") == "skipped")
    assert ready["enabled"] is False
    assert ready["reason"] == "disabled_by_env"
    assert not any(step.get("phase") == "summary" for step in retrieval_steps)
