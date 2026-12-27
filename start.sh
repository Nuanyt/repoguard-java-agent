#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

if [ -x ".venv/Scripts/python.exe" ]; then
  PYTHON=".venv/Scripts/python.exe"
elif [ -x ".venv/bin/python" ]; then
  PYTHON=".venv/bin/python"
else
  echo "首次运行：正在检查 Python 3.12/3.13 并创建 .venv，请稍候..."
  BASE_PYTHON=""
  for candidate in python3.13 python3.12 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 \
      && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info[:2] in ((3, 12), (3, 13)) else 1)' >/dev/null 2>&1; then
      BASE_PYTHON="$candidate"
      break
    fi
  done
  if [ -z "$BASE_PYTHON" ]; then
    echo "错误：未找到 Python 3.12/3.13，请先安装兼容版本并加入 PATH。" >&2
    exit 1
  fi
  "$BASE_PYTHON" -m venv .venv
  if [ -x ".venv/Scripts/python.exe" ]; then
    PYTHON=".venv/Scripts/python.exe"
  else
    PYTHON=".venv/bin/python"
  fi
  echo "首次运行：正在安装 RepoGuard 依赖（可能需要几分钟）..."
  if ! "$PYTHON" -m pip install -e .; then
    echo "错误：依赖安装失败，请检查上方输出与 .repoguard/logs/ui.log。" >&2
    exit 1
  fi
fi

if ! "$PYTHON" -c "import repoguard" >/dev/null 2>&1; then
  echo "首次运行：正在安装 RepoGuard 依赖（可能需要几分钟）..."
  if ! "$PYTHON" -m pip install -e .; then
    echo "错误：依赖安装失败，请检查上方输出与 .repoguard/logs/ui.log。" >&2
    exit 1
  fi
fi

exec "$PYTHON" -m repoguard ui "$@"
