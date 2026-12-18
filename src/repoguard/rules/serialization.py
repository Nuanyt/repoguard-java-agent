"""序列化规则：SE-001 Long ID 序列化为 JSON 数字。"""

from __future__ import annotations

import re

from ..index.java_ast import JavaAnnotation, JavaField, JavaMethod
from .base import Candidate, RuleContext, annotation_has, get_annotation, make_candidate, owner_methods, simple_type

_GLOBAL_LONG_TO_STRING_RE = re.compile(
    r"(?:serializerByType|addSerializer)\s*\(\s*(?:Long|java\.lang\.Long)\.(?:class|TYPE)\s*,"
    r"\s*ToStringSerializer\.(?:instance|class)",
    re.DOTALL,
)
_ID_FIELD_NAME_RE = re.compile(r"^(?:id|[a-z][A-Za-z0-9_]*Id|[A-Z][A-Za-z0-9_]*Id|.*_id|.*ID|.*_ID)$")


def _annotation_stringifies(annotation: JavaAnnotation) -> bool:
    name = annotation.simple_name
    args = annotation.arguments or ""
    if name == "JsonSerialize" and "ToStringSerializer" in args:
        return True
    if name == "JsonFormat" and re.search(r"\bSTRING\b", args):
        return True
    return False


def _is_controller(type_info, ast) -> bool:
    names = {ann.simple_name for ann in type_info.annotations}
    if "RestController" in names:
        return True
    if "Controller" in names:
        if "ResponseBody" in names:
            return True
        for method in owner_methods(ast, type_info.name):
            if method.has_annotation("ResponseBody") or method.has_annotation("RestController"):
                return True
    return False


def _extract_return_types(return_type: str, known_types: set[str]) -> set[str]:
    if not return_type:
        return set()
    names = set(re.findall(r"\b[A-Z][A-Za-z0-9_]*\b", return_type))
    return {name for name in names if name in known_types}


def _field_has_getter_annotation(ast, owner: str, field: JavaField) -> bool:
    getter_candidates = {
        "get" + field.name[:1].upper() + field.name[1:],
        "is" + field.name[:1].upper() + field.name[1:],
    }
    for method in owner_methods(ast, owner):
        if method.name not in getter_candidates:
            continue
        for ann in method.annotations:
            if _annotation_stringifies(ann):
                return True
    return False


def detect_se001(context: RuleContext) -> list[Candidate]:
    if _GLOBAL_LONG_TO_STRING_RE.search(context.all_java_text()):
        return []

    # 收集 diff 内所有可解析类型
    types_by_file: dict[str, dict[str, object]] = {}
    known_types: set[str] = set()
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        mapping: dict[str, object] = {}
        for type_info in ast.types:
            if not type_info.name:
                continue
            mapping[type_info.name] = type_info
            known_types.add(type_info.name)
        types_by_file[file_ctx.path] = mapping

    # 找到 Controller 返回的 DTO/VO 类型及其证据位置
    returned_types: dict[str, tuple[str, str, int]] = {}
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            if not type_info.name or not _is_controller(type_info, ast):
                continue
            for method in owner_methods(ast, type_info.name):
                if method.is_constructor:
                    continue
                for target in _extract_return_types(method.return_type, known_types):
                    returned_types.setdefault(
                        target,
                        (type_info.name, method.name, method.line_start),
                    )

    if not returned_types:
        return []

    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            type_name = type_info.name
            if not type_name or type_name not in returned_types:
                continue
            if any(_annotation_stringifies(ann) for ann in type_info.annotations):
                continue
            controller_name, controller_method, controller_line = returned_types[type_name]
            for field in ast.fields:
                if field.owner != type_name:
                    continue
                field_type = simple_type(field.type_name)
                if field_type not in {"Long", "long"}:
                    continue
                if not _ID_FIELD_NAME_RE.match(field.name):
                    continue
                if any(_annotation_stringifies(ann) for ann in field.annotations):
                    continue
                if _field_has_getter_annotation(ast, type_name, field):
                    continue
                candidate = make_candidate(
                    file_ctx,
                    rule_id="SE-001",
                    line_start=field.name_line,
                    line_end=field.name_line,
                    title="Controller 返回对象的 Long ID 字段会序列化为 JSON 数字",
                    evidence=(
                        f"{type_name}.{field.name} 为 `{field.type_name}` 且未见 "
                        "@JsonSerialize(using = ToStringSerializer.class) / @JsonFormat(shape = STRING) 注解；"
                        f"该类型由 Controller {controller_name}.{controller_method}（第 {controller_line} 行）返回，"
                        "前端 JS Number 解析 64 位雪花 ID 可能丢精度。"
                    ),
                    suggestion="对 ID 字段加 @JsonSerialize(using = ToStringSerializer.class) 或全局配置 Long→String，或直接返回 String ID。",
                    symbol=f"{type_name}.{field.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates
