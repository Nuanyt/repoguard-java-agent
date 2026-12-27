"""MCP 工具服务（T2-4）：基于官方 MCP Python SDK 暴露 5 个只读工具。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from .audit import AuditLog
from .repo_tools import RepoGuardTools, ToolInitError

SERVER_NAME = "repoguard"
SERVER_INSTRUCTIONS = (
    "RepoGuard read-only repository tools. All paths are confined to the configured repository root; "
    "traversal, absolute paths, symlinks, sensitive files and generated outputs are rejected. "
    "run_rule returns candidates only, never final findings."
)

# 单一事实来源：MCP 页面配置生成、自检预期工具列表与服务器注册均读取此定义。
MCP_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "git_diff",
        "description": (
            "Show changed files and unified diff between base and head commit-ish inside the repository root. "
            "Fixed shell-free git arguments, 10s timeout, truncates and marks when over 300 files or 200KB. "
            "Sensitive/credential files are excluded from the diff."
        ),
        "read_only": True,
    },
    {
        "name": "read_file",
        "description": (
            "Read numbered text lines from a file inside the repository root. Returns lines, total_lines and "
            "truncated flag; rejects traversal, absolute paths, symlinks, binaries, sensitive and generated files. "
            "Capped at 200 lines and 16KB per response."
        ),
        "read_only": True,
    },
    {
        "name": "query_ast",
        "description": (
            "Query indexed AST/SQL/config facts for one indexed file, optionally filtered by exact symbol. "
            "Returns classes, methods, fields, annotations, calls, SQL statements and sanitized config entries "
            "with line coordinates; max 50 items; empty result plus explanation when symbol is not found."
        ),
        "read_only": True,
    },
    {
        "name": "run_rule",
        "description": (
            "Run one allowlisted deterministic RepoGuard rule on a single indexed .java/.xml file. "
            "Returns rule candidates only (not final findings/severity); read-only and never executes repository code."
        ),
        "read_only": True,
    },
    {
        "name": "search_code",
        "description": (
            "Search indexed repository chunks with BM25. k must be between 1 and 8; returns top-k chunks with "
            "path:start-end references, scores and truncation flag; response size is capped."
        ),
        "read_only": True,
    },
)

_MCP_TOOL_BY_NAME = {item["name"]: item for item in MCP_TOOL_DEFINITIONS}
MCP_TOOL_NAMES: tuple[str, ...] = tuple(item["name"] for item in MCP_TOOL_DEFINITIONS)


def get_mcp_tool_definitions() -> list[dict[str, Any]]:
    """返回工具定义的副本（供本地 MCP 配置页面展示与校验）。"""
    return [dict(item) for item in MCP_TOOL_DEFINITIONS]


def _tool_description(name: str) -> str:
    return str(_MCP_TOOL_BY_NAME[name]["description"])


def create_mcp_server(tools: RepoGuardTools, *, name: str = SERVER_NAME) -> MCPServer:
    """创建并注册 5 个 MCP 工具的 Server 实例。"""
    server = MCPServer(name=name, instructions=SERVER_INSTRUCTIONS)

    @server.tool(name="git_diff", description=_tool_description("git_diff"))
    def git_diff(base: str, head: str) -> str:
        return tools.execute_json("git_diff", {"base": base, "head": head})

    @server.tool(name="read_file", description=_tool_description("read_file"))
    def read_file(path: str, start: int = 1, end: int | None = None) -> str:
        arguments: dict[str, Any] = {"path": path, "start": start}
        if end is not None:
            arguments["end"] = end
        return tools.execute_json("read_file", arguments)

    @server.tool(name="query_ast", description=_tool_description("query_ast"))
    def query_ast(file_path: str, symbol: str | None = None) -> str:
        arguments: dict[str, Any] = {"file_path": file_path}
        if symbol is not None:
            arguments["symbol"] = symbol
        return tools.execute_json("query_ast", arguments)

    @server.tool(name="run_rule", description=_tool_description("run_rule"))
    def run_rule(rule_id: str, file_path: str) -> str:
        return tools.execute_json("run_rule", {"rule_id": rule_id, "file_path": file_path})

    @server.tool(name="search_code", description=_tool_description("search_code"))
    def search_code(query: str, k: int = 5) -> str:
        return tools.execute_json("search_code", {"query": query, "k": k})

    return server


def run_mcp_server_stdio(
    repo_root: str | Path,
    *,
    cache_dir: str | Path | None = None,
    audit_log: str | Path | None = None,
) -> None:
    audit = AuditLog(path=audit_log)
    tools = RepoGuardTools(repo_root, cache_dir=cache_dir, audit_log=audit)
    server = create_mcp_server(tools)
    server.run(transport="stdio")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run RepoGuard MCP tool server over stdio.")
    parser.add_argument("--repo-root", default=".", help="Repository root directory to index and jail to.")
    parser.add_argument("--cache-dir", default=None, help="Index cache directory (default <repo>/.repoguard/index).")
    parser.add_argument("--audit-log", default=None, help="Optional JSONL audit log path.")
    args = parser.parse_args(argv)
    try:
        run_mcp_server_stdio(args.repo_root, cache_dir=args.cache_dir, audit_log=args.audit_log)
    except ToolInitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
