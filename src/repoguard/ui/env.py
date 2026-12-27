"""本地工作台 `.env` 加载与首次生成。

规则：
- 仅由 ``repoguard ui`` / 启动脚本调用，不改变现有 ``load_api_settings`` 的测试语义；
- 优先级：进程环境变量 > ``.env`` > 代码默认值；
- 首次启动且根目录没有 ``.env`` 时，从 ``.env.example`` 生成，并替换
  ``REPOGUARD_API_KEY`` 占位符为随机值；已有 ``.env`` 永不覆盖；
- 不把任何配置值写入日志或异常消息。
"""

from __future__ import annotations

import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import MutableMapping

from dotenv import dotenv_values

ENV_FILENAME = ".env"
ENV_TEMPLATE_FILENAME = ".env.example"
API_KEY_PLACEHOLDER = "replace-with-a-long-random-token"
API_KEY_LINE_PREFIX = "REPOGUARD_API_KEY="


class UIEnvError(RuntimeError):
    """本地 `.env` 生成或读取失败（消息中不包含配置值）。"""


@dataclass(frozen=True)
class UIEnvLoadResult:
    env_file: Path | None
    generated: bool
    loaded_keys: tuple[str, ...]


def _atomic_write_private(path: Path, content: str) -> None:
    root = path.parent
    temp_name: str | None = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".env.", suffix=".tmp", dir=str(root))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
            try:
                os.chmod(temp_name, 0o600)
            except OSError:
                pass
            os.replace(temp_name, path)
            temp_name = None
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
    except OSError as exc:
        raise UIEnvError("无法创建本地 .env 配置") from exc


def ensure_ui_env_file(project_root: str | Path) -> tuple[Path | None, bool]:
    """确保工作台有可用的本地 `.env`；返回 `(路径, 是否新生成)`。"""
    root = Path(project_root)
    env_path = root / ENV_FILENAME
    if env_path.is_file():
        return env_path, False

    template_path = root / ENV_TEMPLATE_FILENAME
    if not template_path.is_file():
        return None, False

    try:
        template_text = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UIEnvError("无法读取 .env.example 模板") from exc

    token = secrets.token_urlsafe(32)
    lines = template_text.splitlines(keepends=True)
    replaced = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(API_KEY_LINE_PREFIX):
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            lines[index] = f"{API_KEY_LINE_PREFIX}{token}{ending}"
            replaced = True
            break
    if not replaced:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines.append("\n")
        lines.append(f"{API_KEY_LINE_PREFIX}{token}\n")

    _atomic_write_private(env_path, "".join(lines))
    return env_path, True


def load_ui_environment(
    project_root: str | Path,
    *,
    environ: MutableMapping[str, str] | None = None,
) -> UIEnvLoadResult:
    """生成（如需）并加载 `.env` 到目标环境映射；已存在的环境变量优先。"""
    env_path, generated = ensure_ui_env_file(project_root)
    target: MutableMapping[str, str] = os.environ if environ is None else environ
    loaded_keys: list[str] = []
    if env_path is not None and env_path.is_file():
        try:
            parsed = dotenv_values(env_path, interpolate=False)
        except Exception as exc:  # noqa: BLE001 - 统一转为不含值的本地配置错误
            raise UIEnvError("无法读取本地 .env 配置") from exc
        for raw_key, raw_value in parsed.items():
            if not isinstance(raw_key, str) or raw_value is None:
                continue
            key = raw_key.strip()
            if not key or key in target:
                continue
            target[key] = str(raw_value)
            loaded_keys.append(key)
    return UIEnvLoadResult(
        env_file=env_path,
        generated=generated,
        loaded_keys=tuple(sorted(loaded_keys)),
    )


__all__ = [
    "API_KEY_PLACEHOLDER",
    "ENV_FILENAME",
    "ENV_TEMPLATE_FILENAME",
    "UIEnvError",
    "UIEnvLoadResult",
    "ensure_ui_env_file",
    "load_ui_environment",
]
