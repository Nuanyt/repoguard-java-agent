"""P3 内置能力适配层：清单引用校验、拒绝原因、启用开关、API 与扫描规则组映射。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.models import RULE_ORDER
from repoguard.skills import BUILTIN_SKILLS_DIR, SkillError, SkillRegistry
from repoguard.tools.mcp_server import MCP_TOOL_NAMES

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}

JAVA_SOURCE = """package com.demo;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
@Service
public class OrderServiceImpl {
    @Transactional
    public void createOrder() {
        this.saveOrderItem();
    }
    public void saveOrderItem() {}
}
"""


def _client(tmp_path: Path):
    settings = ApiSettings(host="127.0.0.1", api_key="skills-api-secret", db_path=str(tmp_path / "skills.db"))
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _registry(tmp_path: Path) -> SkillRegistry:
    return SkillRegistry(tmp_path)


def test_builtin_manifests_cover_all_rules_and_reference_existing_tools_and_prompts(tmp_path):
    registry = _registry(tmp_path)
    skills = registry.list_skills()
    rejected = registry.rejected()
    assert rejected == []
    assert len(skills) == 8
    rule_packs = [item for item in skills if item["category"] == "rule-pack"]
    capabilities = [item for item in skills if item["category"] == "capability"]
    assert len(rule_packs) == 5
    assert len(capabilities) == 3
    covered: list[str] = []
    for skill in skills:
        assert skill["schema_version"] == "1"
        assert skill["enabled"] is True
        assert set(skill["tools"]) <= set(MCP_TOOL_NAMES)
        for prompt in skill["prompts"]:
            assert (Path(__file__).resolve().parents[2] / "prompts" / prompt).is_file()
        for rule in skill["rules"]:
            covered.append(rule["id"])
    for pack in rule_packs:
        assert pack["rules"]
        assert sorted(pack["rule_ids"]) == sorted(set(pack["rule_ids"]))
    # 所有 12 条规则被 5 个规则组无重复、无遗漏覆盖；全选与全部启用规则组等价。
    assert sorted(covered) == sorted(RULE_ORDER)
    assert len(covered) == len(set(covered)) == 12
    assert BUILTIN_SKILLS_DIR.is_dir()


def test_invalid_unknown_duplicate_and_script_manifests_are_rejected_with_reasons(tmp_path):
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    valid = {
        "schema_version": "1",
        "id": "valid-pack",
        "name": "有效规则组",
        "description": "仅引用已注册规则与工具",
        "category": "rule-pack",
        "rules": ["TX-001"],
        "tools": ["read_file"],
        "prompts": ["reviewer_v1.md"],
        "enabled_by_default": True,
    }
    (builtin / "valid.json").write_text(json.dumps(valid, ensure_ascii=False), encoding="utf-8")
    duplicate = {**valid, "name": "重复 ID"}
    (builtin / "z-duplicate.json").write_text(json.dumps(duplicate, ensure_ascii=False), encoding="utf-8")
    unknown_rule = {**valid, "id": "bad-rule", "rules": ["XX-999"]}
    (builtin / "bad-rule.json").write_text(json.dumps(unknown_rule, ensure_ascii=False), encoding="utf-8")
    unknown_tool = {**valid, "id": "bad-tool", "rules": [], "category": "capability", "tools": ["run_shell"]}
    (builtin / "bad-tool.json").write_text(json.dumps(unknown_tool, ensure_ascii=False), encoding="utf-8")
    missing_prompt = {**valid, "id": "bad-prompt", "rules": [], "category": "capability", "prompts": ["missing_v1.md"]}
    (builtin / "bad-prompt.json").write_text(json.dumps(missing_prompt, ensure_ascii=False), encoding="utf-8")
    script_manifest = {**valid, "id": "script-pack", "script": "import os; os.system('rm -rf /')"}
    (builtin / "script.json").write_text(json.dumps(script_manifest, ensure_ascii=False), encoding="utf-8")
    (builtin / "broken.json").write_text("{not-json", encoding="utf-8")

    registry = SkillRegistry(tmp_path, builtin_dir=builtin)
    assert [item["id"] for item in registry.list_skills()] == ["valid-pack"]
    rejected = {item["file"]: item for item in registry.rejected()}
    assert set(rejected) == {
        "broken.json",
        "z-duplicate.json",
        "bad-rule.json",
        "bad-tool.json",
        "bad-prompt.json",
        "script.json",
    }
    assert rejected["broken.json"]["code"] == "SKILL_MANIFEST_INVALID"
    assert rejected["z-duplicate.json"]["code"] == "SKILL_DUPLICATE_ID"
    assert rejected["bad-rule.json"]["code"] == "SKILL_REFERENCE_INVALID"
    assert "XX-999" in rejected["bad-rule.json"]["reason"]
    assert rejected["bad-tool.json"]["code"] == "SKILL_REFERENCE_INVALID"
    assert "run_shell" in rejected["bad-tool.json"]["reason"]
    assert rejected["bad-prompt.json"]["code"] == "SKILL_REFERENCE_INVALID"
    assert rejected["script.json"]["code"] == "SKILL_MANIFEST_INVALID"
    assert "script" not in json.dumps(registry.summary())


def test_enable_state_persistence_and_rule_resolution_errors(tmp_path):
    registry = _registry(tmp_path)
    assert registry.resolve_scan_rules("spring-tx", None) == ("TX-001", "TX-002")
    assert registry.resolve_scan_rules("spring-tx", ["TX-002", "TX-001"]) == ("TX-001", "TX-002")
    with pytest.raises(SkillError) as conflict:
        registry.resolve_scan_rules("spring-tx", ["TX-001"])
    assert conflict.value.code == "SKILL_RULES_CONFLICT"
    with pytest.raises(SkillError) as no_rules:
        registry.resolve_scan_rules("ast-context")
    assert no_rules.value.code == "SKILL_HAS_NO_RULES"
    with pytest.raises(SkillError) as unknown:
        registry.resolve_scan_rules("not-exist")
    assert unknown.value.code == "SKILL_NOT_FOUND"

    updated = registry.set_enabled("spring-tx", False)
    assert updated["enabled"] is False
    state_file = tmp_path / ".repoguard" / "skills.json"
    assert state_file.is_file()
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["enabled"]["spring-tx"] is False
    with pytest.raises(SkillError) as disabled:
        registry.resolve_scan_rules("spring-tx")
    assert disabled.value.code == "SKILL_DISABLED"

    reloaded = SkillRegistry(tmp_path)
    assert reloaded.get("spring-tx")["enabled"] is False
    assert reloaded.set_enabled("spring-tx", True)["enabled"] is True
    assert reloaded.resolve_scan_rules("spring-tx") == ("TX-001", "TX-002")


def test_skills_api_auth_summary_and_toggle_validation(tmp_path):
    client, _app = _client(tmp_path)
    denied = client.get("/ui/api/skills")
    assert denied.status_code != 200
    response = client.get("/ui/api/skills", headers=UI_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["summary"]["total"] == 8
    assert body["summary"]["rejected_count"] == 0
    assert body["auto_rule_changes"] is False
    assert "不执行" in body["scope_note"]

    bad = client.put("/ui/api/skills/spring-tx", headers=UI_HEADERS, json={"enabled": "yes"})
    assert bad.status_code == 422
    extra = client.put("/ui/api/skills/spring-tx", headers=UI_HEADERS, json={"enabled": True, "x": 1})
    assert extra.status_code == 422
    missing = client.put("/ui/api/skills/not-exist", headers=UI_HEADERS, json={"enabled": False})
    assert missing.status_code == 404

    toggled = client.put("/ui/api/skills/spring-tx", headers=UI_HEADERS, json={"enabled": False})
    assert toggled.status_code == 200, toggled.text
    payload = toggled.json()
    assert payload["skill"]["id"] == "spring-tx"
    assert payload["skill"]["enabled"] is False
    assert next(item for item in payload["skills"] if item["id"] == "spring-tx")["enabled"] is False


def _wait_scan(client: TestClient, scan_id: str, *, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in ("completed", "degraded", "failed", "cancelled"):
            return body
        time.sleep(0.03)
    raise AssertionError("scan did not finish")


def test_scan_api_uses_skill_rule_group_and_rejects_conflict_disabled_and_unknown(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    source = project / "OrderServiceImpl.java"
    source.write_text(JAVA_SOURCE, encoding="utf-8", newline="\n")
    client, _app = _client(tmp_path)
    body = {"source": "local_folder", "path": str(source), "mode": "rules_fast", "skill": "spring-tx"}
    created = client.post("/ui/api/scans", headers=UI_HEADERS, json=body)
    assert created.status_code == 201, created.text
    payload = created.json()
    assert payload["allowed_rules"] == ["TX-001", "TX-002"]
    finished = _wait_scan(client, payload["scan_id"])
    assert finished["status"] in ("completed", "degraded")
    assert finished["allowed_rules"] == ["TX-001", "TX-002"]

    conflict = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={**body, "rules": ["MB-001"]},
    )
    assert conflict.status_code == 422
    assert conflict.json()["error"]["code"] == "SKILL_RULES_CONFLICT"

    unknown = client.post("/ui/api/scans", headers=UI_HEADERS, json={**body, "skill": "missing-skill"})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "SKILL_NOT_FOUND"

    assert (
        client.put("/ui/api/skills/spring-tx", headers=UI_HEADERS, json={"enabled": False}).status_code
        == 200
    )
    disabled = client.post("/ui/api/scans", headers=UI_HEADERS, json=body)
    assert disabled.status_code == 409
    assert disabled.json()["error"]["code"] == "SKILL_DISABLED"

    # 无技能时保持原有 rules 语义与全选等价。
    fallback = client.post(
        "/ui/api/scans",
        headers=UI_HEADERS,
        json={**body, "skill": None, "rules": list(RULE_ORDER)},
    )
    assert fallback.status_code == 201, fallback.text
    assert fallback.json()["allowed_rules"] == list(RULE_ORDER)
    _wait_scan(client, fallback.json()["scan_id"])


def test_bundled_skills_dir_contains_expected_manifests():
    files = sorted(path.name for path in BUILTIN_SKILLS_DIR.glob("*.json"))
    assert files == [
        "ast-context.json",
        "cache-consistency.json",
        "concurrency-config.json",
        "evidence-verifier.json",
        "github-repo-source.json",
        "lock-mq.json",
        "mybatis-sql.json",
        "spring-tx.json",
    ]
