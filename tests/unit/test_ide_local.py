"""IDE 免插件集成：一键配置生成、选区推导、本地扫描客户端与命令行跳转兜底。"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.scan.models import TERMINAL_STATUSES
from repoguard.ui import ide_local
from repoguard.ui.ide_local import (
    IDELocalError,
    configure_project,
    derive_selection_from_text,
    open_in_configured_ide,
    run_scan,
)

ROOT = Path(__file__).resolve().parents[2]
UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SAMPLE_DIFF = (ROOT / "eval" / "diffs" / "d-pos-01.diff").read_text(encoding="utf-8")
JAVA_LINES = [
    line[1:]
    for line in SAMPLE_DIFF.splitlines()
    if line.startswith("+") and not line.startswith("+++")
]
JAVA_REL = "src/main/java/com/repoguard/shop/order/OrderServiceImpl.java"


def _make_project(tmp_path: Path, name: str = "My Java Service") -> tuple[Path, Path]:
    project = tmp_path / name
    java_file = project / JAVA_REL
    java_file.parent.mkdir(parents=True, exist_ok=True)
    java_file.write_text("\n".join(JAVA_LINES) + "\n", encoding="utf-8", newline="\n")
    return project, java_file


def test_configure_project_writes_merged_vscode_intellij_and_is_idempotent(tmp_path):
    project, _ = _make_project(tmp_path)
    vscode_dir = project / ".vscode"
    vscode_dir.mkdir()
    (vscode_dir / "tasks.json").write_text(
        """
        {
          // 保留用户任务与注释
          "version": "2.0.0",
          "tasks": [
            {"label": "Existing Task", "type": "shell", "command": "echo hi"},
            {"label": "RepoGuard: 扫描当前文件", "type": "shell", "command": "old"},
          ],
        }
        """,
        encoding="utf-8",
    )
    (vscode_dir / "settings.json").write_text(
        '{ /* keep */ "editor.tabSize": 4, }',
        encoding="utf-8",
    )
    tools_dir = project / ".idea" / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "External Tools.xml").write_text(
        '<toolSet name="External Tools">'
        '<tool name="Existing Tool" description="keep" showInMainMenu="true" showInEditor="false" '
        'showInProject="false" showInSearchPopup="false" disabled="false" useConsole="true" '
        'showConsoleOnStdOut="false" showConsoleOnStdErr="false" synchronizeAfterRun="false">'
        '<exec><option name="COMMAND" value="echo" /><option name="PARAMETERS" value="x" />'
        '<option name="WORKING_DIRECTORY" value="$ProjectFileDir$" /></exec></tool>'
        "</toolSet>",
        encoding="utf-8",
    )

    python_exe = r"C:\Tools\Python 3.13\python.exe"
    summary = configure_project(project, ide="all", python_exe=python_exe)
    assert summary["mode"] == "zero-plugin"
    assert summary["ides"] == ["vscode", "intellij"]
    assert set(summary["configured"]) == {"vscode", "intellij"}
    assert (project / ".repoguard" / "ide-setup.json").is_file()

    tasks = json.loads((vscode_dir / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    labels = [item["label"] for item in tasks]
    assert labels.count("Existing Task") == 1
    assert labels.count("RepoGuard: 扫描当前文件") == 1
    assert labels.count("RepoGuard: 扫描选区") == 1
    current_task = next(item for item in tasks if item["label"] == "RepoGuard: 扫描当前文件")
    selection_task = next(item for item in tasks if item["label"] == "RepoGuard: 扫描选区")
    assert current_task["type"] == "process"
    assert current_task["command"] == python_exe
    assert current_task["group"] == {"kind": "build", "isDefault": True}
    assert current_task["options"]["cwd"] == "${workspaceFolder}"
    assert "--project" in current_task["args"] and "${workspaceFolder}" in current_task["args"]
    assert "${file}" in current_task["args"]
    assert "--selected-text=${selectedText}" in selection_task["args"]
    assert "--cursor-line=${lineNumber}" in selection_task["args"]
    assert all("http://" not in str(item) and "https://" not in str(item) for item in tasks)

    settings = json.loads((vscode_dir / "settings.json").read_text(encoding="utf-8"))
    assert settings == {"editor.tabSize": 4, "task.saveBeforeRun": "always"}

    root = ET.parse(tools_dir / "External Tools.xml").getroot()
    assert root.tag == "toolSet" and root.get("name") == "External Tools"
    tool_names = [tool.get("name") for tool in root.findall("tool")]
    assert tool_names.count("Existing Tool") == 1
    assert tool_names.count("RepoGuard: 扫描当前文件") == 1
    assert tool_names.count("RepoGuard: 扫描选区") == 1
    current_tool = next(tool for tool in root.findall("tool") if tool.get("name") == "RepoGuard: 扫描当前文件")
    selection_tool = next(tool for tool in root.findall("tool") if tool.get("name") == "RepoGuard: 扫描选区")
    assert current_tool.get("showInEditor") == "true" and current_tool.get("showInMainMenu") == "true"
    current_options = {item.get("name"): item.get("value") for item in current_tool.findall("exec/option")}
    selection_options = {item.get("name"): item.get("value") for item in selection_tool.findall("exec/option")}
    assert current_options["COMMAND"] == python_exe
    assert '"$FileDir$"' not in current_options["PARAMETERS"]
    assert '"$ProjectFileDir$"' in current_options["PARAMETERS"]
    assert '"$FilePath$"' in current_options["PARAMETERS"]
    assert "$SelectionStartLine$" in selection_options["PARAMETERS"]
    assert "$SelectionEndLine$" in selection_options["PARAMETERS"]
    assert current_options["WORKING_DIRECTORY"] == "$ProjectFileDir$"

    setup = json.loads((project / ".repoguard" / "ide-setup.json").read_text(encoding="utf-8"))
    assert setup["schema_version"] == 1 and setup["mode"] == "zero-plugin"
    assert setup["ides"] == ["vscode", "intellij"]

    # 再次执行不会产生重复任务/工具或丢失已有条目。
    configure_project(project, ide="all", python_exe=python_exe)
    tasks_again = json.loads((vscode_dir / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    assert [item["label"] for item in tasks_again] == labels
    root_again = ET.parse(tools_dir / "External Tools.xml").getroot()
    assert [tool.get("name") for tool in root_again.findall("tool")] == tool_names


def test_configure_project_single_ide_and_invalid_existing_files_are_not_overwritten(tmp_path):
    project, _ = _make_project(tmp_path)
    configure_project(project, ide="vscode")
    assert (project / ".vscode" / "tasks.json").is_file()
    assert not (project / ".idea").exists()
    setup = json.loads((project / ".repoguard" / "ide-setup.json").read_text(encoding="utf-8"))
    assert setup["ides"] == ["vscode"]

    broken_project, _ = _make_project(tmp_path, "broken-json")
    tasks_path = broken_project / ".vscode" / "tasks.json"
    tasks_path.parent.mkdir(parents=True)
    tasks_path.write_text("{broken", encoding="utf-8")
    with pytest.raises(IDELocalError):
        configure_project(broken_project, ide="vscode")
    assert tasks_path.read_text(encoding="utf-8") == "{broken"

    broken_xml_project, _ = _make_project(tmp_path, "broken-xml")
    xml_path = broken_xml_project / ".idea" / "tools" / "External Tools.xml"
    xml_path.parent.mkdir(parents=True)
    xml_path.write_text("<toolSet><tool></toolSet>", encoding="utf-8")
    with pytest.raises(IDELocalError):
        configure_project(broken_xml_project, ide="intellij")
    assert xml_path.read_text(encoding="utf-8") == "<toolSet><tool></toolSet>"

    with pytest.raises(IDELocalError):
        configure_project(project, ide="unknown")


def test_derive_selection_from_text_supports_forward_backward_crlf_and_placeholders():
    text = "line one\r\nline two\r\nline three\r\nline four\r\n"
    assert derive_selection_from_text(text, "line two", 2) == (2, 2)
    assert derive_selection_from_text(text, "line two\nline three", 3) == (2, 3)
    assert derive_selection_from_text(text, "line two\nline three", 2) == (2, 3)
    assert derive_selection_from_text(text, "line two\n", 3) == (2, 2)
    assert derive_selection_from_text(text, "missing text", 2) is None
    assert derive_selection_from_text(text, "", 2) is None
    assert derive_selection_from_text(text, "${selectedText}", 2) is None
    assert derive_selection_from_text(text, "line two", None) is None


@contextlib.contextmanager
def _live_ui(tmp_path: Path, project_root: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ide-local-secret",
        db_path=str(tmp_path / "ide-local.db"),
    )
    app = create_app(settings, enable_ui=True, project_root=project_root, environ={})
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}/"
    deadline = time.time() + 15
    ready = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "health", timeout=0.5) as response:
                if response.status == 200:
                    ready = True
                    break
        except OSError:
            time.sleep(0.05)
    try:
        if not ready:
            raise AssertionError("local UI server did not start")
        yield app, base, port
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        try:
            app.state.store.close()
        except Exception:  # noqa: BLE001
            pass


def _wait_scan(app, scan_id: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    latest: dict | None = None
    while time.time() < deadline:
        latest = app.state.scan_manager.get_scan(scan_id)
        if latest is not None and latest.get("status") in TERMINAL_STATUSES:
            return latest
        time.sleep(0.05)
    raise AssertionError(f"scan did not finish in time: {latest}")


def test_run_scan_discovers_runtime_file_and_creates_ide_scans_for_both_editors(tmp_path):
    project, java_file = _make_project(tmp_path)
    with _live_ui(tmp_path, project) as (app, base, port):
        run_dir = project / ".repoguard" / "run"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "ui.json").write_text(
            json.dumps({"host": "127.0.0.1", "port": port, "url": base}),
            encoding="utf-8",
        )
        opened: list[str] = []
        vscode_result = run_scan(
            ide="vscode",
            file=java_file,
            project=project,
            no_open=False,
            browser_opener=opened.append,
            environ={},
        )
        assert vscode_result["source"] == "ide_vscode"
        assert vscode_result["file_path"] == JAVA_REL
        assert vscode_result["selection"] is None
        assert opened == [vscode_result["url"]]
        assert "?view=workbench&scan=" in vscode_result["url"]
        scan = _wait_scan(app, vscode_result["scan_id"])
        assert scan["source"] == "ide_vscode"
        assert scan["scope"] == "file"
        assert scan["is_dirty"] is False
        findings = (scan.get("report") or {}).get("findings") or []
        assert "TX-001" in {item.get("rule_id") for item in findings}

        # IntelliJ：显式选区行号
        intellij_result = run_scan(
            ide="intellij",
            file=java_file,
            project=project,
            line_start=2,
            line_end=5,
            no_open=True,
            environ={},
        )
        assert intellij_result["source"] == "ide_intellij"
        assert intellij_result["selection"] == [2, 5]
        selection_scan = _wait_scan(app, intellij_result["scan_id"])
        assert selection_scan["source"] == "ide_intellij"
        assert selection_scan["scope"] == "selection"
        assert selection_scan["target_scope"] == "selection"

        # VS Code：由 ${selectedText} + ${lineNumber} 推导选区
        selected_text = "\n".join(JAVA_LINES[1:4])
        vscode_selection = run_scan(
            ide="vscode",
            file=java_file,
            project=project,
            selected_text=selected_text,
            cursor_line=4,
            no_open=True,
            environ={},
        )
        assert vscode_selection["selection"] == [2, 4]
        vscode_selection_scan = _wait_scan(app, vscode_selection["scan_id"])
        assert vscode_selection_scan["source"] == "ide_vscode"
        assert vscode_selection_scan["scope"] == "selection"

        # 空选区退回整文件扫描
        whole_file_again = run_scan(
            ide="vscode",
            file=java_file,
            project=project,
            selected_text="",
            cursor_line=2,
            no_open=True,
            environ={},
        )
        assert whole_file_again["selection"] is None


def test_run_scan_validation_and_missing_workbench_errors(tmp_path, monkeypatch):
    project, java_file = _make_project(tmp_path)
    monkeypatch.setattr(ide_local, "candidate_workbench_urls", lambda *a, **k: [])
    with pytest.raises(IDELocalError) as missing:
        run_scan(ide="vscode", file=java_file, project=project, environ={})
    assert "python -m repoguard ui" in str(missing.value)

    outside = tmp_path / "outside.java"
    outside.write_text("class Outside {}", encoding="utf-8")
    with pytest.raises(IDELocalError):
        run_scan(ide="vscode", file=outside, project=project, environ={})
    with pytest.raises(IDELocalError):
        run_scan(ide="vscode", file=project / "missing.java", project=project, environ={})
    with pytest.raises(IDELocalError):
        run_scan(ide="vscode", file=java_file, project=project, line_start=1, line_end=999999, environ={})
    with pytest.raises(IDELocalError):
        run_scan(ide="vscode", file=java_file, project=project, line_start=1, environ={})
    with pytest.raises(IDELocalError):
        run_scan(ide="unknown", file=java_file, project=project, environ={})
    with pytest.raises(IDELocalError):
        run_scan(ide="vscode", file=java_file, project=project, max_findings=0, environ={})


def test_open_in_configured_ide_uses_cli_and_respects_setup_scope(tmp_path):
    project, java_file = _make_project(tmp_path)
    fake_code = tmp_path / "Code.exe"
    fake_code.write_text("x", encoding="utf-8")
    fake_idea = tmp_path / "idea64.exe"
    fake_idea.write_text("x", encoding="utf-8")
    calls: list[tuple[list[str], dict]] = []

    def fake_popen(command, **kwargs):
        calls.append((list(command), dict(kwargs)))
        return object()

    # 未配置项目不做任何启动
    assert open_in_configured_ide(project, JAVA_REL, 3, which=lambda name: None, popen=fake_popen, environ={}) is None

    configure_project(project, ide="all")
    result = open_in_configured_ide(
        project,
        JAVA_REL,
        7,
        scan_source="ide_vscode",
        which=lambda name: None,
        popen=fake_popen,
        environ={"REPOGUARD_VSCODE_BIN": str(fake_code)},
    )
    assert result is not None and result["mode"] == "cli" and result["ide"] == "vscode"
    command, kwargs = calls[-1]
    assert command[0] == str(fake_code)
    assert command[1:3] == ["--reuse-window", "--goto"]
    assert command[3].endswith(f"{os.sep}{JAVA_REL.replace('/', os.sep)}:7:1")
    assert kwargs["shell"] is False and kwargs["cwd"] == str(project.resolve())

    result = open_in_configured_ide(
        project,
        JAVA_REL,
        9,
        scan_source="ide_intellij",
        which=lambda name: None,
        popen=fake_popen,
        environ={"REPOGUARD_IDEA_BIN": str(fake_idea)},
    )
    assert result is not None and result["ide"] == "intellij"
    command, _ = calls[-1]
    assert command[0] == str(fake_idea) and command[1:3] == ["--line", "9"]
    assert command[3].endswith(f"{os.sep}{JAVA_REL.replace('/', os.sep)}")

    # 没有可执行文件 / 越界文件 / 不存在文件时返回 None
    assert open_in_configured_ide(project, JAVA_REL, 1, which=lambda name: None, popen=fake_popen, environ={}) is None
    assert open_in_configured_ide(project, "../outside.java", 1, which=lambda name: None, popen=fake_popen, environ={}) is None
    assert open_in_configured_ide(project, "src/missing.java", 1, which=lambda name: None, popen=fake_popen, environ={}) is None


def test_ide_jump_route_falls_back_to_cli_when_plugin_disconnected(tmp_path, monkeypatch):
    project, java_file = _make_project(tmp_path)
    configure_project(project, ide="vscode")
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="jump-cli-secret",
        db_path=str(tmp_path / "jump.db"),
    )
    app = create_app(settings, enable_ui=True, project_root=project, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    fake_code = tmp_path / "Code.exe"
    fake_code.write_text("x", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_popen(command, **kwargs):
        calls.append(list(command))
        return object()

    monkeypatch.setenv("REPOGUARD_VSCODE_BIN", str(fake_code))
    monkeypatch.setattr(ide_local.subprocess, "Popen", fake_popen)
    try:
        response = client.post(
            "/ui/api/ide/jump",
            json={"file_path": JAVA_REL, "line_start": 4, "line_end": 6},
            headers=UI_HEADERS,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["mode"] == "cli" and body["delivered"] is True and body["ide"] == "vscode"
        assert calls and calls[0][0] == str(fake_code)
        assert calls[0][1:3] == ["--reuse-window", "--goto"]
        assert "jump-cli-secret" not in response.text

        # 关闭命令行可执行文件后回退到标准 409 复制提示
        monkeypatch.delenv("REPOGUARD_VSCODE_BIN")
        monkeypatch.setattr(ide_local, "_find_vscode_executable", lambda **kwargs: None)
        fallback = client.post(
            "/ui/api/ide/jump",
            json={"file_path": JAVA_REL, "line_start": 4},
            headers=UI_HEADERS,
        )
        assert fallback.status_code == 409
        error = fallback.json()["error"]
        assert error["code"] == "IDE_NOT_CONNECTED"
        assert error["details"]["fallback"] == "copy_path_line"
    finally:
        app.state.store.close()


def test_ide_local_cli_setup_entry_and_task_script_wrapper(tmp_path, capsys):
    project, _ = _make_project(tmp_path)
    code = ide_local.main(["setup", "--project", str(project), "--ide", "vscode"])
    assert code == 0
    out = capsys.readouterr().out
    assert "已为项目写入免插件 IDE 配置" in out
    assert ".vscode/tasks.json" in out
    assert (project / ".vscode" / "tasks.json").is_file()

    assert ide_local.main(["setup", "--project", str(tmp_path / "nope")]) == 2
    assert "RepoGuard IDE 错误" in capsys.readouterr().err


def test_zero_plugin_frontend_deep_link_and_project_entrypoints_present():
    html = (ROOT / "src" / "repoguard" / "ui" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "src" / "repoguard" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
    assert "python -m repoguard ide setup" in html
    assert "docs/ide-zero-plugin.md" in html
    assert "applyInitialDeepLink" in js
    assert 'params.get("scan")' in js
    assert "applyInitialDeepLink();" in js
    assert (ROOT / "ide" / "repoguard_task.py").is_file()
    assert (ROOT / "setup-ide.bat").is_file()
    assert (ROOT / "setup-ide.sh").is_file()
    assert (ROOT / "docs" / "ide-zero-plugin.md").is_file()
    assert "repoguard ide setup" in (ROOT / "setup-ide.bat").read_text(encoding="utf-8")
