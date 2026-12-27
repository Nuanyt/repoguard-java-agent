"""P2 MCP 配置助手与只读自检页面后端。

安全边界：
- 工具列表来自 ``tools.mcp_server.MCP_TOOL_DEFINITIONS`` 单一事实来源；
- 仅生成 stdio 客户端 JSON 配置片段，不暴露公网监听配置；
- 自检通过受控 stdio 子进程完成 initialize / list_tools / 一次只读 search_code 调用，
  超时自动终止子进程；只返回摘要与工具名称，不返回仓库代码、文件路径或 stderr 内容。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse

from ..api.app import ApiError
from ..tools.mcp_server import (
    MCP_TOOL_DEFINITIONS,
    MCP_TOOL_NAMES,
    SERVER_NAME,
    get_mcp_tool_definitions,
)

_SELF_CHECK_TIMEOUT_S = 20.0
_SAFE_PROBE_TOOL = "search_code"
_SAFE_PROBE_ARGUMENTS = {"query": "repoguard", "k": 1}


class MCPPageError(RuntimeError):
    def __init__(self, code: str, message: str, *, status_code: int = 422, details: Any | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_repo_root(repo_root: str | Path | None, default_root: Path) -> Path:
    if repo_root is None or (isinstance(repo_root, str) and not repo_root.strip()):
        candidate = default_root
    elif isinstance(repo_root, (str, Path)):
        text = str(repo_root).strip()
        if not text:
            candidate = default_root
        else:
            if len(text) > 4096 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
                raise MCPPageError("INVALID_REPO_ROOT", "仓库根目录路径非法")
            candidate = Path(text).expanduser()
            if not candidate.is_absolute():
                candidate = default_root / candidate
    else:
        raise MCPPageError("INVALID_REPO_ROOT", "仓库根目录必须为字符串路径")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise MCPPageError("REPO_ROOT_NOT_FOUND", "仓库根目录不存在或不可访问") from exc
    if not resolved.is_dir():
        raise MCPPageError("REPO_ROOT_NOT_FOUND", "仓库根目录不存在或不是目录")
    if not os.access(resolved, os.R_OK):
        raise MCPPageError("REPO_ROOT_NOT_READABLE", "仓库根目录不可读")
    return resolved


def build_mcp_server_command(repo_root: str | Path) -> list[str]:
    """使用当前 Python 解释器构造固定的 stdio MCP 启动命令。"""
    return [sys.executable, "-m", "repoguard", "mcp", "--repo-root", str(Path(repo_root))]


def build_mcp_client_config(repo_root: str | Path) -> dict[str, Any]:
    """生成常见 MCP 客户端可用的 ``mcpServers`` JSON 片段。"""
    command = build_mcp_server_command(repo_root)
    return {
        "mcpServers": {
            SERVER_NAME: {
                "command": command[0],
                "args": command[1:],
                "transport": "stdio",
            }
        }
    }


class MCPConfigAssistant:
    """MCP 配置与只读自检助手。"""

    def __init__(
        self,
        project_root: str | Path | None = None,
        *,
        self_check_runner: Callable[[Path, float], dict[str, Any]] | None = None,
    ) -> None:
        self.project_root = Path(project_root) if project_root is not None else Path.cwd()
        self._self_check_runner = self_check_runner

    def tools(self) -> list[dict[str, Any]]:
        return get_mcp_tool_definitions()

    def config_payload(self, repo_root: str | Path | None = None) -> dict[str, Any]:
        resolved = _resolve_repo_root(repo_root, self.project_root)
        command = build_mcp_server_command(resolved)
        config = build_mcp_client_config(resolved)
        snippet = json.dumps(config, ensure_ascii=False, indent=2)
        return {
            "schema_version": 1,
            "server_name": SERVER_NAME,
            "transport": "stdio",
            "repo_root": str(resolved),
            "python_executable": sys.executable,
            "command": command,
            "config": config,
            "config_json": snippet,
            "snippet": snippet,
            "tools": self.tools(),
            "tool_count": len(MCP_TOOL_DEFINITIONS),
            "tool_names": list(MCP_TOOL_NAMES),
            "instructions": [
                "将上述 JSON 片段合并到支持 MCP 的本地客户端配置（mcpServers 字段）。",
                "该配置仅通过标准输入输出（stdio）启动本地只读工具服务，不监听网络端口，不暴露公网。",
                "所有文件路径均限制在所选的仓库根目录内；不会执行仓库代码或构建命令。",
                "修改仓库根目录或 Python 环境后请重新复制配置并重启客户端。",
            ],
            "security_notes": [
                "仅使用本地 stdio 传输，无需配置监听地址或公网访问。",
                "工具均为只读：git_diff、read_file、query_ast、run_rule、search_code。",
                "run_rule 仅返回规则候选，不代表最终审查结论。",
            ],
            "copyable": True,
        }

    def self_check(self, repo_root: str | Path | None = None, *, timeout_s: float | None = None) -> dict[str, Any]:
        resolved = _resolve_repo_root(repo_root, self.project_root)
        timeout = _SELF_CHECK_TIMEOUT_S if timeout_s is None else max(1.0, min(60.0, float(timeout_s)))
        started = time.monotonic()
        try:
            if self._self_check_runner is not None:
                raw = self._self_check_runner(resolved, timeout)
            else:
                raw = run_stdio_self_check(resolved, timeout_s=timeout)
        except MCPPageError as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return _self_check_error(exc.code, exc.message, elapsed_ms, status_code=exc.status_code)
        except Exception:  # noqa: BLE001
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return _self_check_error("MCP_SELF_CHECK_FAILED", "MCP 只读自检失败，请检查本地服务与仓库索引配置", elapsed_ms)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        tools = raw.get("tools") if isinstance(raw, Mapping) else None
        tool_names = [str(name) for name in tools] if isinstance(tools, (list, tuple)) else []
        expected = list(MCP_TOOL_NAMES)
        tools_match = set(tool_names) == set(expected) and len(tool_names) == len(expected)
        call_ok = bool(raw.get("call_ok")) if isinstance(raw, Mapping) else False
        if not call_ok:
            return _self_check_error("MCP_SELF_CHECK_TOOL_FAILED", "MCP 只读工具调用未成功", elapsed_ms)
        if not tools_match:
            return {
                **_self_check_error("MCP_TOOL_MISMATCH", "MCP 服务返回的工具列表与当前 RepoGuard 定义不一致", elapsed_ms),
                "details": {"expected_count": len(expected), "actual_count": len(tool_names)},
            }
        server_info = raw.get("server_name") if isinstance(raw, Mapping) else None
        protocol_version = raw.get("protocol_version") if isinstance(raw, Mapping) else None
        result_chars = raw.get("result_chars") if isinstance(raw, Mapping) else None
        return {
            "success": True,
            "ok": True,
            "status": "ok",
            "category": None,
            "repo_root": str(resolved),
            "server_name": str(server_info or SERVER_NAME),
            "protocol_version": str(protocol_version or ""),
            "transport": "stdio",
            "tools": tool_names,
            "tool_count": len(tool_names),
            "expected_tool_count": len(expected),
            "tools_match": True,
            "checked_tool": _SAFE_PROBE_TOOL,
            "call_ok": True,
            "result_chars": int(result_chars) if isinstance(result_chars, int) else 0,
            "latency_ms": elapsed_ms,
            "message": "MCP 只读自检通过（initialize / list_tools / search_code），未返回仓库代码内容",
            "error": None,
        }

    def snapshot(self, repo_root: str | Path | None = None) -> dict[str, Any]:
        payload = self.config_payload(repo_root)
        payload["self_check"] = self.self_check(repo_root)
        return payload


def _self_check_error(code: str, message: str, elapsed_ms: int | None, *, status_code: int = 502) -> dict[str, Any]:
    return {
        "success": False,
        "ok": False,
        "status": "error",
        "category": "self_check_error",
        "checked_tool": _SAFE_PROBE_TOOL,
        "call_ok": False,
        "latency_ms": elapsed_ms,
        "message": message,
        "error": {"code": code, "message": message, "status_code": status_code},
    }


async def _async_stdio_self_check(repo_root: Path, timeout_s: float) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    env = {
        key: value
        for key, value in os.environ.items()
        if key in {
            "PATH",
            "PATHEXT",
            "SYSTEMROOT",
            "WINDIR",
            "HOME",
            "USERPROFILE",
            "TEMP",
            "TMP",
            "APPDATA",
            "LOCALAPPDATA",
            "COMSPEC",
            "PYTHONPATH",
            "VIRTUAL_ENV",
            "PYTHONHOME",
        }
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "repoguard", "mcp", "--repo-root", str(repo_root)],
        env=env,
        cwd=str(repo_root),
        encoding="utf-8",
        encoding_error_handler="replace",
    )

    async def _run() -> dict[str, Any]:
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_result = await session.initialize()
                tools_result = await session.list_tools()
                tool_names = [getattr(tool, "name", "") for tool in getattr(tools_result, "tools", [])]
                call_result = await session.call_tool(_SAFE_PROBE_TOOL, dict(_SAFE_PROBE_ARGUMENTS))
                is_error = bool(getattr(call_result, "isError", False) or getattr(call_result, "is_error", False))
                content = getattr(call_result, "content", None)
                result_chars = 0
                if isinstance(content, (list, tuple)):
                    for item in content:
                        text = getattr(item, "text", None)
                        if isinstance(text, str):
                            result_chars += len(text)
                server_info = getattr(init_result, "serverInfo", None) or getattr(init_result, "server_info", None)
                server_name = getattr(server_info, "name", None) if server_info is not None else None
                protocol_version = getattr(init_result, "protocolVersion", None) or getattr(init_result, "protocol_version", None)
                return {
                    "server_name": server_name,
                    "protocol_version": protocol_version,
                    "tools": tool_names,
                    "call_ok": not is_error,
                    "result_chars": result_chars,
                }

    try:
        return await asyncio.wait_for(_run(), timeout=timeout_s)
    except asyncio.TimeoutError as exc:
        raise MCPPageError("MCP_SELF_CHECK_TIMEOUT", "MCP 只读自检超时，已终止子进程") from exc
    except MCPPageError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MCPPageError("MCP_SELF_CHECK_FAILED", "MCP 只读自检失败，请检查本地服务与仓库索引配置") from exc


def run_stdio_self_check(repo_root: str | Path, *, timeout_s: float = _SELF_CHECK_TIMEOUT_S) -> dict[str, Any]:
    """同步封装：启动受控 stdio MCP 子进程并完成只读自检，仅返回摘要。"""
    resolved = Path(repo_root)
    timeout = max(1.0, min(60.0, float(timeout_s)))

    def _runner() -> dict[str, Any]:
        return asyncio.run(_async_stdio_self_check(resolved, timeout))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _runner()
    # 在已有事件循环线程中调用时放到独立线程，避免 asyncio.run 嵌套失败。
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_runner).result(timeout=timeout + 5.0)


def _assistant(request: Request) -> MCPConfigAssistant:
    assistant = getattr(request.app.state, "mcp_assistant", None)
    if isinstance(assistant, MCPConfigAssistant):
        return assistant
    project_root = getattr(request.app.state, "project_root", None)
    assistant = MCPConfigAssistant(project_root)
    request.app.state.mcp_assistant = assistant
    return assistant


def register_mcp_routes(api: FastAPI) -> None:
    def _config_response(request: Request, repo_root: Any) -> JSONResponse:
        assistant = _assistant(request)
        try:
            content = assistant.config_payload(repo_root)
        except MCPPageError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message, details=exc.details) from exc
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/mcp", response_model=None)
    def ui_mcp_page(
        request: Request,
        repo_root: str | None = None,
    ) -> JSONResponse:
        return _config_response(request, repo_root)

    @api.get("/ui/api/mcp/config", response_model=None)
    def ui_mcp_config(
        request: Request,
        repo_root: str | None = None,
    ) -> JSONResponse:
        return _config_response(request, repo_root)

    @api.get("/ui/api/mcp/tools", response_model=None)
    def ui_mcp_tools(request: Request) -> JSONResponse:
        assistant = _assistant(request)
        return JSONResponse(
            status_code=200,
            content={
                "server_name": SERVER_NAME,
                "tools": assistant.tools(),
                "tool_count": len(MCP_TOOL_DEFINITIONS),
                "transport": "stdio",
            },
            headers={"Cache-Control": "no-store"},
        )

    @api.post("/ui/api/mcp/config", response_model=None)
    def ui_mcp_config_post(request: Request, payload: Any = Body(default=None)) -> JSONResponse:
        if payload is None:
            repo_root = None
        elif isinstance(payload, Mapping):
            unknown = sorted(set(payload.keys()) - {"repo_root", "repo", "path"})
            if unknown:
                raise ApiError(422, "UNKNOWN_MCP_PARAM", f"不支持的 MCP 参数: {', '.join(str(item) for item in unknown)}")
            repo_root = payload.get("repo_root", payload.get("repo", payload.get("path")))
        else:
            raise ApiError(422, "INVALID_MCP_REQUEST", "MCP 配置请求体必须为 JSON 对象")
        return _config_response(request, repo_root)

    @api.post("/ui/api/mcp/self-check", response_model=None)
    def ui_mcp_self_check(request: Request, payload: Any = Body(default=None)) -> JSONResponse:
        if payload is None:
            repo_root = None
        elif isinstance(payload, Mapping):
            unknown = sorted(set(payload.keys()) - {"repo_root", "repo", "path", "timeout_s"})
            if unknown:
                raise ApiError(422, "UNKNOWN_MCP_PARAM", f"不支持的 MCP 参数: {', '.join(str(item) for item in unknown)}")
            repo_root = payload.get("repo_root", payload.get("repo", payload.get("path")))
            timeout_raw = payload.get("timeout_s")
            timeout_override: float | None = None
            if timeout_raw is not None:
                try:
                    timeout_override = float(timeout_raw)
                except (TypeError, ValueError) as exc:
                    raise ApiError(422, "INVALID_SELF_CHECK_TIMEOUT", "自检超时时间必须为数字") from exc
            else:
                timeout_override = None
        else:
            raise ApiError(422, "INVALID_MCP_REQUEST", "MCP 自检请求体必须为 JSON 对象")
        assistant = _assistant(request)
        try:
            if timeout_override is not None:
                result = assistant.self_check(repo_root, timeout_s=timeout_override)
            else:
                result = assistant.self_check(repo_root)
        except MCPPageError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message, details=exc.details) from exc
        status_code = 200 if result.get("success") else 502
        return JSONResponse(status_code=status_code, content=result, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/mcp/check", response_model=None)
    def ui_mcp_self_check_alias(request: Request, payload: Any = Body(default=None)) -> JSONResponse:
        return ui_mcp_self_check(request, payload)


__all__ = [
    "MCPConfigAssistant",
    "MCPPageError",
    "build_mcp_client_config",
    "build_mcp_server_command",
    "register_mcp_routes",
    "run_stdio_self_check",
]
