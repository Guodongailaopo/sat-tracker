# 本地一键启动：可选先更新数据，再打开本地仪表盘
param(
    [string]$PythonExe = $env:SAT_TRACKER_PYTHON,
    [switch]$Update,
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $PythonExe) { $PythonExe = "python" }

Push-Location $root
try {
    if ($Update) {
        Write-Host "== 更新数据（会消耗上游请求额度）=="
        & $PythonExe -m sat_tracker run
        if ($LASTEXITCODE -ne 0) { Write-Warning "更新未完全成功，继续用现有数据启动" }
    }
    Write-Host "本地仪表盘：http://127.0.0.1:$Port/"
    & $PythonExe -m sat_tracker serve --port $Port
} finally {
    Pop-Location
}
