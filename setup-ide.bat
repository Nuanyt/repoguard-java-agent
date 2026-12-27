@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not exist ".venv\Scripts\python.exe" (
  echo 尚未初始化 RepoGuard 运行环境。
  echo 请先双击 start.bat 完成首次环境初始化并启动工作台一次，然后再运行本脚本。
  pause
  exit /b 1
)

set "PROJECT=%~1"
if not defined PROJECT (
  echo 请输入或拖入要配置的 Java 项目根目录，然后按回车：
  set /p "PROJECT=> "
)
if not defined PROJECT (
  echo 未输入项目路径，已取消。
  pause
  exit /b 1
)
set "PROJECT=%PROJECT:"=%"

".venv\Scripts\python.exe" -m repoguard ide setup --project "%PROJECT%"
if errorlevel 1 (
  echo.
  echo 配置失败，请查看上方提示。
  pause
  exit /b 1
)

echo.
echo 一键配置完成：已写入 VS Code 任务(.vscode/tasks.json)与 IntelliJ 外部工具(.idea/tools/External Tools.xml)。
echo 使用前请在目标 Java 项目根目录启动本地工作台：python -m repoguard ui
echo 然后在 VS Code 中按 Ctrl+Shift+B 扫描当前文件，或在 IntelliJ 菜单 Tools -^> External Tools 中触发 RepoGuard。
pause
