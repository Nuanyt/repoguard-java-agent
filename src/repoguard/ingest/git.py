"""本地 git diff 生成封装（T1-1）。

固定参数列表、``shell=False``、超时与输出大小上限，ref 先做格式校验。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .diff_parser import (
    DiffTooLargeError,
    ParsedDiff,
    parse_unified_diff,
)
from .guards import DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_FILES, validate_git_ref


class GitDiffError(RuntimeError):
    """git diff 调用失败（非零退出、超时或仓库不可用）。"""


def git_diff_text(
    repo_dir: str | Path,
    base: str,
    head: str,
    *,
    context_lines: int = 3,
    max_bytes: int = DEFAULT_MAX_DIFF_BYTES,
    timeout: float = 10.0,
) -> str:
    """在本地仓库执行只读 ``git diff base head`` 并返回 unified diff 文本。"""
    repo = Path(repo_dir)
    if not repo.is_dir():
        raise GitDiffError(f"repository directory does not exist: {repo}")
    if isinstance(context_lines, bool) or not isinstance(context_lines, int) or not 0 <= context_lines <= 100:
        raise ValueError("context_lines must be an integer between 0 and 100")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < float("inf"):
        raise ValueError("timeout must be positive and finite")

    try:
        safe_base = validate_git_ref(base)
        safe_head = validate_git_ref(head)
    except ValueError as exc:
        raise GitDiffError(str(exc)) from exc

    command = [
        "git",
        "--no-pager",
        "-C",
        str(repo),
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--find-renames",
        f"--unified={context_lines}",
        safe_base,
        safe_head,
        "--",
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except FileNotFoundError as exc:
        raise GitDiffError("git executable was not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitDiffError(f"git diff timed out after {timeout} seconds") from exc
    except OSError as exc:
        raise GitDiffError(f"failed to run git diff: {exc}") from exc

    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise GitDiffError(f"git diff failed (exit {completed.returncode}): {stderr}")
    if len(completed.stdout) > max_bytes:
        raise DiffTooLargeError(len(completed.stdout), max_bytes)
    return completed.stdout.decode("utf-8", errors="replace")


def parse_git_diff(
    repo_dir: str | Path,
    base: str,
    head: str,
    *,
    context_lines: int = 3,
    max_bytes: int = DEFAULT_MAX_DIFF_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    timeout: float = 10.0,
    skip_generated: bool = True,
    skip_sensitive: bool = True,
) -> ParsedDiff:
    """生成本地 git diff 并解析为 ``ParsedDiff``。"""
    text = git_diff_text(
        repo_dir,
        base,
        head,
        context_lines=context_lines,
        max_bytes=max_bytes,
        timeout=timeout,
    )
    return parse_unified_diff(
        text,
        max_bytes=max_bytes,
        max_files=max_files,
        skip_generated=skip_generated,
        skip_sensitive=skip_sensitive,
    )
