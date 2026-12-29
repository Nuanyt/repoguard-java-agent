"""P1 统一扫描、SSE 事件流、代码查看器、反馈、IDE Bridge 与 GitHub 仓库接口。

所有路由都挂载在 ``/ui/*`` 下，复用 P0 的本地 UI 中间件（回环 Host、会话 Cookie、
Origin 与 ``X-RepoGuard-UI`` 请求头）；SSE 也通过 fetch 流式读取并携带该请求头。
IDE Bridge 的 WebSocket 不经过 HTTP 中间件，由 :class:`IDEBridge` 手动校验。
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, AsyncIterator, Mapping

from fastapi import Body, FastAPI, Path as PathParam, Query, Request, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..api.app import ApiError
from ..integrations.github_auth import build_repo_auth_provider, normalize_repo_auth_mode
from ..integrations.github_repo import inspect_github_repo
from ..scan.events import EventBuffer
from ..scan.models import TERMINAL_STATUSES, ScanError
from ..skills.loader import SkillError
from ..storage import StorageError
from .schemas import (
    UIIDEJumpRequest,
    UIGitHubInspectRequest,
    UIScanCreateRequest,
    UIScanFeedbackRequest,
    UIScanOptions,
)

_MAX_SSE_REPLAY = 500
_MAX_SSE_WAIT = 100
_SSE_POLL_TIMEOUT = 0.25
_KEEPALIVE_EVERY = 4


def _raise_api_from_scan(exc: ScanError) -> None:
    raise ApiError(
        exc.status_code,
        exc.code,
        exc.message,
        details=exc.details,
    ) from exc


def _scan_manager(request: Request) -> Any:
    manager = getattr(request.app.state, "scan_manager", None)
    if manager is None:
        raise ApiError(503, "SCAN_MANAGER_UNAVAILABLE", "扫描任务管理器未启用")
    return manager


def _augment_scan_payload(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    bridge = getattr(request.app.state, "ide_bridge", None)
    scan_id = payload.get("scan_id")
    if bridge is not None and isinstance(scan_id, str) and scan_id:
        stale, reason = bridge.scan_stale_info(scan_id)
        payload["stale"] = bool(stale)
        payload["stale_reason"] = reason
        ide_status = bridge.status()
        payload["ide_connected"] = bool(ide_status.get("connected"))
    else:
        payload.setdefault("stale", False)
        payload.setdefault("stale_reason", None)
        payload.setdefault("ide_connected", False)
    return payload


def _resolve_ide_root(project_root: str) -> str:
    try:
        return Path(project_root).expanduser().resolve(strict=True).as_posix()
    except OSError:
        return project_root


def _synthetic_terminal_sse(payload: dict[str, Any]) -> bytes:
    status = str(payload.get("status") or "failed")
    event_name = "scan_completed"
    data: dict[str, Any] = {
        "scan_id": payload.get("scan_id"),
        "status": status,
        "report_id": payload.get("report_id"),
        "stats": payload.get("stats") or {},
        "degraded": bool(payload.get("degraded")),
        "degrade_reason": payload.get("degrade_reason"),
        "mode": payload.get("mode"),
        "backend_kind": payload.get("backend_kind"),
        "llm_called": bool(payload.get("llm_called")),
        "model": payload.get("model") or {},
        "prompt_hash": payload.get("prompt_hash") or "",
        "warnings": payload.get("warnings") or [],
        "synthetic": True,
    }
    if status == "cancelled":
        event_name = "scan_cancelled"
        data["message"] = "扫描已取消或已中断"
    elif status == "failed":
        event_name = "error"
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        data["code"] = str(error.get("code") or "SCAN_FAILED")
        data["message"] = str(error.get("message") or "扫描失败或服务重启中断")
        if payload.get("interrupted"):
            data["interrupted"] = True
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {encoded}\n\n".encode("utf-8")


def _parse_last_event_id(request: Request, query_value: int | None) -> int:
    raw = request.headers.get("last-event-id")
    if raw is not None and raw.strip():
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ApiError(400, "INVALID_LAST_EVENT_ID", "Last-Event-ID 必须为非负整数") from exc
        if value < 0:
            raise ApiError(400, "INVALID_LAST_EVENT_ID", "Last-Event-ID 必须为非负整数")
        return value
    if query_value is not None:
        return max(0, int(query_value))
    return 0


async def _event_stream(
    buffer: EventBuffer,
    after_seq: int,
    *,
    scan_id: str,
) -> AsyncIterator[bytes]:
    replay, truncated = buffer.replay(after_seq, limit=_MAX_SSE_REPLAY)
    if truncated:
        notice = {
            "scan_id": scan_id,
            "code": "EVENT_BUFFER_TRUNCATED",
            "message": "事件缓冲已截断，仅回放最近事件；请刷新扫描状态获取完整统计",
        }
        yield (
            "event: error\ndata: "
            + json.dumps(notice, ensure_ascii=False, separators=(",", ":"))
            + "\n\n"
        ).encode("utf-8")
    for item in replay:
        yield item.to_sse().encode("utf-8")
        after_seq = item.seq
    idle = 0
    while True:
        events, closed = await asyncio.to_thread(
            buffer.wait_for_events,
            after_seq,
            timeout=_SSE_POLL_TIMEOUT,
            limit=_MAX_SSE_WAIT,
        )
        if events:
            idle = 0
            for item in events:
                yield item.to_sse().encode("utf-8")
                after_seq = item.seq
            continue
        if closed:
            remaining, _ = buffer.replay(after_seq, limit=_MAX_SSE_REPLAY)
            for item in remaining:
                yield item.to_sse().encode("utf-8")
                after_seq = item.seq
            break
        idle += 1
        if idle >= _KEEPALIVE_EVERY:
            idle = 0
            yield b": keep-alive\n\n"


def _feedback_response(
    request: Request,
    scan_id: str,
    payload: UIScanFeedbackRequest,
) -> JSONResponse:
    manager = _scan_manager(request)
    try:
        scan = manager.get_scan(scan_id)
    except ScanError as exc:
        _raise_api_from_scan(exc)
    if scan is None:
        raise ApiError(404, "SCAN_NOT_FOUND", "扫描任务不存在")
    report_id = scan.get("report_id")
    if not report_id:
        raise ApiError(409, "REPORT_NOT_READY", "扫描尚未生成报告，暂时不能提交反馈")
    repository = getattr(request.app.state.store, "repository", None)
    if (
        repository is None
        or not callable(getattr(repository, "resolve_finding_for_run", None))
        or not callable(getattr(repository, "record_feedback", None))
    ):
        raise ApiError(
            503,
            "FEEDBACK_STORE_UNAVAILABLE",
            "反馈功能需要 SQLite 持久化存储",
        )
    try:
        finding = repository.resolve_finding_for_run(
            str(report_id),
            finding_id=payload.finding_id,
            finding_index=payload.finding_index,
            fingerprint=payload.fingerprint,
        )
    except StorageError as exc:
        raise ApiError(422, "INVALID_FEEDBACK", "反馈参数非法") from exc
    if finding is None:
        raise ApiError(404, "FINDING_NOT_FOUND", "finding 不存在或不属于当前扫描报告")
    try:
        result = repository.record_feedback(
            payload.action,
            finding_id=int(finding["id"]),
            run_id=str(finding["run_id"]),
            actor=payload.actor,
            comment=payload.comment,
            source="api",
        )
    except StorageError as exc:
        raise ApiError(500, "FEEDBACK_FAILED", "记录反馈失败") from exc
    return JSONResponse(
        status_code=201,
        content={
            "status": result["status"],
            "feedback_id": result["feedback_id"],
            "finding_id": result["finding_id"],
            "finding_index": finding.get("finding_index"),
            "run_id": result["run_id"],
            "scan_id": scan_id,
            "action": result["action"],
            "auto_rule_changes": False,
        },
        headers={"Cache-Control": "no-store"},
    )


def register_scan_routes(api: FastAPI) -> None:
    """注册 P1 扫描与 IDE/GitHub 相关路由（在 register_ui 内调用）。"""

    @api.post("/ui/api/scans", response_model=None)
    def ui_create_scan(payload: UIScanCreateRequest, request: Request) -> JSONResponse:
        manager = _scan_manager(request)
        if payload.mode == "deep_scan" and not payload.confirm_deep_scan:
            raise ApiError(
                422,
                "DEEP_SCAN_CONFIRM_REQUIRED",
                "全行 LLM 深审为实验功能，请显式确认实验警告、费用/时间与预算上限后再启动",
            )
        effective_rules = payload.rules
        if payload.skill is not None:
            registry = getattr(request.app.state, "skills_registry", None)
            if registry is None:
                raise ApiError(503, "SKILLS_UNAVAILABLE", "能力中心未启用")
            try:
                effective_rules = list(registry.resolve_scan_rules(payload.skill, payload.rules))
            except SkillError as exc:
                raise ApiError(exc.status_code, exc.code, exc.message) from exc
        try:
            if payload.source.startswith("ide_"):
                result = manager.create_ide_scan(
                    source=payload.source,
                    project_root=str(payload.project_root),
                    file_path=str(payload.file_path),
                    text=str(payload.text if payload.text is not None else ""),
                    document_version=payload.document_version,
                    is_dirty=payload.is_dirty,
                    selection=payload.resolved_selection(),
                    rules=effective_rules,
                    mode=payload.mode,
                    max_findings=payload.max_findings,
                    agent_backend=payload.agent_backend,
                    max_cost_cny=payload.max_cost_cny,
                    max_llm_calls=payload.max_llm_calls,
                    timeout_s=payload.timeout_s,
                    repo_label=payload.repo_label,
                )
                bridge = getattr(request.app.state, "ide_bridge", None)
                if bridge is not None:
                    bridge.note_scan(
                        scan_id=str(result["scan_id"]),
                        source=payload.source,
                        project_root=_resolve_ide_root(str(payload.project_root)),
                        file_path=str(result.get("primary_file") or payload.file_path),
                        content_hash=str(result.get("content_hash") or ""),
                        document_version=payload.document_version,
                        scope=str(result.get("scope") or "file"),
                    )
            elif payload.source == "github_repo":
                auth_mode = payload.resolved_auth_mode()
                auth_provider = None
                if auth_mode != "public":
                    auth_provider = build_repo_auth_provider(
                        request.app.state.settings,
                        auth_mode,
                        transport=getattr(manager, "github_transport", None),
                    )
                try:
                    result = manager.create_github_scan(
                        payload.resolved_repo(),
                        ref=payload.resolved_ref(),
                        directory=payload.resolved_directory(),
                        rules=effective_rules,
                        mode=payload.mode,
                        max_findings=payload.max_findings,
                        agent_backend=payload.agent_backend,
                        max_cost_cny=payload.max_cost_cny,
                        max_llm_calls=payload.max_llm_calls,
                        timeout_s=payload.timeout_s,
                        auth_mode=auth_mode,
                        auth_provider=auth_provider,
                    )
                except Exception:
                    if auth_provider is not None:
                        try:
                            auth_provider.close()
                        except Exception:  # noqa: BLE001
                            pass
                    raise
            else:
                result = manager.create_local_scan(
                    payload.resolved_local_path(),
                    repo_label=payload.repo_label,
                    selection=payload.resolved_selection(),
                    rules=effective_rules,
                    mode=payload.mode,
                    max_findings=payload.max_findings,
                    agent_backend=payload.agent_backend,
                    max_cost_cny=payload.max_cost_cny,
                    max_llm_calls=payload.max_llm_calls,
                    timeout_s=payload.timeout_s,
                )
        except ScanError as exc:
            _raise_api_from_scan(exc)
        content = _augment_scan_payload(request, result)
        return JSONResponse(
            status_code=201,
            content=content,
            headers={
                "Cache-Control": "no-store",
                "Location": f"/ui/api/scans/{content.get('scan_id')}",
            },
        )

    @api.get("/ui/api/scans/{scan_id}", response_model=None)
    def ui_get_scan(
        request: Request,
        scan_id: str = PathParam(min_length=1, max_length=128),
    ) -> JSONResponse:
        manager = _scan_manager(request)
        try:
            content = manager.get_scan(scan_id)
        except ScanError as exc:
            _raise_api_from_scan(exc)
        if content is None:
            raise ApiError(404, "SCAN_NOT_FOUND", "扫描任务不存在")
        return JSONResponse(
            status_code=200,
            content=_augment_scan_payload(request, content),
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/ui/api/scans/{scan_id}/events", response_model=None)
    def ui_scan_events(
        request: Request,
        scan_id: str = PathParam(min_length=1, max_length=128),
        last_event_id: int | None = Query(default=None, ge=0),
    ) -> Any:
        manager = _scan_manager(request)
        after_seq = _parse_last_event_id(request, last_event_id)
        buffer = manager.get_event_buffer(scan_id)
        if buffer is None:
            try:
                payload = manager.get_scan(scan_id)
            except ScanError as exc:
                _raise_api_from_scan(exc)
            if payload is None:
                raise ApiError(404, "SCAN_NOT_FOUND", "扫描任务不存在")
            terminal = str(payload.get("status") or "") in TERMINAL_STATUSES

            async def _single() -> AsyncIterator[bytes]:
                if terminal:
                    yield _synthetic_terminal_sse(payload)
                else:
                    notice = {
                        "scan_id": scan_id,
                        "code": "SCAN_NOT_ACTIVE",
                        "message": "扫描事件缓冲不可用（服务可能已重启）",
                    }
                    yield (
                        "event: error\ndata: "
                        + json.dumps(notice, ensure_ascii=False, separators=(",", ":"))
                        + "\n\n"
                    ).encode("utf-8")

            return StreamingResponse(
                _single(),
                media_type="text/event-stream; charset=utf-8",
                headers={
                    "Cache-Control": "no-cache, no-store",
                    "X-Accel-Buffering": "no",
                },
            )
        return StreamingResponse(
            _event_stream(buffer, after_seq, scan_id=scan_id),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-cache, no-store",
                "X-Accel-Buffering": "no",
            },
        )

    @api.post("/ui/api/scans/{scan_id}/cancel", response_model=None)
    def ui_cancel_scan(
        request: Request,
        scan_id: str = PathParam(min_length=1, max_length=128),
    ) -> JSONResponse:
        manager = _scan_manager(request)
        try:
            before = manager.get_scan(scan_id)
            if before is None:
                raise ApiError(404, "SCAN_NOT_FOUND", "扫描任务不存在")
            was_terminal = str(before.get("status") or "") in TERMINAL_STATUSES
            content = manager.cancel_scan(scan_id)
        except ScanError as exc:
            _raise_api_from_scan(exc)
        status_code = 200 if was_terminal else 202
        return JSONResponse(
            status_code=status_code,
            content=_augment_scan_payload(request, content),
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/ui/api/scans/{scan_id}/code", response_model=None)
    def ui_scan_code(
        request: Request,
        scan_id: str = PathParam(min_length=1, max_length=128),
        file_path: str = Query(min_length=1, max_length=4096),
        start_line: int = Query(default=1, ge=1),
        end_line: int | None = Query(default=None, ge=1),
    ) -> JSONResponse:
        manager = _scan_manager(request)
        try:
            content = manager.get_code_chunk(
                scan_id,
                file_path,
                start_line=start_line,
                end_line=end_line,
            )
        except ScanError as exc:
            _raise_api_from_scan(exc)
        augmented = _augment_scan_payload(request, content)
        return JSONResponse(
            status_code=200,
            content=augmented,
            headers={"Cache-Control": "no-store"},
        )

    @api.post("/ui/api/scans/{scan_id}/feedback", response_model=None)
    def ui_scan_feedback(
        scan_id: str,
        request: Request,
        payload: UIScanFeedbackRequest,
    ) -> JSONResponse:
        return _feedback_response(request, scan_id, payload)

    @api.get("/ui/api/diagnostics", response_model=None)
    def ui_diagnostics(
        request: Request,
        probe: bool = Query(default=False),
    ) -> JSONResponse:
        """环境自检：端口、代理、TLS/CA、模型状态；probe=1 时执行只读 TLS 握手探测。"""
        from .diagnostics import collect_diagnostics

        payload = collect_diagnostics(
            settings_manager=getattr(request.app.state, "settings_manager", None),
            settings=getattr(request.app.state, "settings", None),
            port=request.url.port,
            environ=dict(os.environ),
            probe_network=bool(probe),
        )
        return JSONResponse(status_code=200, content=payload, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/feedback/stats", response_model=None)
    def ui_feedback_stats(request: Request) -> JSONResponse:
        repository = getattr(request.app.state.store, "repository", None)
        if repository is None or not callable(getattr(repository, "feedback_report", None)):
            raise ApiError(503, "FEEDBACK_STORE_UNAVAILABLE", "反馈统计需要 SQLite 持久化存储")
        try:
            report = repository.feedback_report()
        except StorageError as exc:
            raise ApiError(500, "FEEDBACK_STATS_FAILED", "读取反馈统计失败") from exc
        report["auto_rule_changes"] = False
        return JSONResponse(status_code=200, content=report, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/feedback/regression", response_model=None)
    def ui_feedback_regression(
        request: Request,
        download: bool = Query(default=False),
    ) -> Any:
        """导出反馈回归候选：仅元数据，不自动改规则/评测集，不包含源码或 diff。"""
        repository = getattr(request.app.state.store, "repository", None)
        if repository is None or not callable(getattr(repository, "feedback_regression_candidates", None)):
            raise ApiError(503, "FEEDBACK_STORE_UNAVAILABLE", "反馈回归导出需要 SQLite 持久化存储")
        try:
            payload = repository.feedback_regression_candidates()
        except StorageError as exc:
            raise ApiError(500, "FEEDBACK_REGRESSION_FAILED", "读取反馈回归候选失败") from exc
        if download:
            lines = "".join(
                json.dumps(record, ensure_ascii=False) + "\n"
                for record in payload.get("records", [])
            )
            return Response(
                content=lines,
                media_type="application/x-ndjson; charset=utf-8",
                headers={
                    "Content-Disposition": 'attachment; filename="feedback-regression-candidates.jsonl"',
                    "Cache-Control": "no-store",
                },
            )
        return JSONResponse(status_code=200, content=payload, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/github/repo/inspect", response_model=None)
    def ui_github_inspect(payload: UIGitHubInspectRequest, request: Request) -> JSONResponse:
        manager = _scan_manager(request)
        current_settings = request.app.state.settings
        api_base = (
            getattr(manager, "github_api_base_url", None)
            or current_settings.github_api_base_url
        )
        timeout_s = float(
            getattr(manager, "github_http_timeout_s", None)
            or current_settings.github_http_timeout_s
        )
        transport = getattr(manager, "github_transport", None)
        ca_bundle = None
        settings_manager = getattr(request.app.state, "settings_manager", None)
        if settings_manager is not None:
            try:
                from ..tls import resolve_ca_bundle

                ca_bundle = resolve_ca_bundle(settings_manager.effective_env())
            except Exception:  # noqa: BLE001
                ca_bundle = None
        if not ca_bundle:
            ca_bundle = getattr(current_settings, "ca_bundle_path", None)
        auth_mode = normalize_repo_auth_mode(payload.resolved_auth_mode())
        auth_provider = None
        try:
            if auth_mode != "public":
                auth_provider = build_repo_auth_provider(
                    current_settings,
                    auth_mode,
                    transport=transport,
                )
            result = inspect_github_repo(
                payload.resolved_repo(),
                ref=payload.resolved_ref(),
                directory=payload.resolved_directory(),
                limits=manager.limits,
                api_base_url=api_base,
                timeout_s=timeout_s,
                transport=transport,
                auth_mode=auth_mode,
                auth_provider=auth_provider,
                ca_bundle=ca_bundle,
            )
        except ScanError as exc:
            _raise_api_from_scan(exc)
        finally:
            if auth_provider is not None:
                try:
                    auth_provider.close()
                except Exception:  # noqa: BLE001
                    pass
        return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/ide/status", response_model=None)
    def ui_ide_status(request: Request) -> JSONResponse:
        bridge = getattr(request.app.state, "ide_bridge", None)
        if bridge is None:
            return JSONResponse(
                status_code=200,
                content={
                    "connected": False,
                    "connection_state": "disconnected",
                    "client_type": None,
                    "source": None,
                    "project_root": None,
                    "active_context": None,
                    "last_scan_id": None,
                    "last_scan": None,
                    "stale": False,
                    "stale_reason": None,
                    "disk_only": True,
                    "fallback_notice": "未连接 IntelliJ 插件，仅扫描磁盘文件，无法读取未保存内容（VS Code 插件未连接时同理）",
                },
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(status_code=200, content=bridge.status(), headers={"Cache-Control": "no-store"})

    def _fallback_jump_details(payload: UIIDEJumpRequest) -> dict[str, str]:
        copy_text = f"{payload.file_path}:{payload.line_start}"
        if payload.line_end is not None and payload.line_end != payload.line_start:
            copy_text = f"{payload.file_path}:{payload.line_start}-{payload.line_end}"
        return {"fallback": "copy_path_line", "copy_text": copy_text}

    def _try_cli_jump(request: Request, payload: UIIDEJumpRequest) -> dict[str, Any] | None:
        from .ide_local import open_in_configured_ide

        scan_source: str | None = None
        manager = getattr(request.app.state, "scan_manager", None)
        if manager is not None and payload.scan_id:
            try:
                scan = manager.get_scan(payload.scan_id)
            except Exception:  # noqa: BLE001 - 仅用于优先选择 IDE 类型
                scan = None
            if isinstance(scan, Mapping):
                source_value = scan.get("source")
                if isinstance(source_value, str):
                    scan_source = source_value
        return open_in_configured_ide(
            str(getattr(request.app.state, "project_root", "") or ""),
            payload.file_path,
            payload.line_start,
            payload.line_end,
            scan_source=scan_source,
        )

    @api.post("/ui/api/ide/jump", response_model=None)
    def ui_ide_jump(payload: UIIDEJumpRequest, request: Request) -> JSONResponse:
        bridge = getattr(request.app.state, "ide_bridge", None)
        connected = False
        if bridge is not None:
            try:
                connected = bool(bridge.status().get("connected"))
            except Exception:  # noqa: BLE001
                connected = False
        if bridge is not None and connected:
            try:
                result = bridge.jump_to(
                    payload.file_path,
                    payload.line_start,
                    payload.line_end,
                )
            except ScanError as exc:
                _raise_api_from_scan(exc)
            return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})

        # 未连接扩展/插件时，若项目已一键配置免插件 IDE，尝试调用 IDE 命令行定位。
        opened = _try_cli_jump(request, payload)
        if opened is not None:
            return JSONResponse(status_code=200, content=opened, headers={"Cache-Control": "no-store"})

        if bridge is None:
            raise ApiError(
                409,
                "IDE_NOT_CONNECTED",
                "未连接 IntelliJ 插件，且未配置免插件 IDE 定位；请复制文件路径:行号并在 IDE 中打开",
                details=_fallback_jump_details(payload),
            )
        try:
            result = bridge.jump_to(
                payload.file_path,
                payload.line_start,
                payload.line_end,
            )
        except ScanError as exc:
            _raise_api_from_scan(exc)
        return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/ide/scan", response_model=None)
    def ui_ide_scan_request(
        request: Request,
        target: str = Query(default="current_file", pattern="^(current_file|selection)$"),
        payload: UIScanOptions | None = Body(default=None),
    ) -> JSONResponse:
        bridge = getattr(request.app.state, "ide_bridge", None)
        if bridge is None:
            raise ApiError(503, "IDE_BRIDGE_UNAVAILABLE", "IDE Bridge 未启用")
        options = payload.model_dump(exclude_none=True) if payload is not None else None
        try:
            result = bridge.request_scan(target=target, options=options)
        except ScanError as exc:
            _raise_api_from_scan(exc)
        return JSONResponse(status_code=202, content=result, headers={"Cache-Control": "no-store"})

    @api.websocket("/ui/ide/ws")
    async def ui_ide_websocket(websocket: WebSocket) -> None:
        bridge = getattr(api.state, "ide_bridge", None)
        if bridge is None:
            await websocket.close(code=1008)
            return
        await bridge.handle_websocket(websocket)


__all__ = ["register_scan_routes"]
