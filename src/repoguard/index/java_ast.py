"""最小 Java AST 工具（T1-4）。

基于 tree-sitter-java 提取类/接口/枚举、字段、方法、注解、方法调用、对象创建、
循环、try/catch/finally 与 throw 的行号信息，为 Phase 1 规则提供确定性输入。
解析失败（含语法错误节点）时优雅降级为空结构，并在 ``errors`` 中记录原因。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator

import tree_sitter_java
from tree_sitter import Language, Node, Parser

_LANGUAGE = Language(tree_sitter_java.language())
_PARSER = Parser(_LANGUAGE)

_TYPE_NODES: dict[str, str] = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "annotation_type_declaration": "@interface",
}
_METHOD_NODES: frozenset[str] = frozenset(
    {"method_declaration", "constructor_declaration", "compact_constructor_declaration"}
)
_FIELD_NODES: frozenset[str] = frozenset({"field_declaration", "constant_declaration"})
_LOOP_NODES: dict[str, str] = {
    "for_statement": "for",
    "enhanced_for_statement": "enhanced_for",
    "while_statement": "while",
    "do_statement": "do",
}
_CONDITION_NODES: dict[str, str] = {
    "if_statement": "if",
    "switch_expression": "switch",
    "switch_statement": "switch",
    "ternary_expression": "ternary",
}
_ANNOTATION_NODES: frozenset[str] = frozenset({"annotation", "marker_annotation"})
_THROWS_PREFIX_RE = re.compile(r"^\s*throws\s+")


@dataclass(frozen=True)
class JavaAnnotation:
    name: str
    arguments: str
    text: str
    line_start: int
    line_end: int

    @property
    def simple_name(self) -> str:
        return _simple_name(self.name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "arguments": self.arguments,
            "text": self.text,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True)
class JavaParameter:
    name: str
    type_name: str
    text: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type_name": self.type_name,
            "text": self.text,
            "line": self.line,
        }


@dataclass(frozen=True)
class JavaType:
    name: str
    kind: str
    annotations: tuple[JavaAnnotation, ...]
    modifiers: tuple[str, ...]
    superclass: str
    interfaces: tuple[str, ...]
    line_start: int
    line_end: int
    owner: str

    def has_annotation(self, name: str) -> bool:
        return any(item.simple_name == name for item in self.annotations)

    def annotation(self, name: str) -> JavaAnnotation | None:
        return next((item for item in self.annotations if item.simple_name == name), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "annotations": [item.to_dict() for item in self.annotations],
            "modifiers": list(self.modifiers),
            "superclass": self.superclass,
            "interfaces": list(self.interfaces),
            "line_start": self.line_start,
            "line_end": self.line_end,
            "owner": self.owner,
        }


@dataclass(frozen=True)
class JavaField:
    name: str
    type_name: str
    annotations: tuple[JavaAnnotation, ...]
    modifiers: tuple[str, ...]
    owner: str
    line_start: int
    line_end: int
    name_line: int
    initializer: str = ""

    @property
    def is_static(self) -> bool:
        return "static" in self.modifiers

    def has_annotation(self, name: str) -> bool:
        return any(item.simple_name == name for item in self.annotations)

    def annotation(self, name: str) -> JavaAnnotation | None:
        return next((item for item in self.annotations if item.simple_name == name), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type_name": self.type_name,
            "annotations": [item.to_dict() for item in self.annotations],
            "modifiers": list(self.modifiers),
            "owner": self.owner,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "name_line": self.name_line,
            "initializer": self.initializer,
        }


@dataclass(frozen=True)
class JavaMethod:
    name: str
    return_type: str
    parameters: tuple[JavaParameter, ...]
    annotations: tuple[JavaAnnotation, ...]
    modifiers: tuple[str, ...]
    throws: tuple[str, ...]
    owner: str
    line_start: int
    line_end: int
    name_line: int
    body_start: int
    body_end: int
    is_constructor: bool = False

    @property
    def is_private(self) -> bool:
        return "private" in self.modifiers

    @property
    def is_final(self) -> bool:
        return "final" in self.modifiers

    @property
    def is_static(self) -> bool:
        return "static" in self.modifiers

    def has_annotation(self, name: str) -> bool:
        return any(item.simple_name == name for item in self.annotations)

    def annotation(self, name: str) -> JavaAnnotation | None:
        return next((item for item in self.annotations if item.simple_name == name), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "return_type": self.return_type,
            "parameters": [item.to_dict() for item in self.parameters],
            "annotations": [item.to_dict() for item in self.annotations],
            "modifiers": list(self.modifiers),
            "throws": list(self.throws),
            "owner": self.owner,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "name_line": self.name_line,
            "body_start": self.body_start,
            "body_end": self.body_end,
            "is_constructor": self.is_constructor,
        }


@dataclass(frozen=True)
class JavaCall:
    name: str
    receiver: str
    arguments: str
    owner_type: str
    owner_method: str
    line_start: int
    line_end: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "receiver": self.receiver,
            "arguments": self.arguments,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "text": self.text,
        }


@dataclass(frozen=True)
class JavaCreation:
    type_name: str
    arguments: str
    owner_type: str
    owner_method: str
    line_start: int
    line_end: int
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "type_name": self.type_name,
            "arguments": self.arguments,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "text": self.text,
        }


@dataclass(frozen=True)
class JavaLoop:
    kind: str
    header: str
    owner_type: str
    owner_method: str
    line_start: int
    line_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "header": self.header,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True)
class JavaTry:
    line_start: int
    line_end: int
    try_body_start: int
    try_body_end: int
    has_finally: bool
    finally_line_start: int | None
    finally_line_end: int | None
    finally_text: str
    owner_type: str
    owner_method: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_start": self.line_start,
            "line_end": self.line_end,
            "try_body_start": self.try_body_start,
            "try_body_end": self.try_body_end,
            "has_finally": self.has_finally,
            "finally_line_start": self.finally_line_start,
            "finally_line_end": self.finally_line_end,
            "finally_text": self.finally_text,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
        }


@dataclass(frozen=True)
class JavaCatch:
    exception_types: tuple[str, ...]
    variable: str
    body: str
    owner_type: str
    owner_method: str
    line_start: int
    line_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "exception_types": list(self.exception_types),
            "variable": self.variable,
            "body": self.body,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True)
class JavaThrow:
    expression: str
    exception_type: str
    owner_type: str
    owner_method: str
    line_start: int
    line_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "expression": self.expression,
            "exception_type": self.exception_type,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True)
class JavaCondition:
    kind: str
    header: str
    owner_type: str
    owner_method: str
    line_start: int
    line_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "header": self.header,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True)
class JavaParseErrorRecord:
    path: str
    message: str
    node_type: str
    line_start: int
    line_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "message": self.message,
            "node_type": self.node_type,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }


@dataclass(frozen=True)
class JavaAst:
    path: str
    source: str
    package: str = ""
    imports: tuple[str, ...] = ()
    types: tuple[JavaType, ...] = ()
    fields: tuple[JavaField, ...] = ()
    methods: tuple[JavaMethod, ...] = ()
    calls: tuple[JavaCall, ...] = ()
    creations: tuple[JavaCreation, ...] = ()
    loops: tuple[JavaLoop, ...] = ()
    conditions: tuple[JavaCondition, ...] = ()
    tries: tuple[JavaTry, ...] = ()
    catches: tuple[JavaCatch, ...] = ()
    throws: tuple[JavaThrow, ...] = ()
    errors: tuple[JavaParseErrorRecord, ...] = ()
    has_error: bool = False
    _lines: tuple[str, ...] = field(default=(), repr=False, compare=False)

    @property
    def lines(self) -> tuple[str, ...]:
        if self._lines:
            return self._lines
        return tuple(self.source.split("\n"))

    @property
    def line_count(self) -> int:
        return len(self.lines)

    def slice_lines(self, line_start: int, line_end: int) -> str:
        """按 1-based 闭区间返回源码行；越界自动裁剪。"""
        if line_start < 1:
            line_start = 1
        if line_end > self.line_count:
            line_end = self.line_count
        if line_start > line_end:
            return ""
        return "\n".join(self.lines[line_start - 1 : line_end])

    def type_named(self, name: str) -> JavaType | None:
        return next((item for item in self.types if item.name == name), None)

    def methods_of(self, owner: str) -> tuple[JavaMethod, ...]:
        return tuple(item for item in self.methods if item.owner == owner)

    def methods_named(self, name: str, owner: str | None = None) -> tuple[JavaMethod, ...]:
        return tuple(
            item
            for item in self.methods
            if item.name == name and (owner is None or item.owner == owner)
        )

    def fields_of(self, owner: str) -> tuple[JavaField, ...]:
        return tuple(item for item in self.fields if item.owner == owner)

    def calls_in_method(self, owner: str, method: str) -> tuple[JavaCall, ...]:
        return tuple(
            item for item in self.calls if item.owner_type == owner and item.owner_method == method
        )

    def has_parse_error(self) -> bool:
        return bool(self.errors) or self.has_error

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "package": self.package,
            "imports": list(self.imports),
            "types": [item.to_dict() for item in self.types],
            "fields": [item.to_dict() for item in self.fields],
            "methods": [item.to_dict() for item in self.methods],
            "calls": [item.to_dict() for item in self.calls],
            "creations": [item.to_dict() for item in self.creations],
            "loops": [item.to_dict() for item in self.loops],
            "conditions": [item.to_dict() for item in self.conditions],
            "tries": [item.to_dict() for item in self.tries],
            "catches": [item.to_dict() for item in self.catches],
            "throws": [item.to_dict() for item in self.throws],
            "errors": [item.to_dict() for item in self.errors],
            "has_error": self.has_error,
        }


def _simple_name(name: str) -> str:
    text = name.strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text.replace("()", "").strip()


def _node_text(source: bytes, node: Node | None) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()


def _strip_parens(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("(") and stripped.endswith(")"):
        inner = stripped[1:-1]
        # 仅当最外层括号确实配对时才去掉，避免 "(a) + (b)" 误剥。
        depth = 0
        for index, ch in enumerate(stripped):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and index != len(stripped) - 1:
                    return stripped
        return inner.strip()
    return stripped


def _split_top_level(text: str, separator: str = ",") -> list[str]:
    items: list[str] = []
    depth = 0
    start = 0
    for index, ch in enumerate(text):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == separator and depth == 0:
            items.append(text[start:index].strip())
            start = index + 1
    tail = text[start:].strip()
    if tail:
        items.append(tail)
    return items


def _line_span(node: Node) -> tuple[int, int]:
    return node.start_point[0] + 1, node.end_point[0] + 1


def _parse_annotation_node(source: bytes, child: Node) -> JavaAnnotation:
    name = _node_text(source, child.child_by_field_name("name"))
    args_node = child.child_by_field_name("arguments")
    args_text = _strip_parens(_node_text(source, args_node)) if args_node is not None else ""
    start, end = _line_span(child)
    return JavaAnnotation(
        name=name,
        arguments=args_text,
        text=_node_text(source, child),
        line_start=start,
        line_end=end,
    )


def _parse_annotations(source: bytes, container: Node | None) -> tuple[tuple[JavaAnnotation, ...], tuple[str, ...]]:
    """从声明节点的直接 modifiers 子节点（或直接注解子节点）提取注解与修饰符。"""
    if container is None:
        return (), ()
    annotations: list[JavaAnnotation] = []
    modifiers: list[str] = []
    modifier_holders: list[Node] = []
    for child in container.children:
        if child.type == "modifiers":
            modifier_holders.append(child)
        elif child.type in _ANNOTATION_NODES:
            annotations.append(_parse_annotation_node(source, child))
    for holder in modifier_holders:
        for child in holder.children:
            if child.type in _ANNOTATION_NODES:
                annotations.append(_parse_annotation_node(source, child))
            else:
                token = _node_text(source, child)
                if token and not token.startswith("@"):
                    modifiers.append(token)
    annotations.sort(key=lambda item: (item.line_start, item.line_end))
    return tuple(annotations), tuple(modifiers)


def _parse_parameters(source: bytes, params_node: Node | None) -> tuple[JavaParameter, ...]:
    if params_node is None:
        return ()
    params: list[JavaParameter] = []
    for child in params_node.children:
        if child.type not in ("formal_parameter", "spread_parameter", "receiver_parameter"):
            continue
        if child.type == "spread_parameter":
            text = _node_text(source, child)
            type_node = child.child_by_field_name("type")
            type_name = (_node_text(source, type_node) + "...") if type_node is not None else ""
            name = ""
            for sub in child.children:
                if sub.type == "variable_declarator":
                    name = _node_text(source, sub.child_by_field_name("name"))
            params.append(JavaParameter(name=name, type_name=type_name, text=text, line=child.start_point[0] + 1))
            continue
        if child.type == "receiver_parameter":
            continue
        type_name = _node_text(source, child.child_by_field_name("type"))
        name = _node_text(source, child.child_by_field_name("name"))
        params.append(
            JavaParameter(
                name=name,
                type_name=type_name,
                text=_node_text(source, child),
                line=child.start_point[0] + 1,
            )
        )
    return tuple(params)


def _parse_throws(source: bytes, throws_node: Node | None) -> tuple[str, ...]:
    if throws_node is None:
        return ()
    raw = _node_text(source, throws_node)
    raw = _THROWS_PREFIX_RE.sub("", raw)
    return tuple(item.strip() for item in _split_top_level(raw) if item.strip())


def _parse_interfaces(source: bytes, interfaces_node: Node | None) -> tuple[str, ...]:
    if interfaces_node is None:
        return ()
    raw = _node_text(source, interfaces_node)
    raw = re.sub(r"^\s*(?:implements|extends)\s+", "", raw)
    return tuple(item.strip() for item in _split_top_level(raw) if item.strip())


def _error_nodes(node: Node) -> Iterator[Node]:
    if node.type == "ERROR" or node.is_missing:
        yield node
    for child in node.children:
        yield from _error_nodes(child)


def _degraded_ast(path: str, source_text: str, errors: list[JavaParseErrorRecord]) -> JavaAst:
    return JavaAst(
        path=path,
        source=source_text,
        errors=tuple(errors),
        has_error=True,
        _lines=tuple(source_text.split("\n")),
    )


def parse_java(source: str | bytes, path: str = "") -> JavaAst:
    """解析 Java 源码；出现语法错误或解析异常时返回空结构并记录 ``errors``。"""
    if isinstance(source, bytes):
        source_text = source.decode("utf-8", errors="replace")
    elif isinstance(source, str):
        source_text = source
    else:
        raise TypeError("source must be str or bytes")
    source_text = source_text.replace("\r\n", "\n").replace("\r", "\n")
    source_bytes = source_text.encode("utf-8")

    try:
        tree = _PARSER.parse(source_bytes)
        root = tree.root_node
    except Exception as exc:  # pragma: no cover - 防御性降级
        return _degraded_ast(
            path,
            source_text,
            [JavaParseErrorRecord(path=path, message=f"parser exception: {exc}", node_type="parser", line_start=1, line_end=1)],
        )

    syntax_errors: list[JavaParseErrorRecord] = []
    for err in _error_nodes(root):
        start, end = _line_span(err)
        syntax_errors.append(
            JavaParseErrorRecord(
                path=path,
                message="missing token" if err.is_missing else "syntax error",
                node_type=err.type,
                line_start=start,
                line_end=end,
            )
        )
    if syntax_errors:
        return _degraded_ast(path, source_text, syntax_errors)

    package = ""
    imports: list[str] = []
    types: list[JavaType] = []
    fields: list[JavaField] = []
    methods: list[JavaMethod] = []
    calls: list[JavaCall] = []
    creations: list[JavaCreation] = []
    loops: list[JavaLoop] = []
    conditions: list[JavaCondition] = []
    tries: list[JavaTry] = []
    catches: list[JavaCatch] = []
    throws: list[JavaThrow] = []

    def parse_type_node(node: Node, owner: str) -> JavaType:
        annotations, modifiers = _parse_annotations(source_bytes, node)
        name = _node_text(source_bytes, node.child_by_field_name("name"))
        superclass = _node_text(source_bytes, node.child_by_field_name("superclass"))
        interfaces_node = node.child_by_field_name("interfaces")
        if interfaces_node is None:
            interfaces_node = node.child_by_field_name("extends_interfaces")
        if interfaces_node is None:
            for child in node.children:
                if child.type in ("super_interfaces", "extends_interfaces"):
                    interfaces_node = child
                    break
        interfaces = _parse_interfaces(source_bytes, interfaces_node)
        start, end = _line_span(node)
        return JavaType(
            name=name,
            kind=_TYPE_NODES[node.type],
            annotations=annotations,
            modifiers=modifiers,
            superclass=superclass,
            interfaces=interfaces,
            line_start=start,
            line_end=end,
            owner=owner,
        )

    def parse_method_node(node: Node, owner: str) -> JavaMethod:
        annotations, modifiers = _parse_annotations(source_bytes, node)
        is_constructor = node.type in ("constructor_declaration", "compact_constructor_declaration")
        name_node = node.child_by_field_name("name")
        name = _node_text(source_bytes, name_node)
        if not name and is_constructor:
            name = owner
        return_type = "" if is_constructor else _node_text(source_bytes, node.child_by_field_name("type"))
        params = _parse_parameters(source_bytes, node.child_by_field_name("parameters"))
        throws_node = None
        for child in node.children:
            if child.type == "throws":
                throws_node = child
                break
        throws_types = _parse_throws(source_bytes, throws_node)
        body = node.child_by_field_name("body")
        start, end = _line_span(node)
        name_line = name_node.start_point[0] + 1 if name_node is not None else start
        if body is not None:
            body_start, body_end = _line_span(body)
        else:
            body_start, body_end = name_line, name_line
        return JavaMethod(
            name=name,
            return_type=return_type,
            parameters=params,
            annotations=annotations,
            modifiers=modifiers,
            throws=throws_types,
            owner=owner,
            line_start=start,
            line_end=end,
            name_line=name_line,
            body_start=body_start,
            body_end=body_end,
            is_constructor=is_constructor,
        )

    def parse_field_nodes(node: Node, owner: str) -> list[JavaField]:
        annotations, modifiers = _parse_annotations(source_bytes, node)
        type_name = _node_text(source_bytes, node.child_by_field_name("type"))
        start, end = _line_span(node)
        result: list[JavaField] = []
        for child in node.children:
            if child.type != "variable_declarator":
                continue
            name_node = child.child_by_field_name("name")
            name = _node_text(source_bytes, name_node)
            if not name:
                continue
            value_node = child.child_by_field_name("value")
            result.append(
                JavaField(
                    name=name,
                    type_name=type_name,
                    annotations=annotations,
                    modifiers=modifiers,
                    owner=owner,
                    line_start=start,
                    line_end=end,
                    name_line=name_node.start_point[0] + 1,
                    initializer=_node_text(source_bytes, value_node),
                )
            )
        return result

    def walk(node: Node, owner_type: str, owner_method: str) -> None:
        nonlocal package
        node_type = node.type
        if node_type in _TYPE_NODES:
            type_info = parse_type_node(node, owner_type)
            types.append(type_info)
            body = node.child_by_field_name("body")
            if body is not None:
                for child in body.named_children:
                    walk(child, type_info.name or owner_type, "")
            return
        if node_type in _METHOD_NODES:
            method_info = parse_method_node(node, owner_type)
            methods.append(method_info)
            body = node.child_by_field_name("body")
            if body is not None:
                for child in body.named_children:
                    walk(child, owner_type, method_info.name)
            return
        if node_type in _FIELD_NODES:
            parsed_fields = parse_field_nodes(node, owner_type)
            fields.extend(parsed_fields)
            for child in node.children:
                if child.type == "variable_declarator":
                    value_node = child.child_by_field_name("value")
                    if value_node is not None:
                        walk(value_node, owner_type, "")
            return
        if node_type == "package_declaration":
            for child in node.named_children:
                if child.type in ("scoped_identifier", "identifier"):
                    package = _node_text(source_bytes, child)
                    break
            return
        if node_type == "import_declaration":
            raw = _node_text(source_bytes, node)
            raw = re.sub(r"^\s*import\s+(?:static\s+)?", "", raw).rstrip(";").strip()
            if raw:
                imports.append(raw)
            return
        if node_type == "method_invocation":
            start, end = _line_span(node)
            calls.append(
                JavaCall(
                    name=_node_text(source_bytes, node.child_by_field_name("name")),
                    receiver=_node_text(source_bytes, node.child_by_field_name("object")),
                    arguments=_strip_parens(_node_text(source_bytes, node.child_by_field_name("arguments"))),
                    owner_type=owner_type,
                    owner_method=owner_method,
                    line_start=start,
                    line_end=end,
                    text=_node_text(source_bytes, node),
                )
            )
        elif node_type == "object_creation_expression":
            start, end = _line_span(node)
            creations.append(
                JavaCreation(
                    type_name=_node_text(source_bytes, node.child_by_field_name("type")),
                    arguments=_strip_parens(_node_text(source_bytes, node.child_by_field_name("arguments"))),
                    owner_type=owner_type,
                    owner_method=owner_method,
                    line_start=start,
                    line_end=end,
                    text=_node_text(source_bytes, node),
                )
            )
        elif node_type in _LOOP_NODES:
            start, end = _line_span(node)
            first_line = source_text.split("\n")[start - 1].strip()
            loops.append(
                JavaLoop(
                    kind=_LOOP_NODES[node_type],
                    header=first_line[:200],
                    owner_type=owner_type,
                    owner_method=owner_method,
                    line_start=start,
                    line_end=end,
                )
            )
        elif node_type in _CONDITION_NODES:
            start, end = _line_span(node)
            condition_node = node.child_by_field_name("condition")
            if condition_node is not None:
                header = _node_text(source_bytes, condition_node)
            else:
                header = source_text.split("\n")[start - 1].strip()[:200]
            conditions.append(
                JavaCondition(
                    kind=_CONDITION_NODES[node_type],
                    header=header[:200],
                    owner_type=owner_type,
                    owner_method=owner_method,
                    line_start=start,
                    line_end=end,
                )
            )
        elif node_type == "try_statement":
            start, end = _line_span(node)
            body = node.child_by_field_name("body")
            if body is not None:
                try_start, try_end = _line_span(body)
            else:
                try_start, try_end = start, start
            finally_node = None
            for child in node.children:
                if child.type == "finally_clause":
                    finally_node = child
                    break
            if finally_node is not None:
                finally_start, finally_end = _line_span(finally_node)
                finally_text = _node_text(source_bytes, finally_node)
            else:
                finally_start, finally_end, finally_text = None, None, ""
            tries.append(
                JavaTry(
                    line_start=start,
                    line_end=end,
                    try_body_start=try_start,
                    try_body_end=try_end,
                    has_finally=finally_node is not None,
                    finally_line_start=finally_start,
                    finally_line_end=finally_end,
                    finally_text=finally_text,
                    owner_type=owner_type,
                    owner_method=owner_method,
                )
            )
        elif node_type == "catch_clause":
            start, end = _line_span(node)
            header_match = re.match(r"\s*catch\s*\(([^)]*)\)", _node_text(source_bytes, node), re.DOTALL)
            header = header_match.group(1).strip() if header_match else ""
            parts = header.rsplit(None, 1)
            exception_raw = parts[0].strip() if len(parts) == 2 else header
            variable = parts[1].strip() if len(parts) == 2 else ""
            exception_types = tuple(
                item.strip() for item in _split_top_level(exception_raw, "|") if item.strip()
            )
            body_node = node.child_by_field_name("body")
            catches.append(
                JavaCatch(
                    exception_types=exception_types,
                    variable=variable,
                    body=_node_text(source_bytes, body_node),
                    owner_type=owner_type,
                    owner_method=owner_method,
                    line_start=start,
                    line_end=end,
                )
            )
        elif node_type == "throw_statement":
            start, end = _line_span(node)
            raw = _node_text(source_bytes, node)
            expression = re.sub(r"^\s*throw\s+", "", raw).rstrip(";").strip()
            type_match = re.match(r"new\s+([\w.$]+)", expression)
            throws.append(
                JavaThrow(
                    expression=expression,
                    exception_type=type_match.group(1) if type_match else "",
                    owner_type=owner_type,
                    owner_method=owner_method,
                    line_start=start,
                    line_end=end,
                )
            )
        for child in node.named_children:
            walk(child, owner_type, owner_method)

    walk(root, "", "")

    return JavaAst(
        path=path,
        source=source_text,
        package=package,
        imports=tuple(imports),
        types=tuple(types),
        fields=tuple(fields),
        methods=tuple(methods),
        calls=tuple(calls),
        creations=tuple(creations),
        loops=tuple(loops),
        conditions=tuple(conditions),
        tries=tuple(tries),
        catches=tuple(catches),
        throws=tuple(throws),
        errors=(),
        has_error=False,
        _lines=tuple(source_text.split("\n")),
    )


def parse_java_file(path: str) -> JavaAst:
    """读取并解析 Java 文件；读取失败也以空 AST + errors 形式返回。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return _degraded_ast(
            path,
            "",
            [JavaParseErrorRecord(path=path, message=f"read failed: {exc}", node_type="io", line_start=1, line_end=1)],
        )
    return parse_java(data, path=path)
