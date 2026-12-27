"""`repoguard ui` 一键本地工作台启动器（P0）。

职责：加载/首次生成 `.env`、选择回环端口、生成一次性的 UI 会话令牌、
启动 uvicorn 并可选打开浏览器；只写不含密钥的运行摘要与本地日志。
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, MutableMapping
from urllib.parse import urlsplit

from ..api.config import ApiSettingsError, load_api_settings
from ..storage import StorageError
from .env import UIEnvError, load_ui_environment
from .logging import append_ui_log
from .paths import ide_bridge_path, ui_runtime_path
from .security import is_ui_loopback_host

_ALLOWED_LOG_LEVELS = ("critical", "error", "warning", "info", "debug", "trace")
_DEFAULT_PORT_ATTEMPTS = 10


class UILauncherError(RuntimeError):
    """本地工作台启动参数/环境错误（消息不含配置值）。"""


def _format_host_for_url(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _is_port_available(host: str, port: int) -> bool:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for family, socktype, proto, _canonname, sockaddr in infos:
        probe = socket.socket(family, socktype, proto)
        try:
            probe.bind(sockaddr)
        except OSError:
            return False
        finally:
            probe.close()
    return True


def select_available_port(
    host: str,
    preferred_port: int,
    *,
    attempts: int = _DEFAULT_PORT_ATTEMPTS,
) -> int:
    """从 preferred_port 起尝试最多 attempts 个端口；均不可用时报错。"""
    if not 1 <= preferred_port <= 65535:
        raise UILauncherError("端口必须在 1-65535 之间")
    if attempts < 1:
        raise UILauncherError("端口尝试次数必须为正整数")
    upper = min(65535, preferred_port + attempts - 1)
    for candidate in range(preferred_port, upper + 1):
        if _is_port_available(host, candidate):
            return candidate
    raise UILauncherError(
        f"端口 {preferred_port}-{upper} 均不可用，请使用 --port 指定其他端口"
    )


def wait_for_ui_port(
    url: str,
    timeout_s: float = 10.0,
    *,
    stop_event: threading.Event | None = None,
) -> bool:
    """等待本地工作台端口开始接受连接（用于自动打开浏览器）。"""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
    except ValueError:
        return False
    deadline = time.monotonic() + max(0.1, timeout_s)
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return True
        except OSError:
            if stop_event is not None:
                if stop_event.wait(0.15):
                    return False
            else:
                time.sleep(0.15)
    return False


def wait_for_ui_ready(
    url: str,
    timeout_s: float = 15.0,
    *,
    stop_event: threading.Event | None = None,
) -> bool:
    """等待本地工作台 ``/health`` 返回 200（用于自动打开浏览器前确认就绪）。"""
    health_url = f"{str(url).rstrip('/')}/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + max(0.1, timeout_s)
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            with opener.open(health_url, timeout=0.8) as response:
                if response.status == 200:
                    return True
        except Exception:  # noqa: BLE001 - 服务尚未就绪时继续轮询
            pass
        if stop_event is not None:
            if stop_event.wait(0.15):
                return False
        else:
            time.sleep(0.15)
    return False


def _default_browser_opener(url: str) -> None:
    try:
        webbrowser.open(url, new=2)
    except Exception:  # noqa: BLE001 - 浏览器打开失败不影响服务
        return


def _open_browser_async(
    url: str,
    stop_event: threading.Event,
    opener: Callable[[str], Any],
) -> None:
    if not wait_for_ui_ready(url, stop_event=stop_event):
        return
    if stop_event.is_set():
        return
    try:
        opener(url)
    except Exception:  # noqa: BLE001 - 浏览器打开失败不影响服务
        return


def _default_server_runner(
    api: Any,
    *,
    host: str,
    port: int,
    log_level: str,
) -> None:
    import uvicorn

    uvicorn.run(
        api,
        host=host,
        port=port,
        log_level=log_level,
        access_log=False,
    )


def _write_runtime_info(
    project_root: Path,
    *,
    host: str,
    port: int,
    url: str,
    version: str,
) -> None:
    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "url": url,
        "version": version,
        "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ui_session": {
            "cookie": "repoguard_ui_session",
            "issued_by": "GET /",
            "token_stored": False,
        },
    }
    path = ui_runtime_path(project_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _cleanup_runtime_info(project_root: Path) -> None:
    path = ui_runtime_path(project_root)
    try:
        if not path.is_file():
            return
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict) or payload.get("pid") != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        return


def _write_ide_bridge_descriptor(
    project_root: Path,
    *,
    host: str,
    port: int,
    token: str,
) -> None:
    """写入仅本机可读的 IDE Bridge 描述文件（含一次性会话 token，不写日志）。"""
    payload = {
        "protocol_version": 1,
        "bridge_id": "repoguard-local",
        "host": host,
        "port": int(port),
        "ws_url": f"ws://{_format_host_for_url(host)}:{int(port)}/ui/ide/ws",
        "token": token,
        "pid": os.getpid(),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = ide_bridge_path(project_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _cleanup_ide_bridge_descriptor(project_root: Path) -> None:
    path = ide_bridge_path(project_root)
    try:
        if not path.is_file():
            return
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict) or payload.get("pid") != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        return


def run_ui(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    log_level: str = "info",
    open_browser: bool = True,
    project_root: str | Path | None = None,
    environ: MutableMapping[str, str] | None = None,
    server_runner: Callable[..., Any] | None = None,
    browser_opener: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """启动 P0 本地工作台；返回本次运行的安全摘要（不含环境值/密钥）。"""
    host_clean = str(host).strip() if host is not None else ""
    if not host_clean:
        raise UILauncherError("监听地址不能为空")
    if not is_ui_loopback_host(host_clean):
        raise UILauncherError("本地工作台仅允许绑定回环地址（127.0.0.1 / localhost / ::1）")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise UILauncherError("端口必须在 1-65535 之间")
    normalized_level = str(log_level).strip().lower()
    if normalized_level not in _ALLOWED_LOG_LEVELS:
        raise UILauncherError(f"未知日志级别 {log_level!r}")

    root = Path(project_root) if project_root is not None else Path.cwd()
    if not root.is_dir():
        raise UILauncherError("项目目录不存在")

    target_env: MutableMapping[str, str] = os.environ if environ is None else environ
    # 记录加载 .env 前的原始进程环境，避免设置页把 .env 项误判为进程环境变量。
    process_env_snapshot: dict[str, str] = {
        str(key): str(value) for key, value in dict(target_env).items()
    }
    try:
        env_result = load_ui_environment(root, environ=target_env)
    except UIEnvError as exc:
        raise UILauncherError(str(exc)) from exc
    if env_result.generated:
        append_ui_log("已生成 .env 本地配置（含随机 API Key，不覆盖已有文件）", project_root=root)

    try:
        settings = load_api_settings(host=host_clean, env=target_env)
        settings.ensure_serve_safe()
    except ApiSettingsError as exc:
        raise UILauncherError(str(exc)) from exc

    selected_port = select_available_port(host_clean, port)
    if selected_port != port:
        append_ui_log(
            f"端口 {port} 不可用，已改用 {selected_port}",
            project_root=root,
        )

    from ..api.app import SERVICE_VERSION, create_app

    try:
        api = create_app(
            settings,
            enable_ui=True,
            project_root=root,
            environ=process_env_snapshot,
        )
    except StorageError as exc:
        raise UILauncherError("无法初始化 SQLite 存储") from exc

    url = f"http://{_format_host_for_url(host_clean)}:{selected_port}/"
    info: dict[str, Any] = {
        "pid": os.getpid(),
        "host": host_clean,
        "port": selected_port,
        "url": url,
        "version": SERVICE_VERSION,
    }
    _write_runtime_info(
        root,
        host=host_clean,
        port=selected_port,
        url=url,
        version=SERVICE_VERSION,
    )
    ide_bridge = getattr(api.state, "ide_bridge", None)
    if ide_bridge is not None and isinstance(getattr(ide_bridge, "token", None), str):
        _write_ide_bridge_descriptor(
            root,
            host=host_clean,
            port=selected_port,
            token=ide_bridge.token,
        )
    append_ui_log(
        f"本地工作台启动 {url}（版本 {SERVICE_VERSION}，仅本机回环访问）",
        project_root=root,
    )
    print(f"RepoGuard 本地工作台: {url}", flush=True)

    stop_event = threading.Event()
    if open_browser:
        opener = browser_opener or _default_browser_opener
        thread = threading.Thread(
            target=_open_browser_async,
            args=(url, stop_event, opener),
            name="repoguard-ui-browser",
            daemon=True,
        )
        thread.start()

    runner = server_runner or _default_server_runner
    try:
        runner(
            api,
            host=host_clean,
            port=selected_port,
            log_level=normalized_level,
        )
    except KeyboardInterrupt:
        return info
    except Exception:
        append_ui_log("本地工作台异常退出", project_root=root)
        raise
    finally:
        stop_event.set()
        _cleanup_ide_bridge_descriptor(root)
        _cleanup_runtime_info(root)
        append_ui_log("本地工作台已停止", project_root=root)
    return info


__all__ = [
    "UILauncherError",
    "run_ui",
    "select_available_port",
    "wait_for_ui_port",
    "wait_for_ui_ready",
]
