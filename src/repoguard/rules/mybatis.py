"""持久层规则：MB-001 循环查询 N+1，MB-002 MyBatis `${}` SQL 注入。"""

from __future__ import annotations

import re

from ..index.java_ast import JavaCall
from .base import (
    Candidate,
    FileContext,
    RuleContext,
    is_mapper_query_call,
    make_candidate,
    owner_methods,
)

_ITERATION_CALLBACKS: frozenset[str] = frozenset(
    {
        "forEach",
        "map",
        "flatMap",
        "filter",
        "peek",
        "anyMatch",
        "allMatch",
        "noneMatch",
        "collect",
        "reduce",
        "sorted",
        "removeIf",
    }
)


def _mapper_queries_inside(
    ast,
    owner: str,
    method_name: str,
    start_line: int,
    end_line: int,
    *,
    skip_line: int | None = None,
) -> list[JavaCall]:
    result: list[JavaCall] = []
    for call in ast.calls_in_method(owner, method_name):
        if call.line_start < start_line or call.line_end > end_line:
            continue
        if skip_line is not None and call.line_start == skip_line:
            continue
        if is_mapper_query_call(ast, owner, call):
            result.append(call)
    return result


def detect_mb001(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            owner = type_info.name
            if not owner:
                continue
            for method in owner_methods(ast, owner):
                calls = ast.calls_in_method(owner, method.name)
                if not calls:
                    continue

                # 1) for / enhanced_for / while / do 循环体中的 Mapper 查询
                for loop in ast.loops:
                    if loop.owner_type != owner or loop.owner_method != method.name:
                        continue
                    inner_queries = _mapper_queries_inside(
                        ast,
                        owner,
                        method.name,
                        loop.line_start,
                        loop.line_end,
                        skip_line=loop.line_start,  # 循环头部的单次查询不是 N+1
                    )
                    for query in inner_queries:
                        candidate = make_candidate(
                            file_ctx,
                            rule_id="MB-001",
                            line_start=query.line_start,
                            line_end=query.line_end,
                            title="循环内逐条调用 Mapper 查询（N+1）",
                            evidence=(
                                f"{owner}.{method.name} 在 {loop.kind} 循环（第 {loop.line_start}-"
                                f"{loop.line_end} 行）内调用 `{query.text}`，每条记录都会触发一次数据库查询。"
                            ),
                            suggestion="循环前批量查询（IN / 批量接口）后按 key 在内存组装，或改写为 JOIN。",
                            symbol=f"{owner}.{method.name}->{query.name}",
                        )
                        if candidate is not None:
                            candidates.append(candidate)

                # 2) forEach / Stream 遍历回调中的 Mapper 查询
                iteration_reported: set[int] = set()
                for outer in calls:
                    if outer.name not in _ITERATION_CALLBACKS:
                        continue
                    outer_region = file_ctx.slice_lines(outer.line_start, outer.line_end)
                    arrow_pos = outer_region.find("->")
                    if arrow_pos < 0:
                        # 无 lambda 的链式调用（如 mapper.batch().stream().collect(...)）不是遍历回调
                        continue
                    for inner in calls:
                        if inner is outer:
                            continue
                        if inner.line_start < outer.line_start or inner.line_end > outer.line_end:
                            continue
                        if not is_mapper_query_call(ast, owner, inner):
                            continue
                        # 只认 lambda 体内的查询，排除 stream 接收者链上、箭头之前的批量查询
                        if outer_region.find(inner.text, arrow_pos + 2) < 0:
                            continue
                        if inner.line_start in iteration_reported:
                            continue
                        iteration_reported.add(inner.line_start)
                        candidate = make_candidate(
                            file_ctx,
                            rule_id="MB-001",
                            line_start=inner.line_start,
                            line_end=inner.line_end,
                            title="遍历回调内逐条调用 Mapper 查询（N+1）",
                            evidence=(
                                f"{owner}.{method.name} 在 `{outer.name}` 遍历回调（第 {outer.line_start}-"
                                f"{outer.line_end} 行）内调用 `{inner.text}`，会按元素逐条访问数据库。"
                            ),
                            suggestion="遍历前批量查询并在内存按 key 分组，回调内只访问本地集合。",
                            symbol=f"{owner}.{method.name}->{inner.name}",
                        )
                        if candidate is not None:
                            candidates.append(candidate)

    # 3) MyBatis XML <collection ... select="..."> 嵌套查询
    collection_re = re.compile(r"<collection\b[^>]*\bselect\s*=\s*['\"][^'\"]+['\"]", re.IGNORECASE)
    for file_ctx in context.xml_files:
        for line_no, line in enumerate(file_ctx.lines, start=1):
            if collection_re.search(line):
                candidate = make_candidate(
                    file_ctx,
                    rule_id="MB-001",
                    line_start=line_no,
                    line_end=line_no,
                    title="MyBatis <collection select> 嵌套查询（N+1）",
                    evidence=f"XML 第 {line_no} 行使用 <collection ... select=\"...\"> 嵌套查询：`{line.strip()[:160]}`。",
                    suggestion="改为批量查询子表后按外键在内存分组，或使用 JOIN 一次取回。",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates


_PLACEHOLDER_INTERP_RE = re.compile(r"\$\{([^}]*)\}")
_CONSTANT_LIKE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_SQL_ANNOTATIONS: frozenset[str] = frozenset({"Select", "Update", "Delete", "Insert"})


def _has_mb002_whitelist_guard(context: RuleContext) -> bool:
    """检查上下文是否存在完整白名单（固定映射 + 未知值拒绝）证据。"""
    for file_ctx in context.java_files:
        text = file_ctx.text
        has_map = bool(
            re.search(r"\bMap\.of\s*\(|\bMap\.ofEntries\s*\(|\bSet\.of\s*\(|\bList\.of\s*\(", text)
        )
        has_lookup = ".get(" in text or ".getOrDefault(" in text or "containsKey(" in text
        has_reject = bool(
            re.search(r"throw\s+new\s+IllegalArgumentException|==\s*null|containsKey", text)
        )
        if has_map and has_lookup and has_reject:
            return True
    return False


def _is_direction_guarded(context: RuleContext) -> bool:
    for file_ctx in context.java_files:
        text = file_ctx.text
        if "ASC" in text and "DESC" in text and re.search(r"equalsIgnoreCase|Set\.of|\?|if", text):
            return True
    return False


def _xml_comment_mask(text: str) -> str:
    """把 XML 注释替换为等长空白（保留换行与行号）。"""
    return _XML_COMMENT_RE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def detect_mb002(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    whitelist_guarded = _has_mb002_whitelist_guard(context) and _is_direction_guarded(context)

    # 1) MyBatis XML 中的 ${...}
    for file_ctx in context.xml_files:
        masked = _xml_comment_mask(file_ctx.text)
        masked_lines = masked.split("\n")
        for line_no, line in enumerate(masked_lines, start=1):
            matches = _PLACEHOLDER_INTERP_RE.findall(line)
            if not matches:
                continue
            if whitelist_guarded:
                continue
            if all(_CONSTANT_LIKE_RE.match(item.strip()) for item in matches):
                continue
            if line_no > len(file_ctx.lines):
                continue
            candidate = make_candidate(
                file_ctx,
                rule_id="MB-002",
                line_start=line_no,
                line_end=line_no,
                title="MyBatis XML 使用 ${} 字符串替换",
                evidence=(
                    f"XML 第 {line_no} 行 SQL 使用 {', '.join('${' + item + '}' for item in matches)} "
                    f"直接替换：`{file_ctx.line(line_no).strip()[:160]}`。"
                ),
                suggestion="改用 #{} 预编译参数；排序/列名等动态片段使用完整白名单映射并拒绝未知值。",
            )
            if candidate is not None:
                candidates.append(candidate)

    # 2) Java 注解 SQL（@Select/@Update/@Delete/@Insert）中的 ${...}
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        annotations = []
        for type_info in ast.types:
            annotations.extend(type_info.annotations)
        for method in ast.methods:
            annotations.extend(method.annotations)
        for field in ast.fields:
            annotations.extend(field.annotations)
        for ann in annotations:
            if ann.simple_name not in _SQL_ANNOTATIONS:
                continue
            if "${" not in (ann.arguments or ""):
                continue
            for line_no in range(ann.line_start, ann.line_end + 1):
                line = file_ctx.line(line_no)
                sql_line = re.sub(r"//.*$", "", line)
                matches = _PLACEHOLDER_INTERP_RE.findall(sql_line)
                if not matches:
                    continue
                if whitelist_guarded:
                    continue
                if all(_CONSTANT_LIKE_RE.match(item.strip()) for item in matches):
                    continue
                candidate = make_candidate(
                    file_ctx,
                    rule_id="MB-002",
                    line_start=line_no,
                    line_end=line_no,
                    title="Java 注解 SQL 使用 ${} 字符串替换",
                    evidence=(
                        f"第 {line_no} 行 @{ann.simple_name} 注解 SQL 使用 "
                        f"{', '.join('${' + item + '}' for item in matches)} 直接替换："
                        f"`{line.strip()[:160]}`。"
                    ),
                    suggestion="改用 #{} 预编译参数；动态排序/列名使用服务端白名单映射。",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates
