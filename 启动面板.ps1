# ComfyUI 助手 · 启动网页面板
# 双击运行，或：.\启动面板.ps1

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot "paths.ps1")   # $OWUI_BASE / $OWUI_PY 来自 config\paths.json
$base = $OWUI_BASE
$py   = $OWUI_PY
$url  = "http://127.0.0.1:3000"

function Test-Web {
    try { Invoke-RestMethod "$url/health" -TimeoutSec 5 | Out-Null; return $true } catch { return $false }
}

if (Test-Web) {
    Write-Host "面板已经在运行：$url" -ForegroundColor Green
    Start-Process $url
    exit
}

if (-not (Test-Path $py)) { throw "找不到 Open WebUI 环境：$py" }

Write-Host "启动网页面板（首次约 30~60 秒）…"
Start-Process -FilePath $py -ArgumentList "serve.py" -WorkingDirectory $base -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $base "owui.log") `
    -RedirectStandardError  (Join-Path $base "owui.err.log")

$deadline = (Get-Date).AddSeconds(180)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    if (Test-Web) {
        Write-Host "就绪：$url" -ForegroundColor Green
        Start-Process $url
        exit
    }
    Write-Host "  …启动中"
}

throw "180 秒内没起来，看日志：$base\owui.err.log"