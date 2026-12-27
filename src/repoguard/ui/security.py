"""本地工作台安全守卫（仅回环 Host、会话 Cookie、Origin 与自定义请求头）。"""

from __future__ import annotations

import hmac
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

UI_SESSION_COOKIE = "repoguard_ui_session"
UI_REQUEST_HEADER = "x-repoguard-ui"
UI_REQUEST_HEADER_VALUE = "1"
_LOOPBACK_HOSTNAMES = frozenset({"localhost", "::1", "0:0:0:0:0:0:0:1"})


def _ui_error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def is_ui_loopback_host(host: str | None) -> bool:
    """严格判断 UI 回环主机名：localhost、IPv6 ::1 或点分四段 127.0.0.0/8。"""
    if not isinstance(host, str):
        return False
    normalized = host.strip().lower()
    if not normalized:
        return False
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    if normalized in _LOOPBACK_HOSTNAMES:
        return True
    parts = normalized.split(".")
    if len(parts) != 4:
        return False
    if not all(part.isascii() and part.isdigit() and 0 <= int(part) <= 255 for part in parts):
        return False
    return parts[0] == "127"


def is_allowed_ui_host(host_header: str | None) -> bool:
    """只接受本机回环 Host（支持 `127.x`、`localhost`、`[::1]` 与显式端口）。"""
    if not isinstance(host_header, str):
        return False
    value = host_header.strip().lower()
    if not value:
        return False
    if any(ch.isspace() for ch in value) or any(ch in value for ch in "@\\/"):
        return False
    host: str
    port: str | None
    if value.startswith("["):
        end = value.find("]")
        if end < 1:
            return False
        host = value[1:end]
        rest = value[end + 1 :]
        if rest:
            if not rest.startswith(":") or len(rest) < 2:
                return False
            port = rest[1:]
        else:
            port = None
    else:
        if value.count(":") > 1:
            return False
        if ":" in value:
            host, port = value.rsplit(":", 1)
        else:
            host, port = value, None
    if not host:
        return False
    if port is not None:
        if not port.isdigit():
            return False
        if not 1 <= int(port) <= 65535:
            return False
    return is_ui_loopback_host(host)


def is_allowed_ui_origin(origin: str | None, host_header: str | None) -> bool:
    """存在 Origin 时必须与当前 Host 同源且为回环地址。"""
    if origin is None:
        return True
    if not isinstance(origin, str) or not isinstance(host_header, str):
        return False
    if not origin.strip() or not host_header.strip():
        return False
    try:
        parsed = urlsplit(origin.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    return parsed.netloc.lower() == host_header.strip().lower()


def is_valid_ui_session(request: Request, token: str) -> bool:
    if not isinstance(token, str) or not token:
        return False
    provided = request.cookies.get(UI_SESSION_COOKIE)
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), token.encode("utf-8"))


def set_ui_session_cookie(response: Any, token: str) -> None:
    response.set_cookie(
        key=UI_SESSION_COOKIE,
        value=token,
        path="/",
        httponly=True,
        samesite="strict",
        secure=False,
    )


def is_ui_guarded_path(path: str) -> bool:
    return path == "/" or path == "/ui" or path.startswith("/ui/")


def install_ui_middleware(api: FastAPI, session_token: str) -> None:
    """安装本地 UI 中间件；仅保护 `/` 与 `/ui/*`，不影响原有 `/review` 等 API。"""

    @api.middleware("http")
    async def _local_ui_guard(
        request: Request,
        call_next: Callable[[Request], Awaitable[Any]],
    ) -> Any:
        path = request.url.path
        if not is_ui_guarded_path(path):
            return await call_next(request)

        host_header = request.headers.get("host")
        if not is_allowed_ui_host(host_header):
            return _ui_error(400, "INVALID_HOST", "工作台仅允许通过本机回环地址访问")

        if path.startswith("/ui/api/"):
            origin = request.headers.get("origin")
            if origin is not None and not is_allowed_ui_origin(origin, host_header):
                return _ui_error(403, "INVALID_ORIGIN", "请求来源不被允许")
            if request.headers.get(UI_REQUEST_HEADER) != UI_REQUEST_HEADER_VALUE:
                return _ui_error(403, "UI_HEADER_REQUIRED", "缺少本地工作台请求标记")
            if not is_valid_ui_session(request, session_token):
                return _ui_error(401, "UI_SESSION_REQUIRED", "请通过本机工作台首页打开界面")
        return await call_next(request)


__all__ = [
    "UI_REQUEST_HEADER",
    "UI_REQUEST_HEADER_VALUE",
    "UI_SESSION_COOKIE",
    "install_ui_middleware",
    "is_allowed_ui_host",
    "is_allowed_ui_origin",
    "is_ui_loopback_host",
    "is_ui_guarded_path",
    "is_valid_ui_session",
    "set_ui_session_cookie",
]
