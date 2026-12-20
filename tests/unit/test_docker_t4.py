"""T4-4 Docker 与配置静态检查（离线；无 Docker daemon 也可运行）。"""

from __future__ import annotations

import re
from pathlib import Path

from repoguard.api import load_api_settings

ROOT = Path(__file__).resolve().parents[2]


def test_dockerfile_is_multistage_non_root_and_has_healthcheck():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    from_lines = [line.strip() for line in text.splitlines() if line.strip().startswith("FROM ")]
    assert len(from_lines) >= 2
    assert "AS builder" in from_lines[0]
    assert "AS runtime" in from_lines[-1]
    assert "python:3.13-slim" in from_lines[0]

    assert re.search(r"^USER\s+10001:10001\s*$", text, re.MULTILINE)
    assert not re.search(r"^USER\s+(?:root|0)\s*$", text, re.MULTILINE)
    assert "HEALTHCHECK" in text
    assert "/health" in text
    assert "EXPOSE 8000" in text
    assert "PYTHONDONTWRITEBYTECODE=1" in text
    assert "VOLUME" in text and "/app/.repoguard" in text
    assert 'CMD ["repoguard", "serve"' in text
    assert "pip install" in text

    # 镜像不能复制本地 .env / 密钥文件，也不能把 API Key 写进 ENV。
    copy_lines = [line for line in text.splitlines() if line.strip().startswith("COPY ")]
    assert copy_lines
    assert all(".env" not in line for line in copy_lines)
    assert not re.search(r"ENV\s+[^\n]*REPOGUARD_API_KEY", text)
    assert not re.search(r"sk-[A-Za-z0-9]{16,}", text)


def test_dockerignore_excludes_secrets_vcs_runtime_and_tests():
    lines = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    patterns = set(lines)
    for expected in (
        ".git",
        ".venv",
        ".env",
        ".env.*",
        ".repoguard",
        "**/__pycache__",
        "**/*.py[cod]",
        "docs",
        "tests",
        "eval",
        "fixtures",
    ):
        assert expected in patterns, expected
    assert any("*.db" in item for item in patterns)
    assert "!.env.example" in patterns


def test_env_example_documents_settings_and_has_no_real_secret():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    parsed: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        parsed[key.strip()] = value.strip()

    for key in (
        "REPOGUARD_API_HOST",
        "REPOGUARD_API_KEY",
        "REPOGUARD_DB_PATH",
        "REPOGUARD_MAX_DIFF_BYTES",
        "REPOGUARD_MAX_FILES",
        "REPOGUARD_REVIEW_TIMEOUT_S",
        "REPOGUARD_MAX_STORED_REVIEWS",
        "REPOGUARD_LLM_PROVIDER",
        "REPOGUARD_LLM_MODEL",
        "REPOGUARD_LLM_API_KEY",
        "REPOGUARD_LLM_BASE_URL",
    ):
        assert key in parsed, key

    assert parsed["REPOGUARD_API_HOST"] == "127.0.0.1"
    assert "replace" in parsed["REPOGUARD_API_KEY"]
    assert parsed["REPOGUARD_LLM_API_KEY"] == ""
    assert "sk-" not in text

    settings = load_api_settings(env=parsed)
    assert settings.host == "127.0.0.1"
    assert settings.db_path == ".repoguard/repoguard.db"
    assert settings.max_diff_bytes == 1_000_000
    assert settings.max_files == 300
    assert settings.review_timeout_s == 60.0
    assert settings.max_stored_reviews == 1000
    assert settings.requires_auth is True
    settings.ensure_serve_safe()


def test_readme_contains_local_cli_and_docker_startup_commands():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in (
        "Quick Start",
        "repoguard --help",
        "repoguard review",
        "repoguard eval",
        "repoguard serve",
        ".env.example",
        "docker build -t repoguard:0.1.0 .",
        "docker run",
        "--env-file .env",
        "-v repoguard-data:/app/.repoguard",
        "curl http://127.0.0.1:8000/health",
        "REPOGUARD_API_KEY",
        "X-API-Key",
        "non-root",
    ):
        assert needle in text, needle

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore.splitlines()
    assert ".dockerignore" in {path.name for path in ROOT.iterdir()}
