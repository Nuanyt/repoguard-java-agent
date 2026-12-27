"""P3 内置能力（skills）适配层：内置清单发现、校验、启用状态与扫描规则组映射。

安全边界：
- 只读取随包发布的内置清单目录；不接受任意路径/远程清单/脚本/命令；
- 清单只引用已注册的规则 ID、只读 MCP 工具名与已有 Prompt 文件，不执行清单内容；
- 无效/未知清单被拒绝并记录原因，不影响其他有效能力；
- 启用状态写入项目运行时 ``.repoguard/skills.json``（不含密钥与源码）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator

from ..agents.prompts import PROMPTS_DIR, load_schema
from ..models import RULE_CATALOG, RULE_ORDER
from ..tools.mcp_server import MCP_TOOL_NAMES

SKILL_SCHEMA_NAME = "skill.schema.json"
BUILTIN_SKILLS_DIR = Path(__file__).with_name("builtin")
SKILLS_STATE_RELATIVE = Path(".repoguard") / "skills.json"


class SkillError(RuntimeError):
    """能力中心错误（带稳定错误码）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status_code = int(status_code)


def _prompt_exists(name: str) -> bool:
    if not isinstance(name, str) or not name or Path(name).name != name:
        return False
    if not name.endswith(".md"):
        return False
    path = (PROMPTS_DIR / name).resolve()
    try:
        return path.parent == PROMPTS_DIR.resolve() and path.is_file()
    except OSError:
        return False


def _atomic_write(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    if os.name != "nt":
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
    os.replace(temp, path)


class SkillRegistry:
    """发现并校验内置 skills，管理启用开关与扫描规则组解析。"""

    def __init__(
        self,
        project_root: str | Path | None = None,
        *,
        builtin_dir: str | Path | None = None,
    ) -> None:
        self.project_root = Path(project_root) if project_root is not None else Path.cwd()
        self.builtin_dir = Path(builtin_dir) if builtin_dir is not None else BUILTIN_SKILLS_DIR
        self.state_path = self.project_root / SKILLS_STATE_RELATIVE
        self._schema = load_schema(SKILL_SCHEMA_NAME)
        self._validator = Draft202012Validator(self._schema)
        self._skills: dict[str, dict[str, Any]] = {}
        self._rejected: list[dict[str, str]] = []
        self._enabled: dict[str, bool] = {}
        self._load_manifests()
        self._load_enabled_state()

    # ------------------------------------------------------------------ 加载与校验
    def _reject(self, file_name: str, code: str, reason: str) -> None:
        self._rejected.append({"file": file_name, "code": code, "reason": reason[:300]})

    def _validate_references(self, manifest: dict[str, Any]) -> list[str]:
        problems: list[str] = []
        rules = manifest.get("rules", [])
        tools = manifest.get("tools", [])
        prompts = manifest.get("prompts", [])
        if manifest["category"] == "rule-pack" and not rules:
            problems.append("rule-pack 必须至少引用一条已注册规则")
        for rule_id in rules:
            if rule_id not in RULE_CATALOG:
                problems.append(f"未知规则引用: {rule_id}")
        known_tools = set(MCP_TOOL_NAMES)
        for tool in tools:
            if tool not in known_tools:
                problems.append(f"未知只读工具引用: {tool}")
        for prompt in prompts:
            if not _prompt_exists(prompt):
                problems.append(f"Prompt 引用不存在或非法: {prompt}")
        return problems

    def _load_manifests(self) -> None:
        if not self.builtin_dir.is_dir():
            return
        for path in sorted(self.builtin_dir.glob("*.json"), key=lambda item: item.name):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._reject(path.name, "SKILL_MANIFEST_INVALID", "清单不是合法 JSON")
                continue
            if not isinstance(raw, dict):
                self._reject(path.name, "SKILL_MANIFEST_INVALID", "清单顶层必须为 JSON 对象")
                continue
            errors = sorted(
                self._validator.iter_errors(raw),
                key=lambda item: [str(part) for part in item.absolute_path],
            )
            if errors:
                first = errors[0]
                location = "/".join(str(part) for part in first.absolute_path) or "$"
                self._reject(
                    path.name,
                    "SKILL_MANIFEST_INVALID",
                    f"清单不符合 schema: {location}: {first.message}",
                )
                continue
            manifest = {
                "schema_version": str(raw["schema_version"]),
                "id": str(raw["id"]),
                "name": str(raw["name"]),
                "description": str(raw["description"]),
                "category": str(raw["category"]),
                "rules": list(raw.get("rules", [])),
                "tools": list(raw.get("tools", [])),
                "prompts": list(raw.get("prompts", [])),
                "enabled_by_default": bool(raw.get("enabled_by_default", True)),
                "experimental": bool(raw.get("experimental", False)),
            }
            problems = self._validate_references(manifest)
            if problems:
                self._reject(path.name, "SKILL_REFERENCE_INVALID", "；".join(problems))
                continue
            if manifest["id"] in self._skills:
                self._reject(path.name, "SKILL_DUPLICATE_ID", f"重复的 skill id: {manifest['id']}")
                continue
            self._skills[manifest["id"]] = manifest

    def _load_enabled_state(self) -> None:
        saved: dict[str, Any] = {}
        if self.state_path.is_file():
            try:
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("enabled"), dict):
                    saved = raw["enabled"]
            except (OSError, ValueError):
                saved = {}
        for skill_id, manifest in self._skills.items():
            value = saved.get(skill_id)
            self._enabled[skill_id] = bool(value) if isinstance(value, bool) else bool(manifest["enabled_by_default"])

    def _save_enabled_state(self) -> None:
        try:
            _atomic_write(self.state_path, {"schema_version": "1", "enabled": dict(sorted(self._enabled.items()))})
        except OSError as exc:
            raise SkillError("SKILL_STATE_WRITE_FAILED", "无法保存能力启用状态", status_code=500) from exc

    # ------------------------------------------------------------------ 公共查询
    def _public_skill(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        rules = [
            {
                "id": rule_id,
                "category": RULE_CATALOG[rule_id].category,
                "severity": RULE_CATALOG[rule_id].severity,
            }
            for rule_id in manifest["rules"]
        ]
        return {
            **dict(manifest),
            "rules": rules,
            "rule_ids": list(manifest["rules"]),
            "enabled": bool(self._enabled.get(str(manifest["id"]), False)),
        }

    def list_skills(self) -> list[dict[str, Any]]:
        order = {rule_id: index for index, rule_id in enumerate(RULE_ORDER)}
        items = [self._public_skill(item) for item in self._skills.values()]
        items.sort(
            key=lambda item: (
                0 if item["category"] == "rule-pack" else 1,
                min((order.get(rule_id, 99) for rule_id in item["rule_ids"]), default=99),
                item["id"],
            )
        )
        return items

    def rejected(self) -> list[dict[str, str]]:
        return [dict(item) for item in self._rejected]

    def get(self, skill_id: str) -> dict[str, Any]:
        if not isinstance(skill_id, str) or skill_id not in self._skills:
            raise SkillError("SKILL_NOT_FOUND", "能力不存在", status_code=404)
        return self._public_skill(self._skills[skill_id])

    def summary(self) -> dict[str, Any]:
        skills = self.list_skills()
        return {
            "available": True,
            "total": len(skills),
            "enabled": sum(1 for item in skills if item["enabled"]),
            "rule_packs": sum(1 for item in skills if item["category"] == "rule-pack"),
            "capabilities": sum(1 for item in skills if item["category"] == "capability"),
            "rejected_count": len(self._rejected),
            "note": "内置能力仅描述既有规则/工具/Prompt；不执行脚本，不自动修改规则。",
        }

    def set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        if skill_id not in self._skills:
            raise SkillError("SKILL_NOT_FOUND", "能力不存在", status_code=404)
        if not isinstance(enabled, bool):
            raise SkillError("INVALID_SKILL_STATE", "enabled 必须为布尔值")
        self._enabled[skill_id] = enabled
        self._save_enabled_state()
        return self.get(skill_id)

    def resolve_scan_rules(
        self,
        skill_id: str | None,
        rules: Sequence[str] | None = None,
    ) -> tuple[str, ...] | None:
        """校验 skill 启用状态并返回其规则组；与显式 rules 冲突时拒绝。"""
        if skill_id is None:
            return tuple(rules) if rules is not None else None
        if not isinstance(skill_id, str) or skill_id not in self._skills:
            raise SkillError("SKILL_NOT_FOUND", "能力不存在", status_code=422)
        if not self._enabled.get(skill_id, False):
            raise SkillError("SKILL_DISABLED", "该能力已在能力中心禁用", status_code=409)
        manifest = self._skills[skill_id]
        skill_rules = tuple(manifest["rules"])
        if not skill_rules:
            raise SkillError("SKILL_HAS_NO_RULES", "该能力不包含规则组，不能用于规则扫描", status_code=422)
        if rules is not None:
            normalized = tuple(dict.fromkeys(str(item) for item in rules))
            if set(normalized) != set(skill_rules):
                raise SkillError(
                    "SKILL_RULES_CONFLICT",
                    "所选技能与显式规则列表不一致，请只选择技能或匹配其规则组",
                    status_code=422,
                )
        return skill_rules


__all__ = [
    "BUILTIN_SKILLS_DIR",
    "SKILL_SCHEMA_NAME",
    "SKILLS_STATE_RELATIVE",
    "SkillError",
    "SkillRegistry",
]
