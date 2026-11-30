# 注册 Windows 计划任务：每天定时运行采集
# 用法：
#   .\scripts\install_task.ps1 -PythonExe "C:\path\to\python.exe" -Time 08:00
param(
    [string]$PythonExe = $env:SAT_TRACKER_PYTHON,
    [string]$Time = "08:00",
    [string]$TaskName = "SatTrackerDaily"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

if (-not $PythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) {
        throw "找不到 python，请用 -PythonExe 指定解释器路径（例如 DSH 自带的 python.exe）"
    }
    $PythonExe = $cmd.Source
}
if (-not (Test-Path $PythonExe)) { throw "PythonExe 不存在: $PythonExe" }

$script = Join-Path $root "scripts\run_daily.ps1"
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -PythonExe `"$PythonExe`"" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Description "卫星星座每日追踪：抓取 SATCAT 并生成本地仪表盘数据" -Force | Out-Null

Write-Host "已注册计划任务 '$TaskName'，每天 $Time 运行。"
Write-Host "查看：Get-ScheduledTask -TaskName $TaskName"
Write-Host "删除：Unregister-ScheduledTask -TaskName $TaskName -Confirm:`$false"
