param(
    [switch]$WithDev
)
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot
Write-Host "[RepoGuard] 仓库目录: $RepoRoot"

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) {
    Write-Host "[RepoGuard] 使用 uv tool install --editable（需要 prompts/schemas 源码目录，因此采用 editable 模式）"
    uv tool install --force --editable $RepoRoot
    Write-Host "[RepoGuard] 安装完成：确保 %USERPROFILE%\.local\bin 在 PATH 中，然后运行 repoguard ui / repoguard --help"
    exit 0
}

Write-Host "[RepoGuard] 未检测到 uv，回退到本地 .venv + pip editable 安装"
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    python -m venv .venv
}
& ".venv\Scripts\python.exe" -m pip install -U pip | Out-Null
if ($WithDev) {
    & ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
} else {
    & ".venv\Scripts\python.exe" -m pip install -e .
}
Write-Host "[RepoGuard] 安装完成：运行 start.bat 或 .venv\Scripts\python.exe -m repoguard ui"
