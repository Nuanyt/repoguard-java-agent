"""T2-3 检索与上下文打包测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repoguard.index import build_index, build_relations
from repoguard.retrieval import (
    BM25Retriever,
    ContextBlock,
    ContextPacker,
    DisabledVectorRetriever,
    HybridRetriever,
    TokenCounter,
    build_chunks,
    tokenize,
    vector_retrieval_status,
)
from repoguard.retrieval.benchmark import build_bm25_val_report, render_retrieval_markdown

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
ORDER_SERVICE = "src/main/java/com/repoguard/fixture/OrderService.java"
ORDER_MAPPER = "src/main/java/com/repoguard/fixture/OrderMapper.java"
ORDER_XML = "src/main/resources/mapper/OrderMapper.xml"
APP_YML = "src/main/resources/application.yml"


def _write_repo(repo: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    return repo


def test_tokenize_splits_camel_case_underscore_and_keeps_cjk():
    tokens = tokenize("orderMapper selectByKeyword ${orderBy} 发券记录 OrderVO")
    assert "ordermapper" in tokens
    assert "order" in tokens and "mapper" in tokens
    assert "select" in tokens and "keyword" in tokens
    assert "orderby" in tokens
    assert "发券记录" in tokens
    assert "ordervo" in tokens and "vo" in tokens


def test_chunks_cover_fixture_kinds_and_coordinates(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    chunks = build_chunks(index)
    kinds = {chunk.kind for chunk in chunks}
    assert {"method", "type", "xml_statement", "xml", "config"}.issubset(kinds)
    for chunk in chunks:
        assert chunk.path in index.files
        assert chunk.ref == f"{chunk.path}:{chunk.line_start}-{chunk.line_end}"
        assert 1 <= chunk.line_start <= chunk.line_end <= index.files[chunk.path].line_count
        assert chunk.text.strip()
        assert chunk.chunk_id == f"{chunk.path}:{chunk.line_start}-{chunk.line_end}:{chunk.kind}"

    # 方法块只包含方法范围内的行，并带 owner.name 符号。
    method_chunks = [c for c in chunks if c.path == ORDER_SERVICE and c.kind == "method"]
    assert any(c.symbol == "OrderService.createOrder" and "@Transactional" in c.text for c in method_chunks)
    assert all(c.symbol.startswith("OrderService.") for c in method_chunks)

    xml_statements = [c for c in chunks if c.path == ORDER_XML and c.kind == "xml_statement"]
    assert any(c.symbol.endswith(".selectByKeyword") for c in xml_statements)
    xml_chunks = [c for c in chunks if c.path == ORDER_XML]
    assert any("<collection" in c.text for c in xml_chunks)

    config_chunks = [c for c in chunks if c.path == APP_YML and c.kind == "config"]
    assert any(c.symbol == "mybatis-plus.mapper-locations" for c in config_chunks)
    assert any("default-timeout = 30" in c.text for c in config_chunks)
    # 不把整份配置文件按原行切块，避免敏感原文进入检索语料。
    assert not any(c.path == APP_YML and c.kind == "type" for c in chunks)
    assert chunks == build_chunks(index)


def test_config_chunks_never_expose_secret_values(tmp_path):
    secret = "super-secret-retrieval-value-123"
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/resources/application.yml": (
                "spring:\n"
                "  redis:\n"
                f"    password: {secret}\n"
                "  transaction:\n"
                "    default-timeout: 30\n"
            ),
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    chunks = build_chunks(index)
    assert chunks
    combined = "\n".join(chunk.text for chunk in chunks)
    assert secret not in combined
    assert "spring.redis.password" in combined
    assert "[REDACTED]" in combined
    assert any(chunk.symbol == "spring.transaction.default-timeout" for chunk in chunks)

    retriever = BM25Retriever(chunks)
    assert retriever.search(secret, k=5) == []


def test_bm25_search_metadata_filter_and_hybrid_retrieval(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    retriever = BM25Retriever.from_index(index)

    hits = retriever.search("selectByKeyword orderMapper MyBatis SQL", k=5)
    assert hits
    assert [hit.rank for hit in hits] == list(range(1, len(hits) + 1))
    assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)
    assert all(hit.score > 0 for hit in hits)
    assert all(hit.ref == f"{hit.chunk.path}:{hit.chunk.line_start}-{hit.chunk.line_end}" for hit in hits)
    refs = [hit.ref for hit in hits]
    assert any(ref.startswith(ORDER_MAPPER) for ref in refs)
    assert any(ref.startswith(ORDER_XML) for ref in refs)

    xml_only = retriever.search("selectByKeyword orderMapper", k=5, kind="xml_statement")
    assert xml_only and all(hit.chunk.kind == "xml_statement" for hit in xml_only)
    by_path = retriever.search("selectByKeyword orderMapper", k=5, path=ORDER_MAPPER)
    assert by_path and all(hit.chunk.path == ORDER_MAPPER for hit in by_path)
    prefixed = retriever.search(
        "orderMapper", k=5, path_prefix="src/main/resources/"
    )
    assert prefixed and all(hit.chunk.path.startswith("src/main/resources/") for hit in prefixed)
    no_config = retriever.search("mybatis-plus mapper-locations", k=10, include_config=False)
    assert all(hit.chunk.kind != "config" for hit in no_config)
    assert retriever.search("zzzz_not_present_token", k=5) == []
    assert retriever.search("", k=5) == []
    with pytest.raises(ValueError):
        retriever.search("order", k=0)
    assert retriever.count_matches("selectByKeyword orderMapper") >= len(
        retriever.search("selectByKeyword orderMapper", k=1)
    )
    assert retriever.count_matches("selectByKeyword orderMapper", path=ORDER_MAPPER) <= (
        retriever.count_matches("selectByKeyword orderMapper")
    )

    hybrid = HybridRetriever(index, build_relations(index))
    result = hybrid.retrieve(
        ORDER_SERVICE,
        line_start=25,
        line_end=34,
        rule_id="TX-001",
        symbol="OrderService.createOrder",
        evidence="同类自调用绕过事务代理",
        k=5,
    )
    assert result.structured_count > 0
    assert result.refs == tuple(block.ref for block in result.blocks)
    assert any(block.kind == "method" and block.path == ORDER_SERVICE for block in result.blocks)
    assert result.bm25_total_matches >= result.bm25_count
    # 结构化已有同文件完全覆盖的块不会重复出现。
    keys = [(block.path, block.line_start, block.line_end) for block in result.blocks]
    assert len(keys) == len(set(keys))
    assert result.query and "TX-001" in result.query
    # 图构建阶段可能报告未索引类型等缺口，属于正常诊断信息。
    assert isinstance(result.missing, tuple)

    filtered = hybrid.retrieve(
        ORDER_MAPPER,
        line_start=10,
        line_end=11,
        rule_id="MB-002",
        evidence="ORDER BY ${orderBy}",
        bm25_path=ORDER_XML,
        bm25_kind="xml_statement",
        k=3,
    )
    bm25_blocks = [block for block in filtered.blocks if block.source == "bm25"]
    assert bm25_blocks
    assert all(block.path == ORDER_XML and block.kind == "xml_statement" for block in bm25_blocks)
    assert all(block.priority == 30 for block in bm25_blocks)

    no_bm25 = hybrid.retrieve(
        ORDER_SERVICE, line_start=25, line_end=34, include_bm25=False
    )
    assert no_bm25.bm25_count == 0 and no_bm25.bm25_total_matches == 0

    result_dict = result.to_dict()
    assert json.loads(json.dumps(result_dict, ensure_ascii=False)) == result_dict
    assert {"query", "refs", "blocks", "missing"}.issubset(result_dict)


def test_context_packer_prioritizes_and_truncates_with_references():
    blocks = [
        ContextBlock(
            kind="type",
            path="a/A.java",
            line_start=1,
            line_end=3,
            text="class A {\n  int x;\n}",
            reason="type",
            priority=20,
        ),
        ContextBlock(
            kind="method",
            path="a/A.java",
            line_start=10,
            line_end=22,
            text="\n".join(f"line-{n}" for n in range(10, 23)),
            reason="anchor",
            priority=0,
            source="structured",
        ),
        ContextBlock(
            kind="method",
            path="b/B.java",
            line_start=1,
            line_end=2,
            text="void b() {\n}",
            reason="bm25",
            priority=30,
            source="bm25",
            score=1.5,
        ),
        ContextBlock(kind="empty", path="c/C.java", line_start=1, line_end=1, text="  "),
    ]
    counter = TokenCounter(tokenizer=lambda text: len(text))
    packer = ContextPacker(budget_tokens=90, max_blocks=3, counter=counter)
    packed = packer.pack(blocks)

    assert packed.truncated is True
    assert packed.budget_tokens == 90
    assert packed.used_tokens <= 90
    assert packed.blocks[0].priority == 0
    assert all(block.priority <= packed.blocks[i + 1].priority for i, block in enumerate(packed.blocks[:-1]))
    assert packed.refs == tuple(block.ref for block in packed.blocks)
    assert all(block.tokens > 0 for block in packed.blocks)
    assert packed.truncated_block_count + packed.omitted_count >= 1
    anchor = packed.blocks[0]
    assert anchor.truncated is True
    assert anchor.line_end < 22
    assert anchor.ref == f"a/A.java:{anchor.line_start}-{anchor.line_end}"
    assert len(anchor.text.split("\n")) == anchor.line_end - anchor.line_start + 1
    assert packed.token_counter == "custom"

    payload = packed.to_dict()
    assert json.loads(json.dumps(payload, ensure_ascii=False)) == payload
    assert {"refs", "budget_tokens", "used_tokens", "truncated", "blocks"}.issubset(payload)

    huge_budget = ContextPacker(budget_tokens=10_000, max_blocks=3, counter=counter).pack(blocks)
    assert huge_budget.truncated is False
    assert huge_budget.omitted_count == 0
    assert [block.source for block in huge_budget.blocks if block.source == "bm25"] == ["bm25"]
    assert any(block.kind == "type" for block in huge_budget.blocks)
    serialized = huge_budget.to_dict(include_text=False)
    assert all("text" not in block for block in serialized["blocks"])

    tiny = ContextPacker(budget_tokens=1, max_blocks=3, counter=counter).pack(blocks)
    assert tiny.blocks == ()
    assert tiny.truncated is True and tiny.omitted_count == 3
    assert tiny.refs == ()

    with pytest.raises(ValueError):
        ContextBlock(kind="method", path="a", line_start=0, line_end=1, text="x")
    with pytest.raises(ValueError):
        ContextBlock(kind="method", path="a", line_start=3, line_end=2, text="x")
    with pytest.raises(ValueError):
        ContextPacker(budget_tokens=0)
    with pytest.raises(ValueError):
        ContextPacker(max_blocks=0)


def test_hybrid_retrieve_and_pack_budget_and_known_defects(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    hybrid = HybridRetriever(index)
    defects = json.loads((FIXTURE_REPO / "known-defects.json").read_text(encoding="utf-8"))["defects"]

    for defect in defects:
        rule_id = defect["rule_ids"][0]
        for anchor in defect["anchors"]:
            result, packed = hybrid.retrieve_and_pack(
                path=anchor["path"],
                line_start=anchor["line_start"],
                line_end=anchor["line_end"],
                rule_id=rule_id,
                symbol=anchor["path"].rsplit("/", 1)[-1].split(".")[0],
                evidence=defect["title"],
                budget_tokens=400,
                counter=TokenCounter(tokenizer=lambda text: max(1, len(text) // 4)),
            )
            assert result.blocks
            assert packed.used_tokens <= 400
            assert packed.refs == tuple(block.ref for block in packed.blocks)
            assert all(block.line_start <= block.line_end for block in packed.blocks)
            if packed.truncated:
                assert packed.omitted_count + packed.truncated_block_count > 0
            assert packed.token_counter == "custom"

    # 预算很小的时候必须标记截断，且仍保留引用坐标。
    result, packed = hybrid.retrieve_and_pack(
        path=ORDER_SERVICE,
        line_start=25,
        line_end=34,
        rule_id="TX-001",
        budget_tokens=80,
        counter=TokenCounter(tokenizer=lambda text: max(1, len(text) // 4)),
    )
    assert result.blocks
    assert packed.truncated is True
    assert packed.used_tokens <= 80
    assert packed.refs
    assert packed.omitted_count + packed.truncated_block_count > 0


def test_vector_interface_is_disabled_by_decision_gate():
    status = vector_retrieval_status()
    assert status["enabled"] is False
    assert status["implemented"] is False
    assert status["decision"] == "disabled_pending_val_evaluation"
    assert "BM25" in status["reason"]
    retriever = DisabledVectorRetriever()
    assert retriever.enabled is False
    assert retriever.search("query", k=5) == []


def test_bm25_val_report_structure_and_markdown():
    report = build_bm25_val_report(
        ROOT / "tests" / "fixtures" / "eval" / "cases.jsonl",
        split="dev",
        k=3,
        code_version="test-version",
        generated_at="2026-12-18T00:00:00Z",
    )
    assert report["schema_version"] == "retrieval-eval-0.1"
    assert report["metadata"]["split"] == "dev"
    assert report["metadata"]["k"] == 3
    assert report["metadata"]["generated_at"] == "2026-12-18T00:00:00Z"
    assert report["metadata"]["code_version"] == "test-version"
    summary = report["summary"]
    assert summary["case_count"] == 3
    assert summary["positive_case_count"] == 2
    assert summary["negative_case_count"] == 1
    assert summary["positive_label_count"] == 3
    for variant in ("bm25_global", "bm25_metadata_path"):
        metrics = summary["variants"][variant]
        assert 0.0 <= metrics["recall@1"] <= metrics["recall@3"] <= 1.0
        assert 0.0 <= metrics["mrr"] <= 1.0
    assert report["vector_decision"]["enabled"] is False
    assert len(report["cases"]) == 3
    assert report["limitations"]

    markdown = render_retrieval_markdown(report)
    assert "# RepoGuard BM25 检索对照记录（dev）" in markdown
    assert "bm25_global" in markdown
    assert "bm25_metadata_path" in markdown
    assert "向量检索决策" in markdown
    with pytest.raises(ValueError):
        build_bm25_val_report(ROOT / "tests" / "fixtures" / "eval" / "cases.jsonl", split="dev", k=0)
