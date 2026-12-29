#!/usr/bin/env bash
# RepoGuard 一键安装：优先 uv tool install --editable，否则本地 .venv + pip editable。
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
echo "[RepoGuard] 仓库目录: $REPO_ROOT"

if command -v uv >/dev/null 2>&1; then
  echo "[RepoGuard] 使用 uv tool install --editable（prompts/schemas 需要源码目录，因此采用 editable 模式）"
  uv tool install --force --editable "$REPO_ROOT"
  echo "[RepoGuard] 安装完成：确保 ~/.local/bin 在 PATH 中，然后运行 repoguard ui 或 repoguard --help"
  exit 0
fi

echo "[RepoGuard] 未检测到 uv，回退到本地 .venv + pip editable 安装"
if [ ! -x ".venv/Scripts/python.exe" ] && [ ! -x ".venv/bin/python" ]; then
  python3 -m venv .venv 2>/dev/null || python -m venv .venv
fi
if [ -x ".venv/Scripts/python.exe" ]; then PY=".venv/Scripts/python.exe"; else PY=".venv/bin/python"; fi
"$PY" -m pip install -U pip >/dev/null
if [ "${1:-}" = "--with-dev" ]; then
  "$PY" -m pip install -e ".[dev]"
else
  "$PY" -m pip install -e .
fi
echo "[RepoGuard] 安装完成：运行 start.sh / start.bat 或 $PY -m repoguard ui"
