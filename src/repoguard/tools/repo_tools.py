"""Reviewer 只读工具实现（T2-4）：Pydantic 校验、路径 jail、超时、响应上限与审计。"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..index import RepositoryIndex, build_index
from ..index.config import REDACTED_VALUE, is_application_config_name
from ..index.models import FILE_KIND_CONFIG, FILE_KIND_JAVA, FILE_KIND_MYBATIS_XML
from ..ingest.guards import (
    canonical_repo_path,
    is_generated_path,
    is_sensitive_path,
    skip_reason_for_path,
    validate_git_ref,
)
from ..models import RULE_CATALOG, RuleSpec
from ..retrieval.bm25 import BM25Retriever, SearchHit
from ..rules.base import FileContext, RuleContext
from ..rules.engine import DETECTORS
from .audit import AuditLog, summarize_params

ALLOWED_TOOLS: tuple[str, ...] = (
    "git_diff",
    "read_file",
    "query_ast",
    "run_rule",
    "search_code",
)

DEFAULT_TIMEOUTS: dict[str, float] = {
    "git_diff": 10.0,
    "read_file": 5.0,
    "query_ast": 5.0,
    "run_rule": 5.0,
    "search_code": 10.0,
}

DEFAULT_MAX_READ_LINES = 200
DEFAULT_MAX_READ_BYTES = 16 * 1024
DEFAULT_MAX_SEARCH_BYTES = 32 * 1024

_SECRET_ASSIGN_RE = re.compile(
    r"^(\s*(?:-\s*)?[A-Za-z0-9_.\-\[\]]*"
    r"(?:password|passwd|pwd|secret|token|access[-_]?key|api[-_]?key|credential)"
    r"[A-Za-z0-9_.\-\[\]]*\s*[:=]\s*)(.+)$",
    re.IGNORECASE,
)
_URL_CRED_RE = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^@\s/]+)@")
_DIFF_SECTION_RE = re.compile(r"^diff --git ", re.MULTILINE)


class ToolInitError(RuntimeError):
    """工具服务初始化失败（仓库不存在、索引不可建立等）。"""


class ToolError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class ToolLimits:
    max_read_lines: int = DEFAULT_MAX_READ_LINES
    max_read_bytes: int = DEFAULT_MAX_READ_BYTES
    max_read_full_bytes: int = 4_000_000
    max_query_ast_items: int = 50
    max_query_ast_text_chars: int = 500
    max_rule_file_bytes: int = 512_000
    max_rule_candidates: int = 50
    max_search_query_chars: int = 200
    max_search_k: int = 8
    max_search_bytes: int = DEFAULT_MAX_SEARCH_BYTES
    max_search_hit_chars: int = 2000
    max_git_diff_bytes: int = 200_000
    max_git_diff_files: int = 300
    max_git_stderr_chars: int = 300

    def __post_init__(self) -> None:
        for name in (
            "max_read_lines",
            "max_read_bytes",
            "max_read_full_bytes",
            "max_query_ast_items",
            "max_query_ast_text_chars",
            "max_rule_file_bytes",
            "max_rule_candidates",
            "max_search_query_chars",
            "max_search_k",
            "max_search_bytes",
            "max_search_hit_chars",
            "max_git_diff_bytes",
            "max_git_diff_files",
            "max_git_stderr_chars",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReadFileRequest(_StrictRequest):
    path: str = Field(min_length=1, max_length=1024)
    start: int = Field(default=1, ge=1, le=10_000_000)
    end: int | None = Field(default=None, ge=1, le=10_000_000)

    @model_validator(mode="after")
    def _check_range(self) -> "ReadFileRequest":
        if self.end is not None and self.end < self.start:
            raise ValueError("end must be greater than or equal to start")
        return self


class QueryAstRequest(_StrictRequest):
    file_path: str = Field(min_length=1, max_length=1024)
    symbol: str | None = Field(default=None, min_length=1, max_length=256)


class RunRuleRequest(_StrictRequest):
    rule_id: str = Field(min_length=1, max_length=32)
    file_path: str = Field(min_length=1, max_length=1024)


class SearchCodeRequest(_StrictRequest):
    query: str = Field(min_length=1, max_length=512)
    k: int = Field(default=5, ge=1, le=8)


class GitDiffRequest(_StrictRequest):
    base: str = Field(min_length=1, max_length=256)
    head: str = Field(min_length=1, max_length=256)


_REQUEST_MODELS: dict[str, type[_StrictRequest]] = {
    "git_diff": GitDiffRequest,
    "read_file": ReadFileRequest,
    "query_ast": QueryAstRequest,
    "run_rule": RunRuleRequest,
    "search_code": SearchCodeRequest,
}


def _clip_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return data[:max_bytes].decode("utf-8", errors="ignore")


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _normalized_lines(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.splitlines()


def _redact_line(text: str) -> str:
    redacted = _URL_CRED_RE.sub(r"\1[REDACTED]@", text)
    match = _SECRET_ASSIGN_RE.match(redacted)
    if match:
        return f"{match.group(1)}{REDACTED_VALUE}"
    return redacted


def _default_git_runner(command: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command,
        capture_output=True,
        timeout=timeout,
        check=False,
        shell=False,
    )


def _stdout_bytes(completed: subprocess.CompletedProcess[Any]) -> bytes:
    stdout = completed.stdout
    if isinstance(stdout, bytes):
        return stdout
    if isinstance(stdout, str):
        return stdout.encode("utf-8", errors="replace")
    return b""


def _stderr_text(completed: subprocess.CompletedProcess[Any], limit: int) -> str:
    stderr = completed.stderr
    if isinstance(stderr, bytes):
        text = stderr.decode("utf-8", errors="replace")
    elif isinstance(stderr, str):
        text = stderr
    else:
        text = ""
    text = " ".join(text.split())
    return text[:limit]


def _diff_section_path(section: str) -> str | None:
    lines = section.splitlines()
    for line in lines:
        if line.startswith("+++ b/"):
            return line[len("+++ b/") :].strip()
        if line.startswith("+++ "):
            value = line[4:].strip()
            if value != "/dev/null" and value.startswith("b/"):
                return value[2:]
    for line in lines:
        if line.startswith("--- a/"):
            return line[len("--- a/") :].strip()
        if line.startswith("--- "):
            value = line[4:].strip()
            if value != "/dev/null" and value.startswith("a/"):
                return value[2:]
    if lines and lines[0].startswith("diff --git "):
        header = lines[0][len("diff --git ") :]
        # 处理无 ---/+++ 的纯二进制 diff / 模式变更。
        index = header.find(" b/")
        if index >= 0:
            value = header[index + 3 :].strip()
            return value or None
    return None


class RepoGuardTools:
    """5 个只读工具的统一进程内实现，供 MCP Server 与 Gateway 复用。"""

    def __init__(
        self,
        repo_root: str | Path,
        *,
        cache_dir: str | Path | None = None,
        index: RepositoryIndex | None = None,
        audit_log: AuditLog | None = None,
        limits: ToolLimits | None = None,
        timeouts: dict[str, float] | None = None,
        git_runner: Callable[[list[str], float], subprocess.CompletedProcess[Any]] | None = None,
        clock: Callable[[], Any] | None = None,
    ) -> None:
        root = Path(repo_root).expanduser()
        if not root.is_dir():
            raise ToolInitError(f"repository root is not a directory: {root}")
        self.repo_root = root.resolve()
        self.limits = limits or ToolLimits()
        merged_timeouts = dict(DEFAULT_TIMEOUTS)
        for name, value in (timeouts or {}).items():
            if name not in DEFAULT_TIMEOUTS:
                raise ValueError(f"unknown tool timeout: {name!r}")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < float(value) < float("inf"):
                raise ValueError(f"timeout for {name} must be positive and finite")
            merged_timeouts[name] = float(value)
        self.timeouts = merged_timeouts
        self.audit = audit_log or AuditLog(clock=clock)
        self.git_runner = git_runner or _default_git_runner
        if index is None:
            try:
                self.index = build_index(self.repo_root, cache_dir=cache_dir)
            except Exception as exc:
                raise ToolInitError(f"failed to build repository index: {exc}") from exc
        else:
            self.index = index
        self._bm25: BM25Retriever | None = None
        self._bm25_lock = threading.Lock()

    # ------------------------------------------------------------------ 执行框架

    def execute(self, tool_name: str, arguments: Any = None) -> dict[str, Any]:
        """执行单个工具，始终返回结构化 JSON 化结果并写入审计（不回显内容）。"""
        started = time.perf_counter()
        summary = summarize_params(tool_name, arguments)
        truncated = False
        result_count = 0
        bytes_out = 0
        status = "ok"
        error_code: str | None = None
        try:
            if tool_name not in _REQUEST_MODELS:
                raise ToolError("UNKNOWN_TOOL", f"unknown tool: {tool_name!r}")
            request = self._validate(tool_name, arguments)
            result = self._invoke_with_timeout(tool_name, request)
            payload: dict[str, Any] = {"ok": True, "tool": tool_name, "result": result}
            truncated = bool(result.get("truncated", False))
            result_count = self._result_count(tool_name, result)
        except ToolError as exc:
            status = "error"
            error_code = exc.code
            error: dict[str, Any] = {"code": exc.code, "message": exc.message}
            if exc.details:
                error["details"] = exc.details
            payload = {"ok": False, "tool": tool_name, "error": error}
        except Exception as exc:  # pragma: no cover - 防御性兜底，避免泄露内部细节
            status = "error"
            error_code = "INTERNAL_ERROR"
            payload = {
                "ok": False,
                "tool": tool_name,
                "error": {"code": error_code, "message": f"internal tool error: {type(exc).__name__}"},
            }
        bytes_out = _json_bytes(payload)
        duration_ms = (time.perf_counter() - started) * 1000.0
        self.audit.record(
            tool_name,
            status=status,
            params_summary=summary,
            duration_ms=duration_ms,
            truncated=truncated,
            result_count=result_count,
            bytes_out=bytes_out,
            error_code=error_code,
        )
        return payload

    def execute_json(self, tool_name: str, arguments: Any = None) -> str:
        return json.dumps(self.execute(tool_name, arguments), ensure_ascii=False)

    def _validate(self, tool_name: str, arguments: Any) -> _StrictRequest:
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ToolError("INVALID_ARGUMENTS", "tool arguments must be a JSON object")
        model = _REQUEST_MODELS[tool_name]
        try:
            return model.model_validate(arguments)
        except ValidationError as exc:
            details = [
                {
                    "loc": ".".join(str(part) for part in error.get("loc", ())),
                    "type": str(error.get("type", "")),
                    "msg": str(error.get("msg", ""))[:200],
                }
                for error in exc.errors(include_url=False, include_input=False, include_context=False)
            ]
            raise ToolError("INVALID_ARGUMENTS", "invalid tool arguments", details={"errors": details}) from exc

    def _invoke_with_timeout(self, tool_name: str, request: _StrictRequest) -> dict[str, Any]:
        handlers: dict[str, Callable[[Any], dict[str, Any]]] = {
            "git_diff": self._tool_git_diff,
            "read_file": self._tool_read_file,
            "query_ast": self._tool_query_ast,
            "run_rule": self._tool_run_rule,
            "search_code": self._tool_search_code,
        }
        box: dict[str, Any] = {}
        timeout = self.timeouts[tool_name]
        if tool_name == "git_diff":
            timeout += 0.25

        def target() -> None:
            try:
                box["value"] = handlers[tool_name](request)
            except ToolError as exc:
                box["error"] = exc
            except Exception as exc:  # pragma: no cover - 由 execute 统一兜底
                box["unexpected"] = exc

        worker = threading.Thread(target=target, name=f"repoguard-tool-{tool_name}", daemon=True)
        worker.start()
        worker.join(timeout)
        if worker.is_alive():
            raise ToolError("TIMEOUT", f"{tool_name} exceeded timeout of {self.timeouts[tool_name]:.2f}s")
        if "error" in box:
            raise box["error"]
        if "unexpected" in box:
            raise box["unexpected"]
        if "value" not in box:
            raise ToolError("INTERNAL_ERROR", f"{tool_name} produced no result")
        return box["value"]

    @staticmethod
    def _result_count(tool_name: str, result: dict[str, Any]) -> int:
        if tool_name == "read_file":
            return len(result.get("lines", []))
        if tool_name == "query_ast":
            return len(result.get("items", []))
        if tool_name == "run_rule":
            return len(result.get("candidates", []))
        if tool_name == "search_code":
            return len(result.get("hits", []))
        if tool_name == "git_diff":
            return len(result.get("changed_files", []))
        return 0

    # ------------------------------------------------------------------ 路径安全

    @staticmethod
    def _canonical_path(raw: str) -> str:
        try:
            return canonical_repo_path(raw)
        except ValueError as exc:
            message = str(exc)
            lowered = message.lower()
            code = "PATH_OUTSIDE_ROOT"
            if not any(word in lowered for word in ("traversal", "absolute", "drive", "scheme")):
                code = "PATH_INVALID"
            raise ToolError(code, f"invalid repository path: {message}") from exc

    @staticmethod
    def _check_path_policy(canonical: str) -> None:
        if is_sensitive_path(canonical):
            raise ToolError("SENSITIVE_PATH", "sensitive credential path is not readable")
        if is_generated_path(canonical):
            raise ToolError("GENERATED_PATH", "generated or build output path is not readable")

    def _resolve_inside_root(self, canonical: str) -> Path:
        current = self.repo_root
        for segment in canonical.split("/"):
            current = current / segment
            if current.is_symlink():
                raise ToolError("PATH_SYMLINK", "symlink paths are not allowed")
        try:
            resolved = current.resolve()
        except OSError as exc:
            raise ToolError("PATH_INVALID", "failed to resolve repository path") from exc
        if resolved == self.repo_root or not resolved.is_relative_to(self.repo_root):
            raise ToolError("PATH_OUTSIDE_ROOT", "path escapes repository root")
        return resolved

    # ------------------------------------------------------------------ read_file

    def _tool_read_file(self, request: ReadFileRequest) -> dict[str, Any]:
        canonical = self._canonical_path(request.path)
        self._check_path_policy(canonical)
        target = self._resolve_inside_root(canonical)
        if not target.exists():
            raise ToolError("FILE_NOT_FOUND", "file does not exist")
        if not target.is_file():
            raise ToolError("NOT_A_FILE", "path is not a regular file")
        try:
            size = target.stat().st_size
        except OSError as exc:
            raise ToolError("FILE_READ_ERROR", "failed to stat file") from exc
        if size > self.limits.max_read_full_bytes:
            raise ToolError("FILE_TOO_LARGE", "file exceeds read_file size limit")
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise ToolError("FILE_READ_ERROR", "failed to read file") from exc
        if b"\x00" in data[:8192]:
            raise ToolError("BINARY_FILE", "binary files are not readable")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ToolError("BINARY_FILE", "file is not valid UTF-8 text") from exc

        lines = _normalized_lines(text)
        if is_application_config_name(target.name) or canonical.lower().endswith((".yml", ".yaml", ".properties")):
            lines = [_redact_line(line) for line in lines]
        total_lines = len(lines)
        max_lines = self.limits.max_read_lines
        max_bytes = self.limits.max_read_bytes
        requested_end = request.end if request.end is not None else request.start + max_lines - 1
        range_end = min(total_lines, requested_end)
        start = request.start
        if start > total_lines:
            candidate = []
            end_line = start - 1
        else:
            candidate = lines[start - 1 : range_end]
            end_line = range_end

        truncation_reasons: list[str] = []
        if request.end is None and total_lines > range_end:
            truncation_reasons.append("max_lines")
        if len(candidate) > max_lines:
            candidate = candidate[:max_lines]
            end_line = start + max_lines - 1
            if "max_lines" not in truncation_reasons:
                truncation_reasons.append("max_lines")

        returned: list[dict[str, Any]] = []
        used_bytes = 0
        for offset, line_text in enumerate(candidate):
            line_no = start + offset
            line_bytes = len(line_text.encode("utf-8"))
            # 预留换行/分隔开销；文件不是非常大时这个上界足够精确。
            cost = line_bytes + (1 if returned else 0)
            if used_bytes + cost > max_bytes:
                remaining = max_bytes - used_bytes - (1 if returned else 0)
                clipped = _clip_utf8(line_text, max(0, remaining))
                if clipped:
                    returned.append({"line": line_no, "text": clipped, "line_truncated": True})
                    used_bytes += len(clipped.encode("utf-8")) + (1 if len(returned) > 1 else 0)
                truncation_reasons.append("max_bytes")
                end_line = line_no - (0 if clipped else 1)
                break
            returned.append({"line": line_no, "text": line_text})
            used_bytes += cost

        if candidate and len(returned) < len(candidate) and "max_bytes" not in truncation_reasons:
            truncation_reasons.append("max_bytes")
        if not returned:
            end_line = start - 1
        elif end_line < returned[-1]["line"]:
            end_line = returned[-1]["line"]

        truncated = bool(truncation_reasons)
        result: dict[str, Any] = {
            "path": canonical,
            "start_line": start,
            "end_line": end_line,
            "total_lines": total_lines,
            "lines": returned,
            "line_count": len(returned),
            "bytes_returned": used_bytes,
            "truncated": truncated,
            "truncation_reasons": truncation_reasons,
            "max_lines": max_lines,
            "max_bytes": max_bytes,
        }
        if truncated:
            result["next_start"] = returned[-1]["line"] + 1 if returned else start
        return result

    # ------------------------------------------------------------------ query_ast

    def _tool_query_ast(self, request: QueryAstRequest) -> dict[str, Any]:
        canonical = self._canonical_path(request.file_path)
        self._check_path_policy(canonical)
        entry = self.index.file(canonical)
        if entry is None:
            raise ToolError("NOT_INDEXED", "file is not present in the repository index")
        items = self._ast_items(canonical, entry)
        items.sort(key=lambda item: (item["line_start"], item["line_end"], item["kind"], item.get("name", "")))
        symbol = request.symbol
        if symbol is not None:
            items = self._filter_ast_items(items, symbol)
        total = len(items)
        limit = self.limits.max_query_ast_items
        limited = items[:limit]
        truncated = total > limit
        message = ""
        if not limited:
            if symbol is not None:
                message = f"symbol {symbol!r} not found in indexed file; no guessing performed"
            else:
                message = "no AST or SQL items were indexed for this file"
        result: dict[str, Any] = {
            "path": canonical,
            "symbol": symbol,
            "items": limited,
            "total": total,
            "returned": len(limited),
            "truncated": truncated,
            "message": message,
        }
        if entry.errors:
            result["parse_errors"] = list(entry.errors[:5])
        return result

    def _ast_items(self, path: str, entry: Any) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        text_limit = self.limits.max_query_ast_text_chars

        def make_item(
            kind: str,
            name: str,
            line_start: int,
            line_end: int,
            **extra: Any,
        ) -> dict[str, Any]:
            item: dict[str, Any] = {
                "kind": kind,
                "name": name,
                "line_start": line_start,
                "line_end": line_end,
                "ref": f"{path}:{line_start}-{line_end}",
            }
            item.update(extra)
            return item

        if entry.kind == FILE_KIND_JAVA and entry.java is not None:
            java = entry.java
            for type_info in java.types:
                type_symbol = type_info.name
                items.append(
                    make_item(
                        "type",
                        type_info.name,
                        type_info.line_start,
                        type_info.line_end,
                        symbol=type_symbol,
                        type_kind=type_info.kind,
                        annotations=[ann.simple_name for ann in type_info.annotations],
                    )
                )
                for ann in type_info.annotations:
                    items.append(
                        make_item(
                            "annotation",
                            ann.simple_name,
                            ann.line_start,
                            ann.line_end,
                            owner_symbol=type_symbol,
                            target=f"type:{type_symbol}",
                        )
                    )
            for field in java.fields:
                owner = field.owner
                field_symbol = f"{owner}.{field.name}" if owner else field.name
                items.append(
                    make_item(
                        "field",
                        field.name,
                        field.line_start,
                        field.line_end,
                        symbol=field_symbol,
                        type_name=field.type_name,
                        owner_symbol=owner,
                        annotations=[ann.simple_name for ann in field.annotations],
                    )
                )
                for ann in field.annotations:
                    items.append(
                        make_item(
                            "annotation",
                            ann.simple_name,
                            ann.line_start,
                            ann.line_end,
                            owner_symbol=owner,
                            target=f"field:{field_symbol}",
                        )
                    )
            for method in java.methods:
                owner = method.owner
                method_symbol = f"{owner}.{method.name}" if owner else method.name
                items.append(
                    make_item(
                        "method",
                        method.name,
                        method.line_start,
                        method.line_end,
                        symbol=method_symbol,
                        owner_symbol=owner,
                        return_type=method.return_type,
                        parameters=[
                            {"name": param.name, "type": param.type_name, "line": param.line}
                            for param in method.parameters
                        ],
                        annotations=[ann.simple_name for ann in method.annotations],
                        throws=list(method.throws),
                        is_constructor=method.is_constructor,
                    )
                )
                for ann in method.annotations:
                    items.append(
                        make_item(
                            "annotation",
                            ann.simple_name,
                            ann.line_start,
                            ann.line_end,
                            owner_symbol=owner,
                            method_symbol=method_symbol,
                            target=f"method:{method_symbol}",
                        )
                    )
            for call in java.calls:
                owner = call.owner_type
                method_symbol = f"{owner}.{call.owner_method}" if owner and call.owner_method else ""
                items.append(
                    make_item(
                        "call",
                        call.name,
                        call.line_start,
                        call.line_end,
                        receiver=call.receiver,
                        owner_symbol=owner,
                        method_symbol=method_symbol,
                    )
                )
            for sql_ann in entry.sql_annotations:
                owner = sql_ann.owner_type
                method_symbol = f"{owner}.{sql_ann.owner_method}" if owner and sql_ann.owner_method else owner
                items.append(
                    make_item(
                        "sql_annotation",
                        sql_ann.annotation,
                        sql_ann.line_start,
                        sql_ann.line_end,
                        symbol=method_symbol,
                        owner_symbol=owner,
                        method_symbol=method_symbol,
                        sql=sql_ann.sql[:text_limit],
                        sql_truncated=len(sql_ann.sql) > text_limit,
                        placeholders=[placeholder.text for placeholder in sql_ann.placeholders],
                    )
                )
        elif entry.kind == FILE_KIND_MYBATIS_XML and entry.mybatis is not None:
            for statement in entry.mybatis.statements:
                items.append(
                    make_item(
                        "xml_statement",
                        statement.id,
                        statement.line_start,
                        statement.line_end,
                        symbol=statement.qualified_id,
                        tag=statement.tag,
                        namespace=statement.namespace,
                        sql=statement.sql[:text_limit],
                        sql_truncated=len(statement.sql) > text_limit,
                        placeholders=[placeholder.text for placeholder in statement.placeholders],
                    )
                )
        elif entry.kind == FILE_KIND_CONFIG:
            for config_entry in entry.config_entries:
                value = config_entry.value
                value_truncated = len(value) > text_limit
                items.append(
                    make_item(
                        "config",
                        config_entry.key,
                        config_entry.line_start,
                        config_entry.line_end,
                        symbol=config_entry.key,
                        value=value[:text_limit],
                        value_truncated=value_truncated,
                        category=config_entry.category,
                    )
                )
        return items

    @staticmethod
    def _filter_ast_items(items: list[dict[str, Any]], symbol: str) -> list[dict[str, Any]]:
        primary_kinds = {"type", "field", "method", "xml_statement", "config"}
        matched_symbols: set[str] = set()
        matched_targets: set[str] = set()
        selected_indices: set[int] = set()
        for index, item in enumerate(items):
            if item["kind"] not in primary_kinds:
                continue
            names = {item.get("name", ""), item.get("symbol", "")}
            if symbol in names:
                selected_indices.add(index)
                if item.get("symbol"):
                    matched_symbols.add(item["symbol"])
                if item["kind"] == "type":
                    matched_targets.add(f"type:{item['symbol']}")
                elif item["kind"] == "field":
                    matched_targets.add(f"field:{item['symbol']}")
                elif item["kind"] == "method":
                    matched_targets.add(f"method:{item['symbol']}")
        # 选中类型时返回其字段与方法；选中方法时返回其注解/调用/SQL（不猜测其他同名符号）。
        matched_type_symbols = {symbol for symbol in matched_symbols}
        for index, item in enumerate(items):
            if index in selected_indices or item["kind"] not in {"field", "method"}:
                continue
            if item.get("owner_symbol") in matched_type_symbols:
                selected_indices.add(index)
                if item.get("symbol"):
                    matched_symbols.add(item["symbol"])
                    matched_targets.add(f"{item['kind']}:{item['symbol']}")
        selected: list[dict[str, Any]] = [
            item for index, item in enumerate(items) if index in selected_indices
        ]
        for index, item in enumerate(items):
            if index in selected_indices:
                continue
            kind = item["kind"]
            if kind not in {"annotation", "call", "sql_annotation"}:
                continue
            if item.get("name") == symbol or item.get("symbol") == symbol:
                selected.append(item)
                continue
            method_symbol = item.get("method_symbol", "")
            owner_symbol = item.get("owner_symbol", "")
            if method_symbol and method_symbol in matched_symbols:
                selected.append(item)
            elif owner_symbol and owner_symbol in matched_type_symbols:
                selected.append(item)
            elif item.get("target", "") in matched_targets:
                selected.append(item)
        return selected

    # ------------------------------------------------------------------ run_rule

    def _tool_run_rule(self, request: RunRuleRequest) -> dict[str, Any]:
        spec: RuleSpec | None = RULE_CATALOG.get(request.rule_id)
        if spec is None:
            raise ToolError("RULE_NOT_ALLOWED", f"rule_id is not in the allowlist: {request.rule_id!r}")
        canonical = self._canonical_path(request.file_path)
        self._check_path_policy(canonical)
        entry = self.index.file(canonical)
        if entry is None:
            raise ToolError("NOT_INDEXED", "file is not present in the repository index")
        if not (canonical.endswith(".java") or canonical.endswith(".xml")):
            raise ToolError("UNSUPPORTED_FILE", "run_rule only supports indexed .java/.xml files")
        if entry.size > self.limits.max_rule_file_bytes:
            raise ToolError("FILE_TOO_LARGE", "file exceeds run_rule single-file size limit")
        try:
            text = self.index.read_text(canonical)
        except (OSError, ValueError) as exc:
            raise ToolError("FILE_READ_ERROR", "failed to read indexed file") from exc
        lines = tuple(text.replace("\r\n", "\n").replace("\r", "\n").splitlines())
        if not lines:
            candidates: list[Any] = []
        else:
            file_ctx = FileContext(
                path=canonical,
                lines=lines,
                added_lines=frozenset(range(1, len(lines) + 1)),
                max_new_line=len(lines),
                ast=entry.java if entry.kind == FILE_KIND_JAVA else None,
            )
            detector = DETECTORS.get(request.rule_id)
            if detector is None:
                raise ToolError("RULE_NOT_ALLOWED", f"rule detector is not registered: {request.rule_id!r}")
            try:
                candidates = detector(RuleContext(files=(file_ctx,)))
            except Exception as exc:
                raise ToolError(
                    "RULE_EXECUTION_FAILED",
                    f"rule {request.rule_id} failed: {type(exc).__name__}",
                ) from exc
        total = len(candidates)
        limit = self.limits.max_rule_candidates
        limited = candidates[:limit]
        return {
            "rule_id": request.rule_id,
            "file_path": canonical,
            "candidate_only": True,
            "note": "run_rule 仅返回规则候选，不构成最终结论；需由 Reviewer 与证据校验确认。",
            "candidates": [
                {
                    "rule_id": candidate.rule_id,
                    "file_path": candidate.file_path,
                    "line_start": candidate.line_start,
                    "line_end": candidate.line_end,
                    "title": candidate.title,
                    "evidence": candidate.evidence,
                    "suggestion": candidate.suggestion,
                    "symbol": candidate.symbol,
                    "confidence": candidate.confidence,
                    "candidate_only": True,
                }
                for candidate in limited
            ],
            "total_candidates": total,
            "returned": len(limited),
            "truncated": total > limit,
        }

    # ------------------------------------------------------------------ search_code

    def _get_bm25(self) -> BM25Retriever:
        if self._bm25 is None:
            with self._bm25_lock:
                if self._bm25 is None:
                    self._bm25 = BM25Retriever.from_index(self.index)
        return self._bm25

    def _tool_search_code(self, request: SearchCodeRequest) -> dict[str, Any]:
        query = request.query.strip()
        if not query:
            raise ToolError("INVALID_ARGUMENTS", "query must not be blank")
        if len(query) > self.limits.max_search_query_chars:
            raise ToolError(
                "INVALID_ARGUMENTS",
                f"query exceeds max length of {self.limits.max_search_query_chars} characters",
            )
        if request.k > self.limits.max_search_k:
            raise ToolError(
                "INVALID_ARGUMENTS",
                f"k exceeds max value of {self.limits.max_search_k}",
            )
        bm25 = self._get_bm25()
        hits, total_matches = bm25.search_with_total(query, k=request.k)
        hit_dicts: list[dict[str, Any]] = []
        for hit in hits:
            hit_dicts.append(self._search_hit_dict(hit))

        max_bytes = self.limits.max_search_bytes
        truncated = False
        omitted_hits = 0
        result: dict[str, Any] = {
            "query": query,
            "k": request.k,
            "hits": hit_dicts,
            "total_matches": total_matches,
            "returned": len(hit_dicts),
            "truncated": False,
            "max_bytes": max_bytes,
        }
        while hit_dicts and _json_bytes(result) > max_bytes:
            hit_dicts.pop()
            omitted_hits += 1
            truncated = True
            result["returned"] = len(hit_dicts)
        result["truncated"] = truncated
        if truncated:
            result["omitted_hits"] = omitted_hits
        if not hit_dicts:
            result["message"] = (
                "no indexed chunks matched the query"
                if omitted_hits == 0
                else "results omitted to satisfy search response size limit"
            )
        return result

    def _search_hit_dict(self, hit: SearchHit) -> dict[str, Any]:
        chunk = hit.chunk
        limit = self.limits.max_search_hit_chars
        text = chunk.text
        text_truncated = len(text) > limit
        if text_truncated:
            text = text[:limit]
        return {
            "rank": hit.rank,
            "score": round(hit.score, 6),
            "kind": chunk.kind,
            "path": chunk.path,
            "line_start": chunk.line_start,
            "line_end": chunk.line_end,
            "ref": chunk.ref,
            "symbol": chunk.symbol,
            "text": text,
            "text_truncated": text_truncated,
        }

    # ------------------------------------------------------------------ git_diff

    def _run_git(self, command: list[str], *, timeout: float) -> subprocess.CompletedProcess[Any]:
        try:
            return self.git_runner(command, timeout)
        except subprocess.TimeoutExpired as exc:
            raise ToolError("TIMEOUT", f"git command timed out after {timeout:.2f}s") from exc
        except FileNotFoundError as exc:
            raise ToolError("GIT_UNAVAILABLE", "git executable was not found") from exc
        except OSError as exc:
            raise ToolError("GIT_ERROR", f"failed to run git: {type(exc).__name__}") from exc

    def _tool_git_diff(self, request: GitDiffRequest) -> dict[str, Any]:
        try:
            base = validate_git_ref(request.base)
            head = validate_git_ref(request.head)
        except ValueError as exc:
            raise ToolError("INVALID_ARGUMENTS", str(exc)) from exc

        git_timeout = max(0.01, self.timeouts["git_diff"] - 0.5)
        common = [
            "git",
            "--no-pager",
            "-C",
            str(self.repo_root),
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--find-renames",
        ]
        name_cmd = [*common, "--name-status", "-z", base, head, "--"]
        diff_cmd = [*common, "--unified=3", base, head, "--"]

        name_proc = self._run_git(name_cmd, timeout=git_timeout)
        if name_proc.returncode != 0:
            stderr = _stderr_text(name_proc, self.limits.max_git_stderr_chars)
            raise ToolError("GIT_ERROR", f"git diff --name-status failed (exit {name_proc.returncode}): {stderr}")
        diff_proc = self._run_git(diff_cmd, timeout=git_timeout)
        if diff_proc.returncode != 0:
            stderr = _stderr_text(diff_proc, self.limits.max_git_stderr_chars)
            raise ToolError("GIT_ERROR", f"git diff failed (exit {diff_proc.returncode}): {stderr}")

        entries, skipped = self._parse_name_status(_stdout_bytes(name_proc))
        allowed: list[dict[str, Any]] = []
        skipped_paths = {item["path"] for item in skipped}
        for status, path, old_path in entries:
            reason = skip_reason_for_path(path)
            if reason is not None:
                skipped.append({"path": path, "reason": reason})
                skipped_paths.add(path)
                continue
            if old_path is not None and skip_reason_for_path(old_path) is not None:
                skipped.append({"path": path, "reason": skip_reason_for_path(old_path) or "sensitive"})
                skipped_paths.add(path)
                continue
            item: dict[str, Any] = {"status": status, "path": path}
            if old_path is not None:
                item["old_path"] = old_path
            allowed.append(item)

        total_changed = len(allowed)
        max_files = self.limits.max_git_diff_files
        truncation_reasons: list[str] = []
        if len(allowed) > max_files:
            allowed = allowed[:max_files]
            truncation_reasons.append("max_files")
        allowed_paths = {item["path"] for item in allowed}

        raw_diff = _stdout_bytes(diff_proc).decode("utf-8", errors="replace")
        max_bytes = self.limits.max_git_diff_bytes
        pieces: list[str] = []
        used_bytes = 0
        for path, section in self._split_diff_sections(raw_diff):
            if path is None:
                continue
            try:
                canonical = canonical_repo_path(path)
            except ValueError:
                continue
            if canonical not in allowed_paths or canonical in skipped_paths:
                continue
            section_bytes = section.encode("utf-8")
            remaining = max_bytes - used_bytes
            if remaining <= 0:
                if "max_bytes" not in truncation_reasons:
                    truncation_reasons.append("max_bytes")
                break
            if len(section_bytes) <= remaining:
                pieces.append(section)
                used_bytes += len(section_bytes)
            else:
                clipped = _clip_utf8(section, remaining)
                if clipped:
                    pieces.append(clipped)
                    used_bytes += len(clipped.encode("utf-8"))
                if "max_bytes" not in truncation_reasons:
                    truncation_reasons.append("max_bytes")
                break
        diff_text = "".join(pieces)
        if "max_bytes" not in truncation_reasons and raw_diff:
            emitted = 0
            for path, _ in self._split_diff_sections(raw_diff):
                if path is None:
                    continue
                try:
                    canonical = canonical_repo_path(path)
                except ValueError:
                    continue
                if canonical in allowed_paths and canonical not in skipped_paths:
                    emitted += 1
            if emitted != len(pieces):
                truncation_reasons.append("max_bytes")

        truncated = bool(truncation_reasons)
        return {
            "base": base,
            "head": head,
            "changed_files": allowed,
            "total_changed_files": total_changed,
            "skipped_files": skipped,
            "diff_text": diff_text,
            "diff_bytes": used_bytes,
            "max_diff_bytes": max_bytes,
            "max_files": max_files,
            "truncated": truncated,
            "truncation_reasons": truncation_reasons,
        }

    @staticmethod
    def _parse_name_status(raw: bytes) -> tuple[list[tuple[str, str, str | None]], list[dict[str, str]]]:
        text = raw.decode("utf-8", errors="replace")
        tokens = text.split("\0")
        if tokens and tokens[-1] == "":
            tokens.pop()
        entries: list[tuple[str, str, str | None]] = []
        skipped: list[dict[str, str]] = []
        index = 0
        while index < len(tokens):
            status_token = tokens[index]
            index += 1
            if not status_token:
                continue
            status = status_token[0]
            if status in {"R", "C"}:
                if index + 1 >= len(tokens):
                    break
                old_raw = tokens[index]
                new_raw = tokens[index + 1]
                index += 2
                try:
                    new_path = canonical_repo_path(new_raw)
                    old_path = canonical_repo_path(old_raw)
                except ValueError:
                    skipped.append({"path": new_raw[:200], "reason": "invalid"})
                    continue
                entries.append((status, new_path, old_path))
            else:
                if index >= len(tokens):
                    break
                raw_path = tokens[index]
                index += 1
                try:
                    path = canonical_repo_path(raw_path)
                except ValueError:
                    skipped.append({"path": raw_path[:200], "reason": "invalid"})
                    continue
                entries.append((status, path, None))
        return entries, skipped

    @staticmethod
    def _split_diff_sections(text: str) -> list[tuple[str | None, str]]:
        matches = list(_DIFF_SECTION_RE.finditer(text))
        if not matches:
            return []
        sections: list[tuple[str | None, str]] = []
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            section = text[match.start() : end]
            sections.append((_diff_section_path(section), section))
        return sections
