"""T5-2 FastAPI Webhook 路由：只读原始 body、验签后处理，快速返回 202/200/204。"""

from __future__ import annotations

from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, Response

from .security import WebhookError, read_limited_body


def _webhook_error_response(exc: WebhookError) -> JSONResponse:
    error = {"code": exc.code, "message": exc.message}
    if exc.details is not None:
        error["details"] = exc.details
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": error},
        headers=exc.headers,
    )


def register_github_webhook_route(api: FastAPI) -> None:
    """在给定 FastAPI app 上注册 ``POST /webhooks/github``。"""

    @api.post("/webhooks/github", response_model=None)
    async def github_webhook(request: Request) -> Response:
        settings = request.app.state.settings
        try:
            if not getattr(settings, "github_webhook_secret", None):
                raise WebhookError(
                    503,
                    "WEBHOOK_NOT_CONFIGURED",
                    "GitHub Webhook 未配置（缺少 REPOGUARD_GITHUB_WEBHOOK_SECRET）",
                )
            raw_body = await read_limited_body(
                request,
                int(settings.github_webhook_max_bytes),
            )
            result = request.app.state.webhook_processor.process(
                raw_body=raw_body,
                headers=request.headers,
            )
        except WebhookError as exc:
            return _webhook_error_response(exc)
        if result.status_code == 204:
            return Response(status_code=204)
        return JSONResponse(
            status_code=result.status_code,
            content=result.body if result.body is not None else {},
        )


__all__ = ["register_github_webhook_route"]
