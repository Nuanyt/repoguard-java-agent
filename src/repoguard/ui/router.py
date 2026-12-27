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
from fastapi.responses import FileResponse, JSONResponse, Response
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
    api.mount("/ui/assets", StaticFiles(directory=str(_STATIC_DIR)), name="ui-assets")

    @api.get("/", include_in_schema=False, response_model=None)
    def ui_index(request: Request) -> FileResponse:
        response = FileResponse(
            str(_STATIC_DIR / "index.html"),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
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
        payload = {
            "status": "ok",
            "version": SERVICE_VERSION,
            "service": {
                "host": current_settings.host,
                "port": request.url.port,
                "loopback_only": True,
            },
            "model": {
                "provider": current_settings.llm_provider or "offline-stub",
                "name": current_settings.llm_model_name or "deterministic-offline-stub",
                "live_configured": bool(current_settings.live_llm_configured),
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
            "worker": {
                "configured": not missing_github,
                "managed_by_ui": False,
                "queue": _queue_status(store),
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
                "worker_control": False,
                "settings_edit": False,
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
                "live_configured": bool(current_settings.live_llm_configured),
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

    from .scan_routes import register_scan_routes

    register_scan_routes(api)


__all__ = ["register_ui"]
