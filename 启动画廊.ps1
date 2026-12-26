# ComfyUI 助手 · 启动右侧结果画廊服务（3030）
# 面板右侧那个「本会话结果」侧栏靠它供数据。面板起来后它是必须的。

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot "paths.ps1")   # $OWUI_PY 来自 config\paths.json
$g   = Join-Path $CmpRoot "gallery"
$py  = $OWUI_PY
$url = "http://127.0.0.1:3030"

function Test-Gallery {
    try { Invoke-RestMethod "$url/health" -TimeoutSec 3 | Out-Null; return $true } catch { return $false }
}

# 用户手动启动时，清除“全部关闭”留下的停止标记，避免守护进程继续休眠
$stopFlag = Join-Path $g ".manual_stop.flag"
if (Test-Path $stopFlag) { Remove-Item -LiteralPath $stopFlag -Force -ErrorAction SilentlyContinue }

if (Test-Gallery) {
    Write-Host "结果画廊已在运行：$url" -ForegroundColor Green
    return
}

if (-not (Test-Path $py)) { throw "找不到 Open WebUI 的 Python：$py" }
if (-not (Test-Path (Join-Path $g "server.py"))) { throw "找不到画廊程序：$g\server.py" }

Write-Host "启动结果画廊…"
Start-Process -FilePath $py -ArgumentList "`"$g\server.py`"" -WorkingDirectory $g -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $g "gallery.log") `
    -RedirectStandardError  (Join-Path $g "gallery.err.log")

$deadline = (Get-Date).AddSeconds(40)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 800
    if (Test-Gallery) {
        Write-Host "画廊就绪：$url" -ForegroundColor Green
        return
    }
}

throw "40 秒内没起来，看日志：$g\gallery.err.log"
