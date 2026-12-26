# 一键发布：把「建回滚点 → 静态检查 → 跑测试 → 推库 → 重启 → 冒烟 → 真机 E2E」串成一条命令。
# 顺序不能反，原因写在每步注释里。
#
# 用法：
#   .\发布.ps1                      # 完整发布（含真机 E2E，约 3 分钟）
#   .\发布.ps1 -SkipGpu             # 不跑真机（约 30 秒，改前端/文档时用）
#   .\发布.ps1 -DryRun              # 只演练，不建回滚点、不推库、不重启
#   .\发布.ps1 -AutoRollback        # 任何一步红就自动回滚（默认只打印回滚命令）
#   .\发布.ps1 -Note "  上下文降到16K"
#
# 注意：PowerShell 的 param() 必须是脚本第一条语句，说明只能用 # 注释。
param(
    [switch]$SkipGpu,
    [switch]$DryRun,
    [switch]$AutoRollback,
    [string]$Note = ""
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
Set-Location $Root
. (Join-Path $Root "paths.ps1")     # 同时设置 $env:CMP_HOME，子进程靠它找项目根

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$LogFile = Join-Path $Root "out\release_$stamp.log"
$RollbackDir = Join-Path $Root "out\rollback_$stamp"
$t0 = Get-Date

function Log($msg, $color = 'Gray') {
    Write-Host $msg -ForegroundColor $color
    try { Add-Content -LiteralPath $LogFile -Value $msg -Encoding utf8 } catch { }
}

# 纳入回滚点与发布校验的文件（与 tests\baselines.json 的核心集保持一致）
$Payload = @(
    @{ Rel = "tools\comfy_flow.py";              Flat = "comfy_flow.py" },
    @{ Rel = "配置双身份.py";                    Flat = "配置双身份.py" },
    @{ Rel = "functions\comfy_context_trim.py";  Flat = "comfy_context_trim.py" },
    @{ Rel = "gallery\server.py";                Flat = "server.py" },
    @{ Rel = "gallery\assets\gallery.js";        Flat = "gallery.js" },
    @{ Rel = "gallery\assets\gallery.css";       Flat = "gallery.css" }
)

function Test-Web {
    try { Invoke-RestMethod "http://127.0.0.1:3000/health" -TimeoutSec 5 | Out-Null; return $true } catch { return $false }
}

function Stop-Web {
    $killed = @()
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match 'serve\.py' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $killed += $_.ProcessId }
    # 端口还被占就找占用者（可能是残留的 python）
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        $c = Get-NetTCPConnection -LocalPort 3000 -State Listen -ErrorAction SilentlyContinue
        if (-not $c) { break }
        if ($c.OwningProcess) {
            Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
            $killed += $c.OwningProcess
        }
        Start-Sleep -Milliseconds 500
    }
    return $killed
}

function Start-Web {
    # 必须用 Start-DetachedService（WMI + wscript，无控制台），不能用 Start-Process：
    # Start-Process 起的进程挂在调用者的控制台会话上，调用者一退（比如工具超时被杀）
    # 服务会被一起带走 —— 2026-12-26 第一次真跑就踩到了：日志写「面板就绪」，
    # 但命令返回后 3000 立刻没了监听。
    # serve.py 自己有三级回退找项目根（CMP_HOME → cmp_home.txt → 自动探测），
    # 现有的 cmp_home.txt 已经指对，所以 WMI 创建进程不继承环境变量也没关系。
    . (Join-Path $Root "启动工具.ps1")
    $null = Start-DetachedService -Exe $OWUI_PY -Arguments @("serve.py") `
        -WorkingDirectory $OWUI_BASE `
        -LogOut (Join-Path $OWUI_BASE "owui.log") `
        -LogErr (Join-Path $OWUI_BASE "owui.err.log")
    $deadline = (Get-Date).AddSeconds(180)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        if (Test-Web) { return $true }
    }
    return $false
}

function Invoke-Rollback {
    Log "  执行回滚：$RollbackDir" 'Yellow'
    & pwsh -NoProfile -File (Join-Path $Root "回滚.ps1") -Point $RollbackDir -Apply
}

Log "================================================"
Log " 发布开始 $stamp$([Environment]::NewLine) 说明：$(if($Note){$Note}else{'(未填)'})$(if($DryRun){'  [DryRun]'})"
Log "================================================"

$failed = $null

try {
    # ---------------------------------------------------------- 1 前置检查
    Log "`n[1/7] 前置检查" 'Cyan'
    foreach ($p in @($COMFY_PY, $OWUI_PY)) {
        if (-not (Test-Path $p)) { throw "找不到解释器：$p" }
    }
    if (-not (Test-Path (Join-Path $OWUI_BASE ".token"))) { throw "找不到 $OWUI_BASE\.token（推库要它）" }
    foreach ($it in $Payload) {
        $f = Join-Path $Root $it.Rel
        if (-not (Test-Path $f)) { throw "缺少待发布文件：$($it.Rel)" }
    }
    Log "  OK：6 个待发布文件齐全，两个解释器与 .token 都在"

    # ---------------------------------------------------------- 2 建回滚点
    Log "`n[2/7] 建回滚点" 'Cyan'
    if ($DryRun) {
        Log "  [DryRun] 跳过，原本会建 $RollbackDir"
    } else {
        New-Item -ItemType Directory -Path $RollbackDir -Force | Out-Null
        $manifest = @(
            "# 回滚点 $stamp",
            "# 生成于 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
            "# 说明：$Note",
            "# 还原方式：.\回滚.ps1 -Point out\rollback_$stamp -Apply",
            ""
        )
        foreach ($it in $Payload) {
            $src = Join-Path $Root $it.Rel
            $dst = Join-Path $RollbackDir $it.Flat
            Copy-Item -LiteralPath $src -Destination $dst -Force
            $md5 = (Get-FileHash -LiteralPath $src -Algorithm MD5).Hash
            $manifest += "$($it.Rel)`t$md5`tout\rollback_$stamp\$($it.Flat)"
        }
        $manifest += ""
        Set-Content -LiteralPath (Join-Path $RollbackDir "MANIFEST.txt") -Value $manifest -Encoding utf8
        Log "  OK：$RollbackDir（6 个文件 + MANIFEST）"
    }

    # ---------------------------------------------------------- 3 静态 + 自动化测试
    Log "`n[3/7] 静态检查 + 自动化测试（L0/L1/L2/L3）" 'Cyan'
    if ($DryRun) {
        Log "  [DryRun] 跳过"
    } else {
        $gateArgs = @("-NoProfile", "-File", (Join-Path $Root "run_all.ps1"))
        & pwsh @gateArgs
        if ($LASTEXITCODE -ne 0) { throw "闸门未通过（run_all.ps1 exit $LASTEXITCODE）" }
    }

    # ---------------------------------------------------------- 4 确保 3000 在跑（推库走 HTTP）
    Log "`n[4/7] 确保面板在跑（配置双身份.py 是走 HTTP 推库，不是直接写 sqlite）" 'Cyan'
    if ($DryRun) {
        Log "  [DryRun] 跳过"
    } else {
        if (Test-Web) {
            Log "  面板已在运行"
        } else {
            Log "  面板没在跑，先启动（推库要先有服务）…"
            if (-not (Start-Web)) { throw "面板 180 秒内没起来，看 $OWUI_BASE\owui.err.log" }
            Log "  面板就绪"
        }
    }

    # ---------------------------------------------------------- 5 推库
    Log "`n[5/7] 推库（配置双身份.py）" 'Cyan'
    if ($DryRun) {
        Log "  [DryRun] 跳过"
    } else {
        $out = & $OWUI_PY (Join-Path $Root "配置双身份.py") 2>&1
        $code = $LASTEXITCODE
        $out | ForEach-Object { Log "    $_" }
        if ($code -ne 0) { throw "推库失败（exit $code）" }
        Log "  OK：推库完成"
    }

    # ---------------------------------------------------------- 6 重启 + 冒烟
    Log "`n[6/7] 重启面板 + 冒烟" 'Cyan'
    if ($DryRun) {
        Log "  [DryRun] 跳过"
    } else {
        $killed = Stop-Web
        Log "  已停止旧进程：$(if($killed){$killed -join ', '}else{'（无）'})"
        if (-not (Start-Web)) { throw "重启后面板没起来，看 $OWUI_BASE\owui.err.log" }
        Log "  面板就绪 http://127.0.0.1:3000"

        # 冒烟直接查库：API 的 models 列表不返回 system，看不出推库有没有生效
        $smoke = @'
import sqlite3, json, sys
db = r"%DB%"
con = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
ok = True
row = con.execute("select content from tool where id='comfy_edit'").fetchone()
if not row:
    print("FAIL comfy_edit 不存在"); ok = False
elif 'overrides: str = ""' not in row[0]:
    print('FAIL comfy_edit 里没有 overrides 参数'); ok = False
else:
    print("OK  comfy_edit 参数含 overrides")
row = con.execute("select params from model where id='comfyui-krea2'").fetchone()
if not row:
    print("FAIL comfyui-krea2 不存在"); ok = False
else:
    p = json.loads(row[0] or "{}")
    n = len(p.get("system") or "")
    if n < 5000:
        print("FAIL krea2 system 只有 %d 字符（应 >5000）" % n); ok = False
    else:
        print("OK  krea2 system %d 字符" % n)
sys.exit(0 if ok else 1)
'@
        $smokePy = $smoke.Replace("%DB%", (Join-Path $OWUI_BASE "data\webui.db"))
        $tmp = Join-Path $env:TEMP "cmp_smoke_$stamp.py"
        Set-Content -LiteralPath $tmp -Value $smokePy -Encoding utf8
        $smokeOut = & $COMFY_PY $tmp 2>&1
        $smokeOut | ForEach-Object { Log "    $_" }
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
        if ($LASTEXITCODE -ne 0) { throw "冒烟失败：推库没真正生效" }
    }

    # ---------------------------------------------------------- 7 真机 E2E
    Log "`n[7/7] 真机 E2E" 'Cyan'
    if ($DryRun) {
        Log "  [DryRun] 跳过"
    } elseif ($SkipGpu) {
        Log "  -SkipGpu，跳过"
    } else {
        & $COMFY_PY -m pytest tests -q --no-header -m "gpu or live" 2>&1 | ForEach-Object { Log "    $_" }
        if ($LASTEXITCODE -ne 0) { throw "真机 E2E 未通过" }
    }
}
catch {
    $failed = $_.Exception.Message
}

# ---------------------------------------------------------------- 结论
$sec = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
Log "`n================================================"
if ($failed) {
    Log " 发布失败：$failed" 'Red'
    Log " 用时 ${sec}s   日志：$LogFile" 'Red'
    if ($DryRun) {
        Log " [DryRun] 不自动回滚" 'Yellow'
    } elseif ($AutoRollback) {
        Invoke-Rollback
    } else {
        Log " 回滚命令（回滚点已建好）：" 'Yellow'
        Log "   .\回滚.ps1 -Point out\rollback_$stamp -Apply" 'Yellow'
        Log " 回滚后必须重跑 .\run_all.ps1 并重启面板。" 'Yellow'
    }
    exit 1
}

if ($DryRun) {
    Log " DryRun 结束：前置检查通过，没有任何写盘动作" 'Green'
    Log " 用时 ${sec}s   日志：$LogFile" 'Green'
    Log " 去掉 -DryRun 才是真发布。" 'Green'
    exit 0
}

Log " 发布成功 $([Environment]::NewLine) 用时 ${sec}s$([Environment]::NewLine) 回滚点：$RollbackDir$([Environment]::NewLine) 日志：$LogFile" 'Green'
Log " 别忘了在 使用说明.md 写版本段（本项目惯例）" 'Green'
exit 0