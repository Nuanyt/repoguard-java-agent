"""轻量 MyBatis XML 与 SQL 占位符索引（T2-1）。

不依赖 lxml/第三方 XML 扩展：使用标准库 expat 获取 statement 的起止行，
再从源码行中提取 ``${...}`` / ``#{...}`` 的精确行列（XML 注释会被遮蔽）。
"""

from __future__ import annotations

import re
from typing import Iterable
from xml.parsers import expat

from .models import MyBatisStatement, MyBatisXmlIndex, SqlPlaceholder

STATEMENT_TAGS: frozenset[str] = frozenset({"select", "insert", "update", "delete"})
_PLACEHOLDER_RE = re.compile(r"([$#])\{([^{}]*)\}")
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MAPPER_TAG_RE = re.compile(r"<mapper(?:\s|>|/)", re.IGNORECASE)


def _mask_xml_comments(text: str) -> str:
    return _XML_COMMENT_RE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def looks_like_mybatis_xml(text: str) -> bool:
    """粗略判断 XML 是否包含 mapper 根元素（忽略注释）。"""
    return bool(_MAPPER_TAG_RE.search(_mask_xml_comments(text)))


def extract_sql_placeholders(
    lines: Iterable[str],
    line_start: int,
    line_end: int,
    *,
    xml_comments: bool = False,
    strip_line_comments: bool = False,
) -> tuple[SqlPlaceholder, ...]:
    """在 1-based 闭区间内扫描 ``${...}``/``#{...}``，返回文件绝对行列。"""
    lines_tuple = tuple(lines)
    if line_start < 1:
        line_start = 1
    if line_end > len(lines_tuple):
        line_end = len(lines_tuple)
    if line_start > line_end:
        return ()
    segment = "\n".join(lines_tuple[line_start - 1 : line_end])
    if xml_comments:
        segment = _mask_xml_comments(segment)

    placeholders: list[SqlPlaceholder] = []
    for offset, line in enumerate(segment.split("\n")):
        if strip_line_comments:
            line = re.sub(r"//.*$", "", line)
        for match in _PLACEHOLDER_RE.finditer(line):
            placeholders.append(
                SqlPlaceholder(
                    kind=match.group(1),
                    expression=match.group(2).strip(),
                    line=line_start + offset,
                    column=match.start() + 1,
                )
            )
    return tuple(placeholders)


def _local_name(name: str) -> str:
    return name.rsplit(":", 1)[-1]


def parse_mybatis_xml(text: str, path: str = "") -> MyBatisXmlIndex:
    """解析 MyBatis Mapper XML；格式错误时返回已解析部分与 errors。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = tuple(normalized.split("\n"))
    statements: list[MyBatisStatement] = []
    errors: list[str] = []
    namespace = ""
    root_checked = False
    root_is_mapper = False

    parser = expat.ParserCreate()
    parser.buffer_text = True
    try:
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    except Exception:  # pragma: no cover - 防御性
        pass
    parser.ExternalEntityRefHandler = lambda *args: 1  # 不加载外部实体/DTD

    stack: list[str] = []
    current: dict | None = None

    def start_element(name: str, attrs: dict[str, str]) -> None:
        nonlocal namespace, root_checked, root_is_mapper, current
        local = _local_name(name)
        stack.append(local)
        if not root_checked:
            root_checked = True
            root_is_mapper = local == "mapper"
            if root_is_mapper:
                namespace = (attrs.get("namespace") or "").strip()
            return
        if (
            root_is_mapper
            and current is None
            and local in STATEMENT_TAGS
            and len(stack) >= 2
        ):
            current = {
                "tag": local,
                "id": (attrs.get("id") or "").strip(),
                "start_line": int(parser.CurrentLineNumber),
                "depth": len(stack),
                "parts": [],
            }

    def end_element(name: str) -> None:
        nonlocal current
        local = _local_name(name)
        if (
            current is not None
            and local == current["tag"]
            and len(stack) == current["depth"]
        ):
            start_line = current["start_line"]
            end_line = max(start_line, int(parser.CurrentLineNumber))
            sql = "".join(current["parts"]).strip()
            placeholders = extract_sql_placeholders(
                lines, start_line, end_line, xml_comments=True
            )
            statements.append(
                MyBatisStatement(
                    namespace=namespace,
                    id=current["id"],
                    tag=current["tag"],
                    line_start=start_line,
                    line_end=end_line,
                    sql=sql,
                    placeholders=placeholders,
                )
            )
            current = None
        if stack:
            stack.pop()

    def character_data(data: str) -> None:
        if current is not None and data:
            current["parts"].append(data)

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.CharacterDataHandler = character_data

    try:
        parser.Parse(normalized.encode("utf-8"), True)
    except expat.ExpatError as exc:
        errors.append(f"xml parse error at line {exc.lineno}: {expat.ErrorString(exc.code)}")

    if root_checked and not root_is_mapper and not errors:
        errors.append("root element is not <mapper>")
    if root_is_mapper and not namespace:
        errors.append("mapper element is missing namespace")
    if not normalized.strip():
        errors.append("empty xml document")

    return MyBatisXmlIndex(
        namespace=namespace,
        statements=tuple(statements),
        errors=tuple(errors),
    )
