#!/usr/bin/env bash
# RepoGuard IDE 免插件一键配置（macOS / Linux）
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "尚未初始化 RepoGuard 运行环境：请先运行 start.sh 完成首次初始化。" >&2
  exit 1
fi

PROJECT="${1:-}"
if [[ -z "$PROJECT" ]]; then
  read -r -p "请输入 Java 项目根目录: " PROJECT
fi
if [[ -z "$PROJECT" ]]; then
  echo "未输入项目路径，已取消。" >&2
  exit 1
fi

PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/bin/python -m repoguard ide setup --project "$PROJECT"
