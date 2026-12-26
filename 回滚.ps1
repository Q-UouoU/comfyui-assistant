# 回滚工具：按 MANIFEST.txt 把一个回滚点还原回去。
# 默认 dry-run，只校验不写盘；加 -Apply 才真正覆盖。
#
# 用法：
#   .\回滚.ps1                                  # 列出所有回滚点并校验最新那个
#   .\回滚.ps1 -Point out\rollback_20261225_183502            # 校验指定回滚点
#   .\回滚.ps1 -Point out\rollback_20261225_183502 -Apply     # 真还原（会先自动备份当前文件）
#
# 设计要点：
# 1. MANIFEST 的 MD5 是「还原后应该等于的值」，不是「当前值」。dry-run 就是拿它核对备份有没有坏。
# 2. -Apply 之前先把当前文件存到 out\pre_rollback_<时间>，回滚本身也可再撤回。
# 3. 全程打印耗时，用来验证计划里「回滚恢复 < 5 分钟」这条准入门槛。
param(
    [string]$Point = "",
    [switch]$Apply
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Set-Location $Root
$t0 = Get-Date

# 没指定就挑最新的回滚点
if (-not $Point) {
    $latest = Get-ChildItem (Join-Path $Root "out") -Directory -Filter "rollback_*" -ErrorAction SilentlyContinue |
              Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { throw "out\ 下没有 rollback_* 回滚点" }
    $Point = $latest.FullName
}
if (-not (Test-Path $Point)) { throw "回滚点不存在：$Point" }
$Point = (Resolve-Path $Point).Path

$manifest = Join-Path $Point "MANIFEST.txt"
if (-not (Test-Path $manifest)) { throw "回滚点缺 MANIFEST.txt：$Point" }

Write-Host "回滚点：$Point" -ForegroundColor Cyan
Write-Host ("模式：{0}" -f $(if ($Apply) { "APPLY（会写盘）" } else { "dry-run（只校验）" }))

# 解析 MANIFEST：相对路径 <TAB> 期望MD5 <TAB> 备份相对路径
$items = @()
foreach ($line in Get-Content -LiteralPath $manifest) {
    if (-not $line -or $line.StartsWith("#")) { continue }
    $p = $line -split "`t"
    if ($p.Count -lt 3) { continue }
    $items += [pscustomobject]@{
        Rel  = $p[0].Trim()
        Md5  = $p[1].Trim()
        Bak  = $p[2].Trim()
    }
}
if ($items.Count -eq 0) { throw "MANIFEST 没解析出任何条目" }

# 先核对备份自身有没有坏
$bad = @()
foreach ($it in $items) {
    $bak = Join-Path $Root $it.Bak
    if (-not (Test-Path $bak)) { $bad += "$($it.Rel)：备份文件缺失"; continue }
    $got = (Get-FileHash -LiteralPath $bak -Algorithm MD5).Hash
    if ($got -ne $it.Md5) { $bad += "$($it.Rel)：备份 MD5 不符（$got ≠ $($it.Md5)）" }
}
if ($bad.Count -gt 0) {
    Write-Host "`n回滚点已损坏，不能用于恢复：" -ForegroundColor Red
    $bad | ForEach-Object { Write-Host "  x $_" -ForegroundColor Red }
    exit 2
}
Write-Host ("备份完整性：{0} 个文件全部与 MANIFEST 一致" -f $items.Count) -ForegroundColor Green

# 对比当前线上状态
Write-Host "`n当前状态对比："
$need = @()
foreach ($it in $items) {
    $cur = Join-Path $Root $it.Rel
    if (-not (Test-Path $cur)) {
        Write-Host ("  ? {0}  (当前不存在，回滚会新建)" -f $it.Rel) -ForegroundColor Yellow
        $need += $it
        continue
    }
    $got = (Get-FileHash -LiteralPath $cur -Algorithm MD5).Hash
    if ($got -eq $it.Md5) {
        Write-Host ("  = {0}  (已与回滚点一致)" -f $it.Rel) -ForegroundColor DarkGray
    } else {
        Write-Host ("  * {0}  (已改动，回滚会覆盖)" -f $it.Rel) -ForegroundColor Yellow
        $need += $it
    }
}

if (-not $Apply) {
    $sec = [math]::Round(((Get-Date) - $t0).TotalSeconds, 2)
    Write-Host ("`ndry-run 完成，{0} 个文件需要处理，用时 {1}s" -f $need.Count, $sec) -ForegroundColor Green
    Write-Host "加 -Apply 执行真实还原。" -ForegroundColor Green
    exit 0
}

if ($need.Count -eq 0) {
    Write-Host "`n没有需要还原的文件，线上已是回滚点状态。" -ForegroundColor Green
    exit 0
}

# 先把当前文件存一份，回滚本身也可撤回
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$pre = Join-Path $Root "out\pre_rollback_$stamp"
New-Item -ItemType Directory -Path $pre -Force | Out-Null
$preManifest = @("# 回滚前快照 $stamp", "# 生成于 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
                 "# 撤销本次回滚：把下面文件复制回原路径", "")
foreach ($it in $need) {
    $cur = Join-Path $Root $it.Rel
    if (Test-Path $cur) {
        $hash = (Get-FileHash -LiteralPath $cur -Algorithm MD5).Hash
        $flat = ($it.Rel -replace "[\\/]", "__")
        Copy-Item -LiteralPath $cur -Destination (Join-Path $pre $flat) -Force
        (Get-Item -LiteralPath $cur).IsReadOnly = $false
        $preManifest += "$($it.Rel)`t$hash`tout\pre_rollback_$stamp\$flat"
    }
}
$preManifest += ""
$preManifest += "# 本次回滚目标（仅供参考，撤销时不要用这些，否则会把文件再改回旧版）"
foreach ($it in $items) { $preManifest += "#   $($it.Rel)  ->  $($it.Md5)" }
Set-Content -LiteralPath (Join-Path $pre "MANIFEST.txt") -Value $preManifest -Encoding utf8
Write-Host "`n当前文件已备份到：$pre" -ForegroundColor DarkGray

# 还原
Write-Host "`n开始还原…"
foreach ($it in $need) {
    $dst = Join-Path $Root $it.Rel
    $dir = Split-Path $dst -Parent
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    if (Test-Path $dst) { (Get-Item -LiteralPath $dst).IsReadOnly = $false }
    Copy-Item -LiteralPath (Join-Path $Root $it.Bak) -Destination $dst -Force
}

# 校验
$fail = @()
foreach ($it in $items) {
    $got = (Get-FileHash -LiteralPath (Join-Path $Root $it.Rel) -Algorithm MD5).Hash
    if ($got -ne $it.Md5) { $fail += "$($it.Rel)：还原后 MD5 仍不符" }
}
$sec = [math]::Round(((Get-Date) - $t0).TotalSeconds, 2)
if ($fail.Count -gt 0) {
    Write-Host "`n回滚失败：" -ForegroundColor Red
    $fail | ForEach-Object { Write-Host "  x $_" -ForegroundColor Red }
    Write-Host "撤销快照：$pre" -ForegroundColor Yellow
    exit 1
}

Write-Host ("`n回滚完成，{0} 个文件已还原并校验通过，总耗时 {1}s" -f $items.Count, $sec) -ForegroundColor Green
Write-Host "接下来必须：跑 .\run_all.ps1 确认闸门 → 重启 3000 面板让新代码生效" -ForegroundColor Yellow
Write-Host "撤销本次回滚：把 $pre 里的文件按它自己的 MANIFEST 复制回去" -ForegroundColor DarkGray
exit 0