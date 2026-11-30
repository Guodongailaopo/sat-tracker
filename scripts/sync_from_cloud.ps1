# 从云端（GitHub Pages）同步一份数据到本地，离线也能看
param(
    [Parameter(Mandatory = $true)][string]$BaseUrl,
    [int]$Port = 8787,
    [switch]$Serve
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$dataDir = Join-Path $root "web\data"
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null

$files = @(
    "meta.json", "summary.json", "series_daily.json", "series_monthly.json",
    "shells.json", "batches.json", "satellites.json", "quality.json",
    "sources.json", "decays.json", "recon.json", "all.json"
)

$base = $BaseUrl.TrimEnd("/")
$ok = 0
$tmpDir = Join-Path $env:TEMP ("sat-sync-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
try {
    foreach ($f in $files) {
        $url = "$base/data/$f"
        $tmp = Join-Path $tmpDir $f
        try {
            Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing -TimeoutSec 60
            Move-Item -Path $tmp -Destination (Join-Path $dataDir $f) -Force
            $ok++
            Write-Host "  synced $f"
        } catch {
            Write-Warning "  跳过 $f（$($_.Exception.Message)）"
        }
    }
} finally {
    Remove-Item $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "已同步 $ok / $($files.Count) 个文件到 web\data"

if ($Serve) {
    $py = $env:SAT_TRACKER_PYTHON
    if (-not $py) { $py = "python" }
    Push-Location $root
    try {
        Write-Host "本地查看：http://127.0.0.1:$Port/?snap=1"
        & $py -m sat_tracker serve --port $Port
    } finally {
        Pop-Location
    }
}
