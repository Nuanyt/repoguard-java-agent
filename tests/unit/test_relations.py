"""T2-2 轻量关系与关联上下文检索测试。"""

from __future__ import annotations

import json
from pathlib import Path

from repoguard.index import (
    KIND_CONSTRUCTOR_PARAM_TYPE,
    KIND_FIELD_TYPE,
    KIND_INTRA_CLASS_CALL,
    KIND_MAPPER_XML,
    KIND_RETURN_TYPE,
    KIND_SAME_NAME_CALL,
    KIND_TYPED_CALL,
    build_index,
    build_relations,
    retrieve_related_context,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"


def _write_repo(repo: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    return repo


def test_fixture_relation_graph_links_calls_types_and_mapper_xml(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    graph = build_relations(index)

    def relation(kind: str, source: str, target: str):
        matches = [
            item
            for item in graph.relations
            if item.kind == kind and item.source_symbol == source and item.target_symbol == target
        ]
        assert matches, f"missing relation {kind}: {source} -> {target}"
        return matches[0]

    intra = relation(KIND_INTRA_CLASS_CALL, "OrderService.submit", "OrderService.createOrder")
    assert intra.source_line_start == 21
    assert intra.target_line_start == 25 and intra.target_line_end == 34
    assert "REQUIRES_NEW" not in intra.evidence

    typed = relation(KIND_TYPED_CALL, "OrderService.createOrder", "OrderMapper.insert")
    assert typed.source_line_start == 28
    assert typed.target_path.endswith("OrderMapper.java")
    assert typed.target_line_start == 13
    assert "orderMapper" in typed.evidence

    search = relation(KIND_TYPED_CALL, "OrderService.search", "OrderMapper.selectByKeyword")
    assert search.source_line_start == 38
    assert search.target_path.endswith("OrderMapper.java")
    assert search.target_line_start == 10

    field = relation(KIND_FIELD_TYPE, "OrderController", "OrderService")
    assert field.source_line_start == 11  # 字段行范围包含 @Autowired 注解行
    constructor = relation(
        KIND_CONSTRUCTOR_PARAM_TYPE, "OrderViewController", "OrderService"
    )
    assert constructor.source_line_start == 12
    returned = relation(KIND_RETURN_TYPE, "OrderViewController.getOrder", "OrderVO")
    assert returned.target_path.endswith("OrderVO.java")
    assert returned.target_line_start == 3 and returned.target_line_end == 32

    mapper_sql = relation(KIND_MAPPER_XML, "OrderMapper.selectByKeyword", "com.repoguard.fixture.mapper.OrderMapper.selectByKeyword")
    assert mapper_sql.target_path.endswith("OrderMapper.xml")
    assert mapper_sql.target_line_start == 9 and mapper_sql.target_line_end == 13
    mapper_insert = relation(KIND_MAPPER_XML, "OrderMapper.insert", "com.repoguard.fixture.mapper.OrderMapper.insert")
    assert mapper_insert.target_line_start == 19 and mapper_insert.target_line_end == 21
    assert "selectByKeyword" not in mapper_insert.target_symbol

    # fixture 中不应出现误导性的同名兜底边（如 OrderVO.setUserId / getUserId）
    assert not any(item.kind == KIND_SAME_NAME_CALL for item in graph.relations)
    assert not any(item.target_symbol in {"OrderVO.setUserId", "OrderVO.getUserId"} for item in graph.relations)

    missing_codes = {item.code for item in graph.missing}
    assert "field_type_not_indexed" in missing_codes
    assert "receiver_type_not_indexed" in missing_codes
    assert "method_not_found" in missing_codes
    assert any(
        item.code == "field_type_not_indexed"
        and "ProductMapper" in item.detail
        and item.path.endswith("ProductCacheService.java")
        for item in graph.missing
    )
    assert any(
        item.code == "receiver_type_not_indexed"
        and "OrderRequest" in item.detail
        and item.path.endswith("OrderController.java")
        for item in graph.missing
    )
    assert any(
        item.code == "method_not_found" and "selectAll" in item.detail
        for item in graph.missing
    )
    assert "OrderVO" not in " ".join(
        item.target_symbol for item in graph.relations if item.kind == KIND_SAME_NAME_CALL
    )
    assert graph.missing_for_path("src/main/java/com/repoguard/fixture/OrderService.java")

    # 图序列化与确定性
    again = build_relations(index)
    assert graph == again
    serialized = graph.to_dict()
    assert json.loads(json.dumps(serialized, ensure_ascii=False)) == serialized
    assert {"relations", "missing"}.issubset(serialized)
    outgoing = graph.outgoing("OrderService.submit")
    assert any(item.kind == KIND_INTRA_CLASS_CALL for item in outgoing)
    incoming = graph.incoming("OrderService.createOrder")
    assert any(item.source_symbol == "OrderService.submit" for item in incoming)
    assert graph.for_file("src/main/java/com/repoguard/fixture/OrderService.java")


def test_known_defect_context_retrieval_recall_and_bounds(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    graph = build_relations(index)
    defects = json.loads((FIXTURE_REPO / "known-defects.json").read_text(encoding="utf-8"))["defects"]
    assert len(defects) == 10

    recovered: list[str] = []
    for defect in defects:
        rule_id = defect["rule_ids"][0]
        snippets = []
        for anchor in defect["anchors"]:
            result = retrieve_related_context(
                index,
                graph,
                path=anchor["path"],
                line_start=anchor["line_start"],
                line_end=anchor["line_end"],
                rule_id=rule_id,
                max_snippets=24,
                max_lines_per_snippet=40,
            )
            assert len(result.snippets) <= 24
            assert result.refs == tuple(item.ref for item in result.snippets)
            for snippet in result.snippets:
                assert snippet.ref == f"{snippet.path}:{snippet.line_start}-{snippet.line_end}"
                assert snippet.line_start >= 1
                assert snippet.line_end >= snippet.line_start
                assert snippet.text
                assert snippet.line_end - snippet.line_start + 1 <= 40
                assert snippet.reason
            snippets.extend(result.snippets)
        combined = "\n".join(item.text for item in snippets)
        if all(token in combined for token in defect["expected_tokens"]):
            recovered.append(defect["id"])
        else:
            missing_tokens = [token for token in defect["expected_tokens"] if token not in combined]
            raise AssertionError(f"{defect['id']} missed tokens {missing_tokens}")

    assert len(recovered) == 10  # 验收下限为 8/10；fixture 上应全部可检索


def test_context_retrieval_for_mapper_xml_and_unindexed_path(tmp_path):
    index = build_index(FIXTURE_REPO, cache_dir=tmp_path / "cache")
    graph = build_relations(index)
    xml_context = retrieve_related_context(
        index,
        graph,
        path="src/main/resources/mapper/OrderMapper.xml",
        line_start=5,
        line_end=5,
        rule_id="MB-001",
    )
    assert xml_context.has_kind("xml_statement")
    xml_text = "\n".join(item.text for item in xml_context.snippets)
    assert "<collection" in xml_text
    assert "selectItemsByOrderId" in xml_text
    assert any(item.kind == "xml_statement" for item in xml_context.snippets)

    sql_context = retrieve_related_context(
        index,
        graph,
        path="src/main/java/com/repoguard/fixture/OrderMapper.java",
        line_start=10,
        line_end=11,
        rule_id="MB-002",
    )
    sql_text = "\n".join(item.text for item in sql_context.snippets)
    assert "@Select" in sql_text
    assert "ORDER BY ${orderBy}" in sql_text
    assert "mybatis-plus.mapper-locations" in sql_text

    missing = retrieve_related_context(
        index, graph, path="src/main/java/does/NotExist.java", line_start=1, line_end=2
    )
    assert missing.snippets == ()
    assert [item.code for item in missing.missing] == ["file_not_indexed"]


def test_config_context_uses_sanitized_entries_and_rule_filter(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/resources/application.yml": (
                "spring:\n"
                "  redis:\n"
                "    password: super-secret-context-value\n"
                "  transaction:\n"
                "    default-timeout: 30\n"
            ),
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    graph = build_relations(index)
    context = retrieve_related_context(
        index,
        graph,
        path="src/main/resources/application.yml",
        line_start=3,
        line_end=3,
        rule_id="LK-001",
    )
    assert context.has_kind("config")
    combined = "\n".join(item.text for item in context.snippets)
    assert "spring.redis.password = [REDACTED]" in combined
    assert "super-secret-context-value" not in combined

    tx_context = retrieve_related_context(
        index,
        graph,
        path="src/main/resources/application.yml",
        line_start=5,
        line_end=5,
        rule_id="TX-001",
    )
    tx_text = "\n".join(item.text for item in tx_context.snippets)
    assert "spring.transaction.default-timeout = 30" in tx_text
    assert "spring.redis.password" not in tx_text


def test_context_snippet_bounds_and_truncation(tmp_path):
    body_lines = "\n".join(f"        int value{i} = {i};" for i in range(1, 31))
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/java/demo/Big.java": (
                "package demo;\n\npublic class Big {\n    void longMethod() {\n"
                f"{body_lines}\n    }}\n}}\n"
            )
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    graph = build_relations(index)
    context = retrieve_related_context(
        index,
        graph,
        path="src/main/java/demo/Big.java",
        line_start=5,
        line_end=5,
        max_snippets=3,
        max_lines_per_snippet=6,
    )
    assert len(context.snippets) <= 3
    assert any(item.truncated for item in context.snippets)
    for snippet in context.snippets:
        assert snippet.line_end - snippet.line_start + 1 <= 6
        assert snippet.line_start >= 1
    assert len(set(context.refs)) == len(context.refs)


def test_ambiguous_and_missing_relations_do_not_guess(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/java/demo/a/Foo.java": (
                "package demo.a;\npublic class Foo { public void target() {} public void dup() {} }\n"
            ),
            "src/main/java/demo/b/Foo.java": (
                "package demo.b;\npublic class Foo { public void target() {} public void dup() {} }\n"
            ),
            "src/main/java/demo/a/OrderMapper.java": "package demo.a;\npublic class OrderMapper {}\n",
            "src/main/java/demo/b/OrderMapper.java": "package demo.b;\npublic class OrderMapper {}\n",
            "src/main/java/demo/Unique.java": (
                "package demo;\npublic class Unique { public void uniqueThing() {} }\n"
            ),
            "src/main/java/demo/Use.java": """
                package demo;

                public class Use {
                    private Foo foo;
                    private OrderMapper missingMapper;

                    public Use(OrderMapper mapper) {
                    }

                    public void run() {
                        foo.target();
                        missingMapper.doThing();
                        something.uniqueThing();
                        something.dup();
                        helper();
                    }

                    public void overloaded(int value) {
                    }

                    public void overloaded(String value) {
                    }

                    public void callOverload() {
                        overloaded(1);
                    }
                }
            """,
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    graph = build_relations(index)
    use_path = "src/main/java/demo/Use.java"
    missing_codes = {item.code for item in graph.missing}

    assert "ambiguous_field_type" in missing_codes
    assert "ambiguous_receiver_type" in missing_codes
    assert "ambiguous_same_name_call" in missing_codes
    assert "intra_class_target_missing" in missing_codes
    assert "ambiguous_intra_class_call" in missing_codes

    # 明确的歧义接收者不连边，也不退回同名兜底
    run_calls = [
        item
        for item in graph.relations
        if item.source_path == use_path and item.source_symbol == "Use.run"
    ]
    assert not any(item.target_symbol in {"Foo.target", "Foo.dup"} for item in run_calls)
    assert not any(item.kind == KIND_TYPED_CALL for item in run_calls)
    # 唯一同名方法才给出提示边
    unique_edges = [item for item in run_calls if item.kind == KIND_SAME_NAME_CALL]
    assert len(unique_edges) == 1
    assert unique_edges[0].target_symbol == "Unique.uniqueThing"

    overload_missing = [
        item
        for item in graph.missing
        if item.code == "ambiguous_intra_class_call" and item.source_symbol == "Use.callOverload"
    ]
    assert overload_missing and "多个重载" in overload_missing[0].detail

    # 明确字段类型未索引时不产生边
    assert not any(item.source_symbol == "Use" and item.kind == KIND_FIELD_TYPE for item in graph.relations)


def test_mapper_xml_missing_and_ambiguity_explanations(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/java/demo/mapper/GoodMapper.java": """
                package demo.mapper;

                import org.apache.ibatis.annotations.Mapper;
                import org.apache.ibatis.annotations.Select;

                @Mapper
                public interface GoodMapper {
                    String findOne(Long id);
                    int insert(String value);

                    @Select("select 1")
                    int annotated();
                }
            """,
            "src/main/java/demo/mapper/NoXmlMapper.java": """
                package demo.mapper;

                import org.apache.ibatis.annotations.Mapper;

                @Mapper
                public interface NoXmlMapper {
                    int doThing();
                }
            """,
            "src/main/resources/mapper/GoodMapper.xml": """
                <mapper namespace="demo.mapper.GoodMapper">
                  <select id="findOne">select * from t where id = #{id}</select>
                </mapper>
            """,
            "src/main/resources/mapper/GoodMapperDup.xml": """
                <mapper namespace="demo.mapper.GoodMapper">
                  <select id="findOne">select 2</select>
                </mapper>
            """,
            "src/main/resources/mapper/GhostMapper.xml": """
                <mapper namespace="demo.mapper.GhostMapper">
                  <select id="ghost">select 3</select>
                </mapper>
            """,
            "src/main/resources/mapper/NoNamespace.xml": """
                <mapper>
                  <select id="orphan">select 4</select>
                </mapper>
            """,
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    graph = build_relations(index)
    missing = {(item.code, item.source_symbol): item for item in graph.missing}

    ambiguous = missing[("ambiguous_mapper_xml", "GoodMapper.findOne")]
    assert ambiguous.path.endswith("GoodMapper.java")
    assert "多个" in ambiguous.detail or "存在多个" in ambiguous.detail
    assert ("xml_statement_missing", "GoodMapper.insert") in missing
    assert ("xml_mapper_missing", "NoXmlMapper.doThing") in missing
    assert any(
        item.code == "mapper_interface_missing" and "GhostMapper" in item.detail
        for item in graph.missing
    )
    assert any(
        item.code == "mapper_namespace_missing" and item.path.endswith("NoNamespace.xml")
        for item in graph.missing
    )
    # 有歧义/缺失时不连 mapper_xml 边
    assert not [item for item in graph.relations if item.kind == KIND_MAPPER_XML]
    # annotated() 有 @Select，不应报 xml_mapper_missing
    assert not any(
        item.source_symbol == "GoodMapper.annotated" for item in graph.missing
    )
