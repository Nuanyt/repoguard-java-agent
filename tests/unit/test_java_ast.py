"""T1-4 最小 Java AST 工具测试：3 个 fixture 文件快照 + 解析失败降级。"""

from __future__ import annotations

import json
from pathlib import Path

from repoguard.index.java_ast import parse_java, parse_java_file

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "fixtures" / "java-fixture-repo" / "src" / "main" / "java" / "com" / "repoguard" / "fixture"
SNAPSHOT_DIR = ROOT / "tests" / "snapshots" / "java_ast"

FIXTURE_FILES = ("OrderController.java", "OrderService.java", "OrderMapper.java")


def _snapshot(name: str) -> dict:
    return json.loads((SNAPSHOT_DIR / name.replace(".java", ".json")).read_text(encoding="utf-8"))


def test_fixture_ast_snapshots():
    for name in FIXTURE_FILES:
        ast = parse_java_file(str(FIXTURE_DIR / name))
        assert not ast.has_error, ast.errors
        data = ast.to_dict()
        data["path"] = name
        assert data == _snapshot(name), name


def test_ast_extracts_queries_and_line_numbers():
    ast = parse_java_file(str(FIXTURE_DIR / "OrderService.java"))
    assert ast.package == "com.repoguard.fixture.service"
    service = ast.type_named("OrderService")
    assert service is not None and service.kind == "class" and service.has_annotation("Service")

    submit = ast.methods_named("submit", "OrderService")[0]
    assert submit.has_annotation("Transactional")
    assert submit.line_start == 19 and submit.name_line == 20
    create = ast.methods_named("createOrder", "OrderService")[0]
    assert create.annotation("Transactional").arguments == "propagation = Propagation.REQUIRES_NEW"

    self_call = [call for call in ast.calls_in_method("OrderService", "submit") if call.name == "createOrder"]
    assert len(self_call) == 1 and self_call[0].receiver == "" and self_call[0].line_start == 21

    search = ast.methods_named("search", "OrderService")[0]
    assert search.throws == ("IOException",)
    for_each_calls = [call for call in ast.calls_in_method("OrderService", "search") if call.name == "forEach"]
    assert len(for_each_calls) == 1 and for_each_calls[0].receiver == "orders"

    loop = [item for item in ast.loops if item.owner_method == "refresh"]
    assert len(loop) == 1 and loop[0].kind == "enhanced_for" and loop[0].line_start == 44

    try_node = [item for item in ast.tries if item.owner_method == "createOrder"][0]
    assert try_node.has_finally and try_node.finally_text.startswith("finally {")
    catch_node = [item for item in ast.catches if item.owner_method == "createOrder"][0]
    assert catch_node.exception_types == ("RuntimeException",)
    thrown = [item for item in ast.throws if item.owner_method == "createOrder"][0]
    assert thrown.exception_type == "IllegalStateException"
    assert "insert failed" in thrown.expression

    mapper = parse_java_file(str(FIXTURE_DIR / "OrderMapper.java"))
    assert mapper.type_named("OrderMapper").kind == "interface"
    select_method = mapper.methods_named("selectByKeyword")[0]
    assert select_method.annotation("Select").arguments.startswith('"SELECT * FROM orders')
    assert "${orderBy}" in select_method.annotation("Select").arguments


def test_parse_failure_degrades_to_empty_ast_with_errors():
    broken = parse_java("package demo;\npublic class Broken {\n    void run( {\n}\n", path="Broken.java")
    assert broken.has_error
    assert broken.errors
    assert broken.errors[0].path == "Broken.java"
    assert broken.errors[0].line_start >= 1
    assert broken.types == ()
    assert broken.methods == ()
    assert broken.fields == ()
    assert broken.calls == ()
    assert broken.source  # 保留原文便于上游展示诊断，但结构化结果为空

    missing = parse_java_file(str(FIXTURE_DIR / "Missing.java"))
    assert missing.has_error and missing.errors[0].node_type == "io"
    assert missing.types == () and missing.methods == ()
