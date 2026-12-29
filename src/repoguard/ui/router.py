"""P0 本地工作台路由与静态页面注册。

仅由 ``create_app(..., enable_ui=True)`` 注册；默认 API 行为保持不变。
浏览器不持有 API Key，所有 UI 接口通过回环 Host + HttpOnly 会话 Cookie +
自定义请求头 + Origin 校验访问，并复用现有审查执行管线。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Path as PathParam, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from ..agents.reporter import render_report_markdown
from ..api.app import (
    SERVICE_VERSION,
    ApiError,
    _parse_review_diff,
    _run_with_timeout,
)
from ..api.schemas import ReviewRequest
from ..ingest.diff_parser import DiffTooLargeError, DiffTooManyFilesError
from ..ingest.git import GitDiffError, git_diff_text
from ..models import RULE_CATALOG, RULE_ORDER
from ..storage import StorageError
from .logging import read_ui_log_tail
from .schemas import UIGitReviewRequest
from .security import (
    install_ui_middleware,
    is_valid_ui_session,
    set_ui_session_cookie,
)

_STATIC_DIR = Path(__file__).with_name("static")
_REVIEW_STATUSES = ("completed", "degraded", "failed")
_ASSET_VERSION_PLACEHOLDER = "__ASSET_VERSION__"


class _NoStoreStaticFiles(StaticFiles):
    """本地工作台静态资源不缓存，避免升级后旧 JS/CSS 与新 HTML 不匹配。"""

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response


def _asset_version() -> str:
    """用静态资源（含 modules/ 子目录）最新 mtime 作为版本号，修改后自动破坏浏览器缓存。"""
    latest = 0
    for path in [*_STATIC_DIR.glob("*.js"), *_STATIC_DIR.glob("*.css"), *_STATIC_DIR.glob("modules/*.js"), *_STATIC_DIR.glob("modules/*.css")]:
        try:
            latest = max(latest, int(path.stat().st_mtime))
        except OSError:
            continue
    return str(latest or 1)


def _queue_status(store: Any) -> dict[str, Any]:
    repository = getattr(store, "repository", None)
    database = getattr(repository, "database", None)
    if database is None:
        return {"available": False, "counts": {}, "total": 0}
    try:
        with database.connection() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
            ).fetchall()
    except (StorageError, sqlite3.Error):
        return {"available": False, "counts": {}, "total": 0}
    counts: dict[str, int] = {}
    for row in rows:
        counts[str(row["status"])] = int(row["n"])
    return {"available": True, "counts": counts, "total": sum(counts.values())}


def _github_missing_config(settings: Any) -> list[str]:
    missing: list[str] = []
    if not settings.github_app_id:
        missing.append("REPOGUARD_GITHUB_APP_ID")
    if not settings.github_private_key_path:
        missing.append("REPOGUARD_GITHUB_PRIVATE_KEY_PATH")
    if not settings.github_webhook_secret:
        missing.append("REPOGUARD_GITHUB_WEBHOOK_SECRET")
    if not settings.github_allowed_repos:
        missing.append("REPOGUARD_GITHUB_ALLOWED_REPOS")
    return missing


def _review_listing_payload(request: Request, limit: int, offset: int, repo: str | None, status: str | None) -> dict[str, Any]:
    repo_filter = repo.strip() if isinstance(repo, str) and repo.strip() else None
    status_filter = status.strip().lower() if isinstance(status, str) and status.strip() else None
    if status_filter is not None and status_filter not in _REVIEW_STATUSES:
        raise ApiError(422, "INVALID_STATUS", "status 过滤值非法")
    store = request.app.state.store
    list_reviews = getattr(store, "list_reviews", None)
    if not callable(list_reviews):
        raise ApiError(503, "STORE_UNSUPPORTED", "当前存储不支持历史记录列表")
    items, total = list_reviews(
        limit=limit,
        offset=offset,
        repo=repo_filter,
        status=status_filter,
    )
    return {
        "items": list(items),
        "total": int(total),
        "limit": int(limit),
        "offset": int(offset),
    }


def _execute_ui_review(payload: ReviewRequest, request: Request) -> JSONResponse:
    current_settings = request.app.state.settings
    parsed_diff = _parse_review_diff(payload, current_settings)
    report = _run_with_timeout(
        parsed_diff,
        payload,
        request.app.state.backend_factory,
        float(current_settings.review_timeout_s),
    )
    diff_hash = hashlib.sha256(payload.diff.encode("utf-8")).hexdigest()
    run_id = request.app.state.store.put(report, diff_hash=diff_hash)
    return JSONResponse(
        status_code=200,
        content=report,
        headers={"X-Review-Id": run_id},
    )


def _safe_export_stem(run_id: str) -> str:
    cleaned = "".join(
        ch for ch in str(run_id) if ch.isascii() and (ch.isalnum() or ch in ("-", "_", "."))
    )
    return cleaned.strip(".") or "report"


def register_ui(api: FastAPI) -> None:
    """注册 P0 本地工作台：静态首页、只读状态/历史/日志、diff/git 审查入口。"""
    session_token = getattr(api.state, "ui_session_token", None)
    if not isinstance(session_token, str) or not session_token:
        raise RuntimeError("UI session token must be set before register_ui")
    install_ui_middleware(api, session_token)

    if not _STATIC_DIR.is_dir():
        raise RuntimeError("UI static assets directory is missing")
    api.mount("/ui/assets", _NoStoreStaticFiles(directory=str(_STATIC_DIR)), name="ui-assets")

    @api.get("/", include_in_schema=False, response_model=None)
    def ui_index(request: Request) -> Response:
        try:
            html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
        except OSError as exc:
            raise ApiError(500, "UI_INDEX_UNAVAILABLE", "本地工作台首页不可用") from exc
        html = html.replace(_ASSET_VERSION_PLACEHOLDER, _asset_version())
        response: Response = HTMLResponse(content=html, headers={"Cache-Control": "no-store"})
        if not is_valid_ui_session(request, session_token):
            set_ui_session_cookie(response, session_token)
        return response

    @api.get("/ui/api/status", response_model=None)
    def ui_status(request: Request) -> JSONResponse:
        current_settings = request.app.state.settings
        store = request.app.state.store
        missing_github = _github_missing_config(current_settings)
        try:
            review_count = len(store)
        except (StorageError, sqlite3.Error, TypeError):
            review_count = None
        settings_manager = getattr(request.app.state, "settings_manager", None)
        worker_manager = getattr(request.app.state, "worker_manager", None)
        task_manager = getattr(request.app.state, "task_manager", None)
        worker_status: dict[str, Any] | None = None
        if worker_manager is not None:
            try:
                worker_status = worker_manager.status()
            except Exception:  # noqa: BLE001
                worker_status = None
        github_auth: dict[str, Any] = {}
        llm_snapshot: dict[str, Any] = {}
        live_llm_settings = current_settings
        model_test: dict[str, Any] = {}
        restart_required = False
        if settings_manager is not None:
            try:
                settings_snapshot = settings_manager.snapshot()
                github_auth = settings_snapshot.get("readiness", {}).get("github", {}) or {}
                llm_snapshot = settings_snapshot.get("readiness", {}).get("llm", {}) or {}
                restart_required = bool(settings_snapshot.get("restart_required"))
                live_llm_settings = settings_manager.effective_settings()
                llm_status = getattr(settings_manager, "llm_test_status", None)
                if callable(llm_status):
                    model_test = llm_status(live_llm_settings)
            except Exception:  # noqa: BLE001
                settings_snapshot = None
        llm_missing = (
            list(getattr(live_llm_settings, "llm_missing_fields", []) or [])
            if hasattr(live_llm_settings, "llm_missing_fields")
            else []
        )
        if not llm_missing and hasattr(live_llm_settings, "llm_missing_config"):
            try:
                llm_missing = list(live_llm_settings.llm_missing_config())
            except Exception:  # noqa: BLE001
                llm_missing = []
        live_configured = bool(getattr(live_llm_settings, "live_llm_configured", False))
        queue_payload = _queue_status(store)
        queue_counts = queue_payload.get("counts", {}) if isinstance(queue_payload, dict) else {}
        if queue_payload.get("available"):
            if queue_counts.get("running"):
                queue_payload["state"] = "running"
            elif queue_counts.get("queued"):
                queue_payload["state"] = "queued"
            elif queue_counts.get("failed"):
                queue_payload["state"] = "failed"
            else:
                queue_payload["state"] = "idle"
        else:
            queue_payload["state"] = "unavailable"
        webhook_processor = getattr(request.app.state, "webhook_processor", None)
        webhook_summary = (
            webhook_processor.stats()
            if webhook_processor is not None and hasattr(webhook_processor, "stats")
            else {
                "received": 0,
                "accepted": 0,
                "duplicate": 0,
                "ignored": 0,
                "rejected": 0,
                "last_received_at": None,
                "configured": bool(current_settings.webhook_configured),
            }
        )
        tasks_summary: dict[str, Any] = {"available": task_manager is not None, "running": 0, "total": 0}
        if task_manager is not None:
            try:
                listed = task_manager.list_tasks()
                items = listed.get("items", []) if isinstance(listed, dict) else []
                tasks_summary = {
                    "available": True,
                    "total": len(items),
                    "running": sum(1 for item in items if item.get("status") in ("queued", "running")),
                    "succeeded": sum(1 for item in items if item.get("status") == "succeeded"),
                    "failed": sum(1 for item in items if item.get("status") == "failed"),
                }
            except Exception:  # noqa: BLE001
                tasks_summary = {"available": True, "total": 0, "running": 0, "succeeded": 0, "failed": 0}
        worker_payload: dict[str, Any] = {
            "configured": not missing_github,
            "managed_by_ui": worker_manager is not None,
            "queue": queue_payload,
        }
        if worker_status is not None:
            for key in (
                "service",
                "allowed_services",
                "state",
                "running",
                "pid",
                "started_at",
                "stopped_at",
                "updated_at",
                "exit_code",
                "last_error",
                "error_summary",
                "ready",
                "missing_config",
                "poll_interval_s",
                "log_path",
                "runtime_path",
                "config",
                "state_history",
            ):
                if key in worker_status:
                    worker_payload[key] = worker_status[key]
        skills_registry = getattr(request.app.state, "skills_registry", None)
        skills_summary: dict[str, Any] = {
            "available": False,
            "total": 0,
            "enabled": 0,
            "rule_packs": 0,
            "capabilities": 0,
            "rejected_count": 0,
        }
        if skills_registry is not None:
            try:
                skills_summary = {**skills_summary, **skills_registry.summary(), "available": True}
            except Exception:  # noqa: BLE001
                skills_summary["available"] = False
        from ..scan.deep_scan import deep_scan_limits_payload

        deep_scan_info = deep_scan_limits_payload()
        deep_scan_info["enabled"] = bool(getattr(current_settings, "enable_deep_scan", False))
        deep_scan_info["live_configured"] = live_configured
        from ..agents.model_policy import decide_model_policy, policy_summary

        policy_env: dict[str, str] = {}
        if settings_manager is not None:
            try:
                policy_env = settings_manager.effective_env()
            except Exception:  # noqa: BLE001
                policy_env = {}
        model_adapter = policy_summary(
            decide_model_policy(
                getattr(live_llm_settings, "llm_model_name", None) or "",
                provider=getattr(live_llm_settings, "llm_provider", None) or "openai-compatible",
                base_url=getattr(live_llm_settings, "llm_base_url", None) or "",
                environ=policy_env,
            )
        )
        payload = {
            "status": "ok",
            "version": SERVICE_VERSION,
            "service": {
                "host": current_settings.host,
                "port": request.url.port,
                "loopback_only": True,
            },
            "model": {
                "provider": live_llm_settings.llm_provider or "offline-stub",
                "name": live_llm_settings.llm_model_name or "deterministic-offline-stub",
                "live_configured": live_configured,
                "configured": live_configured,
                "connection": model_test.get("connection") or ("untested" if live_configured else "offline"),
                "connection_label": model_test.get("connection_label")
                or ("已配置 · 待测试" if live_configured else "未配置真实模型（离线 stub）"),
                "last_tested_at": model_test.get("last_tested_at"),
                "latency_ms": model_test.get("latency_ms"),
                "base_url_configured": bool(getattr(live_llm_settings, "llm_base_url", None)),
                "missing": llm_missing,
                "adapter": model_adapter,
            },
            "database": {
                "backend": getattr(store, "backend", "memory"),
                "available": bool(getattr(store, "available", True)),
                "reviews": review_count,
            },
            "github": {
                "app_configured": bool(current_settings.github_app_configured),
                "webhook_configured": bool(current_settings.webhook_configured),
                "allowlist_size": len(current_settings.github_allowed_repos),
                "configured": not missing_github,
                "missing": missing_github,
            },
            "worker": worker_payload,
            "queue": queue_payload,
            "webhook": webhook_summary,
            "llm": {
                "ready": live_configured,
                "live_configured": live_configured,
                "missing": llm_missing,
                "provider": live_llm_settings.llm_provider or "offline-stub",
                "model": live_llm_settings.llm_model_name or "deterministic-offline-stub",
                "api_key_configured": bool(
                    getattr(live_llm_settings, "llm_api_key", None) or llm_snapshot.get("api_key_configured")
                ),
                "base_url_configured": bool(
                    getattr(live_llm_settings, "llm_base_url", None) or llm_snapshot.get("base_url")
                ),
                "adapter": model_adapter,
            },
            "github_auth": {
                "modes": github_auth.get("auth_modes", []),
                "app_configured": bool(github_auth.get("app_configured", current_settings.github_app_configured)),
                "pat_configured": bool(github_auth.get("pat_configured", False)),
                "private_key_readable": bool((github_auth.get("private_key_path") or {}).get("readable", False)),
                "pat_file_readable": bool((github_auth.get("pat_file") or {}).get("readable", False)),
                "allowlist_size": int(github_auth.get("allowlist_size", len(current_settings.github_allowed_repos)) or 0),
            },
            "settings": {
                "editable": settings_manager is not None,
                "restart_required": restart_required,
                "env_file": ".env",
            },
            "tasks": tasks_summary,
            "skills": skills_summary,
            "experimental": {"deep_scan": deep_scan_info},
            "mcp": {
                "available": getattr(request.app.state, "mcp_assistant", None) is not None,
                "transport": "stdio",
                "tool_count": 5,
                "server_name": "repoguard",
            },
            "limits": {
                "max_diff_bytes": int(current_settings.max_diff_bytes),
                "max_files": int(current_settings.max_files),
                "max_findings": 100,
                "review_timeout_s": float(current_settings.review_timeout_s),
            },
            "features": {
                "ui": True,
                "diff_review": True,
                "git_range_review": True,
                "folder_scan": True,
                "ide_bridge": True,
                "github_repo_scan": True,
                "worker_control": worker_manager is not None,
                "settings_edit": settings_manager is not None,
                "github_private_repo": True,
                "eval_tasks": task_manager is not None,
                "index_tasks": task_manager is not None,
                "mcp_config": getattr(request.app.state, "mcp_assistant", None) is not None,
                "skills": skills_registry is not None,
                "deep_scan": bool(deep_scan_info.get("enabled")),
                "docker_page": True,
                "quality_dashboard": True,
            },
            "rules": [
                {
                    "id": rule_id,
                    "category": RULE_CATALOG[rule_id].category,
                    "severity": RULE_CATALOG[rule_id].severity,
                }
                for rule_id in RULE_ORDER
            ],
            "logs": {
                "available": True,
                "path": ".repoguard/logs/ui.log",
            },
            "scans": {
                "available": getattr(request.app.state, "scan_manager", None) is not None,
                "modes": [
                    {"id": "rules_fast", "label": "规则快扫", "llm": False},
                    {"id": "agent_review", "label": "规则+Agent 复核", "llm": True},
                ],
                "default_mode": "rules_fast",
                "default_agent_backend": "offline",
                "default_max_findings": 20,
                "live_configured": live_configured,
            },
            "ide": (
                request.app.state.ide_bridge.status()
                if getattr(request.app.state, "ide_bridge", None) is not None
                else {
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
                }
            ),
        }
        return JSONResponse(status_code=200, content=payload, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/reviews", response_model=None)
    def ui_list_reviews(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        repo: str | None = Query(default=None, max_length=256),
        status: str | None = Query(default=None, max_length=32),
    ) -> JSONResponse:
        content = _review_listing_payload(request, limit, offset, repo, status)
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/reviews/{run_id}", response_model=None)
    def ui_get_review(
        request: Request,
        run_id: str = PathParam(min_length=1, max_length=128),
    ) -> JSONResponse:
        report = request.app.state.store.get(run_id)
        if report is None:
            raise ApiError(404, "NOT_FOUND", "review 不存在")
        return JSONResponse(status_code=200, content=report, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/reviews/{run_id}/export", response_model=None)
    def ui_export_review(
        request: Request,
        run_id: str = PathParam(min_length=1, max_length=128),
        export_format: str = Query(default="json", alias="format", pattern="^(json|md)$"),
    ) -> Response:
        report = request.app.state.store.get(run_id)
        if report is None:
            raise ApiError(404, "NOT_FOUND", "review 不存在")
        stem = _safe_export_stem(run_id)
        if export_format == "md":
            try:
                content = render_report_markdown(report)
            except Exception as exc:  # noqa: BLE001 - 不向客户端泄漏内部细节
                raise ApiError(500, "EXPORT_FAILED", "报告 Markdown 渲染失败") from exc
            return Response(
                content=content.encode("utf-8"),
                media_type="text/markdown; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="repoguard-{stem}.md"',
                    "Cache-Control": "no-store",
                },
            )
        content_json = json.dumps(report, ensure_ascii=False, indent=2, default=str)
        return Response(
            content=content_json.encode("utf-8"),
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="repoguard-{stem}.json"',
                "Cache-Control": "no-store",
            },
        )

    @api.post("/ui/api/reviews/diff", response_model=None)
    def ui_create_diff_review(payload: ReviewRequest, request: Request) -> JSONResponse:
        return _execute_ui_review(payload, request)

    @api.post("/ui/api/reviews/git", response_model=None)
    def ui_create_git_review(payload: UIGitReviewRequest, request: Request) -> JSONResponse:
        current_settings = request.app.state.settings
        repo_path = Path(payload.repo_path).expanduser()
        if not repo_path.is_dir():
            raise ApiError(422, "INVALID_GIT_REPO", "仓库目录不存在或不可访问")
        try:
            diff_text = git_diff_text(
                repo_path,
                payload.base,
                payload.head,
                max_bytes=current_settings.max_diff_bytes,
            )
        except DiffTooLargeError as exc:
            raise ApiError(
                413,
                "DIFF_TOO_LARGE",
                f"diff 超过大小限制（最大 {current_settings.max_diff_bytes} 字节）",
                details={
                    "max_diff_bytes": current_settings.max_diff_bytes,
                    "actual_bytes": exc.actual_bytes,
                },
            ) from exc
        except DiffTooManyFilesError as exc:
            raise ApiError(
                413,
                "DIFF_TOO_MANY_FILES",
                f"diff 文件数超过限制（最多 {current_settings.max_files} 个）",
                details={"max_files": current_settings.max_files, "actual_files": exc.actual_files},
            ) from exc
        except GitDiffError as exc:
            raise ApiError(
                422,
                "GIT_DIFF_FAILED",
                "无法生成 git diff，请检查仓库路径、base/head 引用及仓库状态",
            ) from exc
        except ValueError as exc:
            raise ApiError(422, "INVALID_GIT_REQUEST", "git 审查参数非法") from exc
        repo_label = payload.repo or repo_path.resolve().name or "repo"
        review_payload = ReviewRequest(
            repo=repo_label,
            base_sha=payload.base,
            head_sha=payload.head,
            diff=diff_text,
            rules=payload.rules,
            max_findings=payload.max_findings,
            use_llm=payload.use_llm,
        )
        return _execute_ui_review(review_payload, request)

    @api.get("/ui/api/logs", response_model=None)
    def ui_logs(lines: int = Query(default=100, ge=1, le=500)) -> JSONResponse:
        return JSONResponse(
            status_code=200,
            content={
                "lines": read_ui_log_tail(lines),
                "path": ".repoguard/logs/ui.log",
            },
            headers={"Cache-Control": "no-store"},
        )

    from .dashboard import register_dashboard_routes
    from .docker_page import register_docker_routes
    from .mcp_page import register_mcp_routes
    from .path_picker import register_path_picker_routes
    from .scan_routes import register_scan_routes
    from .services import register_service_routes
    from .settings_routes import register_settings_routes
    from .skills_routes import register_skill_routes
    from .tasks import register_task_routes

    register_scan_routes(api)
    register_settings_routes(api)
    register_service_routes(api)
    register_task_routes(api)
    register_mcp_routes(api)
    register_skill_routes(api)
    register_docker_routes(api)
    register_dashboard_routes(api)
    register_path_picker_routes(api)


__all__ = ["register_ui"]
