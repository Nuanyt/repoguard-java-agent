"""本地工作台路径选择：只读列出本机文件夹，供“代码扫描”选择本地 git 仓库。

安全边界：
- 路由位于 ``/ui/api/*``，复用回环 Host、会话 Cookie、Origin 与 ``X-RepoGuard-UI`` 校验；
- 只列出目录名、路径与是否包含 ``.git``，不读取文件内容，不执行任何命令；
- 跳过隐藏目录，最多返回 500 个子目录，响应不缓存。
"""

from __future__ import annotations

import os
import string
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse

from ..api.app import ApiError

_MAX_PATH_CHARS = 4096
_MAX_ENTRIES = 500


def _default_roots() -> list[dict[str, str]]:
    if os.name == "nt":
        drives: list[str] = []
        if hasattr(os, "listdrives"):
            try:
                drives = list(os.listdrives())
            except OSError:
                drives = []
        if not drives:
            drives = [
                f"{letter}:\\"
                for letter in string.ascii_uppercase
                if Path(f"{letter}:\\").exists()
            ]
        return [{"name": drive, "path": drive} for drive in drives]
    return [{"name": "/", "path": "/"}]


def _is_git_directory(path: Path) -> bool:
    try:
        return (path / ".git").exists()
    except OSError:
        return False


def _safe_home(home: Path | None) -> Path:
    candidate = home if home is not None else Path.home()
    try:
        return candidate.resolve()
    except OSError:
        return candidate


def _resolve_directory(raw_path: str | None) -> Path:
    if raw_path is None or not raw_path.strip():
        return _safe_home(None)
    cleaned = raw_path.strip()
    if len(cleaned) > _MAX_PATH_CHARS:
        raise ApiError(422, "INVALID_PATH", "路径过长，请控制在 4096 个字符以内")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ApiError(422, "INVALID_PATH", "路径格式不正确")
    try:
        candidate = Path(cleaned).expanduser()
    except (OSError, RuntimeError) as exc:
        raise ApiError(422, "INVALID_PATH", "路径格式不正确") from exc
    if not candidate.is_absolute():
        raise ApiError(422, "INVALID_PATH", "请输入完整的绝对路径，例如 D:\\projects\\my-service 或 /home/me/my-service")
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ApiError(422, "PATH_NOT_FOUND", "路径不存在或无法访问，请检查后重试") from exc
    except OSError as exc:
        raise ApiError(422, "PATH_UNREADABLE", "无法读取该路径，请检查访问权限") from exc
    if not resolved.is_dir():
        raise ApiError(422, "PATH_NOT_DIRECTORY", "该路径不是文件夹，请选择仓库所在文件夹")
    return resolved


def list_local_directories(
    raw_path: str | None = None,
    *,
    home: Path | None = None,
    roots: list[dict[str, str]] | None = None,
    include_files: bool = False,
) -> dict[str, Any]:
    """返回指定文件夹的只读目录列表；未提供路径时从用户主目录开始。

    默认只列出子目录；``include_files=True`` 时额外列出同层文件（含 ``is_dir=False``），
    供“本地文件或文件夹”等需要选择文件的场景使用。
    """
    target = _resolve_directory(raw_path) if raw_path and raw_path.strip() else _safe_home(home)
    if not target.exists():
        raise ApiError(422, "PATH_NOT_FOUND", "路径不存在或无法访问，请检查后重试")
    if not target.is_dir():
        raise ApiError(422, "PATH_NOT_DIRECTORY", "该路径不是文件夹，请选择仓库所在文件夹")

    try:
        with os.scandir(target) as scanner:
            candidates: list[tuple[str, bool]] = []
            for entry in scanner:
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir()
                    if not is_dir and not include_files:
                        continue
                    if not is_dir and not entry.is_file():
                        continue
                except OSError:
                    continue
                candidates.append((name, is_dir))
    except PermissionError as exc:
        raise ApiError(422, "PATH_UNREADABLE", "无法读取该文件夹，请检查访问权限") from exc
    except OSError as exc:
        raise ApiError(422, "PATH_UNREADABLE", "无法读取该文件夹，请检查访问权限") from exc

    candidates.sort(key=lambda item: (not item[1], item[0].casefold()))
    truncated = len(candidates) > _MAX_ENTRIES
    entries: list[dict[str, Any]] = []
    for name, is_dir in candidates[:_MAX_ENTRIES]:
        entry: dict[str, Any] = {
            "name": name,
            "path": str(target / name),
            "is_git": _is_git_directory(target / name) if is_dir else False,
        }
        if include_files:
            entry["is_dir"] = is_dir
        entries.append(entry)
    parent = target.parent
    return {
        "path": str(target),
        "parent": None if parent == target else str(parent),
        "is_git": _is_git_directory(target),
        "home": str(_safe_home(home)),
        "roots": list(roots) if roots is not None else _default_roots(),
        "entries": entries,
        "truncated": truncated,
    }


def register_path_picker_routes(api: FastAPI) -> None:
    @api.get("/ui/api/fs/dirs", response_model=None)
    def ui_list_directories(
        path: str | None = Query(default=None),
        include_files: bool = Query(default=False),
    ) -> JSONResponse:
        payload = list_local_directories(path, include_files=include_files)
        return JSONResponse(
            status_code=200,
            content=payload,
            headers={"Cache-Control": "no-store"},
        )


__all__ = ["list_local_directories", "register_path_picker_routes"]
