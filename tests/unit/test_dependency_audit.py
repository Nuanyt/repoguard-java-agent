"""P2-3 依赖扫描脚本：pip-audit JSON 解析、漏洞摘要、Markdown 渲染与退出码。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_script():
    path = ROOT / "scripts" / "dependency_audit.py"
    spec = importlib.util.spec_from_file_location("dependency_audit_p23", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _payload_with_vulns():
    return {
        "dependencies": [
            {"name": "safe-pkg", "version": "1.0.0", "vulns": []},
            {
                "name": "risky-pkg",
                "version": "2.3.4",
                "vulns": [
                    {
                        "id": "CVE-2026-0001",
                        "fix_versions": ["2.3.5", "2.4.0"],
                        "aliases": ["GHSA-xxxx-yyyy"],
                    }
                ],
            },
        ],
        "fixes": [],
    }


def test_parse_audit_payload_handles_prefixed_output_and_rejects_invalid():
    module = _load_script()
    payload = _payload_with_vulns()
    parsed = module.parse_audit_payload("some notice\n" + json.dumps(payload) + "\n")
    assert parsed["dependencies"][1]["name"] == "risky-pkg"
    for bad in ("", "no json here", "{broken", "[1, 2]", "null"):
        try:
            module.parse_audit_payload(bad)
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"expected ValueError for {bad!r}")


def test_summarize_and_render_markdown_for_vulnerable_and_clean_payloads():
    module = _load_script()
    summary = module.summarize_audit(_payload_with_vulns())
    assert summary["dependencies"] == 2
    assert summary["vulnerability_count"] == 1
    assert summary["vulnerabilities"] == [
        {
            "name": "risky-pkg",
            "version": "2.3.4",
            "id": "CVE-2026-0001",
            "fix_versions": ["2.3.5", "2.4.0"],
            "aliases": ["GHSA-xxxx-yyyy"],
        }
    ]
    markdown = module.render_markdown(summary, generated_at="2026-12-29T00:00:00Z")
    assert "2026-12-29T00:00:00Z" in markdown
    assert "发现 **1** 条已知漏洞" in markdown
    assert "risky-pkg" in markdown and "CVE-2026-0001" in markdown
    assert "2.3.5, 2.4.0" in markdown

    clean = module.summarize_audit({"dependencies": [{"name": "safe", "version": "1.0", "vulns": []}]})
    assert clean["vulnerability_count"] == 0
    clean_md = module.render_markdown(clean, generated_at="2026-12-29T00:00:00Z")
    assert "未发现已知漏洞" in clean_md


def test_main_writes_reports_and_returns_expected_exit_codes(tmp_path, monkeypatch):
    module = _load_script()
    json_out = tmp_path / "audit.json"
    md_out = tmp_path / "audit.md"

    monkeypatch.setattr(
        module,
        "run_pip_audit",
        lambda: (1, json.dumps(_payload_with_vulns()), ""),
    )
    code = module.main(["--json-output", str(json_out), "--markdown-output", str(md_out)])
    assert code == 1
    saved = json.loads(json_out.read_text(encoding="utf-8"))
    assert saved["vulnerability_count"] == 1
    assert "risky-pkg" in md_out.read_text(encoding="utf-8")

    monkeypatch.setattr(
        module,
        "run_pip_audit",
        lambda: (0, json.dumps({"dependencies": [], "fixes": []}), ""),
    )
    assert module.main([]) == 0

    monkeypatch.setattr(module, "run_pip_audit", lambda: (2, "", "pip-audit not installed"))
    assert module.main([]) == 2

    monkeypatch.setattr(module, "run_pip_audit", lambda: (0, "not json", ""))
    assert module.main([]) == 2
