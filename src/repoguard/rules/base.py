"""规则插件公共模型与纯函数辅助（T1-5）。

规则实现约束：
- 纯函数、确定性、无 LLM、无网络；
- 输入为 ``RuleContext``（变更文件的 head 侧重构文本 + 最小 AST + diff 行信息）；
- 输出 ``Candidate`` 仅作为候选，不直接作为最终结论；
- 候选主区间必须落在 diff 的 head 侧范围并与新增/修改行相交。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from ..eval.matcher import Prediction
from ..index.java_ast import JavaAnnotation, JavaAst, JavaCall, JavaMethod, parse_java
from ..ingest.diff_parser import ParsedDiff
from ..models import RULE_CATALOG

LANGUAGE_EXTENSIONS: tuple[str, ...] = (".java", ".xml")


@dataclass(frozen=True)
class Candidate:
    rule_id: str
    file_path: str
    line_start: int
    line_end: int
    title: str
    evidence: str
    suggestion: str = ""
    symbol: str = ""
    confidence: float = 1.0

    def to_prediction(self) -> Prediction:
        spec = RULE_CATALOG[self.rule_id]
        return Prediction(
            rule_id=self.rule_id,
            file_path=self.file_path,
            line_start=self.line_start,
            line_end=self.line_end,
            evidence=self.evidence,
            title=self.title or f"{self.rule_id} candidate",
            suggestion=self.suggestion or f"Check and fix {self.rule_id} issue at {self.file_path}:{self.line_start}.",
            severity=spec.severity,
            confidence=self.confidence,
            source="rule",
            status="open",
        )


@dataclass(frozen=True)
class FileContext:
    path: str
    lines: tuple[str, ...]
    added_lines: frozenset[int]
    max_new_line: int
    ast: JavaAst | None = None

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def is_java(self) -> bool:
        return self.path.endswith(".java")

    @property
    def is_xml(self) -> bool:
        return self.path.endswith(".xml")

    @property
    def parsed_ast(self) -> JavaAst | None:
        if self.ast is not None and not self.ast.has_error:
            return self.ast
        return None

    def line(self, line_no: int) -> str:
        if 1 <= line_no <= len(self.lines):
            return self.lines[line_no - 1]
        return ""

    def slice_lines(self, line_start: int, line_end: int) -> str:
        if line_start < 1:
            line_start = 1
        if line_end > len(self.lines):
            line_end = len(self.lines)
        if line_start > line_end:
            return ""
        return "\n".join(self.lines[line_start - 1 : line_end])

    def has_added(self, line_start: int, line_end: int) -> bool:
        return any(line in self.added_lines for line in range(line_start, line_end + 1))


@dataclass(frozen=True)
class RuleContext:
    files: tuple[FileContext, ...]

    @property
    def java_files(self) -> tuple[FileContext, ...]:
        return tuple(item for item in self.files if item.parsed_ast is not None)

    @property
    def xml_files(self) -> tuple[FileContext, ...]:
        return tuple(item for item in self.files if item.is_xml)

    def file(self, path: str) -> FileContext | None:
        return next((item for item in self.files if item.path == path), None)

    def all_java_text(self) -> str:
        return "\n".join(item.text for item in self.java_files)

    def all_text(self) -> str:
        return "\n".join(item.text for item in self.files)


def build_rule_context(parsed_diff: ParsedDiff) -> RuleContext:
    """从 ``ParsedDiff`` 重建 head 侧行号文本与 Java AST。缺失的 hunk 间隙用空行占位。"""
    files: list[FileContext] = []
    for diff_file in parsed_diff.files:
        if diff_file.new_path is None:
            continue
        path = diff_file.new_path
        if not path.endswith(LANGUAGE_EXTENSIONS):
            continue
        max_line = diff_file.max_new_line
        lines: list[str] = [""] * max_line
        for hunk in diff_file.hunks:
            for diff_line in hunk.lines:
                if diff_line.new_line is not None and 1 <= diff_line.new_line <= max_line:
                    lines[diff_line.new_line - 1] = diff_line.content
        text = "\n".join(lines)
        ast = parse_java(text, path=path) if path.endswith(".java") else None
        files.append(
            FileContext(
                path=path,
                lines=tuple(lines),
                added_lines=frozenset(diff_file.added_lines),
                max_new_line=max_line,
                ast=ast,
            )
        )
    return RuleContext(files=tuple(files))


def make_candidate(
    file_ctx: FileContext,
    *,
    rule_id: str,
    line_start: int,
    line_end: int,
    title: str,
    evidence: str,
    suggestion: str = "",
    symbol: str = "",
    confidence: float = 1.0,
) -> Candidate | None:
    """构造候选并校验主区间位于 head 侧范围且与新增/修改行相交。"""
    if file_ctx.max_new_line <= 0:
        return None
    start = max(1, line_start)
    end = min(file_ctx.max_new_line, line_end)
    if start > end:
        return None
    if not file_ctx.has_added(start, end):
        return None
    return Candidate(
        rule_id=rule_id,
        file_path=file_ctx.path,
        line_start=start,
        line_end=end,
        title=title,
        evidence=evidence.strip(),
        suggestion=suggestion,
        symbol=symbol,
        confidence=confidence,
    )


def simple_type(type_text: str) -> str:
    text = (type_text or "").strip()
    if not text:
        return ""
    text = text.split("<", 1)[0].strip()
    text = text.replace("[]", "").replace("...", "").strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text.strip()


def base_type_is(type_text: str, *names: str) -> bool:
    return simple_type(type_text) in names


def split_top_level(text: str, separator: str = ",") -> list[str]:
    """按顶层分隔符切分参数/泛型列表，忽略括号、花括号、字符串与泛型尖括号内部。"""
    items: list[str] = []
    depth = 0
    angle = 0
    quote: str | None = None
    escape = False
    start = 0
    prev = ""
    for index, ch in enumerate(text):
        if quote is not None:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            prev = ch
            continue
        if ch in ("'", '"'):
            quote = ch
            prev = ch
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "<" and (prev.isalnum() or prev in "._? "):
            angle += 1
        elif ch == ">" and angle > 0 and prev != "-":
            angle -= 1
        elif ch == separator and depth == 0 and angle == 0:
            items.append(text[start:index].strip())
            start = index + 1
        prev = ch
    tail = text[start:].strip()
    if tail:
        items.append(tail)
    return items


def receiver_root(receiver: str) -> str:
    root = (receiver or "").strip()
    if root.startswith("this."):
        root = root[len("this.") :]
    root = root.lstrip(".")
    root = re.split(r"[.(]", root, maxsplit=1)[0]
    return root.strip()


def annotation_has(annotations: Iterable[JavaAnnotation], name: str) -> bool:
    return any(item.simple_name == name for item in annotations)


def get_annotation(annotations: Iterable[JavaAnnotation], name: str) -> JavaAnnotation | None:
    return next((item for item in annotations if item.simple_name == name), None)


def class_text(file_ctx: FileContext, owner: str) -> str:
    ast = file_ctx.parsed_ast
    if ast is None:
        return ""
    type_info = ast.type_named(owner)
    if type_info is None:
        return ""
    return file_ctx.slice_lines(type_info.line_start, type_info.line_end)


def method_text(file_ctx: FileContext, method: JavaMethod) -> str:
    return file_ctx.slice_lines(method.line_start, method.line_end)


def owner_methods(ast: JavaAst, owner: str) -> tuple[JavaMethod, ...]:
    return tuple(method for method in ast.methods if method.owner == owner)


def find_field(ast: JavaAst, owner: str, name: str):
    return next((field for field in ast.fields if field.owner == owner and field.name == name), None)


def is_mapper_receiver(ast: JavaAst, owner: str, call: JavaCall) -> bool:
    root = receiver_root(call.receiver)
    if not root or root in {"this", "super"}:
        return False
    field = find_field(ast, owner, root)
    if field is not None:
        field_type = simple_type(field.type_name)
        if field_type.endswith("Mapper") or field_type.endswith("Dao") or field_type.endswith("DAO"):
            return True
        if field_type.endswith("Repository"):
            return True
        if root.endswith("Mapper") or root.endswith("Dao") or root.endswith("DAO"):
            return True
        return False
    return bool(re.search(r"(?:Mapper|Mapper|Dao|DAO)$", root)) or root.lower().endswith("mapper")


_QUERY_PREFIX_RE = re.compile(r"^(?:select|list|query|find|get|count|exists|search)", re.IGNORECASE)
_WRITE_PREFIX_RE = re.compile(
    r"^(?:insert|update|delete|save|remove|modify|add|deduct|decrease|increase|"
    r"decrement|increment|subtract|upsert|replace|create|batchInsert|batchUpdate)",
    re.IGNORECASE,
)


def is_mapper_query_call(ast: JavaAst, owner: str, call: JavaCall) -> bool:
    if not is_mapper_receiver(ast, owner, call):
        return False
    name = call.name
    if not _QUERY_PREFIX_RE.match(name):
        return False
    # 纯 getter 风格（如 getId / getMessageId）通常不是 Mapper 查询；Mapper 的 getById 等保留。
    if re.match(r"^get[A-Z][a-z]+$", name) and not re.match(
        r"^get(?:ById|One|By|List|All|Page|Count)", name
    ):
        return False
    return True


def is_mapper_write_call(ast: JavaAst, owner: str, call: JavaCall) -> bool:
    if not is_mapper_receiver(ast, owner, call):
        return False
    return bool(_WRITE_PREFIX_RE.match(call.name))


def is_cache_receiver(receiver: str) -> bool:
    text = receiver or ""
    if "opsForValue" in text:
        return True
    root = receiver_root(text)
    return bool(re.search(r"(?i)(redis|cache)", root))


def is_cache_read_call(call: JavaCall) -> bool:
    return call.name in {"get", "getIfPresent", "getObject"} and is_cache_receiver(call.receiver)


def is_cache_write_call(call: JavaCall) -> bool:
    if call.name not in {"set", "put", "putIfAbsent", "setEx", "psetex"}:
        return False
    return is_cache_receiver(call.receiver)


def is_cache_delete_call(call: JavaCall) -> bool:
    name = call.name
    lower = name.lower()
    if not (
        lower in {"delete", "del", "remove", "evict", "clear"}
        or lower.startswith("delete")
        or lower.startswith("remove")
        or lower.startswith("evict")
    ):
        return False
    return is_cache_receiver(call.receiver)


_LOCK_TEXT_RE = re.compile(
    r"\bsynchronized\b|\bRLock\b|\.lock\s*\(|getLock\s*\(|\.tryLock\s*\("
    r"|\bReentrantLock\b|\bSemaphore\b|\bStampedLock\b|\bLock\s+\w+\s*="
    r"|singleflight|SingleFlight|logicalExpire|LogicalExpire|logical_expire",
)


def has_lock_guard(file_ctx: FileContext, method: JavaMethod) -> bool:
    if "synchronized" in method.modifiers:
        return True
    return bool(_LOCK_TEXT_RE.search(method_text(file_ctx, method)))


def has_after_commit_guard(text: str) -> bool:
    return bool(
        re.search(
            r"TransactionSynchronization|afterCommit|registerSynchronization|"
            r"@TransactionalEventListener\s*\([^)]*AFTER_COMMIT",
            text,
        )
    )


def escape_regex(text: str) -> str:
    return re.escape(text)


def line_quote(file_ctx: FileContext, line_no: int, limit: int = 160) -> str:
    return file_ctx.line(line_no).strip()[:limit]
