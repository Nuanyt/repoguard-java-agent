"""P3 能力中心路由：内置 skills 展示、启用开关与拒绝原因。"""

from __future__ import annotations

from typing import Any

from fastapi import Body, FastAPI, Path as PathParam, Request
from fastapi.responses import JSONResponse

from ..api.app import ApiError
from ..skills.loader import SkillError, SkillRegistry


def _registry(request: Request) -> SkillRegistry:
    registry = getattr(request.app.state, "skills_registry", None)
    if not isinstance(registry, SkillRegistry):
        raise ApiError(503, "SKILLS_UNAVAILABLE", "能力中心未启用")
    return registry


def _payload(registry: SkillRegistry) -> dict[str, Any]:
    return {
        "skills": registry.list_skills(),
        "rejected": registry.rejected(),
        "summary": registry.summary(),
        "auto_rule_changes": False,
        "scope_note": "内置能力只包装既有规则、只读工具与 Prompt 引用；不执行清单内脚本，不自动修改规则。",
    }


def register_skill_routes(api: FastAPI) -> None:
    @api.get("/ui/api/skills", response_model=None)
    def ui_list_skills(request: Request) -> JSONResponse:
        registry = _registry(request)
        return JSONResponse(status_code=200, content=_payload(registry), headers={"Cache-Control": "no-store"})

    @api.put("/ui/api/skills/{skill_id}", response_model=None)
    def ui_update_skill(
        request: Request,
        skill_id: str = PathParam(min_length=1, max_length=64),
        payload: Any = Body(...),
    ) -> JSONResponse:
        registry = _registry(request)
        if not isinstance(payload, dict) or set(payload.keys()) != {"enabled"}:
            raise ApiError(422, "INVALID_SKILL_UPDATE", "请求体必须仅包含 enabled 布尔字段")
        try:
            updated = registry.set_enabled(skill_id, payload.get("enabled"))
        except SkillError as exc:
            raise ApiError(exc.status_code, exc.code, exc.message) from exc
        content = _payload(registry)
        content["skill"] = updated
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})


__all__ = ["register_skill_routes"]
