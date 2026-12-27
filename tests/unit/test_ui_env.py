"""P0 本地工作台 .env 生成/加载测试。"""

from __future__ import annotations

import os
import stat

import pytest

from repoguard.ui.env import (
    API_KEY_PLACEHOLDER,
    ENV_FILENAME,
    ensure_ui_env_file,
    load_ui_environment,
)


def _write_template(root, *, with_key_line: bool = True) -> str:
    lines = [
        "# local test template",
        "REPOGUARD_API_HOST=127.0.0.1",
        "REPOGUARD_DB_PATH=.repoguard/repoguard.db",
    ]
    if with_key_line:
        lines.append(f"REPOGUARD_API_KEY={API_KEY_PLACEHOLDER}")
    lines.append("REPOGUARD_LLM_PROVIDER=openai-compatible")
    template = "\n".join(lines) + "\n"
    (root / ".env.example").write_text(template, encoding="utf-8")
    return template


def test_ensure_ui_env_file_generates_random_key_and_never_overwrites(tmp_path):
    template = _write_template(tmp_path)
    env_path, generated = ensure_ui_env_file(tmp_path)
    assert generated is True
    assert env_path == tmp_path / ENV_FILENAME
    content = env_path.read_text(encoding="utf-8")
    assert "REPOGUARD_API_KEY=" in content
    assert API_KEY_PLACEHOLDER not in content
    key_line = next(line for line in content.splitlines() if line.startswith("REPOGUARD_API_KEY="))
    generated_key = key_line.split("=", 1)[1]
    assert len(generated_key) >= 32
    assert generated_key != API_KEY_PLACEHOLDER
    # 其余模板内容保留
    assert "# local test template" in content
    assert "REPOGUARD_LLM_PROVIDER=openai-compatible" in content
    assert content != template

    if os.name == "posix":
        mode = stat.S_IMODE(env_path.stat().st_mode)
        assert mode == 0o600

    # 已有 .env 永不覆盖
    env_path.write_text("REPOGUARD_API_KEY=existing-custom-key\n", encoding="utf-8", newline="\n")
    second_path, second_generated = ensure_ui_env_file(tmp_path)
    assert second_generated is False
    assert second_path == env_path
    assert env_path.read_text(encoding="utf-8") == "REPOGUARD_API_KEY=existing-custom-key\n"


def test_ensure_ui_env_file_appends_key_when_template_missing_key_line(tmp_path):
    _write_template(tmp_path, with_key_line=False)
    env_path, generated = ensure_ui_env_file(tmp_path)
    assert generated is True
    assert env_path is not None
    lines = env_path.read_text(encoding="utf-8").splitlines()
    key_lines = [line for line in lines if line.startswith("REPOGUARD_API_KEY=")]
    assert len(key_lines) == 1
    value = key_lines[0].split("=", 1)[1]
    assert len(value) >= 32
    assert API_KEY_PLACEHOLDER not in value


def test_load_ui_environment_keeps_process_env_precedence(tmp_path):
    _write_template(tmp_path)
    env = {"REPOGUARD_API_KEY": "from-process", "KEEP_ME": "1"}
    result = load_ui_environment(tmp_path, environ=env)
    assert result.generated is True
    assert result.env_file == tmp_path / ENV_FILENAME
    assert env["REPOGUARD_API_KEY"] == "from-process"
    assert env["KEEP_ME"] == "1"
    assert env["REPOGUARD_API_HOST"] == "127.0.0.1"
    assert env["REPOGUARD_LLM_PROVIDER"] == "openai-compatible"
    assert "REPOGUARD_API_KEY" not in result.loaded_keys
    assert "REPOGUARD_LLM_PROVIDER" in result.loaded_keys
    # 结果对象只包含键名/路径，不携带密钥值
    assert "from-process" not in repr(result)
    key_line = next(
        line
        for line in (tmp_path / ENV_FILENAME).read_text(encoding="utf-8").splitlines()
        if line.startswith("REPOGUARD_API_KEY=")
    )
    assert key_line.split("=", 1)[1] not in repr(result)


def test_load_ui_environment_reads_existing_env_and_returns_none_without_template(tmp_path):
    empty_root = tmp_path / "empty"
    empty_root.mkdir()
    result = load_ui_environment(empty_root, environ={})
    assert result.env_file is None
    assert result.generated is False
    assert result.loaded_keys == ()

    existing_root = tmp_path / "existing"
    existing_root.mkdir()
    (existing_root / ".env").write_text(
        "REPOGUARD_API_KEY=file-secret\nREPOGUARD_DB_PATH=custom.db\n",
        encoding="utf-8",
    )
    target: dict[str, str] = {}
    loaded = load_ui_environment(existing_root, environ=target)
    assert loaded.generated is False
    assert target["REPOGUARD_API_KEY"] == "file-secret"
    assert target["REPOGUARD_DB_PATH"] == "custom.db"
    assert set(loaded.loaded_keys) == {"REPOGUARD_API_KEY", "REPOGUARD_DB_PATH"}


def test_load_ui_environment_only_loads_missing_keys(tmp_path):
    _write_template(tmp_path)
    target = {"REPOGUARD_API_HOST": "127.0.0.1", "REPOGUARD_DB_PATH": "process.db"}
    loaded = load_ui_environment(tmp_path, environ=target)
    assert target["REPOGUARD_DB_PATH"] == "process.db"
    assert "REPOGUARD_DB_PATH" not in loaded.loaded_keys
    assert "REPOGUARD_API_KEY" in loaded.loaded_keys
    assert len(target["REPOGUARD_API_KEY"]) >= 32


@pytest.mark.skipif(os.name != "posix", reason="POSIX 权限位语义仅适用于 POSIX")
def test_generated_env_does_not_leave_temp_files(tmp_path):
    _write_template(tmp_path)
    ensure_ui_env_file(tmp_path)
    leftovers = [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")]
    assert leftovers == []
