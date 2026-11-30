# 把本目录初始化为 git 仓库并推送到 GitHub（需要先安装 Git 或 GitHub Desktop）
param(
    [Parameter(Mandatory = $true)][string]$RepoUrl,
    [string]$Branch = "main"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    throw "未找到 git。请先安装 Git for Windows（https://git-scm.com/download/win）或 GitHub Desktop，然后重新运行本脚本。"
}

Push-Location $root
try {
    if (-not (Test-Path ".git")) {
        & $git.Source init -b $Branch
    }
    & $git.Source add .
    & $git.Source commit -m "sat-tracker v1.5: local + cloud ready" 2>$null
    $remotes = & $git.Source remote
    if ($remotes -notcontains "origin") {
        & $git.Source remote add origin $RepoUrl
    } else {
        & $git.Source remote set-url origin $RepoUrl
    }
    & $git.Source push -u origin $Branch
    Write-Host "已推送。接下来：GitHub 仓库 Settings → Secrets 添加 SPACETRACK_USER / SPACETRACK_PASS；Settings → Pages 选择 GitHub Actions。"
} finally {
    Pop-Location
}
