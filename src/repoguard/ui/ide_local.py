"""IDE 免插件集成：一键生成 VS Code 任务 / IntelliJ 外部工具，并通过本地工作台扫描。

设计目标：
- 不依赖自定义 VS Code 扩展或 IntelliJ 插件安装（原扩展/插件保留为可选方式）；
- ``setup`` 只写入目标项目的 ``.vscode/tasks.json``、``.vscode/settings.json``、
  ``.idea/tools/External Tools.xml`` 与 ``.repoguard/ide-setup.json``，保留已有条目；
- IDE 任务/外部工具调用 ``ide/repoguard_task.py``，读取当前磁盘文件并调用本地工作台
  现有 ``/ui/api/scans``（来源标记为 ``ide_vscode`` / ``ide_intellij``），随后用浏览器
  打开 ``/?view=workbench&scan=<id>`` 直接展示结果；
- 只访问本机回环工作台，不发送源码到外部；工作台不可用、路径越界或返回错误时给出
  可直接阅读的中文提示，不输出密钥/堆栈；
- 跳转优先使用原 IDE Bridge；未连接插件且项目已一键配置时，尝试调用本机 VS Code /
  IntelliJ 命令行定位到 finding 行号，失败仍回退到可复制的 ``路径:行号``。
"""

from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TASK_SCRIPT = _REPO_ROOT / "ide" / "repoguard_task.py"
_SETUP_REL_PATH = Path(".repoguard") / "ide-setup.json"
_VSCODE_TASKS_REL = Path(".vscode") / "tasks.json"
_VSCODE_SETTINGS_REL = Path(".vscode") / "settings.json"
_INTELLIJ_TOOLS_REL = Path(".idea") / "tools" / "External Tools.xml"
_CURRENT_TASK_LABEL = "RepoGuard: 扫描当前文件"
_SELECTION_TASK_LABEL = "RepoGuard: 扫描选区"
_MANAGED_TASK_LABELS = frozenset({_CURRENT_TASK_LABEL, _SELECTION_TASK_LABEL})
_MANAGED_TOOL_NAMES = frozenset({_CURRENT_TASK_LABEL, _SELECTION_TASK_LABEL})
_MAX_DOCUMENT_CHARS = 2 * 1024 * 1024
_MAX_PATH_CHARS = 4096
_DEFAULT_PORTS = (8000, 8001, 8002)
_LOOPBACK_HOSTS = frozenset({"localhost", "::1", "0:0:0:0:0:0:0:1"})
_SCRIPT_PLACEHOLDER_RE = re.compile(r"^\$\{[A-Za-z][A-Za-z0-9]*\}$")
_SCAN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_IDE_LABELS = {"vscode": "VS Code", "intellij": "IntelliJ IDEA"}


class IDELocalError(RuntimeError):
    """可展示给用户的 IDE 免插件配置/扫描错误。"""


# --------------------------------------------------------------------------- 通用工具
def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_project_root(project: str | Path | None) -> Path:
    raw = Path(project) if project is not None else Path.cwd()
    try:
        root = raw.expanduser().resolve(strict=True)
    except OSError as exc:
        raise IDELocalError("项目目录不存在或无法访问，请检查 --project 路径") from exc
    if not root.is_dir():
        raise IDELocalError("--project 必须指向项目根目录")
    return root


def _resolve_repo_root(repo_root: str | Path | None = None) -> Path:
    raw = Path(repo_root) if repo_root is not None else _REPO_ROOT
    try:
        return raw.expanduser().resolve()
    except OSError:
        return raw


def _resolve_task_script(task_script: str | Path | None = None) -> Path:
    raw = Path(task_script) if task_script is not None else _TASK_SCRIPT
    try:
        resolved = raw.expanduser().resolve(strict=True)
    except OSError as exc:
        raise IDELocalError("找不到免插件任务脚本 ide/repoguard_task.py") from exc
    if not resolved.is_file():
        raise IDELocalError("免插件任务脚本不是文件：ide/repoguard_task.py")
    return resolved


def _atomic_write_text(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".repoguard.tmp")
        temp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temp, path)
    except OSError as exc:
        raise IDELocalError(f"无法写入 {path.name}，请检查文件权限") from exc


def _strip_jsonc(text: str) -> str:
    """去掉 JSONC 的 //、/* */ 注释与尾随逗号，保留字符串原样。"""
    without_comments: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    escaped = False
    while index < length:
        char = text[index]
        if in_string:
            without_comments.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            without_comments.append(char)
            index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            end = text.find("*/", index + 2)
            index = length if end == -1 else end + 2
            continue
        without_comments.append(char)
        index += 1

    cleaned = "".join(without_comments)
    result: list[str] = []
    index = 0
    length = len(cleaned)
    in_string = False
    escaped = False
    while index < length:
        char = cleaned[index]
        if in_string:
            result.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            result.append(char)
            index += 1
            continue
        if char == ",":
            look = index + 1
            while look < length and cleaned[look] in " \t\r\n":
                look += 1
            if look < length and cleaned[look] in "}]":
                index += 1
                continue
        result.append(char)
        index += 1
    return "".join(result)


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise IDELocalError(f"无法读取 {label}，未修改该文件") from exc
    if not text.strip():
        return {}
    try:
        data = json.loads(_strip_jsonc(text))
    except ValueError as exc:
        raise IDELocalError(f"{label} 不是合法的 JSON/JSONC，未修改该文件") from exc
    if not isinstance(data, dict):
        raise IDELocalError(f"{label} 顶层必须是 JSON 对象，未修改该文件")
    return data


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- 配置生成
def _vscode_tasks(task_script: Path, python_exe: str) -> list[dict[str, Any]]:
    base_args = [
        str(task_script),
        "scan",
        "--ide",
        "vscode",
        "--project",
        "${workspaceFolder}",
        "--file",
        "${file}",
    ]
    options = {
        "cwd": "${workspaceFolder}",
        "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    }
    return [
        {
            "label": _CURRENT_TASK_LABEL,
            "detail": "免插件：保存后扫描当前文件并在本地工作台打开结果",
            "type": "process",
            "command": python_exe,
            "args": base_args,
            "options": options,
            "group": {"kind": "build", "isDefault": True},
            "presentation": {"reveal": "always", "panel": "shared", "clear": True},
            "problemMatcher": [],
        },
        {
            "label": _SELECTION_TASK_LABEL,
            "detail": "免插件：按当前选区行范围扫描并在本地工作台打开结果",
            "type": "process",
            "command": python_exe,
            "args": base_args + ["--selected-text=${selectedText}", "--cursor-line=${lineNumber}"],
            "options": options,
            "presentation": {"reveal": "always", "panel": "shared", "clear": True},
            "problemMatcher": [],
        },
    ]


def configure_vscode(
    project_root: Path,
    *,
    python_exe: str,
    task_script: Path,
) -> dict[str, Any]:
    tasks_path = project_root / _VSCODE_TASKS_REL
    data = _load_json_object(tasks_path, ".vscode/tasks.json")
    existing = data.get("tasks", [])
    if not isinstance(existing, list):
        raise IDELocalError(".vscode/tasks.json 的 tasks 必须是数组，未修改该文件")
    kept: list[Any] = []
    for item in existing:
        if isinstance(item, Mapping) and item.get("label") in _MANAGED_TASK_LABELS:
            continue
        kept.append(item)
    merged = dict(data)
    merged["version"] = merged.get("version") or "2.0.0"
    merged["tasks"] = kept + _vscode_tasks(task_script, python_exe)
    _write_json(tasks_path, merged)

    settings_path = project_root / _VSCODE_SETTINGS_REL
    settings = _load_json_object(settings_path, ".vscode/settings.json")
    settings["task.saveBeforeRun"] = "always"
    _write_json(settings_path, settings)
    return {
        "files": [
            str(_VSCODE_TASKS_REL).replace("\\", "/"),
            str(_VSCODE_SETTINGS_REL).replace("\\", "/"),
        ],
        "tasks": [_CURRENT_TASK_LABEL, _SELECTION_TASK_LABEL],
        "shortcut": "Ctrl+Shift+B 默认运行“扫描当前文件”；命令面板 Tasks: Run Task 可运行两个任务",
    }


def _quote_ide_arg(value: str) -> str:
    escaped = value.replace('"', '\\"')
    return f'"{escaped}"'


def _intellij_parameters(task_script: Path, *, selection: bool) -> str:
    parts = [
        _quote_ide_arg(str(task_script)),
        "scan",
        "--ide",
        "intellij",
        "--project",
        '"$ProjectFileDir$"',
        "--file",
        '"$FilePath$"',
    ]
    if selection:
        parts.extend(["--line-start", "$SelectionStartLine$", "--line-end", "$SelectionEndLine$"])
    return " ".join(parts)


def _intellij_tool(name: str, description: str, python_exe: str, parameters: str) -> ET.Element:
    tool = ET.Element(
        "tool",
        {
            "name": name,
            "description": description,
            "showInMainMenu": "true",
            "showInEditor": "true",
            "showInProject": "true",
            "showInSearchPopup": "true",
            "disabled": "false",
            "useConsole": "true",
            "showConsoleOnStdOut": "false",
            "showConsoleOnStdErr": "false",
            "synchronizeAfterRun": "false",
        },
    )
    exec_node = ET.SubElement(tool, "exec")
    ET.SubElement(exec_node, "option", {"name": "COMMAND", "value": python_exe})
    ET.SubElement(exec_node, "option", {"name": "PARAMETERS", "value": parameters})
    ET.SubElement(exec_node, "option", {"name": "WORKING_DIRECTORY", "value": "$ProjectFileDir$"})
    return tool


def configure_intellij(
    project_root: Path,
    *,
    python_exe: str,
    task_script: Path,
) -> dict[str, Any]:
    tools_path = project_root / _INTELLIJ_TOOLS_REL
    if tools_path.exists():
        try:
            tree = ET.parse(tools_path)
        except (ET.ParseError, OSError) as exc:
            raise IDELocalError("现有 .idea/tools/External Tools.xml 无法解析，未修改该文件") from exc
        root = tree.getroot()
        if root.tag != "toolSet":
            raise IDELocalError("现有 .idea/tools/External Tools.xml 结构不受支持，未修改该文件")
    else:
        root = ET.Element("toolSet", {"name": "External Tools"})
        tree = ET.ElementTree(root)
    for child in list(root):
        if child.tag == "tool" and child.get("name") in _MANAGED_TOOL_NAMES:
            root.remove(child)
    root.append(
        _intellij_tool(
            _CURRENT_TASK_LABEL,
            "免插件：扫描当前文件并在本地工作台打开结果（读取磁盘文件，建议先保存）",
            python_exe,
            _intellij_parameters(task_script, selection=False),
        )
    )
    root.append(
        _intellij_tool(
            _SELECTION_TASK_LABEL,
            "免插件：按选区行范围扫描并在本地工作台打开结果（读取磁盘文件，建议先保存）",
            python_exe,
            _intellij_parameters(task_script, selection=True),
        )
    )
    ET.indent(tree, space="  ")
    xml_text = ET.tostring(root, encoding="unicode")
    _atomic_write_text(
        tools_path,
        '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_text + "\n",
    )
    return {
        "files": [str(_INTELLIJ_TOOLS_REL).replace("\\", "/")],
        "tools": [_CURRENT_TASK_LABEL, _SELECTION_TASK_LABEL],
        "shortcut": "Tools -> External Tools -> RepoGuard: 扫描当前文件 / 扫描选区（可在 Keymap 中绑定快捷键）",
    }


def configure_project(
    project: str | Path | None = None,
    *,
    ide: str = "all",
    python_exe: str | None = None,
    repo_root: str | Path | None = None,
    task_script: str | Path | None = None,
) -> dict[str, Any]:
    """一键写入目标项目的免插件 IDE 配置，保留既有任务/外部工具/设置。"""
    normalized_ide = str(ide).strip().lower()
    if normalized_ide not in ("all", "vscode", "intellij"):
        raise IDELocalError("--ide 仅支持 all、vscode 或 intellij")
    project_root = _resolve_project_root(project)
    resolved_repo = _resolve_repo_root(repo_root)
    resolved_script = _resolve_task_script(task_script)
    resolved_python = str(python_exe) if python_exe else sys.executable
    ides = ["vscode", "intellij"] if normalized_ide == "all" else [normalized_ide]

    summary: dict[str, Any] = {
        "mode": "zero-plugin",
        "project_root": str(project_root),
        "repo_root": str(resolved_repo),
        "python": resolved_python,
        "task_script": str(resolved_script),
        "ides": ides,
        "files": [],
        "configured": {},
        "warnings": [],
    }
    if "vscode" in ides:
        result = configure_vscode(project_root, python_exe=resolved_python, task_script=resolved_script)
        summary["configured"]["vscode"] = result
        summary["files"].extend(result["files"])
    if "intellij" in ides:
        result = configure_intellij(project_root, python_exe=resolved_python, task_script=resolved_script)
        summary["configured"]["intellij"] = result
        summary["files"].extend(result["files"])

    setup_path = project_root / _SETUP_REL_PATH
    setup_doc = {
        "schema_version": 1,
        "mode": "zero-plugin",
        "configured_at": _now_iso(),
        "project_root": str(project_root),
        "repo_root": str(resolved_repo),
        "python": resolved_python,
        "task_script": str(resolved_script),
        "ides": ides,
        "notes": [
            "VS Code 任务与 IntelliJ 外部工具读取已保存的磁盘文件；VS Code 已配置 task.saveBeforeRun=always，IntelliJ 依赖自动保存或先按 Ctrl+S。",
            "扫描由 ide/repoguard_task.py 调用本机回环工作台 /ui/api/scans，并在浏览器打开结果页。",
            "不包含遥测，不执行仓库代码，不安装扩展或插件。",
        ],
    }
    _write_json(setup_path, setup_doc)
    summary["files"].append(str(_SETUP_REL_PATH).replace("\\", "/"))
    summary["setup_file"] = str(setup_path)
    return summary


# --------------------------------------------------------------------------- 选区推导
def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def derive_selection_from_text(
    text: str,
    selected_text: str | None,
    cursor_line: int | None,
) -> tuple[int, int] | None:
    """根据 VS Code 的 ${selectedText} 与 ${lineNumber} 推导 1 基选区行范围。"""
    if not isinstance(selected_text, str) or not selected_text:
        return None
    if _SCRIPT_PLACEHOLDER_RE.match(selected_text.strip()):
        return None
    if isinstance(cursor_line, bool) or not isinstance(cursor_line, int) or cursor_line < 1:
        return None
    lines = _normalize_newlines(text).split("\n")
    normalized = _normalize_newlines(selected_text)
    trailing_newline = normalized.endswith("\n")
    core = normalized[:-1] if trailing_newline else normalized
    if not core:
        return None
    span = len(core.split("\n"))
    candidates: list[tuple[int, int]] = []
    if trailing_newline:
        # 向前选择到下一行行首（光标在下一行）：选区结束于 cursor_line - 1；
        # 反向选择时起点在光标行。
        candidates.append((cursor_line - span, cursor_line - 1))
        candidates.append((cursor_line, cursor_line + span - 1))
    else:
        # cursor_line 通常是选区活动端：向前选择时为结束行，反向选择时为起始行。
        candidates.append((cursor_line - span + 1, cursor_line))
        candidates.append((cursor_line, cursor_line + span - 1))
    seen: set[tuple[int, int]] = set()
    for start, end in candidates:
        if (start, end) in seen:
            continue
        seen.add((start, end))
        if start < 1 or end < start or end > len(lines):
            continue
        if core in "\n".join(lines[start - 1 : end]):
            return start, end
    return None


# --------------------------------------------------------------------------- 工作台客户端
def _is_loopback_url(url: str) -> str | None:
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS and not host.startswith("127."):
        return None
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return None
    return f"{parsed.scheme}://{parsed.netloc}/"


def _url_from_runtime_file(path: Path) -> str | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    raw_url = payload.get("url")
    if isinstance(raw_url, str):
        normalized = _is_loopback_url(raw_url)
        if normalized:
            return normalized
    host = payload.get("host")
    port = payload.get("port")
    if isinstance(host, str) and isinstance(port, int) and not isinstance(port, bool):
        host_part = f"[{host}]" if ":" in host else host
        normalized = _is_loopback_url(f"http://{host_part}:{port}/")
        if normalized:
            return normalized
    return None


def candidate_workbench_urls(
    project_root: Path,
    repo_root: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    env = os.environ if environ is None else environ
    urls: list[str] = []
    override = env.get("REPOGUARD_UI_URL")
    if isinstance(override, str) and override.strip():
        normalized = _is_loopback_url(override)
        if normalized:
            urls.append(normalized)
    roots = [project_root] if repo_root is None else [project_root, repo_root]
    for root in roots:
        for filename in ("ui.json", "ide-bridge.json"):
            candidate = _url_from_runtime_file(root / ".repoguard" / "run" / filename)
            if candidate:
                urls.append(candidate)
    for port in _DEFAULT_PORTS:
        normalized = _is_loopback_url(f"http://127.0.0.1:{port}/")
        if normalized:
            urls.append(normalized)
    deduped: list[str] = []
    for url in urls:
        if url not in deduped:
            deduped.append(url)
    return deduped


class _WorkbenchClient:
    def __init__(self, base_url: str, *, timeout: float = 5.0) -> None:
        normalized = _is_loopback_url(base_url)
        if normalized is None:
            raise IDELocalError("工作台地址必须是本机回环 http(s) 地址")
        self.base_url = normalized
        parsed = urllib.parse.urlsplit(normalized)
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.timeout = max(0.5, float(timeout))
        self._cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self._cookies),
        )

    def _read_json(self, request: urllib.request.Request) -> Any:
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            message = "请求未被工作台接受"
            try:
                body = json.loads(exc.read().decode("utf-8", "replace"))
                if isinstance(body, Mapping) and isinstance(body.get("error"), Mapping):
                    candidate = body["error"].get("message")
                    if isinstance(candidate, str) and candidate.strip():
                        message = candidate.strip()[:300]
            except (ValueError, OSError):
                pass
            raise IDELocalError(f"工作台返回错误：{message}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise IDELocalError("无法连接本地工作台，请确认 RepoGuard 工作台仍在运行") from exc
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError as exc:
            raise IDELocalError("工作台返回了无法解析的响应") from exc

    def bootstrap(self) -> bool:
        """访问首页建立回环会话 Cookie，并确认目标确实是 RepoGuard 工作台。"""
        request = urllib.request.Request(self.base_url, method="GET", headers={"Accept": "text/html"})
        try:
            with self._opener.open(request, timeout=min(self.timeout, 2.0)) as response:
                text = response.read(256 * 1024).decode("utf-8", "replace")
        except (urllib.error.URLError, OSError):
            return False
        if "RepoGuard" not in text or "本地工作台" not in text:
            return False
        if not any(cookie.name == "repoguard_ui_session" for cookie in self._cookies):
            return False
        status = self._read_json(
            urllib.request.Request(
                f"{self.base_url}ui/api/status",
                method="GET",
                headers=self._headers(),
            )
        )
        return isinstance(status, Mapping) and "version" in status

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        headers = {
            "X-RepoGuard-UI": "1",
            "Origin": self.origin,
            "Accept": "application/json",
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def request_json(self, method: str, path: str, payload: Any | None = None) -> Any:
        url = urllib.parse.urljoin(self.base_url, path.lstrip("/"))
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers=self._headers(json_body=data is not None),
        )
        return self._read_json(request)


def connect_workbench(
    project_root: Path,
    *,
    repo_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    timeout: float = 5.0,
) -> _WorkbenchClient:
    for url in candidate_workbench_urls(project_root, repo_root, environ=environ):
        client = _WorkbenchClient(url, timeout=timeout)
        try:
            if client.bootstrap():
                return client
        except IDELocalError:
            continue
    hint = (
        "未检测到运行中的 RepoGuard 本地工作台。请先在项目根目录执行 "
        "`python -m repoguard ui`（或使用 start.bat / start.sh），再在 IDE 中重试。"
    )
    raise IDELocalError(hint)


# --------------------------------------------------------------------------- 扫描入口
def _resolve_scan_target(project_root: Path, file_path: str | Path) -> tuple[Path, str]:
    raw = str(file_path)
    if not raw.strip() or len(raw) > _MAX_PATH_CHARS:
        raise IDELocalError("当前文件路径无效")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = project_root / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise IDELocalError("当前文件不存在或无法访问，请先在 IDE 中保存后再扫描") from exc
    if not resolved.is_file():
        raise IDELocalError("当前路径不是文件，无法执行当前文件/选区扫描")
    try:
        relative = resolved.relative_to(project_root).as_posix()
    except ValueError as exc:
        raise IDELocalError("当前文件位于项目根目录之外，请打开项目内文件后重试") from exc
    if not relative or relative == ".":
        raise IDELocalError("当前文件路径无效")
    return resolved, relative


def _read_text_file(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise IDELocalError("无法读取当前文件，请检查文件权限") from exc
    text = raw.decode("utf-8", "replace")
    if len(text) > _MAX_DOCUMENT_CHARS:
        raise IDELocalError("当前文件过大，超过单文件扫描上限（2,097,152 字符）")
    return text


def _normalize_selection(
    text: str,
    *,
    line_start: int | None,
    line_end: int | None,
    selected_text: str | None,
    cursor_line: int | None,
) -> tuple[int, int] | None:
    total_lines = len(text.splitlines())
    if line_start is not None or line_end is not None:
        if line_start is None or line_end is None:
            raise IDELocalError("选区需要同时提供 --line-start 与 --line-end")
        if line_start < 1 or line_end < line_start:
            raise IDELocalError("选区行号范围非法")
        if total_lines == 0 or line_end > total_lines:
            raise IDELocalError(f"选区超出文件行数（当前文件共 {total_lines} 行）")
        return line_start, line_end
    if selected_text is None or not selected_text:
        return None
    selection = derive_selection_from_text(text, selected_text, cursor_line)
    if selection is None:
        return None
    start, end = selection
    if total_lines == 0 or end > total_lines:
        return None
    return selection


def run_scan(
    *,
    ide: str,
    file: str | Path,
    project: str | Path | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    selected_text: str | None = None,
    cursor_line: int | None = None,
    mode: str = "rules_fast",
    max_findings: int = 20,
    rules: Sequence[str] | None = None,
    no_open: bool = False,
    timeout: float = 10.0,
    repo_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
    browser_opener: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """读取项目内当前桌面文件并通过本地工作台创建 IDE 来源扫描。"""
    normalized_ide = str(ide).strip().lower()
    if normalized_ide not in ("vscode", "intellij"):
        raise IDELocalError("--ide 仅支持 vscode 或 intellij")
    if mode not in ("rules_fast", "agent_review"):
        raise IDELocalError("--mode 仅支持 rules_fast 或 agent_review")
    if isinstance(max_findings, bool) or not isinstance(max_findings, int) or not 1 <= max_findings <= 100:
        raise IDELocalError("--max-findings 必须为 1-100 的整数")
    project_root = _resolve_project_root(project)
    resolved_file, relative_path = _resolve_scan_target(project_root, file)
    text = _read_text_file(resolved_file)
    selection = _normalize_selection(
        text,
        line_start=line_start,
        line_end=line_end,
        selected_text=selected_text,
        cursor_line=cursor_line,
    )
    cleaned_rules: list[str] | None = None
    if rules:
        cleaned_rules = [str(item).strip() for item in rules if str(item).strip()]
        if not cleaned_rules:
            cleaned_rules = None

    client = connect_workbench(
        project_root,
        repo_root=_resolve_repo_root(repo_root),
        environ=environ,
        timeout=timeout,
    )
    payload: dict[str, Any] = {
        "source": f"ide_{normalized_ide}",
        "project_root": str(project_root),
        "file_path": relative_path,
        "text": text,
        "document_version": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16],
        "is_dirty": False,
        "mode": mode,
        "max_findings": max_findings,
        "agent_backend": "offline",
        "repo_label": project_root.name or "ide-project",
    }
    if selection is not None:
        payload["selection"] = [selection[0], selection[1]]
    if cleaned_rules:
        payload["rules"] = cleaned_rules
    result = client.request_json("POST", "/ui/api/scans", payload)
    if not isinstance(result, Mapping) or not isinstance(result.get("scan_id"), str):
        raise IDELocalError("工作台未返回扫描 ID")
    scan_id = result["scan_id"]
    if not _SCAN_ID_RE.match(scan_id):
        raise IDELocalError("工作台返回了非法扫描 ID")
    open_url = f"{client.base_url}?view=workbench&scan={urllib.parse.quote(scan_id, safe='')}"
    opened = False
    if not no_open:
        opener = browser_opener or webbrowser.open
        try:
            opener(open_url)
            opened = True
        except Exception:  # noqa: BLE001 - 浏览器打开失败不影响扫描
            opened = False
    return {
        "scan_id": scan_id,
        "status": result.get("status"),
        "url": open_url,
        "workspace": client.base_url.rstrip("/"),
        "source": f"ide_{normalized_ide}",
        "ide": normalized_ide,
        "file_path": relative_path,
        "selection": [selection[0], selection[1]] if selection is not None else None,
        "browser_opened": opened,
    }


# --------------------------------------------------------------------------- 跳转兜底
def _load_setup_config(project_root: Path) -> dict[str, Any] | None:
    path = project_root / _SETUP_REL_PATH
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("mode") != "zero-plugin":
        return None
    ides = data.get("ides")
    if not isinstance(ides, list):
        return None
    return data


def _find_vscode_executable(
    *,
    which: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    env = os.environ if environ is None else environ
    override = env.get("REPOGUARD_VSCODE_BIN")
    if isinstance(override, str) and override.strip():
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return str(candidate)
    found = which("code")
    if found:
        path = Path(found)
        if path.suffix.lower() in (".cmd", ".bat"):
            for sibling in (path.parent.parent / "Code.exe", path.with_name("Code.exe")):
                if sibling.is_file():
                    return str(sibling)
        else:
            return str(path)
    candidates: list[Path] = []
    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        candidates.extend(
            [
                Path(local_app_data) / "Programs" / "Microsoft VS Code" / "Code.exe",
                Path(local_app_data) / "Programs" / "Microsoft VS Code Insiders" / "Code - Insiders.exe",
            ]
        )
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        base = env.get(key)
        if base:
            candidates.extend(
                [
                    Path(base) / "Microsoft VS Code" / "Code.exe",
                    Path(base) / "Microsoft VS Code Insiders" / "Code - Insiders.exe",
                ]
            )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _find_intellij_executable(
    *,
    which: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    env = os.environ if environ is None else environ
    override = env.get("REPOGUARD_IDEA_BIN")
    if isinstance(override, str) and override.strip():
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return str(candidate)
    for name in ("idea64.exe", "idea.exe", "idea64", "idea", "idea.sh"):
        found = which(name)
        if not found:
            continue
        path = Path(found)
        if path.suffix.lower() in (".cmd", ".bat"):
            for sibling in ("idea64.exe", "idea.exe"):
                candidate = path.with_name(sibling)
                if candidate.is_file():
                    return str(candidate)
            continue
        return str(path)
    candidates: list[Path] = []
    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        toolbox = Path(local_app_data) / "JetBrains" / "Toolbox" / "apps"
        candidates.extend(toolbox.glob("IDEA-*/ch-*/bin/idea64.exe"))
        candidates.extend(toolbox.glob("IDEA-*/ch-*/bin/idea.exe"))
    program_files = env.get("ProgramFiles")
    if program_files:
        candidates.extend(Path(program_files).glob("JetBrains/IntelliJ IDEA*/bin/idea64.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def open_in_configured_ide(
    project_root: str | Path,
    file_path: str,
    line_start: int,
    line_end: int | None = None,
    *,
    scan_source: str | None = None,
    which: Callable[[str], str | None] | None = None,
    popen: Callable[..., Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """零插件模式：在已配置的 IDE 中打开 finding 所在文件与行号；失败返回 None。"""
    which_func = shutil.which if which is None else which
    popen_func = subprocess.Popen if popen is None else popen
    env = os.environ if environ is None else environ
    try:
        root = Path(project_root).resolve()
    except OSError:
        return None
    config = _load_setup_config(root)
    if config is None:
        return None
    configured = [item for item in config.get("ides", []) if item in _IDE_LABELS]
    if not configured:
        return None
    order = list(configured)
    if scan_source == "ide_vscode" and "vscode" in order:
        order.remove("vscode")
        order.insert(0, "vscode")
    elif scan_source == "ide_intellij" and "intellij" in order:
        order.remove("intellij")
        order.insert(0, "intellij")

    cleaned = str(file_path).strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        target = candidate.resolve(strict=False)
        if target == root or root not in target.parents or not target.is_file():
            return None
    except OSError:
        return None
    line = line_start if isinstance(line_start, int) and not isinstance(line_start, bool) and line_start >= 1 else 1

    for ide in order:
        if ide == "vscode":
            executable = _find_vscode_executable(which=which_func, environ=env)
            if not executable:
                continue
            command = [executable, "--reuse-window", "--goto", f"{target}:{line}:1"]
        else:
            executable = _find_intellij_executable(which=which_func, environ=env)
            if not executable:
                continue
            command = [executable, "--line", str(line), str(target)]
        try:
            popen_func(
                command,
                cwd=str(root),
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            continue
        return {
            "status": "ok",
            "delivered": True,
            "mode": "cli",
            "ide": ide,
            "message": f"已在 {_IDE_LABELS[ide]} 中定位",
        }
    return None


# --------------------------------------------------------------------------- CLI
def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoguard-task",
        description="RepoGuard IDE 免插件任务：扫描当前文件/选区，或一键写入 IDE 配置。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_parser = subparsers.add_parser("scan", help="读取当前文件并通过本地工作台扫描")
    scan_parser.add_argument("--ide", choices=["vscode", "intellij"], required=True)
    scan_parser.add_argument("--project", default=None)
    scan_parser.add_argument("--file", required=True)
    scan_parser.add_argument("--line-start", type=int, default=None)
    scan_parser.add_argument("--line-end", type=int, default=None)
    scan_parser.add_argument("--selected-text", default=None)
    scan_parser.add_argument("--cursor-line", type=int, default=None)
    scan_parser.add_argument("--mode", choices=["rules_fast", "agent_review"], default="rules_fast")
    scan_parser.add_argument("--max-findings", type=int, default=20)
    scan_parser.add_argument("--rules", default="")
    scan_parser.add_argument("--no-open", action="store_true")
    scan_parser.add_argument("--timeout", type=float, default=10.0)

    setup_parser = subparsers.add_parser("setup", help="一键写入 VS Code 任务与 IntelliJ 外部工具")
    setup_parser.add_argument("--project", default=".")
    setup_parser.add_argument("--ide", choices=["all", "vscode", "intellij"], default="all")
    setup_parser.add_argument("--python", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "setup":
            summary = configure_project(args.project, ide=args.ide, python_exe=args.python)
            print(f"已为项目写入免插件 IDE 配置：{summary['project_root']}")
            for item in summary["files"]:
                print(f"  - {item}")
            for ide, detail in summary["configured"].items():
                print(f"  {_IDE_LABELS.get(ide, ide)}：{detail.get('shortcut', '')}")
            print("下一步：在 Java 项目根目录运行 python -m repoguard ui 启动工作台，然后在 IDE 中触发 RepoGuard 任务/外部工具。")
            return 0
        scan_args: dict[str, Any] = {
            "ide": args.ide,
            "file": args.file,
            "project": args.project,
            "line_start": args.line_start,
            "line_end": args.line_end,
            "selected_text": args.selected_text,
            "cursor_line": args.cursor_line,
            "mode": args.mode,
            "max_findings": args.max_findings,
            "rules": [item for item in str(args.rules).split(",") if item.strip()],
            "no_open": bool(args.no_open),
            "timeout": float(args.timeout),
        }
        result = run_scan(**scan_args)
        location = result["file_path"]
        if result.get("selection"):
            location += f":{result['selection'][0]}-{result['selection'][1]}"
        print(f"已提交扫描：{result['scan_id']}（{result['source']} · {location}）")
        print(f"结果页面：{result['url']}")
        if not result.get("browser_opened"):
            print("提示：浏览器未自动打开，请手动访问上方地址。")
        return 0
    except IDELocalError as exc:
        print(f"RepoGuard IDE 错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130


__all__ = [
    "IDELocalError",
    "candidate_workbench_urls",
    "configure_intellij",
    "configure_project",
    "configure_vscode",
    "connect_workbench",
    "derive_selection_from_text",
    "main",
    "open_in_configured_ide",
    "run_scan",
]
