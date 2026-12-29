"""T4-2/T5-2/T5-5 FastAPI 应用：健康检查、审查、GitHub Webhook 与反馈入口。

安全边界：
- ``POST /review`` 只接收 diff 文本与元数据，模型 ``extra="forbid"`` 拒绝任何
  服务器路径字段；读取仓库文件/执行命令的入口不复用用户输入路径；
- diff 字节数与文件段数量在解析前/解析时校验，超限返回 413；
- 非 localhost 绑定必须配置 ``REPOGUARD_API_KEY``，配置后要求 ``X-API-Key``；
- ``POST /webhooks/github`` 使用 Webhook HMAC 签名鉴权（不要求 ``X-API-Key``），
  读取原始字节并限制大小，验签通过后才解析 JSON；``pull_request`` 入队审查，
  ``issue_comment`` 只处理仓库协作者对当前 run finding 的 ``/rg`` 指令并写反馈；
- ``POST /feedback`` 与 ``GET /feedback/stats`` 强制要求配置并校验 ``X-API-Key``，
  仅记录反馈与输出规则统计，不自动修改任何规则；
- 所有错误统一返回 ``{"error": {"code", "message", "details?"}}``，不返回堆栈、
  diff 原文或密钥；``GET /health`` 不触发外部调用、不暴露密钥。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any, Callable, Mapping

from fastapi import FastAPI, Path, Request
from pathlib import Path as FileSystemPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..agents import (
    LLMConfigError,
    OfflineStubBackend,
    create_llm_backend_from_env,
    run_agent_review,
)
from ..ingest.diff_parser import (
    DiffParseError,
    DiffTooLargeError,
    DiffTooManyFilesError,
    ParsedDiff,
    parse_unified_diff,
)
from ..storage import StorageError
from ..webhook import (
    GitHubWebhookProcessor,
    InMemoryJobQueue,
    SqliteJobQueue,
    register_github_webhook_route,
)
from .config import ApiSettings, load_api_settings
from .schemas import FeedbackRequest, ReviewRequest
from .store import InMemoryReviewStore, SqliteReviewStore

SERVICE_VERSION = "0.2.0"
BODY_OVERHEAD_BYTES = 64 * 1024
UI_SCAN_MAX_BODY_BYTES = 4 * 1024 * 1024

BackendFactory = Callable[[bool], Any]

_ERROR_CODE_BY_STATUS = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "INVALID_REQUEST",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
    503: "SERVICE_UNAVAILABLE",
    504: "GATEWAY_TIMEOUT",
}
_ERROR_MESSAGE_BY_STATUS = {
    400: "请求格式错误",
    401: "缺少或无效的 API Key",
    404: "资源不存在",
    405: "请求方法不允许",
    500: "服务器内部错误",
}


class ApiError(Exception):
    """带统一错误码与可选响应头的 API 异常。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Any | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = details
        self.headers = dict(headers) if headers else None


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    details: Any | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return JSONResponse(
        status_code=status_code,
        content={"error": error},
        headers=dict(headers) if headers else None,
    )


def _default_backend_factory(use_llm: bool) -> Any:
    if use_llm:
        return create_llm_backend_from_env()
    return OfflineStubBackend()


def _sanitize_validation_errors(exc: RequestValidationError) -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    for item in exc.errors():
        location = ".".join(str(part) for part in item.get("loc", ()))
        details.append(
            {
                "loc": location,
                "message": str(item.get("msg", "invalid value")),
                "type": str(item.get("type", "value_error")),
            }
        )
    return details


def _require_api_key(request: Request) -> None:
    settings: ApiSettings = request.app.state.settings
    if not settings.requires_auth:
        return
    provided = request.headers.get("x-api-key")
    expected = settings.api_key
    if not expected:
        raise ApiError(
            401,
            "UNAUTHORIZED",
            "非 localhost 绑定已启用，但服务端未配置 API Key",
            headers={"WWW-Authenticate": "X-API-Key"},
        )
    if provided is None or not hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise ApiError(
            401,
            "UNAUTHORIZED",
            "缺少或无效的 X-API-Key",
            headers={"WWW-Authenticate": "X-API-Key"},
        )


def _require_feedback_auth(request: Request) -> None:
    """反馈接口必须配置并校验 API Key（本地绑定也不例外）。"""
    settings: ApiSettings = request.app.state.settings
    expected = settings.api_key
    if not expected:
        raise ApiError(
            401,
            "UNAUTHORIZED",
            "反馈接口要求服务端配置 REPOGUARD_API_KEY",
            headers={"WWW-Authenticate": "X-API-Key"},
        )
    provided = request.headers.get("x-api-key")
    if provided is None or not hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise ApiError(
            401,
            "UNAUTHORIZED",
            "缺少或无效的 X-API-Key",
            headers={"WWW-Authenticate": "X-API-Key"},
        )


def _feedback_repository(request: Request) -> Any:
    repository = getattr(request.app.state.store, "repository", None)
    if repository is None or not callable(getattr(repository, "record_feedback", None)) or not callable(
        getattr(repository, "feedback_report", None)
    ):
        raise ApiError(
            503,
            "FEEDBACK_STORE_UNAVAILABLE",
            "反馈接口需要 SQLite 持久化存储",
        )
    return repository


def _parse_review_diff(payload: ReviewRequest, settings: ApiSettings) -> ParsedDiff:
    if not payload.diff.strip():
        raise ApiError(422, "EMPTY_DIFF", "diff 不能为空")
    try:
        return parse_unified_diff(
            payload.diff,
            max_bytes=settings.max_diff_bytes,
            max_files=settings.max_files,
        )
    except DiffTooLargeError as exc:
        raise ApiError(
            413,
            "DIFF_TOO_LARGE",
            f"diff 超过大小限制（最大 {settings.max_diff_bytes} 字节）",
            details={"max_diff_bytes": settings.max_diff_bytes, "actual_bytes": exc.actual_bytes},
        ) from exc
    except DiffTooManyFilesError as exc:
        raise ApiError(
            413,
            "DIFF_TOO_MANY_FILES",
            f"diff 文件数超过限制（最多 {settings.max_files} 个）",
            details={"max_files": settings.max_files, "actual_files": exc.actual_files},
        ) from exc
    except DiffParseError as exc:
        raise ApiError(422, "INVALID_DIFF", f"unified diff 解析失败: {exc}") from exc
    except ValueError as exc:
        raise ApiError(422, "INVALID_DIFF", f"unified diff 参数错误: {exc}") from exc


def _execute_review(
    parsed_diff: ParsedDiff,
    payload: ReviewRequest,
    backend_factory: BackendFactory,
) -> dict[str, Any]:
    backend: Any | None = None
    try:
        try:
            backend = backend_factory(payload.use_llm)
        except LLMConfigError as exc:
            raise ApiError(
                503,
                "LLM_NOT_CONFIGURED",
                "LLM 后端未配置或不可用；请设置环境变量或使用 use_llm=false",
            ) from exc
        result = run_agent_review(
            parsed_diff,
            backend=backend,
            repo=payload.repo,
            base_sha=payload.base_sha,
            head_sha=payload.head_sha,
            allowed_rules=tuple(payload.rules) if payload.rules is not None else None,
            max_findings=payload.max_findings,
        )
        return result.report
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                pass


def _run_with_timeout(
    parsed_diff: ParsedDiff,
    payload: ReviewRequest,
    backend_factory: BackendFactory,
    timeout_s: float,
) -> dict[str, Any]:
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="repoguard-review")
    future = executor.submit(_execute_review, parsed_diff, payload, backend_factory)
    try:
        return future.result(timeout=timeout_s)
    except FutureTimeoutError as exc:
        future.cancel()
        raise ApiError(504, "REVIEW_TIMEOUT", "review 执行超时") from exc
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一返回，不向客户端泄漏堆栈
        raise ApiError(500, "REVIEW_FAILED", "review 执行失败") from exc
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def create_app(
    settings: ApiSettings | None = None,
    *,
    backend_factory: BackendFactory | None = None,
    store: InMemoryReviewStore | SqliteReviewStore | Any | None = None,
    webhook_receipt_store: Any | None = None,
    job_queue: Any | None = None,
    enable_ui: bool = False,
    project_root: str | FileSystemPath | None = None,
    environ: Mapping[str, str] | None = None,
) -> FastAPI:
    resolved_settings = settings if settings is not None else load_api_settings()
    resolved_store = store if store is not None else SqliteReviewStore(resolved_settings.db_path)
    resolved_factory: BackendFactory = backend_factory or _default_backend_factory
    queue_options = {
        "max_attempts": int(resolved_settings.github_job_max_attempts),
        "lease_timeout_s": float(resolved_settings.github_job_lease_s),
        "retry_base_delay_s": float(resolved_settings.github_job_retry_base_s),
    }
    if job_queue is not None:
        resolved_job_queue = job_queue
    elif webhook_receipt_store is not None and hasattr(webhook_receipt_store, "claim"):
        resolved_job_queue = webhook_receipt_store
    elif isinstance(resolved_store, SqliteReviewStore):
        resolved_job_queue = SqliteJobQueue(
            resolved_store.repository.database,
            **queue_options,
        )
    else:
        resolved_job_queue = InMemoryJobQueue(**queue_options)
    if webhook_receipt_store is not None:
        resolved_webhook_store = webhook_receipt_store
    else:
        resolved_webhook_store = resolved_job_queue
    allowlist = resolved_settings.github_repository_allowlist()
    webhook_processor = GitHubWebhookProcessor(
        secret=resolved_settings.github_webhook_secret,
        allowlist=allowlist,
        receipts=resolved_webhook_store,
        skip_draft=resolved_settings.github_skip_draft,
        pipeline_config_hash=resolved_settings.github_pipeline_config_hash,
        feedback_store=getattr(resolved_store, "repository", None),
    )

    api = FastAPI(
        title="RepoGuard API",
        description="Java/Spring Boot PR 审查 Agent（MVP）",
        version=SERVICE_VERSION,
    )
    api.state.settings = resolved_settings
    api.state.backend_factory = resolved_factory
    api.state.store = resolved_store
    api.state.webhook_receipt_store = resolved_webhook_store
    api.state.job_queue = resolved_job_queue
    api.state.github_repository_allowlist = allowlist
    api.state.webhook_processor = webhook_processor
    api.state.project_root = FileSystemPath(project_root) if project_root is not None else FileSystemPath.cwd()
    api.state.environ = environ

    @api.middleware("http")
    async def _limit_review_body(request: Request, call_next):
        if request.method == "POST" and request.url.path in (
            "/review",
            "/ui/api/reviews/diff",
        ):
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    length = int(content_length)
                except ValueError:
                    return _error_response(400, "BAD_REQUEST", "Content-Length 非法")
                max_body = resolved_settings.max_diff_bytes + BODY_OVERHEAD_BYTES
                if length > max_body:
                    return _error_response(
                        413,
                        "DIFF_TOO_LARGE",
                        f"请求体超过限制（最大 diff {resolved_settings.max_diff_bytes} 字节）",
                        details={"max_diff_bytes": resolved_settings.max_diff_bytes},
                    )
        if request.method == "POST" and request.url.path == "/ui/api/scans":
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    length = int(content_length)
                except ValueError:
                    return _error_response(400, "BAD_REQUEST", "Content-Length 非法")
                if length > UI_SCAN_MAX_BODY_BYTES:
                    return _error_response(
                        413,
                        "SCAN_BODY_TOO_LARGE",
                        f"扫描请求体超过限制（最大 {UI_SCAN_MAX_BODY_BYTES} 字节）",
                        details={"max_body_bytes": UI_SCAN_MAX_BODY_BYTES},
                    )
        return await call_next(request)

    @api.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(
            exc.status_code,
            exc.code,
            exc.message,
            details=exc.details,
            headers=exc.headers,
        )

    @api.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            422,
            "INVALID_REQUEST",
            "请求校验失败",
            details=_sanitize_validation_errors(exc),
        )

    @api.exception_handler(StarletteHTTPException)
    async def _handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _ERROR_CODE_BY_STATUS.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = _ERROR_MESSAGE_BY_STATUS.get(exc.status_code, "请求失败")
        headers = getattr(exc, "headers", None)
        return _error_response(exc.status_code, code, message, headers=headers)

    @api.exception_handler(StorageError)
    async def _handle_storage_error(request: Request, exc: StorageError) -> JSONResponse:
        return _error_response(500, "STORAGE_ERROR", "报告存储操作失败")

    @api.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        return _error_response(500, "INTERNAL_ERROR", "服务器内部错误")

    @api.get("/health", response_model=None)
    def health(request: Request) -> JSONResponse:
        current_settings: ApiSettings = request.app.state.settings
        current_store = request.app.state.store
        store_backend = getattr(current_store, "backend", "memory")
        store_available = bool(getattr(current_store, "available", True))
        model_settings = current_settings
        settings_manager = getattr(request.app.state, "settings_manager", None)
        model_test: dict[str, Any] = {}
        if settings_manager is not None:
            try:
                model_settings = settings_manager.effective_settings()
            except Exception:  # noqa: BLE001
                model_settings = current_settings
            llm_status = getattr(settings_manager, "llm_test_status", None)
            if callable(llm_status):
                try:
                    model_test = llm_status(model_settings)
                except Exception:  # noqa: BLE001
                    model_test = {}
        live_configured = bool(getattr(model_settings, "live_llm_configured", False))
        from ..agents.model_policy import decide_model_policy, policy_summary

        policy_env: dict[str, str] = {}
        if settings_manager is not None:
            try:
                policy_env = settings_manager.effective_env()
            except Exception:  # noqa: BLE001
                policy_env = {}
        model_adapter = policy_summary(
            decide_model_policy(
                getattr(model_settings, "llm_model_name", None) or "",
                provider=getattr(model_settings, "llm_provider", None) or "openai-compatible",
                base_url=getattr(model_settings, "llm_base_url", None) or "",
                environ=policy_env,
            )
        )
        payload = {
            "status": "ok",
            "version": SERVICE_VERSION,
            "model": {
                "provider": model_settings.llm_provider or "offline-stub",
                "name": model_settings.llm_model_name or "deterministic-offline-stub",
                "live_configured": live_configured,
                "configured": live_configured,
                "connection": model_test.get("connection") or ("untested" if live_configured else "offline"),
                "connection_label": model_test.get("connection_label")
                or ("已配置 · 待测试" if live_configured else "未配置真实模型（离线 stub）"),
                "last_tested_at": model_test.get("last_tested_at"),
                "missing": list(model_settings.llm_missing()),
                "adapter": model_adapter,
            },
            "database": {"backend": store_backend, "available": store_available},
            "github": {
                "app_configured": bool(current_settings.github_app_configured),
                "webhook_configured": bool(current_settings.webhook_configured),
                "allowlist_size": len(current_settings.github_allowed_repos),
            },
        }
        return JSONResponse(status_code=200, content=payload)

    @api.post("/review", response_model=None)
    def create_review(payload: ReviewRequest, request: Request) -> JSONResponse:
        _require_api_key(request)
        current_settings: ApiSettings = request.app.state.settings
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

    @api.get("/review/{review_id}", response_model=None)
    def get_review(
        request: Request,
        review_id: str = Path(min_length=1, max_length=128),
    ) -> JSONResponse:
        _require_api_key(request)
        report = request.app.state.store.get(review_id)
        if report is None:
            raise ApiError(404, "NOT_FOUND", "review 不存在")
        return JSONResponse(status_code=200, content=report)

    @api.post("/feedback", response_model=None)
    def create_feedback(payload: FeedbackRequest, request: Request) -> JSONResponse:
        _require_feedback_auth(request)
        repository = _feedback_repository(request)
        finding = repository.resolve_finding_for_pr(
            payload.repo,
            payload.pr_number,
            finding_id=payload.finding_id,
        )
        if finding is None:
            raise ApiError(
                404,
                "FINDING_NOT_FOUND",
                "finding 不存在或不属于指定 repo/PR 的当前 run",
            )
        result = repository.record_feedback(
            payload.action,
            finding_id=payload.finding_id,
            run_id=str(finding["run_id"]),
            actor=payload.actor,
            comment=payload.comment,
            repo=payload.repo,
            pr_number=payload.pr_number,
            source="api",
        )
        return JSONResponse(
            status_code=201,
            content={
                "status": result["status"],
                "feedback_id": result["feedback_id"],
                "finding_id": result["finding_id"],
                "run_id": result["run_id"],
                "action": result["action"],
            },
        )

    @api.get("/feedback/stats", response_model=None)
    def get_feedback_stats(request: Request) -> JSONResponse:
        _require_feedback_auth(request)
        repository = _feedback_repository(request)
        return JSONResponse(status_code=200, content=repository.feedback_report())

    register_github_webhook_route(api)
    if enable_ui:
        from ..scan.manager import ScanManager
        from ..tls import resolve_ca_bundle
        from ..ui.ide_bridge import IDEBridge
        from ..ui.mcp_page import MCPConfigAssistant
        from ..ui.router import register_ui
        from ..ui.services import WorkerServiceManager
        from ..ui.settings import SettingsManager
        from ..ui.tasks import TaskManager

        api.state.ui_enabled = True
        api.state.ui_session_token = secrets.token_urlsafe(32)
        settings_manager = SettingsManager(
            api.state.project_root,
            environ=environ,
            app_settings=resolved_settings,
        )
        api.state.settings_manager = settings_manager

        def _effective_settings() -> ApiSettings:
            try:
                return settings_manager.effective_settings()
            except Exception:  # noqa: BLE001
                return resolved_settings

        def _effective_env() -> dict[str, str]:
            try:
                return dict(settings_manager.effective_env())
            except Exception:  # noqa: BLE001
                return {}

        def _ui_backend_factory(use_llm: bool) -> Any:
            """真实 LLM 后端按当前生效配置（.env + 进程环境）动态构建，保存后无需重启。"""
            if not use_llm:
                return OfflineStubBackend()
            return create_llm_backend_from_env(_effective_env())

        dynamic_factory: BackendFactory = (
            _ui_backend_factory if backend_factory is None else resolved_factory
        )
        if backend_factory is None:
            api.state.backend_factory = dynamic_factory

        def _github_ca_bundle() -> str | None:
            return resolve_ca_bundle(_effective_env()) or getattr(resolved_settings, "ca_bundle_path", None)

        scan_manager = ScanManager(
            resolved_store,
            dynamic_factory,
            default_timeout_s=120.0,
            github_api_base_url=resolved_settings.github_api_base_url,
            github_http_timeout_s=float(resolved_settings.github_http_timeout_s),
            github_ca_bundle_provider=_github_ca_bundle,
            enable_deep_scan=bool(getattr(resolved_settings, "enable_deep_scan", False)),
            structured_log_root=api.state.project_root,
        )
        api.state.scan_manager = scan_manager
        api.state.ide_bridge = IDEBridge(scan_manager=scan_manager)

        api.state.worker_manager = WorkerServiceManager(
            resolved_settings,
            api.state.project_root,
            settings_provider=_effective_settings,
            environ_provider=_effective_env,
            environ=environ,
        )
        api.state.task_manager = TaskManager(
            resolved_settings,
            api.state.project_root,
            settings_provider=_effective_settings,
            environ_provider=_effective_env,
            environ=environ,
        )
        api.state.mcp_assistant = MCPConfigAssistant(api.state.project_root)
        from ..skills.loader import SkillRegistry

        api.state.skills_registry = SkillRegistry(api.state.project_root)
        register_ui(api)
    else:
        api.state.ui_enabled = False
        api.state.ui_session_token = None
        api.state.scan_manager = None
        api.state.ide_bridge = None
        api.state.settings_manager = None
        api.state.worker_manager = None
        api.state.task_manager = None
        api.state.mcp_assistant = None
        api.state.skills_registry = None
    return api


def __getattr__(name: str) -> Any:
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ApiError",
    "SERVICE_VERSION",
    "app",  # noqa: F822 - lazy PEP 562 export
    "create_app",
]
