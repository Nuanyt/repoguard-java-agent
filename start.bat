@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if exist ".venv\Scripts\python.exe" goto use_venv

echo 首次运行：正在检查 Python 3.12/3.13 并创建 .venv，请稍候...
py -3.13 -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) or sys.version_info[:2] == (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 goto make_venv_313
py -3.12 -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 goto make_venv_312
python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) or sys.version_info[:2] == (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 goto make_venv_python

echo 错误：未找到 Python 3.12/3.13，请先安装兼容版本并加入 PATH。
pause
exit /b 1

:make_venv_313
py -3.13 -m venv .venv >nul 2>&1
goto check_venv

:make_venv_312
py -3.12 -m venv .venv >nul 2>&1
goto check_venv

:make_venv_python
python -m venv .venv >nul 2>&1
goto check_venv

:check_venv
if exist ".venv\Scripts\python.exe" goto use_venv
echo 错误：创建虚拟环境失败，请检查 Python 安装是否包含 venv 模块。
pause
exit /b 1

:use_venv
set "PY=.venv\Scripts\python.exe"

"%PY%" -c "import repoguard" >nul 2>&1
if not errorlevel 1 goto run_ui

echo 首次运行：正在安装 RepoGuard 依赖，可能需要几分钟...
"%PY%" -m pip install -e .
if errorlevel 1 goto install_failed

:run_ui
"%PY%" -m repoguard ui %*
if errorlevel 1 goto ui_failed
exit /b 0

:install_failed
echo 错误：依赖安装失败，请检查网络与 Python 环境。
echo 可查看 .repoguard\logs\ui.log 获取启动日志。
pause
exit /b 1

:ui_failed
echo.
echo 本地工作台异常退出，请查看上方错误信息与 .repoguard\logs\ui.log。
pause
exit /b 1
