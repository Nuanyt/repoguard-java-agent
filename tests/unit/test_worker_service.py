"""P2 Worker 服务管理：白名单命令、状态机、进程树停止、配置预检、脱敏与 API。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.ui import services
from repoguard.ui.services import WorkerServiceError, WorkerServiceManager
from repoguard.webhook.jobs import InMemoryJobQueue
from repoguard.webhook.receipts import WebhookJob

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SECRET_PAT = "ghp_worker_hidden_pat_value_abcdef123456"
SECRET_WEBHOOK = "whsec_worker_hidden_secret_value_123456"
SECRET_API = "ui-api-secret-hidden"


class FakeProcess:
    def __init__(self, pid: int = 4242, *, wait_raises: bool = False) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls = 0
        self.wait_raises = wait_raises

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminate_calls += 1
        if not self.wait_raises:
            self.returncode = 0

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self.wait_raises:
            raise subprocess.TimeoutExpired("worker", timeout)
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.kill_calls += 1
        self.returncode = -9


def _key_file(tmp_path: Path) -> Path:
    path = tmp_path / "worker-app-key.pem"
    path.write_text("-----BEGIN PRIVATE KEY-----\nnot-a-real-key\n-----END PRIVATE KEY-----\n", encoding="utf-8")
    return path


def _settings(tmp_path: Path, **overrides) -> ApiSettings:
    values = {
        "host": "127.0.0.1",
        "db_path": str(tmp_path / "worker.db"),
        "github_app_id": "12345",
        "github_private_key_path": str(_key_file(tmp_path)),
        "github_allowed_repos": ("demo/private",),
        "github_worker_poll_interval_s": 7.5,
        "github_pat": SECRET_PAT,
        "github_webhook_secret": SECRET_WEBHOOK,
    }
    values.update(overrides)
    return ApiSettings(**values)


class SpawnRecorder:
    def __init__(self, pid_start: int = 5000, *, wait_raises: bool = False) -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.processes: list[FakeProcess] = []
        self.pid_start = pid_start
        self.wait_raises = wait_raises

    def __call__(self, command, **kwargs):
        self.calls.append((list(command), dict(kwargs)))
        process = FakeProcess(self.pid_start + len(self.calls), wait_raises=self.wait_raises)
        self.processes.append(process)
        return process


def _manager(tmp_path: Path, spawn: SpawnRecorder | None = None, **overrides) -> tuple[WorkerServiceManager, SpawnRecorder]:
    recorder = spawn or SpawnRecorder()
    manager = WorkerServiceManager(
        _settings(tmp_path, **overrides),
        tmp_path,
        spawn_factory=recorder,
        environ={"SECRET_FOR_CHILD": "child-only-value", "GITHUB_WEBHOOK_SECRET": SECRET_WEBHOOK},
        stop_timeout_s=0.05,
    )
    return manager, recorder


def test_worker_start_command_env_and_state_machine(tmp_path):
    manager, spawn = _manager(tmp_path)
    initial = manager.status()
    assert initial["service"] == "worker"
    assert initial["allowed_services"] == ["worker"]
    assert initial["state"] == "stopped"
    assert initial["running"] is False
    assert initial["ready"] is True
    assert initial["missing_config"] == []
    assert initial["config"] == {
        "github_app_configured": True,
        "allowlist_size": 1,
        "db_configured": True,
        "webhook_configured": True,
    }

    started = manager.start()
    assert started["state"] == "running"
    assert started["running"] is True
    assert started["pid"] == 5001
    assert started["ready"] is True
    assert [item["state"] for item in started["state_history"]][-2:] == ["starting", "running"]
    assert len(spawn.calls) == 1
    command, kwargs = spawn.calls[0]
    assert command == [sys.executable, "-m", "repoguard", "worker", "--poll-interval", "7.5"]
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == str(tmp_path)
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.STDOUT
    assert kwargs["stdout"] is not None
    assert kwargs["env"]["PYTHONUTF8"] == "1"
    assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
    assert kwargs["env"]["SECRET_FOR_CHILD"] == "child-only-value"
    if os.name == "nt":
        assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        assert kwargs["start_new_session"] is True

    runtime = tmp_path / ".repoguard" / "run" / "worker.json"
    assert runtime.is_file()
    runtime_payload = json.loads(runtime.read_text(encoding="utf-8"))
    assert runtime_payload["state"] == "running"
    assert runtime_payload["pid"] == 5001
    assert runtime_payload["managed_by_ui"] is True
    assert runtime_payload["log_path"] == ".repoguard/logs/worker.log"

    # 重复启动受保护，不创建第二个进程。
    duplicate = manager.start()
    assert duplicate["state"] == "running"
    assert duplicate["pid"] == 5001
    assert len(spawn.calls) == 1

    # 日志/状态/runtime 不泄漏环境中的密钥值。
    state_dump = json.dumps(manager.status(), ensure_ascii=False)
    runtime_dump = runtime.read_text(encoding="utf-8")
    logs = manager.logs(tail=50)
    logs_dump = json.dumps(logs, ensure_ascii=False)
    for dump in (state_dump, runtime_dump, logs_dump):
        assert SECRET_PAT not in dump
        assert SECRET_WEBHOOK not in dump
        assert "child-only-value" not in dump
    assert logs["path"] == ".repoguard/logs/worker.log"
    assert any("受管 Worker 已启动" in line for line in logs["lines"])
    ui_log = (tmp_path / ".repoguard" / "logs" / "ui.log").read_text(encoding="utf-8")
    assert SECRET_PAT not in ui_log and SECRET_WEBHOOK not in ui_log

    stopped = manager.stop()
    assert stopped["state"] == "stopped"
    assert stopped["running"] is False
    assert stopped["pid"] is None
    assert stopped["exit_code"] == 0
    assert spawn.processes[0].terminate_calls == 1
    assert spawn.processes[0].kill_calls == 0
    assert stopped["state_history"][-1]["state"] == "stopped"
    runtime_payload = json.loads(runtime.read_text(encoding="utf-8"))
    assert runtime_payload["state"] == "stopped"
    assert runtime_payload["pid"] is None
    assert any("受管 Worker 已停止" in line for line in manager.logs()["lines"])


def test_worker_restart_and_abnormal_exit_error_state(tmp_path):
    manager, spawn = _manager(tmp_path)
    started = manager.start()
    first_pid = started["pid"]
    restarted = manager.restart()
    assert restarted["state"] == "running"
    assert restarted["pid"] == first_pid + 1
    assert len(spawn.calls) == 2
    assert spawn.processes[0].terminate_calls == 1
    assert spawn.processes[1].terminate_calls == 0

    # 模拟子进程异常退出。
    spawn.processes[1].returncode = 7
    errored = manager.status()
    assert errored["state"] == "error"
    assert errored["running"] is False
    assert errored["pid"] is None
    assert errored["exit_code"] == 7
    assert errored["last_error"] == "Worker 进程异常退出（退出码 7）"
    assert errored["error_summary"] == errored["last_error"]
    runtime_payload = json.loads((tmp_path / ".repoguard" / "run" / "worker.json").read_text(encoding="utf-8"))
    assert runtime_payload["state"] == "error"
    assert runtime_payload["exit_code"] == 7
    assert SECRET_PAT not in json.dumps(runtime_payload, ensure_ascii=False)

    # error 状态下可重新启动并清理旧错误。
    recovered = manager.start()
    assert recovered["state"] == "running"
    assert recovered["last_error"] is None
    assert recovered["exit_code"] is None
    assert len(spawn.calls) == 3


def test_worker_pre_start_config_check_and_missing_values(tmp_path):
    missing_key = tmp_path / "missing-key.pem"
    manager, spawn = _manager(
        tmp_path,
        github_app_id=None,
        github_private_key_path=str(missing_key),
        github_allowed_repos=(),
    )
    status = manager.status()
    assert status["ready"] is False
    assert status["state"] == "stopped"
    assert status["missing_config"] == [
        "REPOGUARD_GITHUB_APP_ID",
        "REPOGUARD_GITHUB_PRIVATE_KEY_PATH (不可读)",
        "REPOGUARD_GITHUB_ALLOWED_REPOS",
    ]
    with pytest.raises(WorkerServiceError) as exc_info:
        manager.start()
    exc = exc_info.value
    assert exc.code == "WORKER_CONFIG_MISSING"
    assert exc.status_code == 409
    assert set(exc.details["missing"]) == {
        "REPOGUARD_GITHUB_APP_ID",
        "REPOGUARD_GITHUB_PRIVATE_KEY_PATH (不可读)",
        "REPOGUARD_GITHUB_ALLOWED_REPOS",
    }
    assert spawn.calls == []
    after = manager.status()
    assert after["state"] == "error"
    assert after["running"] is False
    assert after["last_error"] == "Worker 启动前配置检查未通过"
    runtime_payload = json.loads((tmp_path / ".repoguard" / "run" / "worker.json").read_text(encoding="utf-8"))
    assert runtime_payload["state"] == "error"
    assert runtime_payload["last_error"] == "Worker 启动前配置检查未通过"

    # DB 路径父级是文件时也会被预检拦截。
    not_a_dir = tmp_path / "db-parent-file"
    not_a_dir.write_text("file", encoding="utf-8")
    db_manager, db_spawn = _manager(tmp_path, db_path=str(not_a_dir / "x.db"))
    assert db_manager.missing_config() == ["REPOGUARD_DB_PATH (目录不可用)"]
    with pytest.raises(WorkerServiceError):
        db_manager.start()
    assert db_spawn.calls == []


def test_worker_spawn_failure_is_sanitized_and_returns_error(tmp_path):
    def broken_spawn(command, **kwargs):
        raise OSError("failed at /private/secret/path token=leaked-value")

    manager = WorkerServiceManager(
        _settings(tmp_path),
        tmp_path,
        spawn_factory=broken_spawn,
        environ={},
        stop_timeout_s=0.05,
    )
    with pytest.raises(WorkerServiceError) as exc_info:
        manager.start()
    assert exc_info.value.code == "WORKER_START_FAILED"
    assert exc_info.value.status_code == 500
    assert "leaked-value" not in str(exc_info.value)
    assert "/private/secret/path" not in str(exc_info.value)
    status = manager.status()
    assert status["state"] == "error"
    assert status["last_error"] == "Worker 子进程启动失败"
    assert status["pid"] is None
    runtime_dump = (tmp_path / ".repoguard" / "run" / "worker.json").read_text(encoding="utf-8")
    assert "leaked-value" not in runtime_dump
    assert SECRET_PAT not in runtime_dump


def test_worker_stop_uses_process_tree_kill_when_graceful_times_out(tmp_path, monkeypatch):
    recorder = SpawnRecorder(wait_raises=True)
    manager, spawn = _manager(tmp_path, spawn=recorder)
    started = manager.start()
    pid = started["pid"]
    assert pid == 5001
    monkeypatch.setattr(services, "_pid_alive", lambda value: True if value == pid else False)

    killed: list[dict] = []
    if os.name == "nt":
        def fake_run(command, **kwargs):
            killed.append({"command": list(command), **kwargs})
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(services.subprocess, "run", fake_run)
    else:
        monkeypatch.setattr(services.os, "getpgid", lambda value: value + 100)
        monkeypatch.setattr(services.os, "killpg", lambda pgid, sig: killed.append({"pgid": pgid, "sig": sig}))

    stopped = manager.stop()
    assert stopped["state"] == "stopped"
    assert stopped["exit_code"] == -9
    assert spawn.processes[0].terminate_calls == 1
    assert spawn.processes[0].kill_calls == 1
    assert len(killed) == 1
    if os.name == "nt":
        assert killed[0]["command"] == ["taskkill", "/PID", str(pid), "/T", "/F"]
        assert killed[0]["shell"] is False
        assert killed[0]["check"] is False
    else:
        assert killed[0]["pgid"] == pid + 100
    assert json.loads((tmp_path / ".repoguard" / "run" / "worker.json").read_text(encoding="utf-8"))["state"] == "stopped"


def test_worker_runtime_and_logs_are_sanitized_on_load_and_read(tmp_path):
    run_dir = tmp_path / ".repoguard" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "worker.json").write_text(
        json.dumps(
            {
                "service": "worker",
                "state": "error",
                "last_error": f"failed with token={SECRET_PAT} and api_key={SECRET_API}",
                "exit_code": 2,
            }
        ),
        encoding="utf-8",
    )
    manager = WorkerServiceManager(_settings(tmp_path), tmp_path, environ={})
    status = manager.status()
    assert status["state"] == "error"
    assert status["exit_code"] == 2
    dumped = json.dumps(status, ensure_ascii=False)
    assert SECRET_PAT not in dumped
    assert SECRET_API not in dumped
    assert "token=[redacted]" in status["last_error"]

    log_path = tmp_path / ".repoguard" / "logs" / "worker.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"line1 token={SECRET_PAT}\n"
        f"line2 Authorization: Bearer {SECRET_PAT}\n"
        f"line3 api_key={SECRET_API}\n"
        "line4 normal\n",
        encoding="utf-8",
    )
    logs = manager.logs(tail=10)
    assert logs["service"] == "worker"
    assert logs["path"] == ".repoguard/logs/worker.log"
    assert logs["tail"] == 10
    joined = "\n".join(logs["lines"])
    assert SECRET_PAT not in joined
    assert SECRET_API not in joined
    assert "line4 normal" in joined
    assert any("[redacted]" in line for line in logs["lines"])
    assert manager.logs(tail=2)["lines"] == logs["lines"][-2:]
    assert manager.logs(tail=999)["tail"] == 500
    assert manager.logs(tail="bad")["tail"] == 200  # type: ignore[arg-type]


def _ui_client(tmp_path: Path, settings: ApiSettings, **kwargs) -> tuple[TestClient, object]:
    app = create_app(
        settings,
        store=InMemoryReviewStore(),
        enable_ui=True,
        project_root=tmp_path,
        environ={},
        **kwargs,
    )
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _error(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    return body["error"]


def test_worker_service_routes_auth_lifecycle_and_only_whitelisted_worker(tmp_path):
    settings = _settings(tmp_path, api_key=SECRET_API)
    client, app = _ui_client(tmp_path, settings)
    recorder = SpawnRecorder()
    try:
        assert client.get("/ui/api/services").status_code in (401, 403)
        assert client.post("/ui/api/services/worker/start").status_code in (401, 403)

        listed = client.get("/ui/api/services", headers=UI_HEADERS)
        assert listed.status_code == 200, listed.text
        assert listed.headers["cache-control"] == "no-store"
        listed_body = listed.json()
        assert listed_body["allowed"] == ["worker"]
        assert [item["id"] for item in listed_body["services"]] == ["worker"]
        assert listed_body["services"][0]["status"]["state"] == "stopped"
        assert SECRET_PAT not in listed.text and SECRET_WEBHOOK not in listed.text

        status_resp = client.get("/ui/api/services/worker/status", headers=UI_HEADERS)
        assert status_resp.status_code == 200
        assert status_resp.headers["cache-control"] == "no-store"
        assert status_resp.json()["state"] == "stopped"
        assert status_resp.json()["ready"] is True
        assert SECRET_PAT not in status_resp.text

        app.state.worker_manager._spawn_factory = recorder
        app.state.worker_manager.stop_timeout_s = 0.05

        started = client.post("/ui/api/services/worker/start", headers=UI_HEADERS)
        assert started.status_code == 200, started.text
        assert started.headers["cache-control"] == "no-store"
        started_body = started.json()
        assert started_body["state"] == "running"
        assert started_body["pid"] == 5001
        assert len(recorder.calls) == 1
        assert recorder.calls[0][1]["shell"] is False
        assert SECRET_PAT not in started.text

        duplicate = client.post("/ui/api/services/worker/start", headers=UI_HEADERS)
        assert duplicate.status_code == 200
        assert duplicate.json()["pid"] == 5001
        assert len(recorder.calls) == 1

        logs = client.get("/ui/api/services/worker/logs", params={"tail": 20}, headers=UI_HEADERS)
        assert logs.status_code == 200, logs.text
        assert logs.headers["cache-control"] == "no-store"
        logs_body = logs.json()
        assert logs_body["service"] == "worker"
        assert any("受管 Worker 已启动" in line for line in logs_body["lines"])
        assert SECRET_PAT not in logs.text and SECRET_WEBHOOK not in logs.text

        restarted = client.post("/ui/api/services/worker/restart", headers=UI_HEADERS)
        assert restarted.status_code == 200, restarted.text
        assert restarted.json()["state"] == "running"
        assert restarted.json()["pid"] == 5002
        assert len(recorder.calls) == 2

        stopped = client.post("/ui/api/services/worker/stop", headers=UI_HEADERS)
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["state"] == "stopped"
        assert stopped.json()["pid"] is None

        for path, method in (
            ("/ui/api/services/other/status", "get"),
            ("/ui/api/services/other/start", "post"),
            ("/ui/api/services/worker/run", "post"),
            ("/ui/api/services/worker/exec", "post"),
        ):
            response = getattr(client, method)(path, headers=UI_HEADERS)
            assert response.status_code == 404, (path, response.text)
        assert recorder.calls[-1][0][:4] == [sys.executable, "-m", "repoguard", "worker"]

        # 只有允许的服务名出现在状态中，不能通过请求体注入任意服务/命令。
        injected = client.post(
            "/ui/api/services/worker/start",
            headers=UI_HEADERS,
            json={"service": "other", "command": "calc.exe"},
        )
        assert injected.status_code in (200, 400, 422)
        if injected.status_code == 200:
            assert injected.json()["service"] == "worker"
            assert all(call[0][:4] == [sys.executable, "-m", "repoguard", "worker"] for call in recorder.calls)
    finally:
        manager = getattr(app.state, "worker_manager", None)
        if manager is not None and manager.status().get("state") in ("running", "starting"):
            manager.stop()
        client.close()


def test_worker_route_start_missing_config_returns_409_without_spawning(tmp_path):
    settings = _settings(
        tmp_path,
        api_key=SECRET_API,
        github_app_id=None,
        github_allowed_repos=(),
    )
    client, app = _ui_client(tmp_path, settings)
    recorder = SpawnRecorder()
    app.state.worker_manager._spawn_factory = recorder
    try:
        response = client.post("/ui/api/services/worker/start", headers=UI_HEADERS)
        assert response.status_code == 409, response.text
        error = _error(response)
        assert error["code"] == "WORKER_CONFIG_MISSING"
        assert "REPOGUARD_GITHUB_APP_ID" in error["details"]["missing"]
        assert "REPOGUARD_GITHUB_ALLOWED_REPOS" in error["details"]["missing"]
        assert recorder.calls == []
        assert SECRET_PAT not in response.text
        status_resp = client.get("/ui/api/services/worker/status", headers=UI_HEADERS)
        assert status_resp.json()["state"] == "error"
        assert status_resp.json()["running"] is False
    finally:
        client.close()


def test_jobs_api_pagination_filters_aliases_and_error_sanitization(tmp_path):
    queue = InMemoryJobQueue()
    settings = _settings(tmp_path, api_key=SECRET_API)
    client, app = _ui_client(tmp_path, settings, job_queue=queue)
    try:
        for index in range(1, 4):
            created = queue.record(
                WebhookJob(
                    delivery_id=f"delivery-{index}",
                    idempotency_key=f"demo/private#10{index}@sha-{index}",
                    repo="demo/private",
                    pr_number=100 + index,
                    head_sha=("a" * 39) + str(index),
                    base_sha="b" * 40,
                    action="synchronize",
                    installation_id=42,
                    sender_login="tester",
                    received_at="2025-01-01T00:00:00Z",
                )
            )
            assert created is True

        assert client.get("/ui/api/jobs").status_code in (401, 403)
        job2 = queue.claim("worker-1")  # claim oldest job (id=1) -> running
        assert job2 is not None and job2.id == 1
        queue.mark_failed(2, f"failed token={SECRET_PAT} Authorization: Bearer {SECRET_WEBHOOK}")

        response = client.get("/ui/api/jobs", params={"limit": 2, "offset": 1}, headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["total"] == 3
        assert body["limit"] == 2
        assert body["offset"] == 1
        assert body["status"] is None
        assert body["counts"] == {"queued": 1, "running": 1, "failed": 1}
        assert [item["id"] for item in body["items"]] == [2, 3]
        assert body["items"][0]["status"] == "failed"
        assert SECRET_PAT not in response.text and SECRET_WEBHOOK not in response.text
        assert "[redacted]" in body["items"][0]["last_error"]

        filtered = client.get("/ui/api/jobs", params={"status": "queued"}, headers=UI_HEADERS)
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1
        assert [item["id"] for item in filtered.json()["items"]] == [3]

        for alias in ("/ui/api/queue/jobs", "/ui/api/services/worker/jobs"):
            alias_resp = client.get(alias, params={"status": "failed"}, headers=UI_HEADERS)
            assert alias_resp.status_code == 200, (alias, alias_resp.text)
            assert alias_resp.headers["cache-control"] == "no-store"
            assert alias_resp.json()["total"] == 1
            assert SECRET_PAT not in alias_resp.text

        invalid_status = client.get("/ui/api/jobs", params={"status": "bogus"}, headers=UI_HEADERS)
        assert invalid_status.status_code == 422, invalid_status.text
        assert _error(invalid_status)["code"] == "INVALID_JOB_STATUS"

        bad_limit = client.get("/ui/api/jobs", params={"limit": 0}, headers=UI_HEADERS)
        assert bad_limit.status_code in (400, 422)

        status_payload = client.get("/ui/api/status", headers=UI_HEADERS).json()
        assert status_payload["worker"]["managed_by_ui"] is True
        assert status_payload["worker"]["allowed_services"] == ["worker"]
        assert status_payload["worker"]["state"] == "stopped"
        assert status_payload["queue"]["available"] is False
        assert status_payload["queue"]["state"] == "unavailable"
        assert SECRET_PAT not in json.dumps(status_payload, ensure_ascii=False)
    finally:
        client.close()


def test_worker_manager_signature_does_not_accept_user_command(tmp_path):
    import inspect

    manager, _ = _manager(tmp_path)
    assert list(inspect.signature(manager.start).parameters) == []
    assert list(inspect.signature(manager.stop).parameters) == []
    assert list(inspect.signature(manager.restart).parameters) == []
    assert services.ALLOWED_SERVICES == ("worker",)
