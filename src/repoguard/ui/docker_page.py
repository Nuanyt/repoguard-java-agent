"""P3 可选 Docker 管理页：只读检测 Docker/Compose 状态与脱敏日志。

安全边界：
- 仅执行固定只读 docker 子命令（``shell=False``），不接受用户自定义命令/服务名；
- 不自动启动容器、不自动暴露公网端口、不创建隧道；
- Docker 不可用时返回明确说明与 ``docs/deployment.md`` 链接，不伪造运行状态；
- 日志逐行脱敏并限制大小/行数，不返回环境变量或 Compose 配置原文。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from ..api.app import ApiError
from .logging import sanitize_ui_log_line

DEPLOYMENT_DOC = "docs/deployment.md"
_MAX_LOG_BYTES = 128 * 1024
_DOCKER_TIMEOUT_S = 3.0
_COMPOSE_KINDS = frozenset({"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"})
_RUNNER = Callable[[list[str], str, float], tuple[int, str, str] | None]


def _default_runner(args: list[str], cwd: str, timeout: float) -> tuple[int, str, str] | None:
    try:
        completed = subprocess.run(
            args,
            cwd=cwd,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.returncode, completed.stdout or "", completed.stderr or ""


class DockerInspector:
    """只读 Docker/Compose 检测；runner 可注入用于离线测试。"""

    def __init__(
        self,
        project_root: str | Path,
        *,
        runner: _RUNNER | None = None,
        docker_binary: str | None = None,
    ) -> None:
        self.project_root = Path(project_root)
        self._runner = runner
        self._docker_binary = docker_binary

    def _docker(self) -> str | None:
        if self._docker_binary is not None:
            return self._docker_binary
        return shutil.which("docker")

    def _run(self, args: list[str], *, timeout: float = _DOCKER_TIMEOUT_S) -> tuple[int, str, str] | None:
        runner = self._runner
        if runner is None:
            return _default_runner(args, str(self.project_root), timeout)
        try:
            return runner(args, str(self.project_root), timeout)
        except Exception:  # noqa: BLE001 - 检测失败按不可用处理
            return None

    def _compose_file(self) -> Path | None:
        for name in sorted(_COMPOSE_KINDS):
            candidate = self.project_root / name
            if candidate.is_file():
                return candidate
        return None

    def _base(self) -> dict[str, Any]:
        return {
            "available": False,
            "cli_available": False,
            "daemon_available": False,
            "compose_file_present": self._compose_file() is not None,
            "state": "unavailable",
            "services": [],
            "message": "",
            "deployment_doc": DEPLOYMENT_DOC,
            "auto_expose_public": False,
            "auto_tunnel": False,
            "safety_note": "Docker 管理页仅做只读状态与日志展示；不会自动暴露公网端口或创建隧道，Compose 默认仅绑定 127.0.0.1。",
        }

    def status(self) -> dict[str, Any]:
        payload = self._base()
        docker = self._docker()
        if not docker:
            payload["message"] = (
                "未检测到 Docker CLI 或 Docker Engine；本地工作台不依赖 Docker，"
                f"部署方式与排查步骤请参阅 {DEPLOYMENT_DOC}。"
            )
            return payload
        payload["cli_available"] = True
        probe = self._run([docker, "info", "--format", "{{.ServerVersion}}"])
        if probe is None or probe[0] != 0:
            payload["message"] = (
                "Docker CLI 可用，但 Docker daemon 当前不可用或未启动；"
                f"请确认 Docker Desktop/Engine 已运行，部署说明见 {DEPLOYMENT_DOC}。"
            )
            return payload
        payload["daemon_available"] = True
        payload["available"] = True
        if not payload["compose_file_present"]:
            payload["state"] = "not_configured"
            payload["message"] = (
                f"Docker 可用，但当前项目未发现 docker-compose.yml；部署步骤见 {DEPLOYMENT_DOC}。"
            )
            return payload
        listed = self._run([docker, "compose", "ps", "--all", "--format", "json"], timeout=5.0)
        if listed is None or listed[0] != 0:
            payload["state"] = "unknown"
            payload["message"] = "Docker 可用，但无法读取 Compose 状态；请检查 docker compose 配置与权限。"
            return payload
        services = _parse_compose_ps(listed[1])
        payload["services"] = services
        if not services:
            payload["state"] = "stopped"
            payload["message"] = "Compose 项目尚未启动；本页不会自动启动容器，可按 docs/deployment.md 手动执行 docker compose up -d。"
        elif all(str(item.get("state", "")).lower() == "running" for item in services):
            payload["state"] = "running"
            payload["message"] = "Compose 服务正在运行（只读状态展示；如需启停请手动操作 Docker Compose）。"
        elif any(str(item.get("state", "")).lower() == "running" for item in services):
            payload["state"] = "partial"
            payload["message"] = "部分 Compose 服务正在运行，请查看各服务状态与日志。"
        else:
            payload["state"] = "stopped"
            payload["message"] = "Compose 服务当前未运行。"
        return payload

    def logs(self, tail: int = 200) -> dict[str, Any]:
        count = max(1, min(500, int(tail)))
        payload: dict[str, Any] = {
            "available": False,
            "lines": [],
            "tail": count,
            "truncated": False,
            "deployment_doc": DEPLOYMENT_DOC,
            "message": "",
        }
        docker = self._docker()
        if not docker:
            payload["message"] = f"未检测到 Docker，无法读取日志；请参阅 {DEPLOYMENT_DOC}。"
            return payload
        probe = self._run([docker, "info", "--format", "{{.ServerVersion}}"])
        if probe is None or probe[0] != 0:
            payload["message"] = "Docker daemon 当前不可用，无法读取 Compose 日志。"
            return payload
        if self._compose_file() is None:
            payload["message"] = "未发现 docker-compose.yml，无可读取的 Compose 日志。"
            return payload
        result = self._run([docker, "compose", "logs", "--no-color", "--tail", str(count)], timeout=5.0)
        if result is None or result[0] != 0:
            payload["message"] = "读取 Compose 日志失败，请检查 Docker 与 Compose 权限。"
            return payload
        raw = (result[1] or "")[-_MAX_LOG_BYTES:]
        lines = [sanitize_ui_log_line(line)[:1000] for line in raw.splitlines()[-count:]]
        payload.update({"available": True, "lines": lines, "truncated": len(lines) >= count, "message": ""})
        return payload


def _parse_compose_ps(stdout: str) -> list[dict[str, str]]:
    items: list[dict[str, Any]] = []
    text = (stdout or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            items = [item for item in parsed if isinstance(item, Mapping)]
        elif isinstance(parsed, Mapping):
            items = [parsed]
    except ValueError:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, Mapping):
                items.append(value)
    services: list[dict[str, str]] = []
    for item in items[:50]:
        raw_service = item.get("Service") or item.get("service") or item.get("Name") or item.get("name")
        service = str(raw_service or "").strip()[:64]
        if not service:
            continue
        state = str(item.get("State") or item.get("state") or "unknown").strip().lower()[:32]
        status = sanitize_ui_log_line(str(item.get("Status") or item.get("status") or ""))[:160]
        name = str(item.get("Name") or item.get("name") or service).strip()[:128]
        services.append({"service": service, "name": name, "state": state, "status": status})
    return services


def _inspector(request: Request) -> DockerInspector:
    existing = getattr(request.app.state, "docker_inspector", None)
    if isinstance(existing, DockerInspector):
        return existing
    project_root = getattr(request.app.state, "project_root", None) or os.getcwd()
    inspector = DockerInspector(project_root)
    request.app.state.docker_inspector = inspector
    return inspector


def register_docker_routes(api: FastAPI) -> None:
    @api.get("/ui/api/docker/status", response_model=None)
    def ui_docker_status(request: Request) -> JSONResponse:
        try:
            content = _inspector(request).status()
        except Exception as exc:  # noqa: BLE001 - 检测失败不暴露堆栈
            raise ApiError(500, "DOCKER_STATUS_FAILED", "读取 Docker 状态失败") from exc
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/docker/logs", response_model=None)
    def ui_docker_logs(
        request: Request,
        tail: int = Query(default=200, ge=1, le=500),
    ) -> JSONResponse:
        try:
            content = _inspector(request).logs(tail=tail)
        except Exception as exc:  # noqa: BLE001 - 日志读取失败不暴露堆栈
            raise ApiError(500, "DOCKER_LOGS_FAILED", "读取 Docker 日志失败") from exc
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})


__all__ = ["DEPLOYMENT_DOC", "DockerInspector", "register_docker_routes"]
