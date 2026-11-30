# 每日运行：抓取 + 入库 + 导出，日志写到 data/logs/
param(
    [string]$PythonExe = $env:SAT_TRACKER_PYTHON
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $PythonExe) { $PythonExe = "python" }

$logDir = Join-Path $root "data\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("run-{0}.log" -f (Get-Date -Format "yyyyMMdd"))

$env:PYTHONIOENCODING = "utf-8"
Push-Location $root
try {
    "=== {0} start ===" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss") | Tee-Object -FilePath $log -Append
    & $PythonExe -m sat_tracker run 2>&1 | Tee-Object -FilePath $log -Append
    $code = $LASTEXITCODE
    "=== {0} exit {1} ===" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $code | Tee-Object -FilePath $log -Append

    # 只保留最近 90 天日志
    Get-ChildItem $logDir -Filter "run-*.log" |
        Sort-Object LastWriteTime -Descending |
        Select-Object -Skip 90 |
        Remove-Item -Force -ErrorAction SilentlyContinue
    exit $code
}
finally {
    Pop-Location
}
