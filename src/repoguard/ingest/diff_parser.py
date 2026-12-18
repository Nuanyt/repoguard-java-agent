"""Unified diff 解析器（T1-1）。

输出 head 侧 1-based 行号、每个 hunk 的新旧行号映射与新增行集合；
二进制、生成文件与敏感文件不进入 ``ParsedDiff.files``，记录在 ``skipped``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .guards import (
    DEFAULT_MAX_DIFF_BYTES,
    DEFAULT_MAX_FILES,
    canonical_repo_path,
    is_generated_path,
    is_sensitive_path,
)

LineKind = Literal["context", "add", "delete"]
FileStatus = Literal["added", "modified", "deleted", "renamed", "copied"]

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_SIMILARITY_RE = re.compile(r"^(\d+)%$")
_NO_NEWLINE_MARKER = r"\ No newline at end of file"
_C_ESCAPES = {
    "a": 7,
    "b": 8,
    "t": 9,
    "n": 10,
    "v": 11,
    "f": 12,
    "r": 13,
    '"': 34,
    "\\": 92,
}


class DiffError(Exception):
    """diff 解析相关错误的基类。"""


class DiffParseError(DiffError):
    def __init__(self, message: str, *, line_no: int | None = None):
        self.line_no = line_no
        location = f"line {line_no}: " if line_no is not None else ""
        super().__init__(f"{location}{message}")


class DiffTooLargeError(DiffError):
    def __init__(self, actual_bytes: int, max_bytes: int, message: str | None = None):
        self.actual_bytes = actual_bytes
        self.max_bytes = max_bytes
        super().__init__(
            message
            or f"diff is too large: {actual_bytes} bytes exceeds limit of {max_bytes} bytes"
        )


class DiffTooManyFilesError(DiffError):
    def __init__(self, actual_files: int, max_files: int):
        self.actual_files = actual_files
        self.max_files = max_files
        super().__init__(
            f"diff touches too many files: {actual_files} exceeds limit of {max_files}"
        )


@dataclass(frozen=True)
class DiffLine:
    kind: LineKind
    old_line: int | None
    new_line: int | None
    content: str
    no_newline_at_eof: bool = False


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    section: str
    lines: tuple[DiffLine, ...]


@dataclass(frozen=True)
class DiffFile:
    old_path: str | None
    new_path: str | None
    status: FileStatus
    hunks: tuple[Hunk, ...]
    added_lines: tuple[int, ...]
    max_new_line: int
    is_binary: bool = False
    old_mode: str | None = None
    new_mode: str | None = None
    similarity: int | None = None

    @property
    def path(self) -> str:
        """head 侧路径；删除文件退回 old_path。"""
        return self.new_path if self.new_path is not None else self.old_path or ""

    @property
    def added_lines_set(self) -> frozenset[int]:
        return frozenset(self.added_lines)


@dataclass(frozen=True)
class SkippedFile:
    path: str
    old_path: str | None
    new_path: str | None
    status: FileStatus
    reason: str
    is_binary: bool = False


@dataclass(frozen=True)
class ParsedDiff:
    files: tuple[DiffFile, ...] = ()
    skipped: tuple[SkippedFile, ...] = ()

    @property
    def skipped_paths(self) -> tuple[str, ...]:
        return tuple(item.path for item in self.skipped)

    @property
    def head_paths(self) -> tuple[str, ...]:
        return tuple(f.new_path for f in self.files if f.new_path is not None)

    @property
    def added_lines_by_path(self) -> dict[str, frozenset[int]]:
        return {
            f.new_path: f.added_lines_set
            for f in self.files
            if f.new_path is not None
        }

    def head_file(self, path: str) -> DiffFile | None:
        try:
            normalized = canonical_repo_path(path)
        except ValueError:
            return None
        for diff_file in self.files:
            if diff_file.new_path == normalized:
                return diff_file
        return None

    def added_lines_for(self, path: str) -> frozenset[int]:
        diff_file = self.head_file(path)
        return diff_file.added_lines_set if diff_file is not None else frozenset()


@dataclass
class _FileBuilder:
    header_old: str | None = None
    header_new: str | None = None
    header_line_no: int | None = None
    saw_dash: bool = False
    old_dash: str | None = None
    new_dash: str | None = None
    is_new: bool = False
    is_deleted: bool = False
    old_mode: str | None = None
    new_mode: str | None = None
    similarity: int | None = None
    rename_from: str | None = None
    rename_to: str | None = None
    copy_from: str | None = None
    copy_to: str | None = None
    is_binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)


@dataclass
class _RawLine:
    kind: LineKind
    old_line: int | None
    new_line: int | None
    content: str
    no_newline_at_eof: bool = False


def _decode_quoted(text: str, start: int) -> tuple[str, int]:
    """解码从 ``text[start] == '"'`` 开始的 git C 风格引用路径。"""
    if start >= len(text) or text[start] != '"':
        raise ValueError("expected a quoted path")
    out = bytearray()
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch == '"':
            return out.decode("utf-8", errors="replace"), i + 1
        if ch == "\\":
            i += 1
            if i >= len(text):
                raise ValueError("unterminated escape in quoted path")
            esc = text[i]
            if esc in _C_ESCAPES:
                out.append(_C_ESCAPES[esc])
                i += 1
            elif "0" <= esc <= "7":
                j = i
                while j < len(text) and j < i + 3 and "0" <= text[j] <= "7":
                    j += 1
                out.append(int(text[i:j], 8) & 0xFF)
                i = j
            else:
                out.extend(esc.encode("utf-8"))
                i += 1
        else:
            out.extend(ch.encode("utf-8"))
            i += 1
    raise ValueError("unterminated quoted path")


def _read_path_value(raw: str, *, side: Literal["old", "new"] | None) -> str | None:
    """从 ---/+++/rename 行的字段部分读出原始路径（未规范化）。"""
    value = raw.strip()
    if not value:
        raise ValueError("empty path")
    if value.startswith('"'):
        decoded, _ = _decode_quoted(value, 0)
        value = decoded
    else:
        # 普通 unified diff 可在路径后用 tab 跟时间戳。
        value = value.split("\t", 1)[0].strip()
    if value == "/dev/null":
        return None
    if side == "old" and value.startswith("a/"):
        value = value[2:]
    elif side == "new" and value.startswith("b/"):
        value = value[2:]
    return value


def _parse_path_field(
    raw: str, *, side: Literal["old", "new"] | None, line_no: int
) -> str | None:
    try:
        value = _read_path_value(raw, side=side)
        if value is None:
            return None
        return canonical_repo_path(value)
    except ValueError as exc:
        raise DiffParseError(f"invalid or unsafe path ({exc}): {raw[:120]!r}", line_no=line_no) from exc


def _parse_git_header(line: str, line_no: int) -> tuple[str | None, str | None]:
    """解析 ``diff --git`` 行；无法无歧义解析时返回 (None, None) 交由后续行补全。"""
    rest = line[len("diff --git ") :].strip()
    if not rest:
        raise DiffParseError("empty diff --git header", line_no=line_no)
    if rest.startswith('"'):
        try:
            old_raw, pos = _decode_quoted(rest, 0)
            remaining = rest[pos:].lstrip()
            if not remaining.startswith('"'):
                raise ValueError("expected two quoted paths")
            new_raw, _ = _decode_quoted(remaining, 0)
        except ValueError as exc:
            raise DiffParseError(f"invalid quoted diff --git header: {exc}", line_no=line_no) from exc
    else:
        separator = rest.find(" b/")
        if separator > 0:
            old_raw = rest[:separator]
            new_raw = rest[separator + 1 :]
        elif rest.count(" ") == 1:
            old_raw, new_raw = rest.split(" ", 1)
        else:
            # 带空格且无 a/ b/ 前缀的路径：留给 ---/+++/rename 行决定。
            return None, None
    old_value = old_raw.strip()
    new_value = new_raw.strip()
    if old_value.startswith("a/"):
        old_value = old_value[2:]
    if new_value.startswith("b/"):
        new_value = new_value[2:]
    try:
        return canonical_repo_path(old_value), canonical_repo_path(new_value)
    except ValueError as exc:
        raise DiffParseError(f"invalid or unsafe path in diff --git header: {exc}", line_no=line_no) from exc


def _parse_optional_percent(raw: str, line_no: int) -> int:
    value = raw.strip()
    match = _SIMILARITY_RE.fullmatch(value)
    if not match:
        raise DiffParseError(f"invalid similarity index: {value!r}", line_no=line_no)
    return int(match.group(1))


def _parse_one_hunk(lines: list[str], start: int) -> tuple[Hunk, int]:
    header_line_no = start + 1
    header = lines[start]
    match = _HUNK_RE.fullmatch(header)
    if not match:
        raise DiffParseError(f"invalid hunk header: {header[:120]!r}", line_no=header_line_no)

    old_start = int(match.group(1))
    old_count = int(match.group(2)) if match.group(2) is not None else 1
    new_start = int(match.group(3))
    new_count = int(match.group(4)) if match.group(4) is not None else 1
    section = match.group(5).strip()

    if old_count > 0 and old_start < 1:
        raise DiffParseError("old hunk start must be >= 1 when old count > 0", line_no=header_line_no)
    if new_count > 0 and new_start < 1:
        raise DiffParseError("new hunk start must be >= 1 when new count > 0", line_no=header_line_no)
    if old_start < 0 or new_start < 0:
        raise DiffParseError("hunk start must be non-negative", line_no=header_line_no)

    old_cursor = old_start
    new_cursor = new_start
    old_remaining = old_count
    new_remaining = new_count
    parsed: list[_RawLine] = []
    i = start + 1
    n = len(lines)

    while old_remaining > 0 or new_remaining > 0:
        if i >= n:
            raise DiffParseError(
                f"truncated hunk: expected {old_remaining} old and {new_remaining} new lines",
                line_no=header_line_no,
            )
        raw = lines[i]
        line_no = i + 1
        if raw.startswith("\\"):
            raise DiffParseError("unexpected '\\ No newline' marker without a preceding line", line_no=line_no)
        if raw.startswith("+"):
            if new_remaining <= 0:
                raise DiffParseError("unexpected '+' line: new-side hunk count exceeded", line_no=line_no)
            item = _RawLine("add", None, new_cursor, raw[1:])
            new_cursor += 1
            new_remaining -= 1
        elif raw.startswith("-"):
            if old_remaining <= 0:
                raise DiffParseError("unexpected '-' line: old-side hunk count exceeded", line_no=line_no)
            item = _RawLine("delete", old_cursor, None, raw[1:])
            old_cursor += 1
            old_remaining -= 1
        elif raw.startswith(" ") or raw == "":
            # 兼容部分手写 diff 省略空上下文行的前导空格。
            if old_remaining <= 0 or new_remaining <= 0:
                raise DiffParseError("unexpected context line: hunk count exceeded", line_no=line_no)
            content = raw[1:] if raw.startswith(" ") else ""
            item = _RawLine("context", old_cursor, new_cursor, content)
            old_cursor += 1
            new_cursor += 1
            old_remaining -= 1
            new_remaining -= 1
        else:
            raise DiffParseError(
                f"unexpected line inside hunk (old remaining={old_remaining}, new remaining={new_remaining}): {raw[:80]!r}",
                line_no=line_no,
            )
        i += 1
        if i < n and lines[i].startswith("\\"):
            if lines[i] != _NO_NEWLINE_MARKER:
                raise DiffParseError(f"invalid no-newline marker: {lines[i][:80]!r}", line_no=i + 1)
            item.no_newline_at_eof = True
            i += 1
        parsed.append(item)

    hunk_lines = tuple(
        DiffLine(
            kind=item.kind,
            old_line=item.old_line,
            new_line=item.new_line,
            content=item.content,
            no_newline_at_eof=item.no_newline_at_eof,
        )
        for item in parsed
    )
    hunk = Hunk(
        old_start=old_start,
        old_count=old_count,
        new_start=new_start,
        new_count=new_count,
        section=section,
        lines=hunk_lines,
    )
    return hunk, i


def _parse_hunks(lines: list[str], start: int, builder: _FileBuilder) -> int:
    i = start
    n = len(lines)
    while i < n and lines[i].startswith("@@"):
        hunk, i = _parse_one_hunk(lines, i)
        builder.hunks.append(hunk)
    return i


def _consume_git_file(lines: list[str], start: int, builder: _FileBuilder) -> int:
    i = start
    n = len(lines)
    while i < n:
        line = lines[i]
        line_no = i + 1
        if (
            line.startswith("diff --git ")
            or line.startswith("diff --cc ")
            or line.startswith("diff --combined ")
        ):
            break
        if not line.strip():
            i += 1
            continue
        if line.startswith("--- "):
            if builder.saw_dash:
                raise DiffParseError("duplicate '---' file header", line_no=line_no)
            if i + 1 >= n or not lines[i + 1].startswith("+++ "):
                raise DiffParseError("'---' header must be followed by '+++' header", line_no=line_no)
            builder.old_dash = _parse_path_field(line[4:], side="old", line_no=line_no)
            builder.new_dash = _parse_path_field(lines[i + 1][4:], side="new", line_no=line_no + 1)
            builder.saw_dash = True
            i += 2
            if i < n and lines[i].startswith("Binary files "):
                builder.is_binary = True
                i += 1
                continue
            if i < n and lines[i].strip() == "GIT binary patch":
                builder.is_binary = True
                i += 1
                while i < n and not (
                    lines[i].startswith("diff --git ")
                    or lines[i].startswith("diff --cc ")
                    or lines[i].startswith("diff --combined ")
                ):
                    i += 1
                break
            i = _parse_hunks(lines, i, builder)
            continue
        if line.startswith("+++ "):
            raise DiffParseError("unexpected '+++' file header without '---'", line_no=line_no)
        if line.startswith("@@"):
            raise DiffParseError("hunk found before file headers", line_no=line_no)
        if line.startswith("Binary files "):
            builder.is_binary = True
            i += 1
            continue
        if line.strip() == "GIT binary patch":
            builder.is_binary = True
            i += 1
            while i < n and not (
                lines[i].startswith("diff --git ")
                or lines[i].startswith("diff --cc ")
                or lines[i].startswith("diff --combined ")
            ):
                i += 1
            break
        if line.startswith("new file mode "):
            builder.is_new = True
            builder.new_mode = line[len("new file mode ") :].strip()
            i += 1
            continue
        if line.startswith("deleted file mode "):
            builder.is_deleted = True
            builder.old_mode = line[len("deleted file mode ") :].strip()
            i += 1
            continue
        if line.startswith("old mode "):
            builder.old_mode = line[len("old mode ") :].strip()
            i += 1
            continue
        if line.startswith("new mode "):
            builder.new_mode = line[len("new mode ") :].strip()
            i += 1
            continue
        if line.startswith("similarity index "):
            builder.similarity = _parse_optional_percent(
                line[len("similarity index ") :], line_no
            )
            i += 1
            continue
        if line.startswith("dissimilarity index "):
            i += 1
            continue
        if line.startswith("index "):
            i += 1
            continue
        if line.startswith("rename from "):
            builder.rename_from = _parse_path_field(
                line[len("rename from ") :], side=None, line_no=line_no
            )
            i += 1
            continue
        if line.startswith("rename to "):
            builder.rename_to = _parse_path_field(
                line[len("rename to ") :], side=None, line_no=line_no
            )
            i += 1
            continue
        if line.startswith("copy from "):
            builder.copy_from = _parse_path_field(
                line[len("copy from ") :], side=None, line_no=line_no
            )
            i += 1
            continue
        if line.startswith("copy to "):
            builder.copy_to = _parse_path_field(
                line[len("copy to ") :], side=None, line_no=line_no
            )
            i += 1
            continue
        raise DiffParseError(f"unexpected line in diff file header: {line[:100]!r}", line_no=line_no)
    return i


def _finalize(
    builder: _FileBuilder,
    *,
    skip_generated: bool,
    skip_sensitive: bool,
) -> tuple[DiffFile | None, SkippedFile | None]:
    old_path = builder.header_old
    new_path = builder.header_new

    if builder.saw_dash:
        old_path = builder.old_dash
        new_path = builder.new_dash

    is_rename = builder.rename_from is not None or builder.rename_to is not None
    is_copy = builder.copy_from is not None or builder.copy_to is not None
    status: FileStatus = "modified"

    if is_rename:
        status = "renamed"
        old_path = builder.rename_from if builder.rename_from is not None else old_path
        new_path = builder.rename_to if builder.rename_to is not None else new_path
    elif is_copy:
        status = "copied"
        old_path = builder.copy_from if builder.copy_from is not None else old_path
        new_path = builder.copy_to if builder.copy_to is not None else new_path
    elif builder.is_new:
        status = "added"
        old_path = None
    elif builder.is_deleted:
        status = "deleted"
        new_path = None
    elif builder.saw_dash:
        if builder.old_dash is None and builder.new_dash is None:
            raise DiffParseError(
                "file header has /dev/null on both sides", line_no=builder.header_line_no
            )
        if builder.old_dash is None:
            status = "added"
            old_path = None
        elif builder.new_dash is None:
            status = "deleted"
            new_path = None

    if status == "added":
        old_path = None
        if new_path is None:
            raise DiffParseError(
                "could not determine new path for added file", line_no=builder.header_line_no
            )
    elif status == "deleted":
        new_path = None
        if old_path is None:
            raise DiffParseError(
                "could not determine old path for deleted file", line_no=builder.header_line_no
            )
    elif old_path is None or new_path is None:
        raise DiffParseError(
            "could not determine old/new file paths from diff", line_no=builder.header_line_no
        )

    path_for_policy = new_path if new_path is not None else old_path
    assert path_for_policy is not None

    if builder.is_binary:
        skipped = SkippedFile(
            path=path_for_policy,
            old_path=old_path,
            new_path=new_path,
            status=status,
            reason="binary",
            is_binary=True,
        )
        return None, skipped

    if skip_generated and is_generated_path(path_for_policy):
        return None, SkippedFile(
            path=path_for_policy,
            old_path=old_path,
            new_path=new_path,
            status=status,
            reason="generated",
        )
    if skip_sensitive and is_sensitive_path(path_for_policy):
        return None, SkippedFile(
            path=path_for_policy,
            old_path=old_path,
            new_path=new_path,
            status=status,
            reason="sensitive",
        )

    added_lines: set[int] = set()
    max_new_line = 0
    for hunk in builder.hunks:
        for line in hunk.lines:
            if line.new_line is not None:
                max_new_line = max(max_new_line, line.new_line)
                if line.kind == "add":
                    added_lines.add(line.new_line)

    active = DiffFile(
        old_path=old_path,
        new_path=new_path,
        status=status,
        hunks=tuple(builder.hunks),
        added_lines=tuple(sorted(added_lines)),
        max_new_line=max_new_line,
        is_binary=False,
        old_mode=builder.old_mode,
        new_mode=builder.new_mode,
        similarity=builder.similarity,
    )
    return active, None


def parse_unified_diff(
    source: str | bytes | bytearray | memoryview,
    *,
    max_bytes: int = DEFAULT_MAX_DIFF_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    skip_generated: bool = True,
    skip_sensitive: bool = True,
) -> ParsedDiff:
    """解析 unified diff（git diff 与普通 ``---/+++`` 格式）。

    Args:
        source: diff 文本或字节；字节输入会按原始字节精确检查上限。
        max_bytes: 输入字节上限，超过抛出 ``DiffTooLargeError``。
        max_files: 文件段数量上限（含被跳过的文件），超过抛出 ``DiffTooManyFilesError``。
        skip_generated: 是否把生成/构建产物放入 ``skipped`` 而非 ``files``。
        skip_sensitive: 是否把密钥/凭证类路径放入 ``skipped`` 而非 ``files``。
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if isinstance(max_files, bool) or not isinstance(max_files, int) or max_files <= 0:
        raise ValueError("max_files must be a positive integer")

    if isinstance(source, str):
        data = source.encode("utf-8")
    elif isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
    else:
        raise TypeError("source must be str or bytes-like")

    if len(data) > max_bytes:
        raise DiffTooLargeError(len(data), max_bytes)

    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    builders: list[_FileBuilder] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        line_no = i + 1
        if not line.strip():
            i += 1
            continue
        if line.startswith("diff --cc ") or line.startswith("diff --combined "):
            raise DiffParseError("combined diffs are not supported", line_no=line_no)
        if line.startswith("diff --git "):
            if len(builders) >= max_files:
                raise DiffTooManyFilesError(len(builders) + 1, max_files)
            header_old, header_new = _parse_git_header(line, line_no)
            builder = _FileBuilder(
                header_old=header_old,
                header_new=header_new,
                header_line_no=line_no,
            )
            i = _consume_git_file(lines, i + 1, builder)
            builders.append(builder)
            continue
        if line.startswith("--- "):
            if len(builders) >= max_files:
                raise DiffTooManyFilesError(len(builders) + 1, max_files)
            if i + 1 >= n or not lines[i + 1].startswith("+++ "):
                raise DiffParseError("'---' header must be followed by '+++' header", line_no=line_no)
            builder = _FileBuilder(header_line_no=line_no)
            builder.saw_dash = True
            builder.old_dash = _parse_path_field(line[4:], side="old", line_no=line_no)
            builder.new_dash = _parse_path_field(
                lines[i + 1][4:], side="new", line_no=line_no + 1
            )
            i += 2
            if i < n and lines[i].startswith("Binary files "):
                builder.is_binary = True
                i += 1
                builders.append(builder)
                continue
            i = _parse_hunks(lines, i, builder)
            builders.append(builder)
            continue
        raise DiffParseError("unexpected content outside a diff file section", line_no=line_no)

    active_files: list[DiffFile] = []
    skipped_files: list[SkippedFile] = []
    for builder in builders:
        active, skipped = _finalize(
            builder, skip_generated=skip_generated, skip_sensitive=skip_sensitive
        )
        if active is not None:
            active_files.append(active)
        if skipped is not None:
            skipped_files.append(skipped)
    return ParsedDiff(files=tuple(active_files), skipped=tuple(skipped_files))


def parse_diff_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_DIFF_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    skip_generated: bool = True,
    skip_sensitive: bool = True,
) -> ParsedDiff:
    """从文件读取 diff，并在读取阶段即执行字节上限检查。"""
    file_path = Path(path)
    with file_path.open("rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        actual = file_path.stat().st_size
        raise DiffTooLargeError(actual, max_bytes)
    return parse_unified_diff(
        data,
        max_bytes=max_bytes,
        max_files=max_files,
        skip_generated=skip_generated,
        skip_sensitive=skip_sensitive,
    )
