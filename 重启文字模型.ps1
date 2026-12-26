# 重启文字模型（35B）。用在你改了 启动文字模型.ps1 的参数之后。
#
# 为什么要单独一个脚本：启动文字模型.ps1 开头有「已在运行就直接退出」的保护，
# 而 llama-server 固定占 8080，必须先把旧的杀掉、等端口释放，新的才起得来。
#
# 用法：
#   .\重启文字模型.ps1
#
# 注意：重启期间 8080 会中断约 40~70 秒，此时 Open WebUI 无法回复。
# 对话历史存在数据库里，不会丢。
$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$port = 8080
$t0 = Get-Date

function Test-Llm {
    try { Invoke-RestMethod "http://127.0.0.1:$port/v1/models" -TimeoutSec 4 | Out-Null; return $true } catch { return $false }
}

Write-Host "旧进程：" -NoNewline
$procs = Get-CimInstance Win32_Process -Filter "Name='llama-server.exe'" -ErrorAction SilentlyContinue
if ($procs) {
    Write-Host ("PID {0}，正在停止…" -f ($procs.ProcessId -join ", "))
    foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
} else {
    Write-Host "没有在跑"
}

# 等端口真正释放，否则新进程会 bind 失败
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
    $busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if (-not $busy) { break }
    Start-Sleep -Milliseconds 500
}
if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
    throw "8080 端口 30 秒内没释放，可能有别的进程占着"
}
Write-Host "端口已释放"

Write-Host "开始启动…"
& pwsh -NoProfile -File (Join-Path $Root "启动文字模型.ps1")
if ($LASTEXITCODE -ne 0) {
    throw "启动失败（返回 $LASTEXITCODE）。手动双击「启动文字模型.ps1」看具体报错。"
}

# 校验新实例：上下文长度是否按新参数生效
try {
    $props = Invoke-RestMethod "http://127.0.0.1:$port/props" -TimeoutSec 8
    $nctx = $props.default_generation_settings.n_ctx
    if (-not $nctx) { $nctx = $props.n_ctx }
    Write-Host ("上下文 n_ctx = {0}" -f $nctx) -ForegroundColor Cyan
} catch {
    Write-Host "（拿不到 /props，跳过上下文校验）" -ForegroundColor Yellow
}

$used = & "C:\Windows\System32\nvidia-smi.exe" --query-gpu=memory.used --format=csv,noheader
$sec = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
Write-Host ("重启完成，显存 {0}，用时 {1}s" -f $used, $sec) -ForegroundColor Green