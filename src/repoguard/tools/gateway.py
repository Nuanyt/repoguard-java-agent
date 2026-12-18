"""Reviewer 工具网关（T2-4）：默认白名单、调用预算与审计。

Reviewer 只能通过 Gateway 调用只读工具，不直接访问文件系统；默认不允许
``git_diff``，需要 diff 上下文时由上游 Planner/Graph 提供。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

from .audit import summarize_params
from .repo_tools import ALLOWED_TOOLS, RepoGuardTools

DEFAULT_REVIEWER_TOOLS: tuple[str, ...] = (
    "read_file",
    "query_ast",
    "search_code",
    "run_rule",
)


class ToolGateway(Protocol):
    def call(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class GatewayCall:
    tool: str
    ok: bool
    error_code: str | None
    bytes_out: int
    duration_ms: float


class InProcessToolGateway:
    """进程内工具网关，复用 ``RepoGuardTools`` 的校验/审计/上限。"""

    def __init__(
        self,
        tools: RepoGuardTools,
        *,
        allowed_tools: tuple[str, ...] | list[str] = DEFAULT_REVIEWER_TOOLS,
        max_calls: int = 50,
        max_response_bytes: int = 256 * 1024,
    ) -> None:
        allowed = tuple(allowed_tools)
        unknown = [name for name in allowed if name not in ALLOWED_TOOLS]
        if unknown:
            raise ValueError(f"unknown tool names in allowed_tools: {unknown}")
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
            raise ValueError("max_calls must be a positive integer")
        if (
            isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or max_response_bytes < 1
        ):
            raise ValueError("max_response_bytes must be a positive integer")
        self.tools = tools
        self.allowed_tools = allowed
        self.max_calls = max_calls
        self.max_response_bytes = max_response_bytes
        self._call_count = 0
        self._call_log: list[GatewayCall] = []

    @property
    def call_count(self) -> int:
        return self._call_count

    @property
    def call_log(self) -> tuple[GatewayCall, ...]:
        return tuple(self._call_log)

    def _error(
        self,
        tool_name: str,
        arguments: Any,
        code: str,
        message: str,
        started: float,
    ) -> dict[str, Any]:
        payload = {"ok": False, "tool": tool_name, "error": {"code": code, "message": message}}
        bytes_out = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        duration_ms = (time.perf_counter() - started) * 1000.0
        self._call_log.append(GatewayCall(tool_name, False, code, bytes_out, duration_ms))
        self.tools.audit.record(
            tool_name,
            status="error",
            params_summary=summarize_params(tool_name, arguments),
            duration_ms=duration_ms,
            result_count=0,
            bytes_out=bytes_out,
            error_code=code,
        )
        return payload

    def call(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        started = time.perf_counter()
        if tool_name not in self.allowed_tools:
            return self._error(
                tool_name,
                arguments,
                "TOOL_NOT_ALLOWED",
                f"tool {tool_name!r} is not in the Reviewer allowlist",
                started,
            )
        if self._call_count >= self.max_calls:
            return self._error(
                tool_name,
                arguments,
                "CALL_BUDGET_EXCEEDED",
                f"tool call budget of {self.max_calls} exceeded",
                started,
            )
        self._call_count += 1
        payload = self.tools.execute(tool_name, arguments)
        bytes_out = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        duration_ms = (time.perf_counter() - started) * 1000.0
        if bytes_out > self.max_response_bytes:
            return self._error(
                tool_name,
                arguments,
                "RESPONSE_TOO_LARGE",
                f"tool response exceeded gateway limit of {self.max_response_bytes} bytes",
                started,
            )
        self._call_log.append(
            GatewayCall(
                tool=tool_name,
                ok=bool(payload.get("ok")),
                error_code=(payload.get("error") or {}).get("code"),
                bytes_out=bytes_out,
                duration_ms=duration_ms,
            )
        )
        return payload

    call_tool = call
