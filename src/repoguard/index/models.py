"""AST 索引的数据模型与 JSON 序列化（T2-1）。

缓存中的每条文件记录只保存结构化索引结果（不重复保存源码），查询片段时由
``RepositoryIndex`` 从仓库相对路径安全读取当前文件。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .java_ast import (
    JavaAnnotation,
    JavaAst,
    JavaCall,
    JavaCatch,
    JavaCondition,
    JavaCreation,
    JavaField,
    JavaLoop,
    JavaMethod,
    JavaParameter,
    JavaParseErrorRecord,
    JavaThrow,
    JavaTry,
    JavaType,
)

INDEX_SCHEMA_VERSION = "repoguard-index-0.1"

FILE_KIND_JAVA = "java"
FILE_KIND_MYBATIS_XML = "mybatis-xml"
FILE_KIND_CONFIG = "config"


@dataclass(frozen=True)
class SqlPlaceholder:
    """SQL 文本中的 ``${...}`` / ``#{...}`` 位置（行/列均 1-based）。"""

    kind: str  # "$" or "#"
    expression: str
    line: int
    column: int

    @property
    def text(self) -> str:
        return f"{self.kind}{{{self.expression}}}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "expression": self.expression,
            "line": self.line,
            "column": self.column,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SqlPlaceholder":
        return cls(
            kind=str(data.get("kind", "")),
            expression=str(data.get("expression", "")),
            line=int(data.get("line", 0)),
            column=int(data.get("column", 0)),
        )


@dataclass(frozen=True)
class SqlAnnotation:
    """Java 注解 SQL（@Select/@Insert/@Update/@Delete）索引。"""

    annotation: str
    owner_type: str
    owner_method: str
    sql: str
    line_start: int
    line_end: int
    placeholders: tuple[SqlPlaceholder, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "annotation": self.annotation,
            "owner_type": self.owner_type,
            "owner_method": self.owner_method,
            "sql": self.sql,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "placeholders": [item.to_dict() for item in self.placeholders],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SqlAnnotation":
        return cls(
            annotation=str(data.get("annotation", "")),
            owner_type=str(data.get("owner_type", "")),
            owner_method=str(data.get("owner_method", "")),
            sql=str(data.get("sql", "")),
            line_start=int(data.get("line_start", 0)),
            line_end=int(data.get("line_end", 0)),
            placeholders=tuple(
                SqlPlaceholder.from_dict(item) for item in data.get("placeholders", [])
            ),
        )


@dataclass(frozen=True)
class MyBatisStatement:
    """MyBatis XML 中的一条 select/insert/update/delete 语句。"""

    namespace: str
    id: str
    tag: str
    line_start: int
    line_end: int
    sql: str
    placeholders: tuple[SqlPlaceholder, ...] = ()

    @property
    def qualified_id(self) -> str:
        return f"{self.namespace}.{self.id}" if self.namespace else self.id

    @property
    def interpolation_placeholders(self) -> tuple[SqlPlaceholder, ...]:
        return tuple(item for item in self.placeholders if item.kind == "$")

    @property
    def parameter_placeholders(self) -> tuple[SqlPlaceholder, ...]:
        return tuple(item for item in self.placeholders if item.kind == "#")

    def to_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "id": self.id,
            "tag": self.tag,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "sql": self.sql,
            "placeholders": [item.to_dict() for item in self.placeholders],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MyBatisStatement":
        return cls(
            namespace=str(data.get("namespace", "")),
            id=str(data.get("id", "")),
            tag=str(data.get("tag", "")),
            line_start=int(data.get("line_start", 0)),
            line_end=int(data.get("line_end", 0)),
            sql=str(data.get("sql", "")),
            placeholders=tuple(
                SqlPlaceholder.from_dict(item) for item in data.get("placeholders", [])
            ),
        )


@dataclass(frozen=True)
class MyBatisXmlIndex:
    """单个 MyBatis Mapper XML 文件索引。"""

    namespace: str
    statements: tuple[MyBatisStatement, ...] = ()
    errors: tuple[str, ...] = ()

    def statement_named(self, statement_id: str) -> tuple[MyBatisStatement, ...]:
        return tuple(item for item in self.statements if item.id == statement_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "statements": [item.to_dict() for item in self.statements],
            "errors": list(self.errors),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MyBatisXmlIndex":
        return cls(
            namespace=str(data.get("namespace", "")),
            statements=tuple(
                MyBatisStatement.from_dict(item) for item in data.get("statements", [])
            ),
            errors=tuple(str(item) for item in data.get("errors", [])),
        )


@dataclass(frozen=True)
class ConfigEntry:
    """仅保留与 12 条规则相关的配置键；敏感值统一脱敏。"""

    key: str
    value: str
    category: str
    line_start: int
    line_end: int
    source_format: str = "yaml"

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "category": self.category,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "source_format": self.source_format,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConfigEntry":
        return cls(
            key=str(data.get("key", "")),
            value=str(data.get("value", "")),
            category=str(data.get("category", "")),
            line_start=int(data.get("line_start", 0)),
            line_end=int(data.get("line_end", 0)),
            source_format=str(data.get("source_format", "yaml")),
        )


def _java_ast_from_dict(data: dict[str, Any]) -> JavaAst:
    def ann(items: list[dict[str, Any]]) -> tuple[JavaAnnotation, ...]:
        return tuple(
            JavaAnnotation(
                name=str(item.get("name", "")),
                arguments=str(item.get("arguments", "")),
                text=str(item.get("text", "")),
                line_start=int(item.get("line_start", 0)),
                line_end=int(item.get("line_end", 0)),
            )
            for item in items
        )

    types = tuple(
        JavaType(
            name=str(item.get("name", "")),
            kind=str(item.get("kind", "")),
            annotations=ann(item.get("annotations", [])),
            modifiers=tuple(str(x) for x in item.get("modifiers", [])),
            superclass=str(item.get("superclass", "")),
            interfaces=tuple(str(x) for x in item.get("interfaces", [])),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            owner=str(item.get("owner", "")),
        )
        for item in data.get("types", [])
    )
    fields = tuple(
        JavaField(
            name=str(item.get("name", "")),
            type_name=str(item.get("type_name", "")),
            annotations=ann(item.get("annotations", [])),
            modifiers=tuple(str(x) for x in item.get("modifiers", [])),
            owner=str(item.get("owner", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            name_line=int(item.get("name_line", 0)),
            initializer=str(item.get("initializer", "")),
        )
        for item in data.get("fields", [])
    )
    methods = tuple(
        JavaMethod(
            name=str(item.get("name", "")),
            return_type=str(item.get("return_type", "")),
            parameters=tuple(
                JavaParameter(
                    name=str(p.get("name", "")),
                    type_name=str(p.get("type_name", "")),
                    text=str(p.get("text", "")),
                    line=int(p.get("line", 0)),
                )
                for p in item.get("parameters", [])
            ),
            annotations=ann(item.get("annotations", [])),
            modifiers=tuple(str(x) for x in item.get("modifiers", [])),
            throws=tuple(str(x) for x in item.get("throws", [])),
            owner=str(item.get("owner", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            name_line=int(item.get("name_line", 0)),
            body_start=int(item.get("body_start", 0)),
            body_end=int(item.get("body_end", 0)),
            is_constructor=bool(item.get("is_constructor", False)),
        )
        for item in data.get("methods", [])
    )
    calls = tuple(
        JavaCall(
            name=str(item.get("name", "")),
            receiver=str(item.get("receiver", "")),
            arguments=str(item.get("arguments", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            text=str(item.get("text", "")),
        )
        for item in data.get("calls", [])
    )
    creations = tuple(
        JavaCreation(
            type_name=str(item.get("type_name", "")),
            arguments=str(item.get("arguments", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            text=str(item.get("text", "")),
        )
        for item in data.get("creations", [])
    )
    loops = tuple(
        JavaLoop(
            kind=str(item.get("kind", "")),
            header=str(item.get("header", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
        )
        for item in data.get("loops", [])
    )
    conditions = tuple(
        JavaCondition(
            kind=str(item.get("kind", "")),
            header=str(item.get("header", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
        )
        for item in data.get("conditions", [])
    )
    tries = tuple(
        JavaTry(
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
            try_body_start=int(item.get("try_body_start", 0)),
            try_body_end=int(item.get("try_body_end", 0)),
            has_finally=bool(item.get("has_finally", False)),
            finally_line_start=(
                int(item["finally_line_start"])
                if item.get("finally_line_start") is not None
                else None
            ),
            finally_line_end=(
                int(item["finally_line_end"]) if item.get("finally_line_end") is not None else None
            ),
            finally_text=str(item.get("finally_text", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
        )
        for item in data.get("tries", [])
    )
    catches = tuple(
        JavaCatch(
            exception_types=tuple(str(x) for x in item.get("exception_types", [])),
            variable=str(item.get("variable", "")),
            body=str(item.get("body", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
        )
        for item in data.get("catches", [])
    )
    throws = tuple(
        JavaThrow(
            expression=str(item.get("expression", "")),
            exception_type=str(item.get("exception_type", "")),
            owner_type=str(item.get("owner_type", "")),
            owner_method=str(item.get("owner_method", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
        )
        for item in data.get("throws", [])
    )
    errors = tuple(
        JavaParseErrorRecord(
            path=str(item.get("path", "")),
            message=str(item.get("message", "")),
            node_type=str(item.get("node_type", "")),
            line_start=int(item.get("line_start", 0)),
            line_end=int(item.get("line_end", 0)),
        )
        for item in data.get("errors", [])
    )
    return JavaAst(
        path=str(data.get("path", "")),
        source="",
        package=str(data.get("package", "")),
        imports=tuple(str(x) for x in data.get("imports", [])),
        types=types,
        fields=fields,
        methods=methods,
        calls=calls,
        creations=creations,
        loops=loops,
        conditions=conditions,
        tries=tries,
        catches=catches,
        throws=throws,
        errors=errors,
        has_error=bool(data.get("has_error", False)),
    )


@dataclass(frozen=True)
class IndexedFile:
    """单个仓库文件的结构化索引记录。"""

    path: str
    kind: str
    sha256: str
    size: int
    line_count: int = 0
    java: JavaAst | None = None
    sql_annotations: tuple[SqlAnnotation, ...] = ()
    mybatis: MyBatisXmlIndex | None = None
    config_entries: tuple[ConfigEntry, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def package(self) -> str:
        return self.java.package if self.java is not None else ""

    @property
    def types(self) -> tuple[JavaType, ...]:
        return self.java.types if self.java is not None else ()

    @property
    def methods(self) -> tuple[JavaMethod, ...]:
        return self.java.methods if self.java is not None else ()

    @property
    def fields(self) -> tuple[JavaField, ...]:
        return self.java.fields if self.java is not None else ()

    @property
    def calls(self) -> tuple[JavaCall, ...]:
        return self.java.calls if self.java is not None else ()

    @property
    def has_errors(self) -> bool:
        return bool(self.errors) or (self.java is not None and self.java.has_error)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "kind": self.kind,
            "sha256": self.sha256,
            "size": self.size,
            "line_count": self.line_count,
            "java": self.java.to_dict() if self.java is not None else None,
            "sql_annotations": [item.to_dict() for item in self.sql_annotations],
            "mybatis": self.mybatis.to_dict() if self.mybatis is not None else None,
            "config_entries": [item.to_dict() for item in self.config_entries],
            "errors": list(self.errors),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IndexedFile":
        raw_java = data.get("java")
        raw_mybatis = data.get("mybatis")
        return cls(
            path=str(data.get("path", "")),
            kind=str(data.get("kind", "")),
            sha256=str(data.get("sha256", "")),
            size=int(data.get("size", 0)),
            line_count=int(data.get("line_count", 0)),
            java=_java_ast_from_dict(raw_java) if isinstance(raw_java, dict) else None,
            sql_annotations=tuple(
                SqlAnnotation.from_dict(item) for item in data.get("sql_annotations", [])
            ),
            mybatis=(
                MyBatisXmlIndex.from_dict(raw_mybatis)
                if isinstance(raw_mybatis, dict)
                else None
            ),
            config_entries=tuple(
                ConfigEntry.from_dict(item) for item in data.get("config_entries", [])
            ),
            errors=tuple(str(item) for item in data.get("errors", [])),
        )


@dataclass(frozen=True)
class IndexBuildStats:
    """一次建索引的增量统计。"""

    total_files: int
    reused_files: int
    rebuilt_files: int
    removed_files: int
    failed_files: int
    elapsed_ms: float
    reused_paths: tuple[str, ...] = field(default_factory=tuple)
    rebuilt_paths: tuple[str, ...] = field(default_factory=tuple)
    removed_paths: tuple[str, ...] = field(default_factory=tuple)
    cache_file: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_files": self.total_files,
            "reused_files": self.reused_files,
            "rebuilt_files": self.rebuilt_files,
            "removed_files": self.removed_files,
            "failed_files": self.failed_files,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "reused_paths": list(self.reused_paths),
            "rebuilt_paths": list(self.rebuilt_paths),
            "removed_paths": list(self.removed_paths),
            "cache_file": self.cache_file,
        }
