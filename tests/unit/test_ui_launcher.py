"""P0 `repoguard ui` 启动器、端口选择、日志脱敏与启动脚本测试。"""

from __future__ import annotations

import json
import os
import socket
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from repoguard.cli import app as cli_app
from repoguard.ui import launcher
from repoguard.ui.env import API_KEY_PLACEHOLDER
from repoguard.ui.launcher import (
    UILauncherError,
    run_ui,
    select_available_port,
    wait_for_ui_port,
    wait_for_ui_ready,
)
from repoguard.ui.logging import read_ui_log_tail, sanitize_ui_log_line
from repoguard.ui.paths import ide_bridge_path, ui_log_path, ui_runtime_path

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_template(root: Path) -> None:
    (root / ".env.example").write_text(
        "\n".join(
            [
                "REPOGUARD_API_HOST=127.0.0.1",
                f"REPOGUARD_API_KEY={API_KEY_PLACEHOLDER}",
                "REPOGUARD_LLM_PROVIDER=offline-stub",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def test_select_available_port_falls_back_when_preferred_is_occupied():
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied = int(blocker.getsockname()[1])
        selected = select_available_port("127.0.0.1", occupied)
        assert selected != occupied
        assert occupied < selected <= occupied + 9
        with pytest.raises(UILauncherError):
            select_available_port("127.0.0.1", occupied, attempts=1)


def test_select_available_port_validates_inputs():
    with pytest.raises(UILauncherError):
        select_available_port("127.0.0.1", 0)
    with pytest.raises(UILauncherError):
        select_available_port("127.0.0.1", 65536)
    with pytest.raises(UILauncherError):
        select_available_port("127.0.0.1", 8000, attempts=0)


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"host": "0.0.0.0"}, "回环地址"),
        ({"host": " "}, "监听地址不能为空"),
        ({"port": 0}, "端口"),
        ({"port": 70000}, "端口"),
        ({"log_level": "verbose"}, "日志级别"),
    ],
)
def test_run_ui_rejects_invalid_arguments(tmp_path, kwargs, expected):
    with pytest.raises(UILauncherError) as exc_info:
        run_ui(project_root=tmp_path, environ={}, server_runner=lambda *a, **k: None, **kwargs)
    assert expected in str(exc_info.value)


def test_run_ui_generates_env_starts_ui_writes_and_cleans_runtime(tmp_path):
    _write_template(tmp_path)
    port = _free_port()
    db_path = tmp_path / "ui.db"
    env = {"REPOGUARD_DB_PATH": str(db_path)}
    captured: dict[str, object] = {}
    browser_calls: list[str] = []
    runtime_path = ui_runtime_path(tmp_path)
    bridge_path = ide_bridge_path(tmp_path)

    def fake_runner(api, *, host, port, log_level):
        captured["host"] = host
        captured["port"] = port
        captured["log_level"] = log_level
        captured["ui_enabled"] = api.state.ui_enabled
        captured["api_key"] = api.state.settings.api_key
        captured["ide_token"] = api.state.ide_bridge.token
        captured["ide_bridge_exists"] = bridge_path.is_file()
        runtime_text = runtime_path.read_text(encoding="utf-8")
        captured["runtime_text"] = runtime_text
        captured["runtime"] = json.loads(runtime_text)
        bridge_text = bridge_path.read_text(encoding="utf-8")
        captured["bridge_text"] = bridge_text
        captured["bridge"] = json.loads(bridge_text)
        with TestClient(api, base_url=f"http://127.0.0.1:{port}") as client:
            index = client.get("/")
            captured["index_status"] = index.status_code
            status = client.get(
                "/ui/api/status",
                headers={"X-RepoGuard-UI": "1", "Origin": f"http://127.0.0.1:{port}"},
            )
            captured["status_code"] = status.status_code
            captured["status"] = status.json()
        api.state.store.close()

    info = run_ui(
        host="127.0.0.1",
        port=port,
        log_level="INFO",
        open_browser=False,
        project_root=tmp_path,
        environ=env,
        server_runner=fake_runner,
        browser_opener=browser_calls.append,
    )

    assert browser_calls == []
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == info["port"]
    assert isinstance(captured["port"], int)
    assert captured["log_level"] == "info"
    assert captured["ui_enabled"] is True
    assert captured["index_status"] == 200
    assert captured["status_code"] == 200
    status = captured["status"]
    assert status["service"]["host"] == "127.0.0.1"
    assert status["service"]["loopback_only"] is True
    assert status["features"]["diff_review"] is True
    assert status["database"]["backend"] == "sqlite"

    runtime = captured["runtime"]
    assert runtime["pid"] == info["pid"]
    assert runtime["host"] == "127.0.0.1"
    assert runtime["port"] == info["port"]
    assert runtime["url"] == info["url"]
    assert runtime["ui_session"] == {
        "cookie": "repoguard_ui_session",
        "issued_by": "GET /",
        "token_stored": False,
    }
    assert runtime_path.exists() is False
    assert not runtime_path.exists()
    assert captured["ide_bridge_exists"] is True
    bridge = captured["bridge"]
    assert bridge["protocol_version"] == 1
    assert bridge["bridge_id"] == "repoguard-local"
    assert bridge["host"] == "127.0.0.1"
    assert bridge["port"] == info["port"]
    assert bridge["ws_url"] == f"ws://127.0.0.1:{info['port']}/ui/ide/ws"
    assert bridge["token"] == captured["ide_token"]
    assert len(bridge["token"]) >= 32
    assert bridge["pid"] == info["pid"]
    assert bridge["created_at"].endswith("Z")
    assert not bridge_path.exists()
    assert bridge["token"] not in str(captured["runtime_text"])
    assert bridge["token"] not in str(captured["api_key"])

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert API_KEY_PLACEHOLDER not in env_text
    generated_key = next(
        line.split("=", 1)[1]
        for line in env_text.splitlines()
        if line.startswith("REPOGUARD_API_KEY=")
    )
    assert len(generated_key) >= 32
    assert generated_key == captured["api_key"]
    assert generated_key not in str(captured["runtime_text"])
    assert generated_key not in json.dumps(info)
    assert captured["api_key"] not in json.dumps(status)
    assert bridge["token"] not in json.dumps(status)
    assert "api_key" not in captured["runtime_text"]

    log_text = ui_log_path(tmp_path).read_text(encoding="utf-8")
    assert "本地工作台启动" in log_text
    assert "本地工作台已停止" in log_text
    assert generated_key not in log_text
    assert bridge["token"] not in log_text


def test_run_ui_works_without_env_template_and_does_not_create_env(tmp_path):
    db_path = tmp_path / "ui.db"
    env = {"REPOGUARD_DB_PATH": str(db_path)}
    seen: dict[str, object] = {}

    def fake_runner(api, *, host, port, log_level):
        seen["ui_enabled"] = api.state.ui_enabled
        seen["store_backend"] = api.state.store.backend
        seen["port"] = port
        api.state.store.close()

    info = run_ui(
        host="127.0.0.1",
        port=_free_port(),
        log_level="warning",
        open_browser=False,
        project_root=tmp_path,
        environ=env,
        server_runner=fake_runner,
    )
    assert seen["ui_enabled"] is True
    assert seen["store_backend"] == "sqlite"
    assert seen["port"] == info["port"]
    assert not (tmp_path / ".env").exists()
    assert not ui_runtime_path(tmp_path).exists()
    assert not ide_bridge_path(tmp_path).exists()


def test_run_ui_logs_port_fallback_without_secrets(tmp_path):
    _write_template(tmp_path)
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        occupied = int(blocker.getsockname()[1])
        seen: dict[str, int] = {}

        def fake_runner(api, *, host, port, log_level):
            seen["port"] = port
            api.state.store.close()

        info = run_ui(
            host="127.0.0.1",
            port=occupied,
            open_browser=False,
            project_root=tmp_path,
            environ={"REPOGUARD_DB_PATH": str(tmp_path / "ui.db")},
            server_runner=fake_runner,
        )
    assert seen["port"] == info["port"] != occupied
    logs = ui_log_path(tmp_path).read_text(encoding="utf-8")
    assert "已改用" in logs
    generated_key = next(
        line.split("=", 1)[1]
        for line in (tmp_path / ".env").read_text(encoding="utf-8").splitlines()
        if line.startswith("REPOGUARD_API_KEY=")
    )
    assert generated_key not in logs


def test_wait_for_ui_ready_checks_health_endpoint_and_browser_opener(monkeypatch):
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 接口
            if self.path == "/health":
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):  # noqa: A002 - 静默测试服务日志
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}/"
        assert wait_for_ui_ready(base, timeout_s=2.0) is True
        stopped = threading.Event()
        stopped.set()
        assert wait_for_ui_ready(base, timeout_s=1.0, stop_event=stopped) is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as server_sock:
        server_sock.bind(("127.0.0.1", 0))
        server_sock.listen(1)
        port = int(server_sock.getsockname()[1])
        assert wait_for_ui_port(f"http://127.0.0.1:{port}/", timeout_s=1.0) is True

    stopped = threading.Event()
    stopped.set()
    assert (
        wait_for_ui_port(
            f"http://127.0.0.1:{port}/",
            timeout_s=1.0,
            stop_event=stopped,
        )
        is False
    )

    monkeypatch.setattr(
        launcher,
        "wait_for_ui_ready",
        lambda url, timeout_s=15.0, stop_event=None: True,
    )
    called = threading.Event()
    opened: list[str] = []

    def opener(url: str) -> None:
        opened.append(url)
        called.set()

    launcher._open_browser_async("http://127.0.0.1:8123/", threading.Event(), opener)
    assert called.wait(1.0)
    assert opened == ["http://127.0.0.1:8123/"]


def test_runtime_cleanup_does_not_remove_other_instance_file(tmp_path):
    path = ui_runtime_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid() + 100000}), encoding="utf-8")
    launcher._cleanup_runtime_info(tmp_path)
    assert path.exists()
    path.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    launcher._cleanup_runtime_info(tmp_path)
    assert not path.exists()


def test_ide_bridge_descriptor_cleanup_respects_pid(tmp_path):
    path = ide_bridge_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid() + 100000, "token": "other"}), encoding="utf-8")
    launcher._cleanup_ide_bridge_descriptor(tmp_path)
    assert path.exists()
    path.write_text(json.dumps({"pid": os.getpid(), "token": "own"}), encoding="utf-8")
    launcher._cleanup_ide_bridge_descriptor(tmp_path)
    assert not path.exists()


def test_log_sanitizer_and_tail_limits(tmp_path):
    line = (
        "api_key=super-secret-value token: tok-123 "
        "ghp_1234567890abcdefghij Authorization: BearerXYZ "
        "Authorization: Bearer spaced-secret-token "
        "-----BEGIN PRIVATE KEY-----abc-----END PRIVATE KEY-----"
    )
    sanitized = sanitize_ui_log_line(line)
    assert "super-secret-value" not in sanitized
    assert "tok-123" not in sanitized
    assert "ghp_1234567890abcdefghij" not in sanitized
    assert "BearerXYZ" not in sanitized
    assert "spaced-secret-token" not in sanitized
    assert "PRIVATE KEY" not in sanitized or "[private key redacted]" in sanitized
    assert "[redacted]" in sanitized

    log_path = ui_log_path(tmp_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        "\n".join(f"line-{index} api_key=secret-{index}" for index in range(600)) + "\n",
        encoding="utf-8",
    )
    tail = read_ui_log_tail(5, project_root=tmp_path)
    assert len(tail) == 5
    assert tail[-1].startswith("line-599")
    assert all("secret-" not in item for item in tail)
    capped = read_ui_log_tail(9999, project_root=tmp_path)
    assert len(capped) == 500
    assert read_ui_log_tail(10, project_root=tmp_path / "missing") == []
    assert sanitize_ui_log_line("line one\nline two") == "line one line two"


def test_cli_ui_help_delegates_and_rejects_remote_host(monkeypatch):
    runner = CliRunner()
    help_result = runner.invoke(cli_app, ["ui", "--help"])
    assert help_result.exit_code == 0, help_result.output
    assert "--no-browser" in help_result.output
    assert "--port" in help_result.output
    assert "本地图形工作台" in help_result.output

    remote = runner.invoke(cli_app, ["ui", "--host", "0.0.0.0"])
    assert remote.exit_code == 2
    assert "回环地址" in remote.output

    calls: list[dict[str, object]] = []

    def fake_run_ui(**kwargs):
        calls.append(kwargs)
        return {}

    monkeypatch.setattr(launcher, "run_ui", fake_run_ui)
    result = runner.invoke(
        cli_app,
        ["ui", "--host", "localhost", "--port", "8123", "--log-level", "debug", "--no-browser"],
    )
    assert result.exit_code == 0, result.output
    assert calls == [
        {
            "host": "localhost",
            "port": 8123,
            "log_level": "debug",
            "open_browser": False,
        }
    ]


def test_one_click_start_scripts_exist_and_invoke_ui():
    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    sh = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert "-m repoguard ui" in bat
    assert "-m repoguard ui" in sh
    assert "PYTHONUTF8" in bat
    assert "PYTHONUTF8" in sh
    assert ".venv" in bat
    assert ".venv" in sh
    assert sh.startswith("#!/usr/bin/env bash")
