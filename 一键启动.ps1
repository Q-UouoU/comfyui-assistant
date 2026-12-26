# ============================================================
#  ComfyUI 助手 · 启动 / 关闭  （Windows PowerShell 5.1 可用）
#  双击桌面「ComfyUI助手」即可，出现菜单后按数字选择。
#  菜单：1 启动 / 2 只关窗口（服务照跑） / 3 只开面板 / 0 全部关闭并退出（释放显存）
#  也支持命令行直通，便于排查：
#     powershell -File 一键启动.ps1 -Action start
#     powershell -File 一键启动.ps1 -Action stop
#     powershell -File 一键启动.ps1 -Action status
# ============================================================
param(
    [ValidateSet('menu', 'start', 'stop', 'status', 'open')]
    [string]$Action = 'menu'
)

$ErrorActionPreference = 'Continue'
# 路径全部来自 config\paths.json（paths.ps1 读出来：
#   $COMFY_DIR / $COMFY_PY / $COMFY_OUT / $COMFY_LOG / $OWUI_BASE / $OWUI_PY / $LLAMA_LOG）
$root = $PSScriptRoot
. (Join-Path $root "paths.ps1")

$GAL_DIR = Join-Path $root "gallery"

$PANEL_URL = "http://127.0.0.1:3000"

# 脱离控制台的启动函数
. (Join-Path $root "启动工具.ps1")

try { $Host.UI.RawUI.WindowTitle = 'ComfyUI 助手  ·  启动 / 关闭' } catch { }
try {
    $raw = $Host.UI.RawUI
    $raw.BufferSize = New-Object Management.Automation.Host.Size(96, 3000)
    $raw.WindowSize = New-Object Management.Automation.Host.Size(96, 26)
} catch { }

# ---------- 工具函数 ----------
function Test-Port([int]$port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(700)) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch { return $false } finally { try { $client.Close() } catch { } }
}

function Test-Http([string]$url) {
    try {
        $r = Invoke-WebRequest -Uri $url -TimeoutSec 3 -UseBasicParsing
        return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 500)
    } catch { return $false }
}

function Get-PortPid([int]$port) {
    try {
        $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($conn) { return [int]$conn.OwningProcess }
    } catch { }
    return 0
}

function Get-VramText {
    try {
        $v = & "C:\Windows\System32\nvidia-smi.exe" --query-gpu=memory.used,memory.total --format=csv,noheader,nounits 2>$null
        if ($v) {
            $parts = ($v -split ',')
            $used = [double]$parts[0].Trim()
            $total = [double]$parts[1].Trim()
            return ("{0:N1} / {1:N0} GB" -f ($used / 1024), ($total / 1024))
        }
    } catch { }
    return "未知"
}

# 文字模型装没装：整合包默认不带 llm\ 和模型。
# 缺了就不能让它挂在那儿等满 5 分钟 —— 双击之后干等三分半，体验太差。
$LLM_READY = (Test-Path -LiteralPath $LLAMA) -and (Test-Path -LiteralPath $MODEL)

$SERVICES = @(
    [pscustomobject]@{ Key = 'comfy'; Port = 8188; Name = '绘画引擎 ComfyUI'; Url = 'http://127.0.0.1:8188/queue';    Wait = 180 },
    [pscustomobject]@{ Key = 'llm';   Port = 8080; Name = '文字模型 Qwen4-35B'; Url = 'http://127.0.0.1:8080/v1/models'; Wait = 300 },
    [pscustomobject]@{ Key = 'panel'; Port = 3000; Name = '网页面板 Open WebUI'; Url = 'http://127.0.0.1:3000/health'; Wait = 180 },
    [pscustomobject]@{ Key = 'gal';   Port = 3030; Name = '右侧结果画廊';       Url = 'http://127.0.0.1:3030/health'; Wait = 60 }
)

# 中文按 2 个字符宽度算，保证控制台里列对齐
function PadTo([string]$text, [int]$width) {
    $w = 0
    foreach ($ch in $text.ToCharArray()) {
        if ([int]$ch -gt 0x2E7F) { $w += 2 } else { $w += 1 }
    }
    if ($w -ge $width) { return $text }
    return $text + (' ' * ($width - $w))
}

function Show-Status {
    $line = '-' * 62
    Write-Host $line -ForegroundColor DarkGray
    foreach ($s in $SERVICES) {
        $up = Test-Port $s.Port
        $pad = PadTo $s.Name 26
        $port = PadTo (':' + $s.Port) 8
        if ($up) {
            Write-Host ("  {0}{1} [ 运行中 ]" -f $pad, $port) -ForegroundColor Green
        } else {
            Write-Host ("  {0}{1} [ 未运行 ]" -f $pad, $port) -ForegroundColor DarkGray
        }
    }
    Write-Host ("  显存 " + (Get-VramText)) -ForegroundColor DarkGray
    Write-Host $line -ForegroundColor DarkGray
}

function Start-All {
    Write-Host ""
    Write-Host "=== 启动 ComfyUI 助手 ===" -ForegroundColor Cyan

    # 1) ComfyUI
    if (Test-Port 8188) {
        Write-Host "  [跳过] 绘画引擎 已在运行" -ForegroundColor DarkGray
    } else {
        if (-not (Test-Path $COMFY_PY)) { Write-Host "  [失败] 找不到 ComfyUI 的 python：$COMFY_PY" -ForegroundColor Red }
        else {
            Write-Host "  [启动] 绘画引擎 ..." -ForegroundColor Yellow
            # ComfyUI-Manager 的 prestartup_script 要调 git，系统里不一定装了。
            # 包里自带便携版：与 comfyui_python 同级的那层目录下的 git\cmd
            #   生产: ...\ComfyUI-aki-v3\python\python.exe  →  ...\ComfyUI-aki-v3\git\cmd
            #   整合包: <包根>\comfy\python\python.exe      →  <包根>\comfy\git\cmd
            $gitDir = Join-Path (Split-Path -Parent (Split-Path -Parent $COMFY_PY)) 'git\cmd'
            if (Test-Path (Join-Path $gitDir 'git.exe')) {
                $env:PATH = $gitDir + ';' + $env:PATH
                $env:GIT_PYTHON_GIT_EXECUTABLE = (Join-Path $gitDir 'git.exe')
                Write-Host "  [OK] 已挂载包内 git" -ForegroundColor DarkGray
            } else {
                Write-Host "  [注意] 没找到包内 git，ComfyUI-Manager 可能会报 Bad git executable" -ForegroundColor Yellow
            }
            try {
                $null = Start-DetachedService -Exe $COMFY_PY -Arguments @('-s', 'main.py', '--port', '8188') `
                    -WorkingDirectory $COMFY_DIR -LogOut $COMFY_LOG -LogErr "$COMFY_LOG.err"
            } catch { Write-Host ("  [失败] " + $_.Exception.Message) -ForegroundColor Red }
        }
    }

    # 2) 文字模型
    if (-not $LLM_READY) {
        Write-Host "  [跳过] 文字模型 未安装" -ForegroundColor DarkGray
        if (-not (Test-Path -LiteralPath $LLAMA)) { Write-Host "         缺 llama-server：$LLAMA" -ForegroundColor DarkGray }
        if (-not (Test-Path -LiteralPath $MODEL)) { Write-Host "         缺模型文件：$MODEL" -ForegroundColor DarkGray }
        Write-Host "         放好后重跑本启动器即可；面板和绘画引擎不受影响" -ForegroundColor DarkGray
    } elseif (Test-Port 8080) {
        Write-Host "  [跳过] 文字模型 已在运行" -ForegroundColor DarkGray
    } else {
        Write-Host "  [启动] 文字模型（加载约 1 分钟）..." -ForegroundColor Yellow
        try {
            $null = Start-DetachedService -Exe "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
                -Arguments @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $root '启动文字模型.ps1'))
        } catch { Write-Host ("  [失败] " + $_.Exception.Message) -ForegroundColor Red }
    }

    # 3) 网页面板
    if (Test-Port 3000) {
        Write-Host "  [跳过] 网页面板 已在运行" -ForegroundColor DarkGray
    } else {
        if (-not (Test-Path $OWUI_PY)) { Write-Host "  [失败] 找不到面板的 python：$OWUI_PY" -ForegroundColor Red }
        else {
            Write-Host "  [启动] 网页面板 ..." -ForegroundColor Yellow
            try {
                $null = Start-DetachedService -Exe $OWUI_PY -Arguments @('serve.py') -WorkingDirectory $OWUI_BASE `
                    -LogOut (Join-Path $OWUI_BASE 'owui.log') -LogErr (Join-Path $OWUI_BASE 'owui.err.log')
            } catch { Write-Host ("  [失败] " + $_.Exception.Message) -ForegroundColor Red }
        }
    }

    # 4) 结果画廊（由守护脚本托管：崩溃自动重启；守护单实例，重复拉起会自行退出）
    $galFlag = Join-Path $GAL_DIR '.manual_stop.flag'
    if (Test-Path $galFlag) { Remove-Item -LiteralPath $galFlag -Force -ErrorAction SilentlyContinue }
    if (Test-Port 3030) {
        Write-Host "  [跳过] 结果画廊 已在运行" -ForegroundColor DarkGray
    } else {
        Write-Host "  [启动] 结果画廊守护（崩溃自动重启）..." -ForegroundColor Yellow
        try {
            $wd = Join-Path $root 'gallery_watchdog.ps1'
            $psExe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
            $null = Start-DetachedService -Exe $psExe `
                -Arguments @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', $wd) `
                -WorkingDirectory $root `
                -LogOut (Join-Path $GAL_DIR 'watchdog.boot.log') -LogErr (Join-Path $GAL_DIR 'watchdog.boot.err.log')
        } catch { Write-Host ("  [失败] " + $_.Exception.Message) -ForegroundColor Red }
    }

    # 等待就绪
    Write-Host ""
    $waitList = if ($LLM_READY) { $SERVICES } else { @($SERVICES | Where-Object { $_.Key -ne 'llm' }) }
    $pending = New-Object System.Collections.ArrayList
    foreach ($s in $waitList) {
        if (-not (Test-Http $s.Url)) { $null = $pending.Add($s) }
    }
    $deadline = (Get-Date).AddSeconds(300)
    while ($pending.Count -gt 0 -and (Get-Date) -lt $deadline) {
        $still = New-Object System.Collections.ArrayList
        foreach ($s in $pending) {
            if (Test-Http $s.Url) {
                Write-Host ("  [就绪] {0}" -f $s.Name) -ForegroundColor Green
            } else { $null = $still.Add($s) }
        }
        $pending = $still
        if ($pending.Count -gt 0) {
            $names = ($pending | ForEach-Object { $_.Name }) -join '、'
            Write-Host ("  等待中：{0}   （显存 {1}）" -f $names, (Get-VramText)) -ForegroundColor DarkGray
            Start-Sleep -Seconds 5
        }
    }

    Write-Host ""
    if ($pending.Count -eq 0) {
        if ($LLM_READY) {
            Write-Host "  四项全部就绪。" -ForegroundColor Green
        } else {
            Write-Host ("  {0} 项已就绪（文字模型未安装，已跳过）。" -f $waitList.Count) -ForegroundColor Green
        }
    } else {
        Write-Host "  有服务没起来：" -ForegroundColor Yellow
        foreach ($s in $pending) { Write-Host ("    - " + $s.Name) -ForegroundColor Yellow }
        Write-Host "  日志：$COMFY_LOG / $LLAMA_LOG / $OWUI_BASE\owui.err.log / $GAL_DIR\gallery.err.log" -ForegroundColor DarkGray
    }

    if (Test-Port 3000) {
        Write-Host ""
        Write-Host "  正在打开面板：$PANEL_URL" -ForegroundColor Cyan
        Start-Process $PANEL_URL
    }
    Write-Host ""
    Write-Host ("  当前显存：{0}" -f (Get-VramText)) -ForegroundColor DarkGray
}

function Stop-All {
    Write-Host ""
    Write-Host "=== 关闭 ComfyUI 助手 ===" -ForegroundColor Cyan
    $any = $false
    foreach ($s in $SERVICES) {
        $procId = Get-PortPid $s.Port
        if ($procId -le 0) {
            Write-Host ("  [跳过] {0} 本来就没开" -f $s.Name) -ForegroundColor DarkGray
            continue
        }
        $any = $true
        try {
            # 画廊有守护进程：先打“手动停止”标记，防止杀掉后 8 秒被自动拉起
            if ($s.Key -eq 'gal') {
                $galFlag = Join-Path $GAL_DIR '.manual_stop.flag'
                try { New-Item -ItemType File -Path $galFlag -Force | Out-Null } catch { }
            }
            Stop-Process -Id $procId -Force -ErrorAction Stop
            Write-Host ("  [已关] {0}（进程 {1}）" -f $s.Name, $procId) -ForegroundColor Green
        } catch {
            Write-Host ("  [失败] {0}：{1}" -f $s.Name, $_.Exception.Message) -ForegroundColor Red
        }
    }

    if (-not $any) {
        Write-Host "  四个服务都没有在运行。" -ForegroundColor DarkGray
    } else {
        $deadline = (Get-Date).AddSeconds(20)
        while ((Get-Date) -lt $deadline) {
            $left = @($SERVICES | Where-Object { Test-Port $_.Port })
            if ($left.Count -eq 0) { break }
            Start-Sleep -Milliseconds 500
        }
        $left = @($SERVICES | Where-Object { Test-Port $_.Port })
        if ($left.Count -eq 0) {
            Write-Host "  端口已全部释放。" -ForegroundColor Green
            Start-Sleep -Seconds 2
            Write-Host ("  当前显存：{0}" -f (Get-VramText)) -ForegroundColor DarkGray
        } else {
            $names = ($left | ForEach-Object { $_.Key + '(' + $_.Port + ')' }) -join ', '
            Write-Host ("  仍有端口占用：{0}，可能是有别的窗口在跑同款服务。" -f $names) -ForegroundColor Yellow
        }
    }
    Write-Host ""
}

function Open-Panel {
    if (-not (Test-Port 3000)) {
        Write-Host ""
        Write-Host "  面板没在运行，先选 [1] 启动。" -ForegroundColor Yellow
    } else {
        Write-Host ""
        Write-Host "  打开：$PANEL_URL" -ForegroundColor Cyan
        Start-Process $PANEL_URL
    }
    Write-Host ""
}

function Pause-Any {
    Write-Host "  按任意键返回菜单 ..." -ForegroundColor DarkGray
    try { $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown') } catch { Start-Sleep -Seconds 2 }
}

function Show-Menu {
    Clear-Host
    Write-Host ""
    Write-Host "  ComfyUI 助手" -ForegroundColor White -BackgroundColor DarkBlue
    Write-Host ""
    Show-Status
    Write-Host "  [1] 启动（已开的自动跳过）并打开面板" -ForegroundColor Cyan
    Write-Host "  [2] 只关窗口（服务继续运行，不释放显存）" -ForegroundColor DarkGray
    Write-Host "  [3] 只打开面板页面" -ForegroundColor Cyan
    Write-Host "  [0] 全部关闭并退出（释放显存）" -ForegroundColor Cyan
    Write-Host ""
}

# ---------- 入口 ----------
switch ($Action) {
    'status' { Show-Status; exit }
    'start'  { Start-All;  exit }
    'stop'   { Stop-All;   exit }
    'open'   { Open-Panel; exit }
}

# 菜单模式：同一时间只允许一个菜单窗口，避免重复双击开出一堆窗口
$createdNew = $false
$menuMutex = New-Object System.Threading.Mutex($true, 'Local\ComfyUI助手菜单窗口', [ref]$createdNew)
if (-not $createdNew) {
    Clear-Host
    Write-Host ""
    Write-Host "  已经有一个「ComfyUI 助手」窗口开着了。" -ForegroundColor Yellow
    Write-Host "  去任务栏找那个窗口直接操作就行，这个窗口会自动关掉。" -ForegroundColor DarkGray
    Write-Host ""
    Start-Sleep -Seconds 3
    exit
}

$running = $true
while ($running) {
    Show-Menu
    Write-Host "  请选择：" -NoNewline -ForegroundColor Yellow
    $key = $null
    try { $key = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown').Character } catch { }
    if ($null -eq $key) { break }
    Write-Host $key
    switch ($key) {
        '1' { Start-All;   Pause-Any }
        '2' { $running = $false }
        '3' { Open-Panel;  Pause-Any }
        '0' { Stop-All;    $running = $false }
        default { }
    }
}
Write-Host ""
if ($key -eq '0') {
    Write-Host "  已全部关闭并退出，显存已释放，本窗口可以关掉。" -ForegroundColor DarkGray
} else {
    Write-Host "  已退出。后台服务继续运行（显存未释放）；要释放显存，再打开菜单按 [0]。" -ForegroundColor DarkGray
}
