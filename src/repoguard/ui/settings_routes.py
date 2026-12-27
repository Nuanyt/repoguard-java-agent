"""P2 设置页与 LLM 测试连接路由。"""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse

from ..api.app import ApiError
from .settings import SettingsError, SettingsManager


def _settings_manager(request: Request) -> SettingsManager:
    manager = getattr(request.app.state, "settings_manager", None)
    if not isinstance(manager, SettingsManager):
        raise ApiError(503, "SETTINGS_UNAVAILABLE", "本地配置管理未启用")
    return manager


def register_settings_routes(api: FastAPI) -> None:
    @api.get("/ui/api/settings", response_model=None)
    def ui_get_settings(request: Request) -> JSONResponse:
        manager = _settings_manager(request)
        try:
            content = manager.snapshot()
        except SettingsError as exc:
            raise ApiError(422, exc.code, exc.message, details=exc.details) from exc
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.put("/ui/api/settings", response_model=None)
    def ui_save_settings(request: Request, payload: Any = Body(...)) -> JSONResponse:
        manager = _settings_manager(request)
        try:
            result = manager.save(payload)
        except SettingsError as exc:
            status = 500 if exc.code == "SETTINGS_WRITE_FAILED" else 422
            raise ApiError(status, exc.code, exc.message, details=exc.details) from exc
        result["settings"] = manager.snapshot()
        return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/config/llm/test", response_model=None)
    def ui_test_llm(request: Request, payload: Any | None = Body(default=None)) -> JSONResponse:
        manager = _settings_manager(request)
        if payload is not None and not isinstance(payload, dict):
            raise ApiError(422, "INVALID_LLM_TEST_REQUEST", "LLM 测试请求体必须为 JSON 对象")
        status_code, content = manager.test_llm_connection(payload)
        return JSONResponse(
            status_code=status_code,
            content=content,
            headers={"Cache-Control": "no-store"},
        )


__all__ = ["register_settings_routes"]
