# 一键跑上线前闸门。没有 CI，这个脚本就是 CI。
# 用法：
#     .\run_all.ps1        L0 静态 + L1 纯函数 + L2 契约 + L3 集成（约 5 秒）
#     .\run_all.ps1 -Gpu   额外跑标了 gpu 的真机测试（要显卡）
# 注意：PowerShell 的 param() 必须是脚本第一条语句，说明只能用 # 注释，不能放 """ 块。
param([switch]$Gpu)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Set-Location $Root

. "$PSScriptRoot\paths.ps1"
$Py = $COMFY_PY
if (-not (Test-Path $Py)) { throw "找不到 Python：$Py" }

$fail = @()

# ---------------------------------------------------------------- L0 静态
Write-Host "`n[L0] Python 语法" -ForegroundColor Cyan
& $Py -m compileall -q tools gallery functions "配置双身份.py" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { $fail += "L0 Python 语法（compileall 失败）" }
else { Write-Host "  OK" -ForegroundColor Green }

$node = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $node) { $node = "node" }   # 依赖系统 PATH 里的 node
if (Test-Path $node) {
    Write-Host "[L0] JS 语法" -ForegroundColor Cyan
    $jsFail = $false
    foreach ($f in @("gallery\assets\gallery.js", "gallery\assets\model-picker.js",
                     "gallery\assets\ctx-meter.js", "gallery\assets\security-guard.js")) {
        & $node --check $f 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { $fail += "L0 JS 语法：$f"; $jsFail = $true }
    }
    if (-not $jsFail) { Write-Host "  OK" -ForegroundColor Green }
} else {
    Write-Host "[L0] 跳过 JS 检查：找不到 node" -ForegroundColor Yellow
}

# ---------------------------------------------------------------- L1 + L2 + L3
Write-Host "`n[L1+L2+L3] 单元 / 契约 / 集成" -ForegroundColor Cyan
$xml = Join-Path $env:TEMP "cmp_pytest_result.xml"
if (Test-Path $xml) { Remove-Item $xml -Force }

$pytestArgs = @("-m", "pytest", "tests", "-q", "--no-header", "--junit-xml", $xml)
if (-not $Gpu) { $pytestArgs += @("-m", "not gpu") }
& $Py @pytestArgs
$pytestCode = $LASTEXITCODE

# 从 junit xml 读准确计数，顺带判断 L3 是否真的跑过（3030 没起会整组 skip）
$total = 0; $bad = 0; $skipped = 0; $xfail = 0; $l3Skipped = 0
if (Test-Path $xml) {
    [xml]$doc = Get-Content -LiteralPath $xml -Raw
    $cases = $doc.SelectNodes("//testcase")
    $total = $cases.Count
    foreach ($c in $cases) {
        if ($c.SelectSingleNode("failure") -or $c.SelectSingleNode("error")) { $bad++ }
        $sk = $c.SelectSingleNode("skipped")
        if ($sk) {
            # xfail 是「已知不达标但记录在案」，跟真的跳过要分开算
            if ($sk.GetAttribute("type") -eq "pytest.xfail") { $xfail++ }
            else {
                $skipped++
                if ($c.classname -match "l3_gallery_http") { $l3Skipped++ }
            }
        }
    }
}
Write-Host ("  合计 {0} 条：失败 {1}，跳过 {2}，已知不达标 {3}" -f $total, $bad, $skipped, $xfail)
if ($xfail -gt 0) {
    Write-Host "  ~ 有 $xfail 项标记为已知不达标（见 使用说明 显存峰值门槛）" -ForegroundColor DarkYellow
}

if ($pytestCode -ne 0 -or $bad -gt 0) { $fail += "L1/L2/L3 未全绿" }

if ($l3Skipped -gt 0) {
    Write-Host "  ! L3 HTTP 整组跳过：3030 画廊没起，接口/CSRF/缓存头这些没验到" -ForegroundColor Yellow
    Write-Host "    先跑 .\启动画廊.ps1 再跑本脚本" -ForegroundColor Yellow
}

# ---------------------------------------------------------------- 结论
Write-Host ""
if ($fail.Count -gt 0) {
    Write-Host "==== 闸门未通过 ====" -ForegroundColor Red
    $fail | ForEach-Object { Write-Host "  x $_" -ForegroundColor Red }
    exit 1
}
if ($l3Skipped -gt 0) {
    Write-Host "==== 闸门通过（但 L3 未验证，3030 没起）====" -ForegroundColor Yellow
    exit 0
}
Write-Host "==== 闸门通过，可以推库/上线 ====" -ForegroundColor Green
exit 0