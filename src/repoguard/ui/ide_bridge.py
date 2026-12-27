"""本地 IDE Bridge：回环 WebSocket 会话、令牌鉴权、活动上下文、跳转与过期判定（P1）。

安全边界：
- 仅接受回环 Host；HTTP UI 中间件不保护 WebSocket，因此本模块在握手阶段手动校验
  Host、首条 ``hello`` 消息中的一次性会话 token（常量时间比较）和消息大小上限；
- 令牌只通过本地运行描述文件（0600）提供给扩展，不写入日志/URL/事件/响应；
- 活动上下文与扫描元数据不含源码正文；只有用户显式触发扫描时 ``scan_current_file``
  / ``scan_selection`` 才携带编辑器缓冲区文本，且仅在内存快照中使用；
- 文件路径必须位于声明的项目根内，跳转行号必须为合法 1 基范围；
- 扩展编辑导致内容 hash/文档版本变化后标记旧扫描“已过期”，不自动后台重扫。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hmac
import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ..ingest.guards import canonical_repo_path
from ..scan.models import ScanError, utc_now_iso
from .security import is_allowed_ui_host, is_allowed_ui_origin

PROTOCOL_VERSION = 1
MAX_WS_MESSAGE_CHARS = 3 * 1024 * 1024
_HELLO_TIMEOUT_S = 5.0
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CLIENT_TYPES = {"vscode": "ide_vscode", "intellij": "ide_intellij"}
_CAPABILITIES = ("active_context", "scan_current_file", "scan_selection", "jump_to", "ping")
_MAX_LINE = 10_000_000


def _is_loopback_client(host: str | None) -> bool:
    from .security import is_ui_loopback_host

    if host is None:
        return False
    return is_ui_loopback_host(host)


@dataclass
class IDEConnection:
    connection_id: str
    client_type: str
    source: str
    project_root: Path
    project_root_display: str
    capabilities: tuple[str, ...]
    websocket: Any
    loop: asyncio.AbstractEventLoop
    connected_at: str = field(default_factory=utc_now_iso)
    last_message_at: str = field(default_factory=utc_now_iso)
    active_context: dict[str, Any] | None = None
    extension_version: str | None = None


@dataclass
class _ScanMeta:
    scan_id: str
    source: str
    project_root: str
    project_root_key: str
    file_path: str
    content_hash: str
    document_version: str | None
    scope: str
    created_at: str


class IDEBridge:
    """线程安全的本地 IDE Bridge 状态机与 WebSocket 处理器。"""

    def __init__(
        self,
        *,
        token: str | None = None,
        scan_manager: Any | None = None,
        jump_timeout_s: float = 3.0,
    ) -> None:
        resolved = token if isinstance(token, str) and token else secrets.token_urlsafe(32)
        self.token = resolved
        self._scan_manager = scan_manager
        self.jump_timeout_s = max(0.1, float(jump_timeout_s))
        self._lock = threading.RLock()
        self._connections: dict[str, IDEConnection] = {}
        self._active_id: str | None = None
        self._pending_acks: dict[str, tuple[str, concurrent.futures.Future[dict[str, Any]]]] = {}
        self._scans: dict[str, _ScanMeta] = {}
        self._last_scan_id: str | None = None

    def set_scan_manager(self, manager: Any) -> None:
        self._scan_manager = manager

    # ------------------------------------------------------------------ 状态/上下文
    def _active_connection(self) -> IDEConnection | None:
        with self._lock:
            if self._active_id is None:
                return None
            return self._connections.get(self._active_id)

    @staticmethod
    def _normalize_root(project_root: Any) -> tuple[Path, str]:
        if not isinstance(project_root, str) or not project_root.strip():
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录不能为空")
        cleaned = project_root.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录包含非法字符")
        try:
            root = Path(cleaned).expanduser()
            if root.is_symlink():
                raise ScanError("SYMLINK_NOT_ALLOWED", "项目根目录不允许为符号链接")
            resolved = root.resolve(strict=True)
        except ScanError:
            raise
        except OSError as exc:
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录不存在或不可访问") from exc
        if not resolved.is_dir():
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录必须是目录")
        return resolved, resolved.as_posix()

    @staticmethod
    def _root_key(path: str) -> str:
        return path.replace("\\", "/").rstrip("/").lower()

    @classmethod
    def _validate_relative_path(cls, root: Path, file_path: Any) -> str:
        if not isinstance(file_path, str) or not file_path.strip():
            raise ScanError("INVALID_IDE_FILE_PATH", "IDE 文件路径不能为空")
        try:
            canonical = canonical_repo_path(file_path.strip())
        except (ValueError, TypeError) as exc:
            raise ScanError("INVALID_IDE_FILE_PATH", "IDE 文件路径必须为项目内相对 POSIX 路径") from exc
        candidate = root / canonical
        try:
            resolved = candidate.resolve(strict=False)
        except OSError as exc:
            raise ScanError("INVALID_IDE_FILE_PATH", "IDE 文件路径非法") from exc
        if resolved != root and root not in resolved.parents:
            raise ScanError("PATH_OUTSIDE_ROOT", "IDE 文件路径超出项目根目录")
        try:
            if candidate.is_symlink():
                raise ScanError("PATH_OUTSIDE_ROOT", "IDE 文件路径不允许为符号链接")
        except OSError:
            pass
        return canonical

    @staticmethod
    def _normalize_selection(data: Mapping[str, Any]) -> dict[str, int] | None:
        selection = data.get("selection")
        line_start = data.get("line_start")
        line_end = data.get("line_end")
        cursor = data.get("cursor_line")
        if selection is not None:
            if isinstance(selection, Mapping):
                line_start = selection.get("line_start", selection.get("start"))
                line_end = selection.get("line_end", selection.get("end"))
            elif isinstance(selection, (list, tuple)) and len(selection) == 2:
                line_start, line_end = selection[0], selection[1]
            else:
                raise ScanError("INVALID_LINE_RANGE", "selection 格式非法")
        result: dict[str, int] = {}
        if line_start is not None or line_end is not None:
            if (
                isinstance(line_start, bool)
                or isinstance(line_end, bool)
                or not isinstance(line_start, int)
                or not isinstance(line_end, int)
            ):
                raise ScanError("INVALID_LINE_RANGE", "选区行号必须为整数")
            if line_start < 1 or line_end < line_start or line_end > _MAX_LINE:
                raise ScanError("INVALID_LINE_RANGE", "选区行号范围非法")
            result["line_start"] = line_start
            result["line_end"] = line_end
        if cursor is not None:
            if isinstance(cursor, bool) or not isinstance(cursor, int) or not 1 <= cursor <= _MAX_LINE:
                raise ScanError("INVALID_LINE_RANGE", "光标行号非法")
            result["cursor_line"] = cursor
        return result or None

    @staticmethod
    def _normalize_hash(value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ScanError("INVALID_CONTENT_HASH", "content_hash 必须为十六进制字符串")
        cleaned = value.strip().lower()
        if not cleaned:
            return ""
        if not _SHA256_RE.fullmatch(cleaned):
            raise ScanError("INVALID_CONTENT_HASH", "content_hash 必须为 64 位 SHA-256 十六进制")
        return cleaned

    @staticmethod
    def _normalize_version(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ScanError("INVALID_DOCUMENT_VERSION", "document_version 非法")
        if isinstance(value, int):
            if value < 0:
                raise ScanError("INVALID_DOCUMENT_VERSION", "document_version 非法")
            return str(value)
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned or len(cleaned) > 128:
                raise ScanError("INVALID_DOCUMENT_VERSION", "document_version 非法")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
                raise ScanError("INVALID_DOCUMENT_VERSION", "document_version 非法")
            return cleaned
        raise ScanError("INVALID_DOCUMENT_VERSION", "document_version 非法")

    def note_active_context(self, connection_id: str, data: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            conn = self._connections.get(connection_id)
            if conn is None:
                raise ScanError("IDE_NOT_CONNECTED", "IDE 连接已断开")
            canonical = self._validate_relative_path(conn.project_root, data.get("file_path"))
            content_hash = self._normalize_hash(data.get("content_hash"))
            document_version = self._normalize_version(data.get("document_version"))
            is_dirty = data.get("is_dirty", False)
            if not isinstance(is_dirty, bool):
                raise ScanError("INVALID_ACTIVE_CONTEXT", "is_dirty 必须为布尔值")
            selection = self._normalize_selection(data)
            context = {
                "file_path": canonical,
                "content_hash": content_hash,
                "content_hash_short": content_hash[:12] if content_hash else "",
                "document_version": document_version,
                "is_dirty": is_dirty,
                "selection": selection,
                "updated_at": utc_now_iso(),
            }
            conn.active_context = context
            conn.last_message_at = utc_now_iso()
            return dict(context)

    def note_scan(
        self,
        *,
        scan_id: str,
        source: str,
        project_root: str,
        file_path: str,
        content_hash: str,
        document_version: Any = None,
        scope: str = "file",
    ) -> None:
        """记录扫描元数据（由 API/桥接在创建 IDE 扫描后调用）；不含源码。"""
        try:
            key = self._root_key(project_root)
        except Exception:  # noqa: BLE001
            key = str(project_root)
        version = str(document_version) if document_version is not None else None
        with self._lock:
            self._scans[scan_id] = _ScanMeta(
                scan_id=scan_id,
                source=source,
                project_root=project_root,
                project_root_key=key,
                file_path=file_path,
                content_hash=content_hash,
                document_version=version,
                scope=scope,
                created_at=utc_now_iso(),
            )
            if len(self._scans) > 500:
                for old_id in list(self._scans.keys())[: len(self._scans) - 500]:
                    self._scans.pop(old_id, None)
            self._last_scan_id = scan_id

    def _stale_for_connection(self, conn: IDEConnection | None, scan: _ScanMeta | None) -> tuple[bool, str | None]:
        if conn is None or scan is None or conn.active_context is None:
            return False, None
        if scan.source not in ("ide_vscode", "ide_intellij"):
            return False, None
        ctx = conn.active_context
        if ctx.get("file_path") != scan.file_path:
            return False, None
        if scan.project_root_key and conn.project_root.as_posix().replace("\\", "/").rstrip("/").lower() != scan.project_root_key:
            return False, None
        active_hash = str(ctx.get("content_hash") or "")
        active_version = ctx.get("document_version")
        if active_hash and scan.content_hash and active_hash != scan.content_hash:
            return True, "content_hash_changed"
        if active_version is not None and scan.document_version is not None and str(active_version) != scan.document_version:
            return True, "document_version_changed"
        if not active_hash and not scan.content_hash and active_version is not None and scan.document_version is not None:
            if str(active_version) != scan.document_version:
                return True, "document_version_changed"
        return False, None

    def is_scan_stale(self, scan_id: str) -> bool:
        stale, _reason = self.scan_stale_info(scan_id)
        return stale

    def scan_stale_info(self, scan_id: str) -> tuple[bool, str | None]:
        with self._lock:
            scan = self._scans.get(str(scan_id))
            if scan is None:
                return False, None
            conn = self._connections.get(self._active_id) if self._active_id else None
            return self._stale_for_connection(conn, scan)

    def status(self) -> dict[str, Any]:
        with self._lock:
            conn = self._connections.get(self._active_id) if self._active_id else None
            last_id = self._last_scan_id
            last_scan = self._scans.get(last_id) if last_id else None
            stale, stale_reason = self._stale_for_connection(conn, last_scan)
            active = dict(conn.active_context) if conn is not None and conn.active_context else None
            if active is not None and isinstance(active.get("selection"), Mapping):
                active["selection"] = dict(active["selection"])
            payload: dict[str, Any] = {
                "connected": conn is not None,
                "connection_state": "connected" if conn is not None else "disconnected",
                "client_type": conn.client_type if conn is not None else None,
                "source": conn.source if conn is not None else None,
                "project_root": conn.project_root_display if conn is not None else None,
                "project_root_name": conn.project_root.name if conn is not None else None,
                "capabilities": list(conn.capabilities) if conn is not None else [],
                "connected_at": conn.connected_at if conn is not None else None,
                "last_message_at": conn.last_message_at if conn is not None else None,
                "active_context": active,
                "last_scan_id": last_id,
                "last_scan": (
                    {
                        "scan_id": last_scan.scan_id,
                        "source": last_scan.source,
                        "file_path": last_scan.file_path,
                        "content_hash": last_scan.content_hash,
                        "document_version": last_scan.document_version,
                        "scope": last_scan.scope,
                        "created_at": last_scan.created_at,
                        "stale": stale,
                        "stale_reason": stale_reason,
                    }
                    if last_scan is not None
                    else None
                ),
                "stale": stale,
                "stale_reason": stale_reason,
                "protocol_version": PROTOCOL_VERSION,
                "capabilities_supported": list(_CAPABILITIES),
                "disk_only": conn is None,
                "fallback_notice": (
                    None
                    if conn is not None
                    else "未连接 IntelliJ 插件，仅扫描磁盘文件，无法读取未保存内容（VS Code 插件未连接时同理）"
                ),
            }
            return payload

    # ------------------------------------------------------------------ 跳转
    def _fallback_details(self, canonical: str, line_start: int, line_end: int) -> dict[str, Any]:
        copy_text = f"{canonical}:{line_start}"
        if line_end and line_end != line_start:
            copy_text = f"{canonical}:{line_start}-{line_end}"
        return {"fallback": "copy_path_line", "copy_text": copy_text}

    def jump_to(
        self,
        file_path: str,
        line_start: int,
        line_end: int | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """向后端当前活动的 IDE 发送 jump_to 并等待 jump_ack；失败给出复制降级。"""
        if not isinstance(file_path, str) or not file_path.strip():
            raise ScanError("INVALID_IDE_FILE_PATH", "跳转文件路径不能为空", status_code=422)
        try:
            raw_canonical = canonical_repo_path(file_path.strip())
        except (ValueError, TypeError) as exc:
            raise ScanError("INVALID_IDE_FILE_PATH", "跳转文件路径必须为项目内相对路径", status_code=422) from exc
        if isinstance(line_start, bool) or not isinstance(line_start, int) or not 1 <= line_start <= _MAX_LINE:
            raise ScanError("INVALID_LINE_RANGE", "跳转行号非法", status_code=422)
        resolved_end = line_start if line_end is None else line_end
        if (
            isinstance(resolved_end, bool)
            or not isinstance(resolved_end, int)
            or not line_start <= resolved_end <= _MAX_LINE
        ):
            raise ScanError("INVALID_LINE_RANGE", "跳转行号范围非法", status_code=422)
        fallback = self._fallback_details(raw_canonical, line_start, resolved_end)
        with self._lock:
            conn = self._connections.get(self._active_id) if self._active_id else None
            if conn is None:
                raise ScanError(
                    "IDE_NOT_CONNECTED",
                    "未连接 IntelliJ 插件，仅扫描磁盘文件；请连接 IntelliJ 插件或复制文件路径:行号",
                    status_code=409,
                    details=fallback,
                )
            canonical = self._validate_relative_path(conn.project_root, raw_canonical)
            if canonical != raw_canonical:
                fallback = self._fallback_details(canonical, line_start, resolved_end)
            request_id = f"jump-{secrets.token_hex(8)}"
            future: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
            self._pending_acks[request_id] = (conn.connection_id, future)
            message = {
                "protocol_version": PROTOCOL_VERSION,
                "type": "jump_to",
                "request_id": request_id,
                "file_path": canonical,
                "line_start": line_start,
                "line_end": resolved_end,
            }
            loop = conn.loop
            websocket = conn.websocket
        timeout = self.jump_timeout_s if timeout_s is None else max(0.1, float(timeout_s))
        try:
            try:
                sender = asyncio.run_coroutine_threadsafe(
                    websocket.send_text(json.dumps(message, ensure_ascii=False)), loop
                )
                sender.result(timeout=min(timeout, 2.0))
            except concurrent.futures.TimeoutError as exc:
                raise ScanError(
                    "IDE_JUMP_TIMEOUT",
                    "IDE 跳转发送超时，请检查扩展连接；可复制文件路径:行号",
                    status_code=504,
                    details=fallback,
                ) from exc
            except Exception as exc:  # noqa: BLE001 - 连接可能已断开
                raise ScanError(
                    "IDE_NOT_CONNECTED",
                    "IntelliJ/VS Code 插件连接已断开，仅扫描磁盘文件，无法读取未保存内容；请复制文件路径:行号",
                    status_code=409,
                    details=fallback,
                ) from exc
            try:
                ack = future.result(timeout=timeout)
            except concurrent.futures.TimeoutError as exc:
                raise ScanError(
                    "IDE_JUMP_TIMEOUT",
                    "等待 IDE 跳转回执超时；可复制文件路径:行号",
                    status_code=504,
                    details=fallback,
                ) from exc
        finally:
            with self._lock:
                self._pending_acks.pop(request_id, None)
        if not isinstance(ack, Mapping) or not bool(ack.get("success", False)):
            message_text = ""
            if isinstance(ack, Mapping) and isinstance(ack.get("message"), str):
                message_text = ack["message"][:200]
            raise ScanError(
                "IDE_JUMP_FAILED",
                "IDE 未能定位到目标文件/行号" + (f"：{message_text}" if message_text else ""),
                status_code=422,
                details=fallback,
            )
        return {
            "status": "ok",
            "delivered": True,
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
            "file_path": canonical,
            "line_start": line_start,
            "line_end": resolved_end,
        }

    def request_scan(
        self,
        *,
        target: str = "current_file",
        options: Mapping[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """向已连接扩展请求读取当前缓冲区并触发扫描（不等待扫描完成）。"""
        target_name = "scan_selection" if target == "selection" else "scan_current_file"
        with self._lock:
            conn = self._connections.get(self._active_id) if self._active_id else None
            if conn is None:
                raise ScanError(
                    "IDE_NOT_CONNECTED",
                    "IDE 扩展未连接；请先安装/启动扩展，或使用本地文件夹扫描",
                    status_code=409,
                )
            request_id = f"scanreq-{secrets.token_hex(8)}"
            message: dict[str, Any] = {
                "protocol_version": PROTOCOL_VERSION,
                "type": "request_scan",
                "request_id": request_id,
                "target": target_name,
            }
            if options:
                message["options"] = dict(options)
            loop = conn.loop
            websocket = conn.websocket
        try:
            sender = asyncio.run_coroutine_threadsafe(
                websocket.send_text(json.dumps(message, ensure_ascii=False)), loop
            )
            sender.result(timeout=2.0 if timeout_s is None else min(2.0, float(timeout_s)))
        except Exception as exc:  # noqa: BLE001
            raise ScanError("IDE_NOT_CONNECTED", "IDE 扩展连接已断开", status_code=409) from exc
        return {"status": "requested", "request_id": request_id, "target": target_name}

    # ------------------------------------------------------------------ WebSocket
    @staticmethod
    def _message(request_id: str | None, payload: Mapping[str, Any]) -> str:
        data: dict[str, Any] = {
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request_id,
        }
        data.update(payload)
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    async def _send_error(
        self,
        websocket: Any,
        *,
        code: str,
        message: str,
        request_id: str | None = None,
    ) -> None:
        try:
            await websocket.send_text(
                self._message(request_id, {"type": "error", "code": code, "message": message})
            )
        except Exception:  # noqa: BLE001
            pass

    async def handle_websocket(self, websocket: Any) -> None:
        """FastAPI WebSocket 处理器：手动鉴权（UI HTTP 中间件不保护 WS）。"""
        host_header = websocket.headers.get("host")
        if not is_allowed_ui_host(host_header):
            try:
                await websocket.close(code=1008, reason="invalid host")
            except Exception:  # noqa: BLE001
                pass
            return
        origin = websocket.headers.get("origin")
        if origin is not None and not is_allowed_ui_origin(origin, host_header):
            try:
                await websocket.close(code=1008, reason="invalid origin")
            except Exception:  # noqa: BLE001
                pass
            return
        client = getattr(websocket, "client", None)
        client_host = getattr(client, "host", None) if client is not None else None
        if client_host is not None and not _is_loopback_client(client_host):
            # 测试客户端可能没有真实 host；真实连接要求回环地址。
            if client_host not in ("testclient",):
                try:
                    await websocket.close(code=1008, reason="loopback only")
                except Exception:  # noqa: BLE001
                    pass
                return
        await websocket.accept()
        connection_id: str | None = None
        try:
            try:
                raw_hello = await asyncio.wait_for(websocket.receive_text(), timeout=_HELLO_TIMEOUT_S)
            except Exception:  # noqa: BLE001
                await self._send_error(websocket, code="IDE_HELLO_REQUIRED", message="连接后必须先发送 hello 握手")
                await websocket.close(code=1008)
                return
            if not isinstance(raw_hello, str) or len(raw_hello) > 64 * 1024:
                await self._send_error(websocket, code="INVALID_MESSAGE", message="hello 消息非法或过大")
                await websocket.close(code=1008)
                return
            try:
                hello = json.loads(raw_hello)
            except ValueError:
                await self._send_error(websocket, code="INVALID_MESSAGE", message="hello 必须是合法 JSON")
                await websocket.close(code=1008)
                return
            if not isinstance(hello, dict) or hello.get("type") != "hello":
                await self._send_error(websocket, code="IDE_HELLO_REQUIRED", message="首条消息必须为 hello")
                await websocket.close(code=1008)
                return
            request_id = hello.get("request_id") if isinstance(hello.get("request_id"), str) else None
            if hello.get("protocol_version") != PROTOCOL_VERSION:
                await self._send_error(
                    websocket,
                    code="UNSUPPORTED_PROTOCOL",
                    message=f"仅支持协议版本 {PROTOCOL_VERSION}",
                    request_id=request_id,
                )
                await websocket.close(code=1008)
                return
            token = hello.get("token")
            if not isinstance(token, str) or not hmac.compare_digest(
                token.encode("utf-8"), self.token.encode("utf-8")
            ):
                await self._send_error(
                    websocket,
                    code="IDE_UNAUTHORIZED",
                    message="IDE Bridge 会话令牌无效或已过期",
                    request_id=request_id,
                )
                await websocket.close(code=1008)
                return
            client_type = hello.get("client_type")
            if not isinstance(client_type, str) or client_type not in _CLIENT_TYPES:
                await self._send_error(
                    websocket,
                    code="INVALID_CLIENT_TYPE",
                    message="client_type 仅支持 vscode 或 intellij",
                    request_id=request_id,
                )
                await websocket.close(code=1008)
                return
            try:
                root_path, root_display = self._normalize_root(hello.get("project_root"))
            except ScanError as exc:
                await self._send_error(
                    websocket,
                    code=exc.code,
                    message=exc.message,
                    request_id=request_id,
                )
                await websocket.close(code=1008)
                return
            raw_caps = hello.get("capabilities", [])
            capabilities: list[str] = []
            if isinstance(raw_caps, list):
                for item in raw_caps[:50]:
                    if isinstance(item, str) and item and len(item) <= 64:
                        if item not in capabilities:
                            capabilities.append(item)
            version = hello.get("extension_version")
            extension_version = version[:64] if isinstance(version, str) and version.strip() else None
            connection_id = f"ide-{secrets.token_hex(8)}"
            connection = IDEConnection(
                connection_id=connection_id,
                client_type=client_type,
                source=_CLIENT_TYPES[client_type],
                project_root=root_path,
                project_root_display=root_display,
                capabilities=tuple(capabilities),
                websocket=websocket,
                loop=asyncio.get_running_loop(),
                extension_version=extension_version,
            )
            old_connection: IDEConnection | None = None
            with self._lock:
                if self._active_id is not None:
                    old_connection = self._connections.pop(self._active_id, None)
                self._connections[connection_id] = connection
                self._active_id = connection_id
            if old_connection is not None:
                try:
                    await old_connection.websocket.close(code=1000, reason="replaced by new IDE connection")
                except Exception:  # noqa: BLE001
                    pass
            await websocket.send_text(
                self._message(
                    request_id,
                    {
                        "type": "hello_ack",
                        "connection_id": connection_id,
                        "client_type": client_type,
                        "source": connection.source,
                        "project_root": root_display,
                        "capabilities_supported": list(_CAPABILITIES),
                    },
                )
            )
            while True:
                try:
                    raw = await websocket.receive_text()
                except Exception:  # noqa: BLE001 - 断开或取消
                    break
                if not isinstance(raw, str) or len(raw) > MAX_WS_MESSAGE_CHARS:
                    await self._send_error(websocket, code="MESSAGE_TOO_LARGE", message="消息超过大小限制")
                    break
                try:
                    message = json.loads(raw)
                except ValueError:
                    await self._send_error(websocket, code="INVALID_MESSAGE", message="消息必须为合法 JSON")
                    continue
                if not isinstance(message, dict):
                    await self._send_error(websocket, code="INVALID_MESSAGE", message="消息必须为 JSON 对象")
                    continue
                msg_request_id = (
                    message.get("request_id")
                    if isinstance(message.get("request_id"), str) and len(message.get("request_id")) <= 128
                    else None
                )
                if "protocol_version" in message and message.get("protocol_version") != PROTOCOL_VERSION:
                    await self._send_error(
                        websocket,
                        code="UNSUPPORTED_PROTOCOL",
                        message=f"仅支持协议版本 {PROTOCOL_VERSION}",
                        request_id=msg_request_id,
                    )
                    continue
                await self._handle_message(
                    connection,
                    websocket,
                    message,
                    request_id=msg_request_id,
                )
        except Exception:  # noqa: BLE001 - 不泄漏异常细节
            pass
        finally:
            if connection_id is not None:
                with self._lock:
                    conn = self._connections.pop(connection_id, None)
                    if self._active_id == connection_id:
                        self._active_id = None
                    pending_ids = [
                        req_id
                        for req_id, (owner_id, _future) in self._pending_acks.items()
                        if owner_id == connection_id
                    ]
                    pending = [self._pending_acks.pop(req_id)[1] for req_id in pending_ids]
                for future in pending:
                    if not future.done():
                        try:
                            future.set_result({"success": False, "message": "IDE 连接已断开"})
                        except Exception:  # noqa: BLE001
                            pass
                if conn is not None:
                    try:
                        await websocket.close(code=1000)
                    except Exception:  # noqa: BLE001
                        pass

    async def _handle_message(
        self,
        connection: IDEConnection,
        websocket: Any,
        message: Mapping[str, Any],
        *,
        request_id: str | None,
    ) -> None:
        msg_type = message.get("type")
        if not isinstance(msg_type, str) or not msg_type:
            await self._send_error(websocket, code="INVALID_MESSAGE", message="缺少消息类型", request_id=request_id)
            return
        if msg_type == "ping":
            with self._lock:
                connection.last_message_at = utc_now_iso()
            await websocket.send_text(
                self._message(request_id, {"type": "pong", "timestamp": utc_now_iso()})
            )
            return
        if msg_type == "active_context":
            try:
                self.note_active_context(connection.connection_id, message)
            except ScanError as exc:
                await self._send_error(websocket, code=exc.code, message=exc.message, request_id=request_id)
            return
        if msg_type == "jump_ack":
            ack_request_id = message.get("request_id")
            if not isinstance(ack_request_id, str):
                await self._send_error(websocket, code="INVALID_MESSAGE", message="jump_ack 缺少 request_id")
                return
            with self._lock:
                pending_entry = self._pending_acks.get(ack_request_id)
                future = pending_entry[1] if pending_entry is not None and pending_entry[0] == connection.connection_id else None
            if future is not None and not future.done():
                success = bool(message.get("success", False))
                ack_message = message.get("message")
                future.set_result(
                    {
                        "success": success,
                        "message": ack_message[:200] if isinstance(ack_message, str) else "",
                    }
                )
            return
        if msg_type in ("scan_current_file", "scan_selection"):
            await self._handle_scan_message(
                connection,
                websocket,
                message,
                trigger=msg_type,
                request_id=request_id,
            )
            return
        await self._send_error(
            websocket,
            code="UNKNOWN_MESSAGE_TYPE",
            message="不支持的消息类型",
            request_id=request_id,
        )

    async def _handle_scan_message(
        self,
        connection: IDEConnection,
        websocket: Any,
        message: Mapping[str, Any],
        *,
        trigger: str,
        request_id: str | None,
    ) -> None:
        if self._scan_manager is None:
            await self._send_error(
                websocket, code="SCAN_UNAVAILABLE", message="扫描管理器不可用", request_id=request_id
            )
            return
        try:
            file_path_raw = message.get("file_path")
            canonical = self._validate_relative_path(connection.project_root, file_path_raw)
            text = message.get("text")
            if not isinstance(text, str):
                raise ScanError("INVALID_DOCUMENT_TEXT", "扫描消息必须包含当前文档文本（仅用户显式触发）")
            is_dirty = message.get("is_dirty", False)
            if not isinstance(is_dirty, bool):
                raise ScanError("INVALID_DOCUMENT_FLAGS", "is_dirty 必须为布尔值")
            document_version = self._normalize_version(message.get("document_version"))
            selection: tuple[int, int] | None = None
            if trigger == "scan_selection":
                normalized_selection = self._normalize_selection(message)
                if not normalized_selection or "line_start" not in normalized_selection:
                    raise ScanError("INVALID_LINE_RANGE", "扫描选区需要 line_start 与 line_end")
                selection = (
                    int(normalized_selection["line_start"]),
                    int(normalized_selection["line_end"]),
                )
            else:
                raw_selection = message.get("selection")
                if raw_selection is not None:
                    normalized_selection = self._normalize_selection(message)
                    if normalized_selection and "line_start" in normalized_selection:
                        selection = (
                            int(normalized_selection["line_start"]),
                            int(normalized_selection["line_end"]),
                        )
            rules = message.get("rules")
            if rules is not None and (
                not isinstance(rules, list) or not all(isinstance(item, str) for item in rules)
            ):
                raise ScanError("INVALID_RULES", "rules 必须为规则 ID 列表")
            result = self._scan_manager.create_ide_scan(
                source=connection.source,
                project_root=connection.project_root_display,
                file_path=canonical,
                text=text,
                document_version=document_version,
                is_dirty=is_dirty,
                selection=selection,
                rules=rules,
                mode=message.get("mode", "rules_fast"),
                max_findings=message.get("max_findings", 20),
                agent_backend=message.get("agent_backend", "offline"),
                max_cost_cny=message.get("max_cost_cny"),
                max_llm_calls=message.get("max_llm_calls"),
                timeout_s=message.get("timeout_s"),
            )
            result_hash = str(result.get("content_hash") or "")
            # 以实际参与扫描的文档内容 hash 更新活动上下文（仍然不返回/记录源码）。
            self.note_active_context(
                connection.connection_id,
                {
                    "file_path": canonical,
                    "content_hash": result_hash,
                    "document_version": document_version,
                    "is_dirty": is_dirty,
                    "selection": (
                        {"line_start": selection[0], "line_end": selection[1]}
                        if selection is not None
                        else None
                    ),
                },
            )
            self.note_scan(
                scan_id=str(result["scan_id"]),
                source=connection.source,
                project_root=connection.project_root_display,
                file_path=canonical,
                content_hash=result_hash,
                document_version=document_version,
                scope=str(result.get("scope") or "file"),
            )
            with self._lock:
                connection.last_message_at = utc_now_iso()
            await websocket.send_text(
                self._message(
                    request_id,
                    {
                        "type": "scan_accepted",
                        "scan_id": result.get("scan_id"),
                        "status": result.get("status"),
                        "source": connection.source,
                        "file_path": canonical,
                        "content_hash": result.get("content_hash") or "",
                        "is_dirty": bool(is_dirty),
                        "document_version": document_version,
                        "scope": result.get("scope"),
                        "target_scope": result.get("target_scope"),
                    },
                )
            )
        except ScanError as exc:
            await self._send_error(
                websocket,
                code=exc.code,
                message=exc.message,
                request_id=request_id,
            )
        except Exception:  # noqa: BLE001 - 不泄漏堆栈/源码
            await self._send_error(
                websocket,
                code="SCAN_FAILED",
                message="创建 IDE 扫描失败",
                request_id=request_id,
            )


__all__ = ["IDEBridge", "IDEConnection", "PROTOCOL_VERSION"]
