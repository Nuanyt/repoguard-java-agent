"""本地工作台运行时路径与 .env 辅助（P0）。

只负责定位 `.repoguard/` 下的运行文件和 `.env`，不输出任何配置值。
"""

from __future__ import annotations

from pathlib import Path

RUNTIME_ROOT_NAME = ".repoguard"
RUN_DIR_NAME = "run"
LOGS_DIR_NAME = "logs"
UI_LOG_FILENAME = "ui.log"
UI_RUNTIME_FILENAME = "ui.json"
IDE_BRIDGE_FILENAME = "ide-bridge.json"


def project_runtime_root(project_root: str | Path | None = None) -> Path:
    root = Path(project_root) if project_root is not None else Path.cwd()
    return root / RUNTIME_ROOT_NAME


def ui_run_dir(project_root: str | Path | None = None) -> Path:
    return project_runtime_root(project_root) / RUN_DIR_NAME


def ui_logs_dir(project_root: str | Path | None = None) -> Path:
    return project_runtime_root(project_root) / LOGS_DIR_NAME


def ui_log_path(project_root: str | Path | None = None) -> Path:
    return ui_logs_dir(project_root) / UI_LOG_FILENAME


def ui_runtime_path(project_root: str | Path | None = None) -> Path:
    return ui_run_dir(project_root) / UI_RUNTIME_FILENAME


def ide_bridge_path(project_root: str | Path | None = None) -> Path:
    return ui_run_dir(project_root) / IDE_BRIDGE_FILENAME


__all__ = [
    "RUNTIME_ROOT_NAME",
    "UI_LOG_FILENAME",
    "UI_RUNTIME_FILENAME",
    "IDE_BRIDGE_FILENAME",
    "project_runtime_root",
    "ui_log_path",
    "ui_logs_dir",
    "ui_run_dir",
    "ui_runtime_path",
    "ide_bridge_path",
]
