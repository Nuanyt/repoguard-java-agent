"""P2 可选后台服务管理：仅托管 ``worker``，固定命令参数与进程树停止。

安全边界：
- 仅允许白名单服务 ``worker``；使用当前 Python 解释器 ``-m repoguard worker``，
  ``shell=False``，不拼接用户命令；
- 运行状态/日志仅包含脱敏摘要，不记录环境变量、密钥或源码；
- 停止时先优雅终止再仅按已记录 PID 终止进程树，不按名称杀无关进程；
- 启动前检查 GitHub App ID/私钥路径可读/allowlist/SQLite 配置，并防止重复托管。
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from ..api.app import ApiError
from ..api.config import ApiSettings
from ..storage import StorageError
from ..webhook.jobs import JOB_STATUSES
from .logging import append_ui_log, sanitize_ui_log_line
from .paths import project_runtime_root, ui_run_dir

ALLOWED_SERVICES = ("worker",)
WORKER_RUNTIME_FILENAME = "worker.json"
WORKER_LOG_FILENAME = "worker.log"
_WORKER_STATES = ("stopped", "starting", "running", "stopping", "error")


class WorkerServiceError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _atomic_write_private(path: Path, payload: Mapping[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temp_path = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        temp_path.write_text(content, encoding="utf-8")
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        os.replace(temp_path, path)
    except OSError:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass


class WorkerServiceManager:
    """管理单一受管 Worker 子进程的状态机、运行描述、日志与配置预检。"""

    def __init__(
        self,
        settings: ApiSettings,
        project_root: str | Path | None = None,
        *,
        settings_provider: Callable[[], ApiSettings] | None = None,
        spawn_factory: Callable[..., Any] | None = None,
        environ: Mapping[str, str] | None = None,
        stop_timeout_s: float = 5.0,
        environ_provider: Callable[[], Mapping[str, str]] | None = None,
    ) -> None:
        self.project_root = Path(project_root) if project_root is not None else Path.cwd()
        self._settings = settings
        self._settings_provider = settings_provider
        self._environ_provider = environ_provider
        self._environ = environ
        self._spawn_factory = spawn_factory
        self.stop_timeout_s = float(stop_timeout_s)
        self.runtime_path = ui_run_dir(self.project_root) / WORKER_RUNTIME_FILENAME
        self.log_path = project_runtime_root(self.project_root) / "logs" / WORKER_LOG_FILENAME
        self._lock = threading.RLock()
        self._process: Any | None = None
        self._state = "stopped"
        self._pid: int | None = None
        self._external_pid: int | None = None
        self._started_at: str | None = None
        self._stopped_at: str | None = None
        self._updated_at: str | None = None
        self._exit_code: int | None = None
        self._last_error: str | None = None
        self._log_handle: Any = None
        self._state_history: list[dict[str, str]] = []
        self._load_runtime()

    # ------------------------------------------------------------------ 基础
    def _current_settings(self) -> ApiSettings:
        if self._settings_provider is not None:
            try:
                candidate = self._settings_provider()
                if isinstance(candidate, ApiSettings):
                    return candidate
            except Exception:  # noqa: BLE001 - 回退到启动时配置
                pass
        return self._settings

    def _transition(self, state: str) -> None:
        if state not in _WORKER_STATES:
            raise ValueError(f"invalid worker state: {state}")
        self._state = state
        self._updated_at = _utc_now_iso()
        self._state_history.append({"state": state, "at": self._updated_at})
        if len(self._state_history) > 50:
            self._state_history = self._state_history[-50:]

    def _load_runtime(self) -> None:
        if not self.runtime_path.is_file():
            return
        try:
            payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        state = payload.get("state")
        pid = payload.get("pid") if isinstance(payload.get("pid"), int) else None
        self._started_at = payload.get("started_at") if isinstance(payload.get("started_at"), str) else None
        self._stopped_at = payload.get("stopped_at") if isinstance(payload.get("stopped_at"), str) else None
        self._updated_at = payload.get("updated_at") if isinstance(payload.get("updated_at"), str) else None
        self._exit_code = payload.get("exit_code") if isinstance(payload.get("exit_code"), int) else None
        raw_error = payload.get("last_error") or payload.get("error_summary")
        if isinstance(raw_error, str):
            self._last_error = sanitize_ui_log_line(raw_error)[:300]
        if state in ("running", "starting") and pid is not None and _pid_alive(pid):
            self._state = "running"
            self._pid = pid
            self._external_pid = pid
        elif state in _WORKER_STATES:
            self._state = "stopped" if state in ("starting", "running", "stopping") else state
            self._pid = None

    def _relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.project_root).as_posix()
        except ValueError:
            return path.as_posix()

    def _write_runtime(self) -> None:
        payload = {
            "service": "worker",
            "managed_by_ui": True,
            "state": self._state,
            "pid": self._pid,
            "started_at": self._started_at,
            "stopped_at": self._stopped_at,
            "updated_at": self._updated_at or _utc_now_iso(),
            "exit_code": self._exit_code,
            "last_error": self._last_error,
            "error_summary": self._last_error,
            "log_path": self._relative(self.log_path),
            "runtime_path": self._relative(self.runtime_path),
            "poll_interval_s": float(self._current_settings().github_worker_poll_interval_s),
        }
        _atomic_write_private(self.runtime_path, payload)

    def _log_summary(self, message: str) -> None:
        append_ui_log(message, project_root=self.project_root)
        safe = sanitize_ui_log_line(message)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(f"{_utc_now_iso()} [ui] {safe}\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ 预检与命令
    def missing_config(self, settings: ApiSettings | None = None) -> list[str]:
        current = settings if settings is not None else self._current_settings()
        missing: list[str] = []
        if not current.github_app_id:
            missing.append("REPOGUARD_GITHUB_APP_ID")
        key_path = current.github_private_key_path
        if not key_path:
            missing.append("REPOGUARD_GITHUB_PRIVATE_KEY_PATH")
        else:
            try:
                resolved = Path(key_path).expanduser()
                readable = resolved.is_file() and os.access(resolved, os.R_OK)
            except OSError:
                readable = False
            if not readable:
                missing.append("REPOGUARD_GITHUB_PRIVATE_KEY_PATH (不可读)")
        if not current.github_allowed_repos:
            missing.append("REPOGUARD_GITHUB_ALLOWED_REPOS")
        db_path = current.db_path
        if not db_path or not str(db_path).strip():
            missing.append("REPOGUARD_DB_PATH")
        else:
            parent = Path(db_path).expanduser().parent
            try:
                if parent.exists() and not parent.is_dir():
                    missing.append("REPOGUARD_DB_PATH (目录不可用)")
            except OSError:
                missing.append("REPOGUARD_DB_PATH (不可访问)")
        return missing

    def _worker_command(self, settings: ApiSettings) -> list[str]:
        interval = float(settings.github_worker_poll_interval_s)
        if interval <= 0:
            interval = 5.0
        return [
            sys.executable,
            "-m",
            "repoguard",
            "worker",
            "--poll-interval",
            f"{interval:g}",
        ]

    def _worker_env(self) -> dict[str, str]:
        base = dict(os.environ if self._environ is None else self._environ)
        if self._environ_provider is not None:
            try:
                extra = self._environ_provider()
                if isinstance(extra, Mapping):
                    for key, value in extra.items():
                        if isinstance(key, str) and isinstance(value, str) and value.strip():
                            # 进程环境变量优先，但 .env 中缺失的 DB/GitHub/LLM 配置需要传入子进程。
                            base.setdefault(key, value)
            except Exception:  # noqa: BLE001
                pass
        base["PYTHONUTF8"] = "1"
        base["PYTHONIOENCODING"] = "utf-8"
        base["PYTHONUNBUFFERED"] = "1"
        return base

    def _is_alive(self) -> bool:
        self._poll_locked()
        if self._state in ("starting", "running", "stopping"):
            return True
        if self._external_pid is not None and _pid_alive(self._external_pid):
            return True
        return False

    def _poll_locked(self) -> None:
        if self._process is not None:
            try:
                code = self._process.poll()
            except Exception:  # noqa: BLE001
                code = None
            if code is not None:
                self._exit_code = int(code) if isinstance(code, int) else None
                self._process = None
                self._close_log_handle()
                self._pid = None
                self._stopped_at = _utc_now_iso()
                if self._state == "stopping":
                    self._transition("stopped")
                elif self._exit_code not in (None, 0):
                    self._last_error = f"Worker 进程异常退出（退出码 {self._exit_code}）"
                    self._transition("error")
                else:
                    self._transition("stopped")
                self._write_runtime()
                return
            if self._state == "starting":
                self._transition("running")
                self._write_runtime()
            return
        if self._external_pid is not None:
            if not _pid_alive(self._external_pid):
                self._external_pid = None
                self._pid = None
                self._stopped_at = _utc_now_iso()
                if self._state not in ("stopped", "error"):
                    self._transition("stopped")
                self._write_runtime()

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._poll_locked()
            settings = self._current_settings()
            missing = self.missing_config(settings)
            running = self._state in ("starting", "running", "stopping")
            payload = {
                "service": "worker",
                "allowed_services": list(ALLOWED_SERVICES),
                "managed_by_ui": True,
                "state": self._state,
                "running": running,
                "pid": self._pid,
                "started_at": self._started_at,
                "stopped_at": self._stopped_at,
                "updated_at": self._updated_at,
                "exit_code": self._exit_code,
                "last_error": self._last_error,
                "error_summary": self._last_error,
                "ready": not missing,
                "missing_config": missing,
                "poll_interval_s": float(settings.github_worker_poll_interval_s),
                "log_path": self._relative(self.log_path),
                "runtime_path": self._relative(self.runtime_path),
                "config": {
                    "github_app_configured": bool(settings.github_app_configured),
                    "allowlist_size": len(settings.github_allowed_repos),
                    "db_configured": bool(settings.db_path),
                    "webhook_configured": bool(settings.webhook_configured),
                },
                "state_history": list(self._state_history[-10:]),
            }
            return payload

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> dict[str, Any]:
        with self._lock:
            self._poll_locked()
            if self._state in ("starting", "running") or (
                self._external_pid is not None and _pid_alive(self._external_pid)
            ):
                return self.status()
            settings = self._current_settings()
            missing = self.missing_config(settings)
            if missing:
                self._last_error = "Worker 启动前配置检查未通过"
                self._transition("error")
                self._write_runtime()
                raise WorkerServiceError(
                    "WORKER_CONFIG_MISSING",
                    "Worker 启动前配置检查未通过，请先在设置中补齐：" + "、".join(missing),
                    status_code=409,
                    details={"missing": missing},
                )
            command = self._worker_command(settings)
            env = self._worker_env()
            log_path = self.log_path
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                self._log_handle = log_path.open("a", encoding="utf-8", newline="\n")
            except OSError as exc:
                self._last_error = "无法打开 Worker 日志文件"
                self._transition("error")
                self._write_runtime()
                raise WorkerServiceError("WORKER_LOG_UNAVAILABLE", "无法打开 Worker 日志文件", status_code=500) from exc
            self._exit_code = None
            self._last_error = None
            self._stopped_at = None
            self._started_at = _utc_now_iso()
            self._transition("starting")
            self._pid = None
            self._write_runtime()
            kwargs: dict[str, Any] = {
                "cwd": str(self.project_root),
                "env": env,
                "shell": False,
                "stdin": subprocess.DEVNULL,
                "stdout": self._log_handle,
                "stderr": subprocess.STDOUT,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                factory = self._spawn_factory or subprocess.Popen
                try:
                    process = factory(command, **kwargs)
                except TypeError as exc:
                    if "unexpected keyword" in str(exc):
                        process = factory(command)
                    else:
                        raise
            except Exception as exc:  # noqa: BLE001 - 启动失败不泄漏内部细节
                self._close_log_handle()
                self._last_error = "Worker 子进程启动失败"
                self._transition("error")
                self._write_runtime()
                self._log_summary("受管 Worker 启动失败")
                raise WorkerServiceError("WORKER_START_FAILED", "Worker 子进程启动失败", status_code=500) from exc
            self._process = process
            pid = getattr(process, "pid", None)
            self._pid = int(pid) if isinstance(pid, int) and pid > 0 else None
            self._external_pid = None
            self._transition("running")
            self._write_runtime()
            self._log_summary(f"受管 Worker 已启动（pid={self._pid}，轮询间隔 {settings.github_worker_poll_interval_s:g}s）")
            return self.status()

    def _close_log_handle(self) -> None:
        handle = self._log_handle
        self._log_handle = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    @staticmethod
    def _wait_process(process: Any, timeout: float) -> bool:
        """等待进程退出，返回是否已退出。"""
        wait = getattr(process, "wait", None)
        if callable(wait):
            try:
                wait(timeout=timeout)
                return True
            except subprocess.TimeoutExpired:
                return False
            except TypeError:
                pass
            except Exception:  # noqa: BLE001
                pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            poll = getattr(process, "poll", None)
            if callable(poll):
                try:
                    if poll() is not None:
                        return True
                except Exception:  # noqa: BLE001
                    return True
            time.sleep(0.05)
        poll = getattr(process, "poll", None)
        if callable(poll):
            try:
                return poll() is not None
            except Exception:  # noqa: BLE001
                return True
        return False

    def _kill_process_tree(self, pid: int, process: Any | None = None) -> None:
        if pid <= 0:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    shell=False,
                    check=False,
                    capture_output=True,
                    timeout=5.0,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        if process is not None:
            kill = getattr(process, "kill", None)
            if callable(kill):
                try:
                    kill()
                except Exception:  # noqa: BLE001
                    pass

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._poll_locked()
            process = self._process
            pid = self._pid or self._external_pid
            if process is None and (pid is None or not _pid_alive(pid)):
                if self._state not in ("stopped",):
                    self._transition("stopped")
                    self._stopped_at = _utc_now_iso()
                    self._pid = None
                    self._external_pid = None
                    self._write_runtime()
                return self.status()
            self._transition("stopping")
            self._write_runtime()
            if process is not None:
                terminate = getattr(process, "terminate", None)
                if callable(terminate):
                    try:
                        terminate()
                    except Exception:  # noqa: BLE001
                        pass
                exited = self._wait_process(process, self.stop_timeout_s)
                if not exited:
                    poll = getattr(process, "poll", None)
                    by_poll = None
                    if callable(poll):
                        try:
                            by_poll = poll()
                        except Exception:  # noqa: BLE001
                            by_poll = None
                    if by_poll is None:
                        if pid is not None and _pid_alive(pid):
                            self._kill_process_tree(pid, process)
                        self._wait_process(process, 2.0)
            elif pid is not None and _pid_alive(pid):
                self._kill_process_tree(pid, None)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and _pid_alive(pid):
                    time.sleep(0.05)
            code = None
            if process is not None:
                poll = getattr(process, "poll", None)
                if callable(poll):
                    try:
                        code = poll()
                    except Exception:  # noqa: BLE001
                        code = None
            if isinstance(code, int):
                self._exit_code = code
            self._process = None
            self._pid = None
            self._external_pid = None
            self._stopped_at = _utc_now_iso()
            self._exit_code = self._exit_code if self._exit_code is not None else 0
            self._last_error = None
            self._close_log_handle()
            self._transition("stopped")
            self._write_runtime()
            self._log_summary(f"受管 Worker 已停止（退出码 {self._exit_code}）")
            return self.status()

    def restart(self) -> dict[str, Any]:
        with self._lock:
            self._poll_locked()
            if self._state in ("starting", "running", "stopping") or (
                self._external_pid is not None and _pid_alive(self._external_pid)
            ):
                self.stop()
            else:
                self._last_error = None
            return self.start()

    # ------------------------------------------------------------------ 日志
    def logs(self, tail: int = 200) -> dict[str, Any]:
        if isinstance(tail, bool) or not isinstance(tail, int):
            tail = 200
        count = max(1, min(500, tail))
        lines: list[str] = []
        if self.log_path.is_file():
            try:
                with self.log_path.open("rb") as handle:
                    handle.seek(0, os.SEEK_END)
                    size = handle.tell()
                    handle.seek(max(0, size - 65536))
                    raw = handle.read().decode("utf-8", errors="replace")
            except OSError:
                raw = ""
            for line in raw.splitlines()[-count:]:
                cleaned = sanitize_ui_log_line(line)
                if len(cleaned) > 1000:
                    cleaned = cleaned[:1000] + "…"
                lines.append(cleaned)
        return {
            "service": "worker",
            "path": self._relative(self.log_path),
            "lines": lines,
            "tail": count,
            "truncated": len(lines) >= count,
        }


def _get_worker_manager(request: Request) -> WorkerServiceManager:
    manager = getattr(request.app.state, "worker_manager", None)
    if not isinstance(manager, WorkerServiceManager):
        raise ApiError(503, "SERVICE_MANAGER_UNAVAILABLE", "本地服务管理未启用")
    return manager


def _safe_last_error(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = sanitize_ui_log_line(" ".join(value.splitlines()))
    return cleaned[:300]


def list_jobs_payload(
    request: Request,
    *,
    limit: int = 20,
    offset: int = 0,
    status: str | None = None,
) -> dict[str, Any]:
    status_filter = status.strip().lower() if isinstance(status, str) and status.strip() else None
    if status_filter is not None and status_filter not in JOB_STATUSES:
        raise ApiError(422, "INVALID_JOB_STATUS", "任务状态过滤值非法")
    store = request.app.state.store
    repository = getattr(store, "repository", None)
    database = getattr(repository, "database", None)
    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    total = 0
    if database is not None:
        try:
            with database.connection() as connection:
                rows = connection.execute(
                    "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
                ).fetchall()
                counts = {str(row["status"]): int(row["n"]) for row in rows}
                where = ""
                params: list[Any] = []
                if status_filter is not None:
                    where = " WHERE status = ?"
                    params.append(status_filter)
                total_row = connection.execute(
                    f"SELECT COUNT(*) AS n FROM jobs{where}", params
                ).fetchone()
                total = int(total_row["n"]) if total_row is not None else 0
                query = (
                    "SELECT id, repo, pr_number, status, attempts, head_sha, base_sha, "
                    "run_id, last_error, created_at, updated_at FROM jobs"
                    + where
                    + " ORDER BY id DESC LIMIT ? OFFSET ?"
                )
                rows = connection.execute(query, [*params, limit, offset]).fetchall()
                for row in rows:
                    items.append(
                        {
                            "id": int(row["id"]),
                            "repo": str(row["repo"]),
                            "pr_number": int(row["pr_number"]),
                            "status": str(row["status"]),
                            "attempts": int(row["attempts"]),
                            "head_sha": str(row["head_sha"]),
                            "base_sha": str(row["base_sha"]),
                            "run_id": row["run_id"],
                            "last_error": _safe_last_error(row["last_error"]),
                            "created_at": str(row["created_at"]),
                            "updated_at": str(row["updated_at"]),
                        }
                    )
        except (StorageError, Exception) as exc:  # noqa: BLE001
            if isinstance(exc, ApiError):
                raise
            items = []
            counts = {}
            total = 0
    else:
        queue = getattr(request.app.state, "job_queue", None)
        list_jobs = getattr(queue, "list_jobs", None)
        if callable(list_jobs):
            try:
                records = list_jobs(status=status_filter)
            except ValueError as exc:
                raise ApiError(422, "INVALID_JOB_STATUS", "任务状态过滤值非法") from exc
            for record in records:
                counts[record.status] = counts.get(record.status, 0) + 1
            total = len(records)
            for record in records[offset : offset + limit]:
                items.append(
                    {
                        "id": int(record.id),
                        "repo": str(record.repo),
                        "pr_number": int(record.pr_number),
                        "status": str(record.status),
                        "attempts": int(record.attempts),
                        "head_sha": str(record.head_sha),
                        "base_sha": str(record.base_sha),
                        "run_id": record.run_id,
                        "last_error": _safe_last_error(record.last_error),
                        "created_at": str(record.created_at),
                        "updated_at": str(record.updated_at),
                    }
                )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "status": status_filter,
        "counts": counts,
    }


def register_service_routes(api: FastAPI) -> None:
    @api.get("/ui/api/services", response_model=None)
    def ui_list_services(request: Request) -> JSONResponse:
        manager = _get_worker_manager(request)
        return JSONResponse(
            status_code=200,
            content={
                "services": [
                    {"id": "worker", "label": "GitHub Worker", "allowed": True, "status": manager.status()}
                ],
                "allowed": list(ALLOWED_SERVICES),
            },
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/ui/api/services/worker/status", response_model=None)
    def ui_worker_status(request: Request) -> JSONResponse:
        return JSONResponse(
            status_code=200,
            content=_get_worker_manager(request).status(),
            headers={"Cache-Control": "no-store"},
        )

    def _run_action(request: Request, action: str) -> JSONResponse:
        manager = _get_worker_manager(request)
        try:
            if action == "start":
                content = manager.start()
            elif action == "stop":
                content = manager.stop()
            else:
                content = manager.restart()
        except WorkerServiceError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message, details=exc.details) from exc
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/services/worker/start", response_model=None)
    def ui_worker_start(request: Request) -> JSONResponse:
        return _run_action(request, "start")

    @api.post("/ui/api/services/worker/stop", response_model=None)
    def ui_worker_stop(request: Request) -> JSONResponse:
        return _run_action(request, "stop")

    @api.post("/ui/api/services/worker/restart", response_model=None)
    def ui_worker_restart(request: Request) -> JSONResponse:
        return _run_action(request, "restart")

    @api.get("/ui/api/services/worker/logs", response_model=None)
    def ui_worker_logs(
        request: Request,
        tail: int = Query(default=200, ge=1, le=500),
    ) -> JSONResponse:
        content = _get_worker_manager(request).logs(tail=tail)
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    def _jobs_handler(
        request: Request,
        limit: int,
        offset: int,
        status: str | None,
    ) -> JSONResponse:
        content = list_jobs_payload(request, limit=limit, offset=offset, status=status)
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/jobs", response_model=None)
    def ui_jobs(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        status: str | None = Query(default=None, max_length=32),
    ) -> JSONResponse:
        return _jobs_handler(request, limit, offset, status)

    @api.get("/ui/api/queue/jobs", response_model=None)
    def ui_queue_jobs(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        status: str | None = Query(default=None, max_length=32),
    ) -> JSONResponse:
        return _jobs_handler(request, limit, offset, status)

    @api.get("/ui/api/services/worker/jobs", response_model=None)
    def ui_worker_jobs(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        status: str | None = Query(default=None, max_length=32),
    ) -> JSONResponse:
        return _jobs_handler(request, limit, offset, status)


__all__ = [
    "ALLOWED_SERVICES",
    "WorkerServiceError",
    "WorkerServiceManager",
    "list_jobs_payload",
    "register_service_routes",
]
