"""轻量一跳关系图与关联上下文检索（T2-2）。

原则：一跳、可解释、缺失不猜。只建立与 12 条规则相关的简单关系：

- 类内调用（``intra_class_call``）；
- 通过字段/参数/构造器类型解析的调用（``typed_call``）；
- 接收者无法解析时，仅在索引中同名目标唯一时给出 ``same_name_call`` 提示；
- 字段/构造器参数类型线索（``field_type`` / ``constructor_param_type``）；
- 返回类型线索（``return_type``）；
- MyBatis Mapper 接口方法 ↔ XML statement id（``mapper_xml``）。

无法确定时不会连边，而是在 ``RelationGraph.missing`` 中给出原因说明。
``retrieve_related_context`` 基于关系图与索引返回带 ``path:start-end`` 引用的
有界上下文片段，供后续 T2-3 检索/打包使用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .java_ast import JavaMethod
from .models import FILE_KIND_CONFIG, FILE_KIND_MYBATIS_XML, ConfigEntry, IndexedFile, MyBatisStatement
from .repository import RepositoryIndex
from .xml import extract_sql_placeholders  # noqa: F401  (re-exported indirectly for tests)

KIND_INTRA_CLASS_CALL = "intra_class_call"
KIND_TYPED_CALL = "typed_call"
KIND_SAME_NAME_CALL = "same_name_call"
KIND_FIELD_TYPE = "field_type"
KIND_CONSTRUCTOR_PARAM_TYPE = "constructor_param_type"
KIND_RETURN_TYPE = "return_type"
KIND_MAPPER_XML = "mapper_xml"

_SQL_ANNOTATIONS = frozenset(
    {"Select", "Insert", "Update", "Delete", "SelectProvider", "InsertProvider", "UpdateProvider", "DeleteProvider"}
)
_INJECTION_ANNOTATIONS = frozenset({"Autowired", "Resource", "Inject"})
_INJECTIONISH_SUFFIX_RE = re.compile(
    r"(?:Mapper|Service|Repository|Controller|Dao|DAO|Client|Manager|FeignClient|Handler|Facade|Component)$"
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_EXTERNAL_LIBRARY_TYPES = frozenset(
    {
        "String",
        "Integer",
        "Long",
        "Boolean",
        "Double",
        "Float",
        "Short",
        "Byte",
        "Character",
        "Object",
        "List",
        "Map",
        "Set",
        "Collection",
        "Optional",
        "Stream",
        "StringBuilder",
        "LocalDate",
        "LocalDateTime",
        "Date",
        "BigDecimal",
        "Exception",
        "RuntimeException",
        "ExecutorService",
        "ScheduledExecutorService",
        "Executor",
        "StringRedisTemplate",
        "RedisTemplate",
        "RestTemplate",
        "ObjectMapper",
    }
)
_GENERIC_CALL_NAMES = frozenset(
    {
        "get",
        "set",
        "put",
        "add",
        "remove",
        "size",
        "isEmpty",
        "contains",
        "containsKey",
        "getOrDefault",
        "equals",
        "hashCode",
        "toString",
        "stream",
        "forEach",
        "map",
        "filter",
        "collect",
        "of",
        "valueOf",
        "append",
        "build",
        "clear",
        "iterator",
        "length",
        "charAt",
        "substring",
        "trim",
        "getId",
        "setId",
    }
)


@dataclass(frozen=True)
class Relation:
    kind: str
    source_symbol: str
    target_symbol: str
    source_path: str
    source_line_start: int
    source_line_end: int
    target_path: str = ""
    target_line_start: int | None = None
    target_line_end: int | None = None
    evidence: str = ""

    @property
    def source_ref(self) -> str:
        return f"{self.source_path}:{self.source_line_start}-{self.source_line_end}"

    @property
    def target_ref(self) -> str:
        if not self.target_path:
            return ""
        start = self.target_line_start or 1
        end = self.target_line_end or start
        return f"{self.target_path}:{start}-{end}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "source_symbol": self.source_symbol,
            "target_symbol": self.target_symbol,
            "source_path": self.source_path,
            "source_line_start": self.source_line_start,
            "source_line_end": self.source_line_end,
            "target_path": self.target_path,
            "target_line_start": self.target_line_start,
            "target_line_end": self.target_line_end,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class MissingRelation:
    code: str
    source_symbol: str
    path: str
    line_start: int
    line_end: int
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "source_symbol": self.source_symbol,
            "path": self.path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RelationGraph:
    relations: tuple[Relation, ...]
    missing: tuple[MissingRelation, ...]

    def outgoing(self, symbol: str) -> tuple[Relation, ...]:
        return tuple(item for item in self.relations if item.source_symbol == symbol)

    def incoming(self, symbol: str) -> tuple[Relation, ...]:
        return tuple(item for item in self.relations if item.target_symbol == symbol)

    def for_file(self, path: str) -> tuple[Relation, ...]:
        return tuple(
            item
            for item in self.relations
            if item.source_path == path or item.target_path == path
        )

    def missing_for_path(self, path: str) -> tuple[MissingRelation, ...]:
        return tuple(item for item in self.missing if item.path == path)

    def to_dict(self) -> dict[str, Any]:
        return {
            "relations": [item.to_dict() for item in self.relations],
            "missing": [item.to_dict() for item in self.missing],
        }


@dataclass(frozen=True)
class ContextSnippet:
    kind: str
    path: str
    line_start: int
    line_end: int
    text: str
    reason: str = ""
    truncated: bool = False

    @property
    def ref(self) -> str:
        return f"{self.path}:{self.line_start}-{self.line_end}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "ref": self.ref,
            "text": self.text,
            "reason": self.reason,
            "truncated": self.truncated,
        }


@dataclass(frozen=True)
class RelatedContext:
    snippets: tuple[ContextSnippet, ...]
    missing: tuple[MissingRelation, ...] = ()

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(item.ref for item in self.snippets)

    def has_kind(self, kind: str) -> bool:
        return any(item.kind == kind for item in self.snippets)

    def to_dict(self) -> dict[str, Any]:
        return {
            "snippets": [item.to_dict() for item in self.snippets],
            "missing": [item.to_dict() for item in self.missing],
        }


_LOCAL_VAR_RE = re.compile(
    r"(?m)(?:^|[;{(])\s*(?:final\s+)?"
    r"([A-Za-z_$][A-Za-z0-9_$.]*(?:\s*<[^;={}()]+>)?(?:\[\])?)\s+"
    r"([a-zA-Z_$][A-Za-z0-9_$]*)\s*(?==|;|,|:)"
)
_LOCAL_TYPE_KEYWORDS = frozenset(
    {
        "return",
        "throw",
        "new",
        "else",
        "case",
        "for",
        "if",
        "while",
        "switch",
        "catch",
        "try",
        "finally",
        "do",
        "synchronized",
        "assert",
        "package",
        "import",
        "class",
        "interface",
        "enum",
    }
)


def _local_variable_types(
    index: RepositoryIndex, entry: IndexedFile, method: JavaMethod
) -> dict[str, str]:
    """在方法体内用轻量正则识别局部变量声明类型（不改变 AST 契约）。"""
    if method.body_start <= 0 or method.body_end < method.body_start:
        return {}
    try:
        text = index.slice_lines(entry.path, method.body_start, method.body_end)
    except (OSError, ValueError):
        return {}
    result: dict[str, str] = {}
    for match in _LOCAL_VAR_RE.finditer(text):
        type_name = match.group(1).strip()
        var_name = match.group(2).strip()
        if type_name.split("<", 1)[0].strip() in _LOCAL_TYPE_KEYWORDS:
            continue
        if var_name in _LOCAL_TYPE_KEYWORDS:
            continue
        result.setdefault(var_name, type_name)
    return result


def _base_type(type_name: str) -> str:
    text = re.sub(r"\s+", "", type_name or "")
    if not text:
        return ""
    text = text.split("<", 1)[0]
    text = text.replace("[]", "").replace("...", "").strip()
    if text.startswith("?"):
        return ""
    text = text.rsplit(".", 1)[-1]
    if not _IDENTIFIER_RE.match(text):
        return ""
    return text


def _generic_identifiers(type_name: str) -> list[str]:
    text = type_name or ""
    if "<" not in text:
        return []
    inner = text[text.find("<") + 1 :]
    names: list[str] = []
    for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$]*", inner):
        if token not in {"extends", "super"} and token not in names:
            names.append(token)
    return names


def _argument_count(arguments: str) -> int:
    text = (arguments or "").strip()
    if not text:
        return 0
    count = 1
    depth = 0
    quote = ""
    escaped = False
    for ch in text:
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in {'"', "'"}:
            quote = ch
        elif ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            count += 1
    return count


def _arity_matches(method: JavaMethod, count: int) -> bool:
    params = method.parameters
    if params and params[-1].type_name.strip().endswith("..."):
        return count >= len(params) - 1
    return count == len(params)


def _resolve_method_candidates(
    candidates: Iterable[JavaMethod], arguments: str
) -> JavaMethod | None:
    items = list(candidates)
    if len(items) == 1:
        return items[0]
    if not items:
        return None
    count = _argument_count(arguments)
    matching = [item for item in items if _arity_matches(item, count)]
    if len(matching) == 1:
        return matching[0]
    return None


def _type_fqn(entry: IndexedFile, type_info: Any) -> str:
    package = entry.java.package if entry.java is not None else ""
    prefix = type_info.owner + "." if getattr(type_info, "owner", "") else ""
    short = f"{prefix}{type_info.name}"
    return f"{package}.{short}" if package else short


def _type_candidates(
    by_simple: dict[str, list[tuple[IndexedFile, Any]]], name: str
) -> list[tuple[IndexedFile, Any]]:
    return by_simple.get(name, [])


def _resolve_type(
    by_simple: dict[str, list[tuple[IndexedFile, Any]]],
    context_entry: IndexedFile,
    type_name: str,
) -> tuple[tuple[IndexedFile, Any] | None, str]:
    """按简单名解析已索引类型；存在歧义时优先按 import/同包消歧。"""
    base = _base_type(type_name)
    if not base:
        return None, "empty"
    candidates = _type_candidates(by_simple, base)
    if not candidates:
        return None, "not_indexed"
    if len(candidates) == 1:
        return candidates[0], ""
    imports = context_entry.java.imports if context_entry.java is not None else ()
    imported_fqns = {item for item in imports if item.endswith("." + base)}
    same_package = context_entry.java.package if context_entry.java is not None else ""

    narrowed: list[tuple[IndexedFile, Any]] = []
    for target_entry, target_type in candidates:
        fqn = _type_fqn(target_entry, target_type)
        if fqn in imported_fqns:
            narrowed.append((target_entry, target_type))
            continue
        if same_package and (target_entry.java is not None and target_entry.java.package == same_package):
            narrowed.append((target_entry, target_type))
    if len(narrowed) == 1:
        return narrowed[0], ""
    return None, "ambiguous"


def _is_mapper_interface(entry: IndexedFile, type_info: Any) -> bool:
    if getattr(type_info, "kind", "") != "interface":
        return False
    if type_info.has_annotation("Mapper"):
        return True
    if type_info.name.endswith("Mapper"):
        return True
    package = entry.java.package if entry.java is not None else ""
    return ".mapper" in package.lower() or package.lower().endswith("mapper")


def _method_has_sql_annotation(method: JavaMethod) -> bool:
    return any(ann.simple_name in _SQL_ANNOTATIONS for ann in method.annotations)


def build_relations(index: RepositoryIndex) -> RelationGraph:
    """从索引构建可解释的一跳关系，并收集所有无法确定连接的缺失说明。"""
    relations: list[Relation] = []
    missing: list[MissingRelation] = []

    def add_relation(relation: Relation) -> None:
        relations.append(relation)

    def add_missing(
        code: str,
        source_symbol: str,
        path: str,
        line_start: int,
        line_end: int,
        detail: str,
    ) -> None:
        missing.append(
            MissingRelation(
                code=code,
                source_symbol=source_symbol,
                path=path,
                line_start=max(1, line_start),
                line_end=max(line_start, line_end),
                detail=detail,
            )
        )

    java_entries = list(index.java_files)
    by_simple: dict[str, list[tuple[IndexedFile, Any]]] = {}
    by_fqn: dict[str, list[tuple[IndexedFile, Any]]] = {}
    type_lookup: dict[tuple[str, str], tuple[IndexedFile, Any]] = {}
    methods_by_name: dict[str, list[tuple[IndexedFile, Any, JavaMethod]]] = {}

    for entry in java_entries:
        if entry.java is None or entry.java.has_error:
            continue
        for type_info in entry.java.types:
            by_simple.setdefault(type_info.name, []).append((entry, type_info))
            by_fqn.setdefault(_type_fqn(entry, type_info), []).append((entry, type_info))
            type_lookup[(entry.path, type_info.name)] = (entry, type_info)
        for method in entry.java.methods:
            if method.is_constructor:
                continue
            type_pair = type_lookup.get((entry.path, method.owner))
            if type_pair is None:
                continue
            methods_by_name.setdefault(method.name, []).append(
                (entry, type_pair[1], method)
            )

    # 1) 字段 / 构造器参数 / 返回类型线索
    unresolved_field_types: set[tuple[str, str, str]] = set()
    for entry in java_entries:
        if entry.java is None or entry.java.has_error:
            continue
        for type_info in entry.java.types:
            owner = type_info.name
            for field in entry.java.fields:
                if field.owner != owner:
                    continue
                base = _base_type(field.type_name)
                if not base:
                    continue
                target, reason = _resolve_type(by_simple, entry, field.type_name)
                if target is not None:
                    target_entry, target_type = target
                    add_relation(
                        Relation(
                            kind=KIND_FIELD_TYPE,
                            source_symbol=owner,
                            target_symbol=target_type.name,
                            source_path=entry.path,
                            source_line_start=field.line_start,
                            source_line_end=field.line_end,
                            target_path=target_entry.path,
                            target_line_start=target_type.line_start,
                            target_line_end=target_type.line_end,
                            evidence=(
                                f"{owner}.{field.name} 字段类型为 {field.type_name}，"
                                f"解析到已索引类型 {target_type.name}"
                                f"（{target_entry.path}:{target_type.line_start}-{target_type.line_end}）。"
                            ),
                        )
                    )
                else:
                    injection_ann = next(
                        (ann.simple_name for ann in field.annotations if ann.simple_name in _INJECTION_ANNOTATIONS),
                        None,
                    )
                    if injection_ann is not None or _INJECTIONISH_SUFFIX_RE.search(base):
                        unresolved_field_types.add((entry.path, owner, base))
                        detail = (
                            f"{owner}.{field.name} 的类型 {base} 未建立索引"
                            if reason == "not_indexed"
                            else f"{owner}.{field.name} 的类型 {base} 在索引中解析歧义"
                        )
                        add_missing(
                            "field_type_not_indexed" if reason == "not_indexed" else "ambiguous_field_type",
                            owner,
                            entry.path,
                            field.line_start,
                            field.line_end,
                            detail,
                        )

            for method in entry.java.methods:
                if method.owner != owner:
                    continue
                if method.is_constructor:
                    for parameter in method.parameters:
                        base = _base_type(parameter.type_name)
                        if not base:
                            continue
                        target, reason = _resolve_type(by_simple, entry, parameter.type_name)
                        if target is not None:
                            target_entry, target_type = target
                            add_relation(
                                Relation(
                                    kind=KIND_CONSTRUCTOR_PARAM_TYPE,
                                    source_symbol=owner,
                                    target_symbol=target_type.name,
                                    source_path=entry.path,
                                    source_line_start=method.line_start,
                                    source_line_end=method.line_end,
                                    target_path=target_entry.path,
                                    target_line_start=target_type.line_start,
                                    target_line_end=target_type.line_end,
                                    evidence=(
                                        f"{owner} 构造器注入参数 {parameter.text}，"
                                        f"解析到已索引类型 {target_type.name}"
                                        f"（{target_entry.path}:{target_type.line_start}-{target_type.line_end}）。"
                                    ),
                                )
                            )
                        elif (
                            _INJECTIONISH_SUFFIX_RE.search(base)
                            and (entry.path, owner, base) not in unresolved_field_types
                        ):
                            unresolved_field_types.add((entry.path, owner, base))
                            add_missing(
                                "field_type_not_indexed" if reason == "not_indexed" else "ambiguous_field_type",
                                owner,
                                entry.path,
                                method.line_start,
                                method.line_end,
                                f"{owner} 构造器参数 {parameter.name} 的类型 {base} 未建立索引",
                            )
                    continue

                # 返回类型线索（对 List<OrderVO> 这类泛型尝试解析内层类型）
                target = None
                matched_return_name = ""
                base = _base_type(method.return_type)
                if base and not method.return_type.strip().startswith("void"):
                    target, _ = _resolve_type(by_simple, entry, method.return_type)
                    if target is not None:
                        matched_return_name = base
                if target is None:
                    for candidate_name in _generic_identifiers(method.return_type):
                        inner_target, _ = _resolve_type(by_simple, entry, candidate_name)
                        if inner_target is not None:
                            target = inner_target
                            matched_return_name = candidate_name
                            break
                if target is not None:
                    target_entry, target_type = target
                    add_relation(
                        Relation(
                            kind=KIND_RETURN_TYPE,
                            source_symbol=f"{owner}.{method.name}",
                            target_symbol=target_type.name,
                            source_path=entry.path,
                            source_line_start=method.line_start,
                            source_line_end=method.line_end,
                            target_path=target_entry.path,
                            target_line_start=target_type.line_start,
                            target_line_end=target_type.line_end,
                            evidence=(
                                f"{owner}.{method.name} 返回类型 {method.return_type}，"
                                f"解析到 {matched_return_name} -> {target_type.name}"
                                f"（{target_entry.path}:{target_type.line_start}-{target_type.line_end}）。"
                            ),
                        )
                    )

    # 2) 调用关系：同类、字段/参数类型、唯一同名方法兜底
    for entry in java_entries:
        if entry.java is None or entry.java.has_error:
            continue
        for type_info in entry.java.types:
            owner = type_info.name
            fields_by_name = {
                field.name: field for field in entry.java.fields if field.owner == owner
            }
            for method in entry.java.methods:
                if method.owner != owner or method.is_constructor:
                    continue
                calls = [
                    call
                    for call in entry.java.calls
                    if call.owner_type == owner and call.owner_method == method.name
                ]
                if not calls:
                    continue
                source_symbol = f"{owner}.{method.name}"
                params_by_name = {param.name: param for param in method.parameters}
                local_types = _local_variable_types(index, entry, method)

                for call in calls:
                    receiver = (call.receiver or "").strip()
                    if receiver.startswith("this."):
                        receiver = receiver[len("this.") :].strip()
                    elif receiver == "this":
                        receiver = ""

                    if receiver == "":
                        if call.name == method.name:
                            continue
                        local_candidates = [
                            item
                            for item in entry.java.methods
                            if item.owner == owner
                            and item.name == call.name
                            and not item.is_constructor
                        ]
                        if local_candidates:
                            resolved_method = _resolve_method_candidates(
                                local_candidates, call.arguments
                            )
                            if resolved_method is not None:
                                add_relation(
                                    Relation(
                                        kind=KIND_INTRA_CLASS_CALL,
                                        source_symbol=source_symbol,
                                        target_symbol=f"{owner}.{resolved_method.name}",
                                        source_path=entry.path,
                                        source_line_start=call.line_start,
                                        source_line_end=call.line_end,
                                        target_path=entry.path,
                                        target_line_start=resolved_method.line_start,
                                        target_line_end=resolved_method.line_end,
                                        evidence=(
                                            f"{source_symbol} 在 {entry.path}:{call.line_start}-{call.line_end} "
                                            f"调用本类方法 {resolved_method.name}（定义于第 "
                                            f"{resolved_method.name_line} 行）。"
                                        ),
                                    )
                                )
                            else:
                                add_missing(
                                    "ambiguous_intra_class_call",
                                    source_symbol,
                                    entry.path,
                                    call.line_start,
                                    call.line_end,
                                    f"{source_symbol} 调用本类方法 {call.name} 存在多个重载，无法按参数个数唯一确定。",
                                )
                        elif call.name not in _GENERIC_CALL_NAMES:
                            add_missing(
                                "intra_class_target_missing",
                                source_symbol,
                                entry.path,
                                call.line_start,
                                call.line_end,
                                f"{source_symbol} 同类中未找到无接收者调用 {call.name} 的方法定义（可能来自父类或外部）。",
                            )
                        continue

                    # 复杂接收者（链式调用/下标等）不猜测
                    if not _IDENTIFIER_RE.match(receiver):
                        continue

                    field = fields_by_name.get(receiver)
                    parameter = params_by_name.get(receiver)
                    type_hint = field.type_name if field is not None else (
                        parameter.type_name
                        if parameter is not None
                        else local_types.get(receiver)
                    )

                    if type_hint is not None:
                        base = _base_type(type_hint)
                        target, reason = _resolve_type(by_simple, entry, type_hint)
                        if target is not None:
                            target_entry, target_type = target
                            candidates = [
                                item
                                for item in target_entry.methods
                                if item.owner == target_type.name
                                and item.name == call.name
                                and not item.is_constructor
                            ]
                            if candidates:
                                resolved_method = _resolve_method_candidates(
                                    candidates, call.arguments
                                )
                                if resolved_method is not None:
                                    add_relation(
                                        Relation(
                                            kind=KIND_TYPED_CALL,
                                            source_symbol=source_symbol,
                                            target_symbol=f"{target_type.name}.{resolved_method.name}",
                                            source_path=entry.path,
                                            source_line_start=call.line_start,
                                            source_line_end=call.line_end,
                                            target_path=target_entry.path,
                                            target_line_start=resolved_method.line_start,
                                            target_line_end=resolved_method.line_end,
                                            evidence=(
                                                f"{source_symbol} 通过 {receiver}（{type_hint}）调用 "
                                                f"{target_type.name}.{call.name}，目标定义于 "
                                                f"{target_entry.path}:{resolved_method.line_start}-{resolved_method.line_end}。"
                                            ),
                                        )
                                    )
                                else:
                                    add_missing(
                                        "ambiguous_call_target",
                                        source_symbol,
                                        entry.path,
                                        call.line_start,
                                        call.line_end,
                                        f"{target_type.name}.{call.name} 存在多个重载，无法按参数个数唯一确定。",
                                    )
                            else:
                                add_missing(
                                    "method_not_found",
                                    source_symbol,
                                    entry.path,
                                    call.line_start,
                                    call.line_end,
                                    f"{source_symbol} 调用 {receiver}.{call.name}()，目标类型 "
                                    f"{target_type.name} 已索引但未找到该方法。",
                                )
                            continue
                        # 接收者类型已由字段/参数明确给出但未索引/有歧义：
                        # 不按同名方法猜测（同名兜底仅用于完全未知的接收者）。
                        if base and (
                            _INJECTIONISH_SUFFIX_RE.search(base)
                            or (
                                base not in _EXTERNAL_LIBRARY_TYPES
                                and call.name not in _GENERIC_CALL_NAMES
                            )
                        ):
                            add_missing(
                                "receiver_type_not_indexed"
                                if reason == "not_indexed"
                                else "ambiguous_receiver_type",
                                source_symbol,
                                entry.path,
                                call.line_start,
                                call.line_end,
                                f"{source_symbol} 调用 {receiver}.{call.name}()，"
                                f"接收者 {receiver} 的类型 {base} "
                                + ("未建立索引，未连边。" if reason == "not_indexed" else "解析存在歧义，未连边。"),
                            )
                        continue

                    if field is None and parameter is None:
                        static_type, _ = _resolve_type(by_simple, entry, receiver)
                        if static_type is not None:
                            target_entry, target_type = static_type
                            candidates = [
                                item
                                for item in target_entry.methods
                                if item.owner == target_type.name
                                and item.name == call.name
                                and not item.is_constructor
                            ]
                            if candidates:
                                resolved_method = _resolve_method_candidates(
                                    candidates, call.arguments
                                )
                                if resolved_method is not None:
                                    add_relation(
                                        Relation(
                                            kind=KIND_TYPED_CALL,
                                            source_symbol=source_symbol,
                                            target_symbol=f"{target_type.name}.{resolved_method.name}",
                                            source_path=entry.path,
                                            source_line_start=call.line_start,
                                            source_line_end=call.line_end,
                                            target_path=target_entry.path,
                                            target_line_start=resolved_method.line_start,
                                            target_line_end=resolved_method.line_end,
                                            evidence=(
                                                f"{source_symbol} 通过已索引类型名 {receiver} 调用 "
                                                f"{target_type.name}.{call.name}"
                                                f"（{target_entry.path}:{resolved_method.line_start}-{resolved_method.line_end}）。"
                                            ),
                                        )
                                    )
                                else:
                                    add_missing(
                                        "ambiguous_call_target",
                                        source_symbol,
                                        entry.path,
                                        call.line_start,
                                        call.line_end,
                                        f"{target_type.name}.{call.name} 存在多个重载，无法唯一确定。",
                                    )
                            else:
                                add_missing(
                                    "method_not_found",
                                    source_symbol,
                                    entry.path,
                                    call.line_start,
                                    call.line_end,
                                    f"{source_symbol} 调用 {receiver}.{call.name}()，"
                                    f"类型 {target_type.name} 已索引但未找到该方法。",
                                )
                            continue

                    if call.name in _GENERIC_CALL_NAMES:
                        continue
                    same_targets = [
                        item
                        for item in methods_by_name.get(call.name, [])
                        if not (
                            item[0].path == entry.path
                            and item[1].name == owner
                            and item[2].name == call.name
                        )
                    ]
                    if not same_targets:
                        continue
                    # 按目标符号去重，同名同符号但重载保留用于参数个数判断
                    symbols: dict[str, list[tuple[IndexedFile, Any, JavaMethod]]] = {}
                    for item in same_targets:
                        symbol = f"{item[1].name}.{item[2].name}"
                        symbols.setdefault(symbol, []).append(item)
                    if len(symbols) == 1:
                        group = next(iter(symbols.values()))
                        chosen = _resolve_method_candidates(
                            [item[2] for item in group], call.arguments
                        )
                        if chosen is not None:
                            target_entry, target_type, target_method = next(
                                item for item in group if item[2] is chosen
                            )
                            add_relation(
                                Relation(
                                    kind=KIND_SAME_NAME_CALL,
                                    source_symbol=source_symbol,
                                    target_symbol=f"{target_type.name}.{target_method.name}",
                                    source_path=entry.path,
                                    source_line_start=call.line_start,
                                    source_line_end=call.line_end,
                                    target_path=target_entry.path,
                                    target_line_start=target_method.line_start,
                                    target_line_end=target_method.line_end,
                                    evidence=(
                                        f"{source_symbol} 的接收者 {receiver!r} 类型未解析；"
                                        f"索引中仅有唯一同名方法 {target_type.name}.{call.name}"
                                        f"（{target_entry.path}:{target_method.line_start}-{target_method.line_end}），"
                                        "按同名线索建立提示边。"
                                    ),
                                )
                            )
                        else:
                            add_missing(
                                "ambiguous_same_name_call",
                                source_symbol,
                                entry.path,
                                call.line_start,
                                call.line_end,
                                f"接收者 {receiver!r} 未解析，同名方法 {call.name} 存在多个重载，未连边。",
                            )
                    else:
                        add_missing(
                            "ambiguous_same_name_call",
                            source_symbol,
                            entry.path,
                            call.line_start,
                            call.line_end,
                            f"接收者 {receiver!r} 未解析，索引中多个类型包含同名方法 "
                            f"{call.name}: {', '.join(sorted(symbols))}，未连边。",
                        )

    # 3) MyBatis Mapper 接口方法 ↔ XML statement id
    statement_lookup: dict[tuple[str, str], list[tuple[IndexedFile, MyBatisStatement]]] = {}
    xml_namespaces: dict[str, list[IndexedFile]] = {}
    for entry in index.xml_files:
        if entry.mybatis is None:
            continue
        namespace = entry.mybatis.namespace.strip()
        xml_namespaces.setdefault(namespace, []).append(entry)
        for statement in entry.mybatis.statements:
            statement_lookup.setdefault((namespace, statement.id), []).append((entry, statement))

    linked_mapper_types: set[tuple[str, str]] = set()
    for namespace, xml_entries in sorted(xml_namespaces.items()):
        if not namespace:
            for xml_entry in xml_entries:
                mybatis = xml_entry.mybatis
                first_line = 1
                if mybatis is not None and mybatis.statements:
                    first_line = mybatis.statements[0].line_start
                add_missing(
                    "mapper_namespace_missing",
                    "",
                    xml_entry.path,
                    first_line,
                    first_line,
                    f"{xml_entry.path} 的 <mapper> 缺少 namespace，无法与 Mapper 接口建立映射。",
                )
            continue
        interface_candidates = [
            pair
            for pair in by_fqn.get(namespace, [])
            if pair[1].kind == "interface"
        ]
        if not interface_candidates:
            interface_candidates = [
                pair
                for pair in by_simple.get(namespace, [])
                if pair[1].kind == "interface"
            ]
        if not interface_candidates:
            xml_entry = xml_entries[0]
            mybatis = xml_entry.mybatis
            line = mybatis.statements[0].line_start if mybatis and mybatis.statements else 1
            add_missing(
                "mapper_interface_missing",
                namespace,
                xml_entry.path,
                line,
                line,
                f"XML namespace {namespace} 未匹配到已索引的 Mapper 接口。",
            )
            continue
        if len(interface_candidates) > 1:
            xml_entry = xml_entries[0]
            mybatis = xml_entry.mybatis
            line = mybatis.statements[0].line_start if mybatis and mybatis.statements else 1
            add_missing(
                "ambiguous_mapper_interface",
                namespace,
                xml_entry.path,
                line,
                line,
                f"XML namespace {namespace} 匹配到多个接口，未建立映射。",
            )
            continue
        mapper_entry, mapper_type = interface_candidates[0]
        linked_mapper_types.add((mapper_entry.path, mapper_type.name))
        namespace_statements = [
            (key, value)
            for key, value in statement_lookup.items()
            if key[0] == namespace
        ]
        # 防止 namespace 在一个 XML 中出现重复 statement id
        for method in mapper_entry.methods:
            if method.owner != mapper_type.name or method.is_constructor:
                continue
            source_symbol = f"{mapper_type.name}.{method.name}"
            items = statement_lookup.get((namespace, method.name), [])
            if len(items) == 1:
                xml_entry, statement = items[0]
                add_relation(
                    Relation(
                        kind=KIND_MAPPER_XML,
                        source_symbol=source_symbol,
                        target_symbol=statement.qualified_id,
                        source_path=mapper_entry.path,
                        source_line_start=method.line_start,
                        source_line_end=method.line_end,
                        target_path=xml_entry.path,
                        target_line_start=statement.line_start,
                        target_line_end=statement.line_end,
                        evidence=(
                            f"Mapper 接口方法 {mapper_type.name}.{method.name} 映射到 XML "
                            f"<{statement.tag} id=\"{statement.id}\"> "
                            f"（{xml_entry.path}:{statement.line_start}-{statement.line_end}）。"
                        ),
                    )
                )
            elif len(items) > 1:
                add_missing(
                    "ambiguous_mapper_xml",
                    source_symbol,
                    mapper_entry.path,
                    method.line_start,
                    method.line_end,
                    f"XML namespace {namespace} 下存在多个 id={method.name!r} 的 statement，未连边。",
                )
            elif not _method_has_sql_annotation(method):
                add_missing(
                    "xml_statement_missing",
                    source_symbol,
                    mapper_entry.path,
                    method.line_start,
                    method.line_end,
                    f"Mapper 接口方法 {source_symbol} 在 XML namespace {namespace} 中"
                    f"未找到 id={method.name!r} 的 statement，且无注解 SQL，未连边。",
                )
        # 若该 namespace 的 XML 存在但接口在另一个 XML 中重复定义不在本处处理；
        _ = namespace_statements

    # 仅有 @Mapper 接口但完全没有 XML namespace：对无注解 SQL 的方法给出缺失说明
    for entry in java_entries:
        if entry.java is None or entry.java.has_error:
            continue
        for type_info in entry.java.types:
            if not _is_mapper_interface(entry, type_info):
                continue
            if (entry.path, type_info.name) in linked_mapper_types:
                continue
            fqn = _type_fqn(entry, type_info)
            if fqn in xml_namespaces or type_info.name in xml_namespaces:
                continue
            for method in entry.methods:
                if method.owner != type_info.name or method.is_constructor:
                    continue
                if _method_has_sql_annotation(method):
                    continue
                add_missing(
                    "xml_mapper_missing",
                    f"{type_info.name}.{method.name}",
                    entry.path,
                    method.line_start,
                    method.line_end,
                    f"Mapper 接口方法 {type_info.name}.{method.name} 未找到 namespace={fqn} 的 XML Mapper 文件，也未发现注解 SQL。",
                )

    # 去重与稳定排序
    unique_relations: dict[tuple[Any, ...], Relation] = {}
    for relation in relations:
        key = (
            relation.kind,
            relation.source_symbol,
            relation.target_symbol,
            relation.source_path,
            relation.source_line_start,
            relation.source_line_end,
            relation.target_path,
            relation.target_line_start,
            relation.target_line_end,
        )
        unique_relations.setdefault(key, relation)
    sorted_relations = tuple(
        sorted(
            unique_relations.values(),
            key=lambda item: (
                item.source_path,
                item.source_line_start,
                item.source_line_end,
                item.kind,
                item.source_symbol,
                item.target_symbol,
                item.target_path,
                item.target_line_start or 0,
            ),
        )
    )

    unique_missing: dict[tuple[Any, ...], MissingRelation] = {}
    for item in missing:
        key = (item.code, item.source_symbol, item.path, item.line_start, item.line_end, item.detail)
        unique_missing.setdefault(key, item)
    sorted_missing = tuple(
        sorted(
            unique_missing.values(),
            key=lambda item: (
                item.path,
                item.line_start,
                item.line_end,
                item.code,
                item.source_symbol,
                item.detail,
            ),
        )
    )
    return RelationGraph(relations=sorted_relations, missing=sorted_missing)


# ---------------------------------------------------------------------------
# T2-2 关联上下文检索（T2-3 会在此基础上做 BM25 与预算打包）
# ---------------------------------------------------------------------------

_RULE_CONFIG_CATEGORIES: dict[str, tuple[str, ...]] = {
    "TX-001": ("transaction",),
    "TX-002": ("transaction",),
    "MB-001": ("mybatis",),
    "MB-002": ("mybatis",),
    "CA-001": ("cache",),
    "CA-002": ("cache",),
    "CA-003": ("cache",),
    "LK-001": ("cache",),
    "MQ-001": (),
    "CC-001": ("thread_pool",),
    "CC-002": ("thread_pool",),
    "SE-001": ("jackson",),
}
_DEFAULT_CONFIG_CATEGORIES = ("transaction", "jackson", "cache", "thread_pool", "mybatis", "aop")


def _overlaps(start: int, end: int, other_start: int, other_end: int) -> bool:
    return start <= other_end and other_start <= end


def _type_snippet_kind(entry: IndexedFile, type_info: Any) -> str:
    return "type"


def retrieve_related_context(
    index: RepositoryIndex,
    graph: RelationGraph,
    *,
    path: str,
    line_start: int,
    line_end: int,
    rule_id: str = "",
    symbol: str = "",
    max_snippets: int = 24,
    max_lines_per_snippet: int = 40,
    include_config: bool = True,
) -> RelatedContext:
    """围绕一个候选位置收集一跳关联片段，所有片段带 ``path:start-end`` 引用。"""
    entry = index.file(path)
    if entry is None:
        return RelatedContext(
            snippets=(),
            missing=(
                MissingRelation(
                    code="file_not_indexed",
                    source_symbol=symbol,
                    path=path,
                    line_start=max(1, line_start),
                    line_end=max(line_start, line_end),
                    detail=f"{path} 不在索引中，无法检索关联上下文。",
                ),
            ),
        )
    canonical_path = entry.path
    snippets: list[ContextSnippet] = []
    seen: set[tuple[str, int, int, str]] = set()

    def add_snippet(
        kind: str,
        snippet_path: str,
        start: int,
        end: int,
        reason: str,
    ) -> None:
        if len(snippets) >= max_snippets:
            return
        if start < 1:
            start = 1
        line_count = index.file(snippet_path).line_count if index.file(snippet_path) else 0
        if line_count and end > line_count:
            end = line_count
        if end < start:
            return
        key = (snippet_path, start, end, kind)
        if key in seen:
            return
        truncated = False
        if end - start + 1 > max_lines_per_snippet:
            end = start + max_lines_per_snippet - 1
            truncated = True
            key = (snippet_path, start, end, kind)
            if key in seen:
                return
        target_entry = index.file(snippet_path)
        try:
            if target_entry is not None and target_entry.kind == FILE_KIND_CONFIG:
                # 配置片段使用已脱敏的 ConfigEntry 值生成，禁止回读原始敏感配置行
                parts = [
                    f"{item.key} = {item.value}"
                    for item in target_entry.config_entries
                    if _overlaps(start, end, item.line_start, item.line_end)
                ]
                text = "\n".join(parts)
            else:
                text = index.slice_lines(snippet_path, start, end)
        except (OSError, ValueError):
            return
        if not text:
            return
        seen.add(key)
        snippets.append(
            ContextSnippet(
                kind=kind,
                path=snippet_path,
                line_start=start,
                line_end=end,
                text=text,
                reason=reason,
                truncated=truncated,
            )
        )

    # 1) 候选位置本身的窗口上下文（适用于 Java/XML/配置任意文件）
    if entry.kind == FILE_KIND_CONFIG:
        # 配置片段由 ConfigEntry 的脱敏值生成，避免输出原始敏感行
        for config_entry in entry.config_entries:
            if _overlaps(config_entry.line_start, config_entry.line_end, line_start, line_end):
                add_snippet(
                    "config",
                    entry.path,
                    config_entry.line_start,
                    config_entry.line_end,
                    f"配置键 {config_entry.key} ({config_entry.category})",
                )
    elif entry.kind == FILE_KIND_MYBATIS_XML:
        # XML 文件先用 anchor 窗口兜底，再叠加命中的 statement 结构化片段
        anchor_start = max(1, line_start - 3)
        anchor_end = min(entry.line_count or line_end, line_end + 3)
        if anchor_end - anchor_start + 1 > max_lines_per_snippet:
            anchor_end = anchor_start + max_lines_per_snippet - 1
        add_snippet("xml", canonical_path, anchor_start, anchor_end, "候选位置附近的 MyBatis XML 片段")
    else:
        anchor_start = max(1, line_start - 2)
        anchor_end = line_end + 2
        add_snippet("anchor", canonical_path, anchor_start, anchor_end, "候选位置附近代码窗口")

    anchor_types: list[Any] = []
    anchor_methods: list[JavaMethod] = []
    anchor_symbols: list[str] = []
    if entry.java is not None and not entry.java.has_error:
        for type_info in entry.java.types:
            if _overlaps(line_start, line_end, type_info.line_start, type_info.line_end):
                anchor_types.append(type_info)
        if not anchor_types:
            # 候选行落在类声明注解/文件头时，取包含首个候选行的最近类型
            for type_info in entry.java.types:
                if type_info.line_start - 5 <= line_start <= type_info.line_end:
                    anchor_types.append(type_info)
                    break
        for type_info in anchor_types:
            for method in entry.java.methods:
                if method.owner != type_info.name or method.is_constructor:
                    continue
                if _overlaps(line_start, line_end, method.line_start, method.line_end + 1) or (
                    method.line_start <= line_start <= method.line_end
                ):
                    anchor_methods.append(method)
        for method in anchor_methods:
            anchor_symbols.append(f"{method.owner}.{method.name}")
        for type_info in anchor_types:
            anchor_symbols.append(type_info.name)
        if symbol:
            anchor_symbols.append(symbol)

        # 2) 候选所在方法完整签名/注解（截断标记由 add_snippet 处理）
        for type_info in anchor_types:
            add_snippet(
                "type",
                canonical_path,
                type_info.line_start,
                type_info.line_end,
                f"类型 {type_info.name} 定义",
            )
            for annotation in type_info.annotations:
                add_snippet(
                    "annotation",
                    canonical_path,
                    annotation.line_start,
                    annotation.line_end,
                    f"类型注解 @{annotation.simple_name}",
                )
        for method in anchor_methods:
            add_snippet(
                "method",
                canonical_path,
                method.line_start,
                method.line_end,
                f"方法 {method.owner}.{method.name} 定义（含签名与注解）",
            )
            for annotation in method.annotations:
                add_snippet(
                    "annotation",
                    canonical_path,
                    annotation.line_start,
                    annotation.line_end,
                    f"方法注解 @{annotation.simple_name}",
                )
            for call in entry.java.calls:
                if call.owner_type != method.owner or call.owner_method != method.name:
                    continue
                if _overlaps(call.line_start, call.line_end, line_start, line_end) or (
                    method.line_start <= call.line_start <= method.line_end
                ):
                    add_snippet(
                        "call",
                        canonical_path,
                        call.line_start,
                        call.line_end,
                        f"方法调用 {call.receiver + '.' if call.receiver else ''}{call.name}()",
                    )
                    # 候选调用附近的同方法关键调用最多补充 8 条，避免无界
                    if len(snippets) >= max_snippets:
                        break

    # 3) SQL 注解（候选文件/有关联的 Mapper 方法）
    def add_sql_annotations_for_java(java_entry: IndexedFile, owner_type: str = "", method_name: str = "") -> None:
        for sql_ann in java_entry.sql_annotations:
            if owner_type and sql_ann.owner_type and sql_ann.owner_type != owner_type:
                continue
            if method_name and sql_ann.owner_method and sql_ann.owner_method != method_name:
                continue
            kinds = ",".join(sorted({placeholder.kind for placeholder in sql_ann.placeholders}))
            add_snippet(
                "annotation",
                java_entry.path,
                sql_ann.line_start,
                sql_ann.line_end,
                f"@{sql_ann.annotation} 注解 SQL"
                + (f"（占位符类型: {kinds}）" if kinds else ""),
            )

    if entry.kind == "java":
        for type_info in anchor_types:
            for annotation in type_info.annotations:
                if annotation.simple_name in {"Select", "Insert", "Update", "Delete"}:
                    add_snippet(
                        "annotation",
                        canonical_path,
                        annotation.line_start,
                        annotation.line_end,
                        f"@{annotation.simple_name} 注解 SQL",
                    )
        for method in anchor_methods:
            add_sql_annotations_for_java(entry, method.owner, method.name)
        if entry.sql_annotations and not anchor_methods:
            add_sql_annotations_for_java(entry)
    elif entry.kind == FILE_KIND_MYBATIS_XML:
        if entry.mybatis is not None:
            for statement in entry.mybatis.statements:
                if _overlaps(line_start, line_end, statement.line_start, statement.line_end):
                    add_snippet(
                        "xml_statement",
                        canonical_path,
                        statement.line_start,
                        statement.line_end,
                        f"XML <{statement.tag} id=\"{statement.id}\">（namespace={statement.namespace}）",
                    )

    # 4) 关系一跳扩展
    def add_relation_context(relation: Relation) -> None:
        if relation.kind in {
            KIND_INTRA_CLASS_CALL,
            KIND_TYPED_CALL,
            KIND_SAME_NAME_CALL,
        }:
            if relation.source_path == canonical_path or relation.target_path == canonical_path:
                # 调用点
                add_snippet(
                    "call",
                    relation.source_path,
                    relation.source_line_start,
                    relation.source_line_end,
                    f"{relation.kind}: {relation.source_symbol} -> {relation.target_symbol}",
                )
                # 目标定义（方法级）
                if relation.target_path:
                    add_snippet(
                        "method",
                        relation.target_path,
                        relation.target_line_start or 1,
                        relation.target_line_end or relation.target_line_start or 1,
                        f"被调用目标 {relation.target_symbol}",
                    )
        elif relation.kind in {KIND_FIELD_TYPE, KIND_CONSTRUCTOR_PARAM_TYPE, KIND_RETURN_TYPE}:
            if relation.source_path == canonical_path:
                if relation.kind == KIND_FIELD_TYPE:
                    add_snippet(
                        "field",
                        relation.source_path,
                        relation.source_line_start,
                        relation.source_line_end,
                        f"字段类型线索 -> {relation.target_symbol}",
                    )
                if relation.target_path:
                    add_snippet(
                        "type",
                        relation.target_path,
                        relation.target_line_start or 1,
                        relation.target_line_end or relation.target_line_start or 1,
                        f"关联类型 {relation.target_symbol}",
                    )
            elif relation.target_path == canonical_path:
                # 候选落在目标类型（如 VO）上时，反向召回字段/返回类型线索来源
                source_kind = "field" if relation.kind == KIND_FIELD_TYPE else "method"
                add_snippet(
                    source_kind,
                    relation.source_path,
                    relation.source_line_start,
                    relation.source_line_end,
                    f"关联来源 {relation.source_symbol}（{relation.kind} -> {relation.target_symbol}）",
                )
        elif relation.kind == KIND_MAPPER_XML:
            if relation.source_path == canonical_path or relation.target_path == canonical_path:
                add_snippet(
                    "annotation" if relation.source_path == canonical_path else "xml_statement",
                    relation.source_path,
                    relation.source_line_start,
                    relation.source_line_end,
                    f"Mapper 映射 {relation.source_symbol} ↔ {relation.target_symbol}",
                )
                if relation.target_path:
                    add_snippet(
                        "xml_statement",
                        relation.target_path,
                        relation.target_line_start or 1,
                        relation.target_line_end or relation.target_line_start or 1,
                        f"XML statement {relation.target_symbol}",
                    )
                if relation.source_path == canonical_path:
                    add_snippet(
                        "annotation",
                        relation.source_path,
                        relation.source_line_start,
                        relation.source_line_end,
                        f"Mapper 接口方法 {relation.source_symbol}",
                    )

    # 候选符号出边/入边
    for target_symbol in list(anchor_symbols):
        for relation in graph.outgoing(target_symbol):
            add_relation_context(relation)
        for relation in graph.incoming(target_symbol):
            add_relation_context(relation)

    # 候选文件内与锚点行重叠/同类型的关系（如 SQL 注解、字段线索）
    for relation in graph.for_file(canonical_path):
        if relation.source_path == canonical_path and _overlaps(
            line_start, line_end, relation.source_line_start, relation.source_line_end
        ):
            add_relation_context(relation)
        if relation.target_path == canonical_path and relation.target_line_start is not None:
            if _overlaps(
                line_start,
                line_end,
                relation.target_line_start,
                relation.target_line_end or relation.target_line_start,
            ):
                add_relation_context(relation)

    # 跟随字段/返回类型线索的目标类型，补充 Mapper XML 与 SQL 注解
    related_types: list[tuple[str, str]] = []
    for target_symbol in list(anchor_symbols):
        for relation in graph.outgoing(target_symbol):
            if relation.kind in {KIND_FIELD_TYPE, KIND_CONSTRUCTOR_PARAM_TYPE, KIND_RETURN_TYPE}:
                if relation.target_path:
                    target_entry = index.file(relation.target_path)
                    target_type_name = relation.target_symbol
                    related_types.append((relation.target_path, target_type_name))
                    if target_entry is not None and target_entry.java is not None:
                        for method in target_entry.methods:
                            if method.owner == target_type_name and not method.is_constructor:
                                add_sql_annotations_for_java(target_entry, target_type_name, method.name)
                    # 关联类型如果是 Mapper 接口，把它的 XML statement 一并召回
                    mapper_symbols = [
                        relation2
                        for relation2 in graph.relations
                        if relation2.kind == KIND_MAPPER_XML
                        and relation2.source_path == relation.target_path
                        and relation2.source_symbol.startswith(target_type_name + ".")
                    ]
                    for mapper_relation in mapper_symbols:
                        add_relation_context(mapper_relation)

    # 如果候选本身是 XML，反向把对应 Mapper 接口方法/注解 SQL 召回
    if entry.kind == FILE_KIND_MYBATIS_XML:
        for relation in graph.relations:
            if relation.kind == KIND_MAPPER_XML and relation.target_path == canonical_path:
                add_relation_context(relation)
                mapper_entry = index.file(relation.source_path)
                if mapper_entry is not None:
                    owner_name, _, method_name = relation.source_symbol.partition(".")
                    add_sql_annotations_for_java(mapper_entry, owner_name, method_name)

    # 5) 规则相关配置键（只在相关类别内召回，值已脱敏）
    if include_config:
        categories = _RULE_CONFIG_CATEGORIES.get(rule_id.strip().upper(), _DEFAULT_CONFIG_CATEGORIES)
        if categories:
            for config_file in index.config_files:
                for config_entry in config_file.config_entries:
                    if config_entry.category not in categories:
                        continue
                    if len(snippets) >= max_snippets:
                        break
                    snippet_text = f"{config_entry.key} = {config_entry.value}"
                    key = (config_file.path, config_entry.line_start, config_entry.line_end, "config")
                    if key in seen:
                        continue
                    if config_entry.line_start < 1:
                        continue
                    seen.add(key)
                    snippets.append(
                        ContextSnippet(
                            kind="config",
                            path=config_file.path,
                            line_start=config_entry.line_start,
                            line_end=config_entry.line_end,
                            text=snippet_text,
                            reason=f"规则相关配置键 {config_entry.key} ({config_entry.category})",
                        )
                    )

    # 缺失说明：候选路径/候选符号/关联类型所在文件的缺失
    relevant_paths = {canonical_path}
    relevant_symbols = set(anchor_symbols)
    for target_symbol in list(anchor_symbols):
        for relation in graph.outgoing(target_symbol):
            relevant_symbols.add(relation.target_symbol)
            relevant_paths.add(relation.source_path)
            if relation.target_path:
                relevant_paths.add(relation.target_path)
        for relation in graph.incoming(target_symbol):
            relevant_symbols.add(relation.source_symbol)
            relevant_paths.add(relation.source_path)
            if relation.target_path:
                relevant_paths.add(relation.target_path)
    for rel_path, _ in related_types:
        relevant_paths.add(rel_path)
    relevant_missing = tuple(
        item
        for item in graph.missing
        if item.path in relevant_paths
        or item.source_symbol in relevant_symbols
        or any(
            item.source_symbol.startswith(sym + ".")
            for sym in anchor_symbols
        )
    )
    return RelatedContext(snippets=tuple(snippets), missing=relevant_missing)
