"""T2-1 索引测试：Java/XML/配置提取、增量缓存、降级与性能。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from repoguard.cli import app
from repoguard.index import (
    CACHE_FILENAME,
    INDEX_SCHEMA_VERSION,
    REDACTED_VALUE,
    IndexBuildError,
    build_index,
    parse_mybatis_xml,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "fixtures" / "java-fixture-repo"
REAL_MODULE = Path(
    r"C:\Users\zhangsy\Desktop\local-life-service-main\local-life-service-main\sky-server"
)


def _write_repo(repo: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    return repo


def test_fixture_repo_index_extracts_java_xml_and_config(tmp_path):
    cache_dir = tmp_path / "cache"
    index = build_index(FIXTURE_REPO, cache_dir=cache_dir)
    assert index.stats.total_files == 13
    assert index.stats.rebuilt_files == 13
    assert index.stats.reused_files == 0
    assert index.stats.failed_files == 0
    assert len(index.java_files) == 11
    assert len(index.xml_files) == 1
    assert len(index.config_files) == 1
    assert (cache_dir / CACHE_FILENAME).is_file()

    payload = json.loads((cache_dir / CACHE_FILENAME).read_text(encoding="utf-8"))
    assert payload["schema_version"] == INDEX_SCHEMA_VERSION
    assert len(payload["files"]) == 13
    assert all("source" not in item for item in payload["files"].values())  # 缓存不保存源码

    service = index.file("src/main/java/com/repoguard/fixture/OrderService.java")
    assert service is not None and service.kind == "java"
    assert service.java is not None and not service.java.has_error
    assert service.java.package == "com.repoguard.fixture.service"
    assert "org.springframework.transaction.annotation.Transactional" in service.java.imports
    types = {item.name: item for item in service.java.types}
    assert types["OrderService"].has_annotation("Service")
    fields = {item.name: item for item in service.java.fields}
    assert fields["orderMapper"].type_name == "OrderMapper"
    assert fields["orderMapper"].annotation("Autowired") is not None
    assert fields["cache"].type_name == "Map<String, Order>"

    methods = {item.name: item for item in service.java.methods}
    assert methods["submit"].annotation("Transactional") is not None
    assert methods["createOrder"].annotation("Transactional").arguments == (
        "propagation = Propagation.REQUIRES_NEW"
    )
    assert methods["search"].throws == ("IOException",)
    assert methods["refresh"].line_start == 43 and methods["refresh"].line_end == 47

    calls = {(item.owner_type, item.owner_method, item.name) for item in service.java.calls}
    assert ("OrderService", "submit", "createOrder") in calls
    assert ("OrderService", "createOrder", "insert") in calls
    assert ("OrderService", "search", "forEach") in calls
    loop = [item for item in service.java.loops if item.owner_method == "refresh"][0]
    assert loop.kind == "enhanced_for" and loop.line_start == 44
    try_node = [item for item in service.java.tries if item.owner_method == "createOrder"][0]
    assert try_node.has_finally and try_node.finally_line_start == 31
    catch_node = [item for item in service.java.catches if item.owner_method == "createOrder"][0]
    assert catch_node.exception_types == ("RuntimeException",)
    thrown = [item for item in service.java.throws if item.owner_method == "createOrder"][0]
    assert thrown.exception_type == "IllegalStateException"

    mapper = index.file("src/main/java/com/repoguard/fixture/OrderMapper.java")
    assert mapper is not None and len(mapper.sql_annotations) == 1
    sql_ann = mapper.sql_annotations[0]
    assert sql_ann.annotation == "Select" and sql_ann.owner_method == "selectByKeyword"
    assert sql_ann.placeholders[0].kind == "$" and sql_ann.placeholders[0].expression == "orderBy"
    assert sql_ann.placeholders[0].line == 10

    xml_entry = index.file("src/main/resources/mapper/OrderMapper.xml")
    assert xml_entry is not None and xml_entry.mybatis is not None
    mybatis = xml_entry.mybatis
    assert mybatis.namespace == "com.repoguard.fixture.mapper.OrderMapper"
    assert mybatis.errors == ()
    statements = {item.id: item for item in mybatis.statements}
    assert set(statements) == {
        "selectByKeyword",
        "selectItemsByOrderId",
        "insert",
        "cancel",
        "deleteById",
    }
    select_stmt = statements["selectByKeyword"]
    assert select_stmt.tag == "select" and select_stmt.line_start == 9 and select_stmt.line_end == 13
    assert [item.text for item in select_stmt.placeholders] == ["${orderBy}"]
    assert select_stmt.placeholders[0].line == 12 and select_stmt.placeholders[0].column == 14
    assert "legacyIgnored" not in select_stmt.sql  # XML 注释被忽略
    assert "legacyIgnored" not in [item.expression for item in select_stmt.placeholders]
    insert_stmt = statements["insert"]
    assert insert_stmt.tag == "insert"
    assert [item.text for item in insert_stmt.placeholders] == ["#{userId}", "#{status}"]
    assert all(item.kind == "#" for item in insert_stmt.placeholders)
    assert statements["selectItemsByOrderId"].placeholders[0].line == 16

    config_entries = {
        item.key: item for item in index.config_files[0].config_entries
    }
    assert config_entries["spring.transaction.default-timeout"].category == "transaction"
    assert config_entries["spring.transaction.default-timeout"].value == "30"
    assert config_entries["spring.transaction.default-timeout"].line_start == 3
    assert config_entries["spring.jackson.serialization.write-dates-as-timestamps"].category == "jackson"
    assert config_entries["spring.cache.type"].category == "cache"
    assert config_entries["spring.task.execution.pool.core-size"].category == "thread_pool"
    assert config_entries["mybatis-plus.mapper-locations"].category == "mybatis"
    assert config_entries["mybatis-plus.mapper-locations"].value == "classpath*:/mapper/**/*.xml"
    # 仅规则相关键；没有无关的 server/logging 配置
    assert all(not key.startswith(("server.", "logging.")) for key in config_entries)


def test_java_ast_index_conditions_and_degraded_parse(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/java/demo/Conditions.java": """
                package demo;

                public class Conditions {
                    void check(int x) {
                        if (x > 0) {
                            x++;
                        }
                        int y = x > 0 ? 1 : 2;
                        switch (x) {
                            case 1: break;
                            default: break;
                        }
                    }
                }
            """,
            "src/main/java/demo/Broken.java": """
                package demo;
                public class Broken {
                    void run( {
                }
            """,
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    conditions = index.file("src/main/java/demo/Conditions.java").java.conditions
    assert [item.kind for item in conditions] == ["if", "ternary", "switch"]
    assert conditions[0].owner_method == "check"
    assert conditions[0].header == "(x > 0)"

    broken = index.file("src/main/java/demo/Broken.java")
    assert broken is not None and broken.java.has_error
    assert broken.errors and "syntax error" in broken.errors[0]
    assert index.stats.failed_files == 1


def test_mybatis_xml_parser_handles_errors_and_comments():
    parsed = parse_mybatis_xml(
        """
        <mapper namespace="demo.Mapper">
          <!-- ${ignored} #{ignored} -->
          <select id="find">
            select * from t where id = #{id} order by ${col}
          </select>
        </mapper>
        """,
        "Mapper.xml",
    )
    assert parsed.namespace == "demo.Mapper"
    assert parsed.errors == ()
    statement = parsed.statements[0]
    assert [item.text for item in statement.placeholders] == ["#{id}", "${col}"]
    assert {item.line for item in statement.placeholders} == {5}

    broken = parse_mybatis_xml("<mapper namespace='x'><select id='a'>", "Broken.xml")
    assert broken.errors and "xml parse error" in broken.errors[0]
    not_mapper = parse_mybatis_xml("<project><name>x</name></project>", "pom.xml")
    assert not_mapper.errors == ("root element is not <mapper>",)
    no_namespace = parse_mybatis_xml("<mapper><select id='a'>select 1</select></mapper>", "x.xml")
    assert "mapper element is missing namespace" in no_namespace.errors


def test_config_index_filters_keys_redacts_secrets_and_parses_properties(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/resources/application-dev.yml": """
                spring:
                  datasource:
                    url: jdbc:mysql://db.internal/app
                    password: super-secret-db-password
                  redis:
                    host: cache.internal
                    password: super-secret-redis-password
                  jackson:
                    time-zone: UTC
                  transaction:
                    default-timeout: 15
                server:
                  port: 8080
                logging:
                  level:
                    root: DEBUG
                sky:
                  jwt:
                    admin-secret-key: super-secret-jwt
            """,
            "src/main/resources/application-test.properties": """
                # comment
                spring.task.execution.pool.core-size=4
                spring.transaction.default-timeout=12
                spring.data.redis.password=super-secret-props-password
                spring.jackson.serialization.write-dates-as-timestamps=false
                logging.level.root=DEBUG
                server.port=9090
            """,
            "src/main/resources/application-extra.yml": """
                spring:
                  cache:
                    type: redis
                  cache:
                    cache-names: [orders, products]
            """,
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    assert len(index.config_files) == 3

    yaml_entries = {
        item.key: item
        for item in index.file("src/main/resources/application-dev.yml").config_entries
    }
    assert yaml_entries["spring.redis.host"].value == "cache.internal"
    assert yaml_entries["spring.redis.password"].value == REDACTED_VALUE
    assert yaml_entries["spring.jackson.time-zone"].category == "jackson"
    assert yaml_entries["spring.transaction.default-timeout"].value == "15"
    assert "spring.datasource.password" not in yaml_entries
    assert "server.port" not in yaml_entries
    assert "logging.level.root" not in yaml_entries
    assert "sky.jwt.admin-secret-key" not in yaml_entries

    props_entries = {
        item.key: item
        for item in index.file("src/main/resources/application-test.properties").config_entries
    }
    assert props_entries["spring.task.execution.pool.core-size"].value == "4"
    assert props_entries["spring.task.execution.pool.core-size"].category == "thread_pool"
    assert props_entries["spring.task.execution.pool.core-size"].line_start == 3
    assert props_entries["spring.transaction.default-timeout"].value == "12"
    assert props_entries["spring.data.redis.password"].value == REDACTED_VALUE
    assert props_entries["spring.jackson.serialization.write-dates-as-timestamps"].value == "false"
    assert "logging.level.root" not in props_entries
    assert "server.port" not in props_entries

    cache_text = (tmp_path / "cache" / CACHE_FILENAME).read_text(encoding="utf-8")
    serialized = json.dumps(index.to_dict(), ensure_ascii=False)
    for secret in (
        "super-secret-db-password",
        "super-secret-redis-password",
        "super-secret-jwt",
        "super-secret-props-password",
    ):
        assert secret not in cache_text
        assert secret not in serialized


def test_incremental_cache_reuses_unchanged_and_rebuilds_changed_files(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/java/demo/A.java": "package demo;\npublic class A { void a() {} }\n",
            "src/main/java/demo/B.java": "package demo;\npublic class B { void b() {} }\n",
            "src/main/resources/mapper/BMapper.xml": (
                '<mapper namespace="demo.BMapper"><select id="find">select 1</select></mapper>\n'
            ),
            "src/main/resources/application.yml": "spring:\n  cache:\n    type: redis\n",
            "pom.xml": "<project><name>ignored</name></project>\n",
            "README.md": "# ignored\n",
        },
    )
    # 默认缓存位于 <repo>/.repoguard/index/index.json
    first = build_index(repo)
    cache_file = repo / ".repoguard" / "index" / CACHE_FILENAME
    assert cache_file.is_file()
    assert first.stats.rebuilt_files == 4 and first.stats.reused_files == 0
    assert first.file("pom.xml") is None and first.file("README.md") is None
    assert (repo / ".repoguard" / "index" / CACHE_FILENAME).stat().st_size > 0

    second = build_index(repo)
    assert second.stats.rebuilt_files == 0
    assert second.stats.reused_files == 4
    assert second.stats.rebuilt_paths == ()
    assert second.stats.removed_paths == ()
    assert second.file("src/main/java/demo/A.java").sha256 == first.file("src/main/java/demo/A.java").sha256

    a_path = repo / "src/main/java/demo/A.java"
    a_path.write_text(
        "package demo;\npublic class A { void a() {} void changed() {} }\n", encoding="utf-8"
    )
    third = build_index(repo)
    assert third.stats.rebuilt_paths == ("src/main/java/demo/A.java",)
    assert third.stats.rebuilt_files == 1
    assert third.stats.reused_files == 3
    assert third.file("src/main/java/demo/A.java").sha256 != first.file("src/main/java/demo/A.java").sha256
    assert len(third.file("src/main/java/demo/A.java").methods) == 2

    (repo / "src/main/java/demo/B.java").unlink()
    fourth = build_index(repo)
    assert fourth.stats.removed_paths == ("src/main/java/demo/B.java",)
    assert fourth.file("src/main/java/demo/B.java") is None
    assert fourth.stats.rebuilt_files == 0 and fourth.stats.reused_files == 3

    _write_repo(
        repo,
        {"src/main/java/demo/C.java": "package demo;\npublic class C { void c() {} }\n"},
    )
    fifth = build_index(repo)
    assert fifth.stats.rebuilt_paths == ("src/main/java/demo/C.java",)
    assert fifth.stats.reused_files == 3
    assert fifth.stats.total_files == 4

    # XML 从 mapper 改为非 mapper 后，旧记录被移除
    (repo / "src/main/resources/mapper/BMapper.xml").write_text(
        "<project><name>not mapper</name></project>\n", encoding="utf-8"
    )
    sixth = build_index(repo)
    assert sixth.stats.removed_paths == ("src/main/resources/mapper/BMapper.xml",)
    assert sixth.file("src/main/resources/mapper/BMapper.xml") is None
    assert sixth.stats.rebuilt_files == 0

    forced = build_index(repo, force_rebuild=True)
    assert forced.stats.reused_files == 0
    assert forced.stats.rebuilt_files == 3
    assert forced.stats.rebuilt_paths == tuple(sorted(forced.paths))

    # 损坏缓存：忽略旧内容并全部重建，不崩溃
    cache_file.write_text("{corrupt", encoding="utf-8")
    recovered = build_index(repo)
    assert recovered.stats.rebuilt_files == 3 and recovered.stats.reused_files == 0
    assert json.loads(cache_file.read_text(encoding="utf-8"))["schema_version"] == INDEX_SCHEMA_VERSION

    with pytest.raises(IndexBuildError, match="not a directory"):
        build_index(tmp_path / "missing-repo")


def test_failed_xml_and_config_are_indexed_with_errors(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/resources/mapper/Broken.xml": '<mapper namespace="x"><select id="a">',
            "src/main/resources/application-bad.yml": "spring:\n  cache: [unclosed\n",
        },
    )
    index = build_index(repo, cache_dir=tmp_path / "cache")
    assert index.stats.total_files == 2
    assert index.stats.failed_files == 2
    assert index.file("src/main/resources/mapper/Broken.xml").errors
    assert index.file("src/main/resources/application-bad.yml").errors


def test_index_read_paths_are_confined_to_repository(tmp_path):
    repo = _write_repo(
        tmp_path / "repo", {"src/main/java/demo/A.java": "package demo; class A {}\n"}
    )
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    index = build_index(repo, cache_dir=tmp_path / "cache")
    assert index.file("../outside.txt") is None
    with pytest.raises(ValueError):
        index.read_text("../outside.txt")
    with pytest.raises(ValueError):
        index.read_text(str(tmp_path / "outside.txt"))
    assert index.slice_lines("src/main/java/demo/A.java", 1, 1) == "package demo; class A {}"


def test_single_file_index_under_two_seconds(tmp_path):
    repo = _write_repo(
        tmp_path / "repo",
        {
            "src/main/java/demo/Heavy.java": "\n".join(
                ["package demo;", "public class Heavy {"]
                + [f"    public int method{i}(int x) {{ return x + {i}; }}" for i in range(60)]
                + ["}"]
            ),
        },
    )
    started = time.perf_counter()
    index = build_index(repo, cache_dir=tmp_path / "cache")
    wall_ms = (time.perf_counter() - started) * 1000.0
    assert index.stats.total_files == 1
    assert index.stats.rebuilt_files == 1
    assert index.stats.elapsed_ms < 2000.0
    assert wall_ms < 2000.0

    # 修改后增量重建单文件也应在 2s 内
    (repo / "src/main/java/demo/Heavy.java").write_text(
        "package demo;\npublic class Heavy { void changed() {} }\n", encoding="utf-8"
    )
    changed = build_index(repo, cache_dir=tmp_path / "cache")
    assert changed.stats.rebuilt_paths == ("src/main/java/demo/Heavy.java",)
    assert changed.stats.elapsed_ms < 2000.0


def test_cli_index_command_json_and_incremental(tmp_path):
    runner = CliRunner()
    cache_dir = tmp_path / "cache"
    result = runner.invoke(
        app,
        ["index", "--repo", str(FIXTURE_REPO), "--cache-dir", str(cache_dir), "--json"],
    )
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert summary["counts"]["files"] == 13
    assert summary["counts"]["java"] == 11
    assert summary["stats"]["rebuilt_files"] == 13
    assert summary["stats"]["reused_files"] == 0
    assert "files" not in summary

    second = runner.invoke(
        app, ["index", "--repo", str(FIXTURE_REPO), "--cache-dir", str(cache_dir), "--json"]
    )
    assert second.exit_code == 0, second.output
    summary2 = json.loads(second.stdout)
    assert summary2["stats"]["rebuilt_files"] == 0
    assert summary2["stats"]["reused_files"] == 13

    text_result = runner.invoke(
        app, ["index", "--repo", str(FIXTURE_REPO), "--cache-dir", str(cache_dir)]
    )
    assert text_result.exit_code == 0
    assert "indexed 13 files" in text_result.output

    missing = runner.invoke(app, ["index", "--repo", str(tmp_path / "nope")])
    assert missing.exit_code == 2
    assert "仓库目录不存在" in missing.output


@pytest.mark.skipif(not REAL_MODULE.is_dir(), reason="local real repository module is not available")
def test_real_repo_module_index_and_redaction(tmp_path):
    index = build_index(REAL_MODULE, cache_dir=tmp_path / "cache")
    assert len(index.java_files) >= 50
    assert len(index.xml_files) >= 5
    assert len(index.config_files) >= 1
    assert index.stats.total_files >= 60
    assert index.stats.rebuilt_files == index.stats.total_files

    # 至少可定位 Mapper XML statement
    all_statements = [
        statement
        for entry in index.xml_files
        if entry.mybatis is not None
        for statement in entry.mybatis.statements
    ]
    assert len(all_statements) >= 20
    assert any(entry.mybatis.namespace for entry in index.xml_files if entry.mybatis)

    # 真实配置中的敏感值必须脱敏，且不相关命名空间不进入索引
    config_payload = json.dumps(
        [
            item.to_dict()
            for entry in index.config_files
            for item in entry.config_entries
        ],
        ensure_ascii=False,
    )
    assert "change_me_jwt" not in config_payload
    assert "access-key-secret" not in config_payload
    assert "spring.redis.password" in config_payload
    assert "logging." not in config_payload
    entries = [
        item
        for entry in index.config_files
        for item in entry.config_entries
    ]
    assert entries
    assert all(not item.key.startswith(("logging.", "server.")) for item in entries)
    assert all("jwt" not in item.key.lower() and "alioss" not in item.key.lower() for item in entries)
    for item in entries:
        lowered = item.key.lower()
        if any(token in lowered for token in ("password", "secret", "token")):
            assert item.value == REDACTED_VALUE

    # 重复建立只复用缓存
    second = build_index(REAL_MODULE, cache_dir=tmp_path / "cache")
    assert second.stats.reused_files == second.stats.total_files
    assert second.stats.rebuilt_files == 0
