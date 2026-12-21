"""T5-8 发布收尾静态检查：版本一致性、Gate G5 说明与文档链接。"""

from __future__ import annotations

from pathlib import Path

from repoguard.api.app import SERVICE_VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_version_is_consistent_across_package_compose_and_docs():
    assert SERVICE_VERSION == "0.2.0"
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.2.0"' in pyproject

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "${REPOGUARD_IMAGE:-repoguard:0.2.0}" in compose

    deployment = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    assert "repoguard:0.2.0" in deployment

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "v0.2.0" in readme
    assert "docker build -t repoguard:0.2.0 ." in readme
    assert "repoguard:0.2.0" in readme


def test_release_notes_and_roadmap_document_gate_g5_honestly():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/release-v0.2.0.md" in readme
    assert "docs/roadmap.md" in readme
    assert "Gate G5" in readme
    assert "tests/unit/test_v1_e2e.py" in readme

    release = (ROOT / "docs" / "release-v0.2.0.md").read_text(encoding="utf-8")
    for needle in (
        "Gate G5",
        "v0.2.0",
        "真实 GitHub App",
        "真实 LLM",
        "Docker",
        "成本可控",
        "--max-cost-cny",
        "GitHub Issues",
        "部分验证（离线）",
    ):
        assert needle in release, needle
    # 不得把未执行的真实环境步骤写成已完成。
    assert "真实 GitHub App 安装已完成" not in release
    assert "真实 LLM 指标已达标" not in release

    roadmap = (ROOT / "docs" / "roadmap.md").read_text(encoding="utf-8")
    assert roadmap.strip()
    assert "v0.2.0" in roadmap
    assert "V2" in roadmap
    assert "待真实环境验证" in roadmap


def test_demo_script_is_updated_for_v1_corpus_and_e2e_flow():
    demo = (ROOT / "docs" / "demo-script.md").read_text(encoding="utf-8")
    for needle in (
        "cases_v1.jsonl",
        "docs/eval-report-v2.md",
        "test_v1_e2e.py",
        "docs/deployment.md",
        "v0.2.0",
        "120",
        "real_only",
        "offline",
    ):
        assert needle in demo, needle
    # 不再引用旧 v0 评测脚本/旧测试数字。
    assert "--dataset eval/cases.jsonl --split val --mode rules" not in demo
    assert "494 passed" not in demo
    assert "507 passed" not in demo
