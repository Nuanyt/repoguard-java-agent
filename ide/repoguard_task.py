#!/usr/bin/env python3
"""RepoGuard IDE 免插件任务入口（由 VS Code 任务与 IntelliJ 外部工具调用）。

无需安装扩展/插件：直接读取当前文件（IDE 保存后的磁盘内容），调用本机回环
RepoGuard 本地工作台创建扫描，并打开结果页面。
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from repoguard.ui.ide_local import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
