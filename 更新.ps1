# ============================================================
#  ComfyUI 助手 · 应用增量补丁
#
#  只替换变了的文件，不碰 venv / 引擎 / 模型。补丁通常是几百 KB。
#
#  用法：
#    .\更新.ps1 -Patch C:\下载\Core_v1.0.3.zip
#    .\更新.ps1 -Patch D:\dist\v1.0.3            （已解压的目录也行）
#    .\更新.ps1 -Patch ... -DryRun              只列计划，不动任何文件
#    .\更新.ps1 -Patch ... -SkipDb              跳过推库（纯前端改动时用）
#
#  做的事：
#    1 校验补丁完整性（每个文件对得上 MANIFEST 的 sha256）
#    2 备份将被覆盖/删除的文件到 out\patch_backup_<时间>
#    3 替换文件、按 DELETE.txt 删文件
#    4 若动到了工具定义（tools\ functions\ skills\ 配置双身份.py）→ 自动推库
#    5 跑 修复环境.ps1 体检
#    任一步失败 → 自动回滚全部文件
# ============================================================

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Patch,
    [switch]$DryRun,
    [switch]$SkipDb
)

$ErrorActionPreference = 'Stop'
# 本脚本就放在项目根（<包根>\ComfyUI助手\更新.ps1）
$ProjRoot = $PSScriptRoot
$PkgRoot  = Split-Path -Parent $ProjRoot
if (-not (Test-Path -LiteralPath (Join-Path $PkgRoot 'runtime\python311\python.exe'))) {
    # 不是整合包形态（比如在开发机上直接跑），包根退化成项目根
    $PkgRoot = $ProjRoot
}

function Say  ($m) { Write-Host $m }
function Ok   ($m) { Write-Host ("  [OK]   " + $m) -ForegroundColor Green }
function Bad  ($m) { Write-Host ("  [失败] " + $m) -ForegroundColor Red }
function Warn ($m) { Write-Host ("  [注意] " + $m) -ForegroundColor Yellow }
function Step ($m) { Write-Host ""; Write-Host ("== " + $m) -ForegroundColor Cyan }

Say ""
Say "ComfyUI 助手 · 应用补丁"
Say ("  项目根 : " + $ProjRoot)
Say ("  补丁   : " + $Patch)

# ------------------------------------------------------------
# 1. 准备补丁内容
# ------------------------------------------------------------
Step "1/6 读取补丁"

$tmpDir = $null
$srcDir = $null
if (Test-Path -LiteralPath $Patch -PathType Container) {
    $srcDir = (Resolve-Path -LiteralPath $Patch).Path
    Ok "目录形态"
} elseif (Test-Path -LiteralPath $Patch -PathType Leaf) {
    if ($Patch -notmatch '\.zip$') { throw "只支持 .zip 或已解压的目录：$Patch" }
    Add-Type -AssemblyName System.IO.Compression | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem | Out-Null
    $tmpDir = Join-Path $env:TEMP ('cmp_patch_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    [System.IO.Compression.ZipFile]::ExtractToDirectory($Patch, $tmpDir)
    $srcDir = $tmpDir
    Ok "已解压到临时目录"
} else {
    throw "找不到补丁：$Patch"
}

$verPath = Join-Path $srcDir 'VERSION.json'
$manPath = Join-Path $srcDir 'MANIFEST.sha256'
$delPath = Join-Path $srcDir 'DELETE.txt'
$fileRoot = Join-Path $srcDir 'ComfyUI助手'

if (-not (Test-Path -LiteralPath $manPath)) { throw "补丁里没有 MANIFEST.sha256，不是本工具的包" }

$ver = $null
if (Test-Path -LiteralPath $verPath) {
    $ver = Get-Content -LiteralPath $verPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Say ("  版本   : " + $ver.version + "  (" + $ver.mode + $(if ($ver.base) { "，基准 " + $ver.base } else { "" }) + ")")
    Say ("  构建   : " + $ver.built)
}

# 当前已装版本
$installedPath = Join-Path $ProjRoot 'config\installed.json'
if (Test-Path -LiteralPath $installedPath) {
    $inst = Get-Content -LiteralPath $installedPath -Raw -Encoding UTF8 | ConvertFrom-Json
    Say ("  已装   : " + $inst.version)
    if ($ver -and $ver.mode -eq 'patch' -and $ver.base -and $inst.version -ne ($ver.base -replace '^v', '')) {
        Warn ("补丁基准是 " + $ver.base + "，当前是 " + $inst.version + "，可能对不上")
        Warn "强行应用可能留下新旧混杂的文件，建议先打对应基准的全量包"
    }
}

# ------------------------------------------------------------
# 2. 校验完整性
# ------------------------------------------------------------
Step "2/6 校验补丁完整性"

$entries = @()
foreach ($line in Get-Content -LiteralPath $manPath -Encoding UTF8) {
    if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$') {
        $entries += [pscustomobject]@{ Hash = $Matches[1].ToLower(); Rel = $Matches[2] }
    }
}
if ($entries.Count -eq 0) { throw "MANIFEST.sha256 是空的" }

$badHash = @()
foreach ($e in $entries) {
    $f = Join-Path $fileRoot $e.Rel
    if (-not (Test-Path -LiteralPath $f)) { $badHash += ($e.Rel + "（包里没有）"); continue }
    if ((Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLower() -ne $e.Hash) { $badHash += ($e.Rel + "（哈希不符）") }
}
if ($badHash.Count -gt 0) {
    Bad ("补丁损坏 " + $badHash.Count + " 处，拒绝应用：")
    $badHash | Select-Object -First 8 | ForEach-Object { Say ("    - " + $_) }
    throw "补丁校验失败，文件可能没下载完整"
}
Ok ("$($entries.Count) 个文件哈希全部对得上")

$toDelete = @()
if (Test-Path -LiteralPath $delPath) {
    $toDelete = @(Get-Content -LiteralPath $delPath -Encoding UTF8 | Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() })
    Ok ("需删除 " + $toDelete.Count + " 个文件")
}

# ------------------------------------------------------------
# 3. 算计划
# ------------------------------------------------------------
Step "3/6 变更计划"

$planNew = @(); $planOverwrite = @(); $planSame = @()
foreach ($e in $entries) {
    $dst = Join-Path $ProjRoot $e.Rel
    if (-not (Test-Path -LiteralPath $dst)) { $planNew += $e.Rel; continue }
    if ((Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash.ToLower() -eq $e.Hash) { $planSame += $e.Rel }
    else { $planOverwrite += $e.Rel }
}
$planDel = @($toDelete | Where-Object { Test-Path -LiteralPath (Join-Path $ProjRoot $_) })

Say ("  新增 " + $planNew.Count + " / 覆盖 " + $planOverwrite.Count + " / 删除 " + $planDel.Count + " / 已一致 " + $planSame.Count)
$show = @($planNew + $planOverwrite + $planDel)
if ($show.Count -eq 0) {
    Ok "文件都已经是最新的，没有需要改的"
} else {
    $show | Select-Object -First 20 | ForEach-Object { Say ("    " + $_) }
    if ($show.Count -gt 20) { Say ("    … 另有 " + ($show.Count - 20) + " 个") }
}

# 需不需要推库
$touchSet = @($planNew + $planOverwrite + $planDel)
$needDb = $false
foreach ($f in $touchSet) {
    if ($f -match '\\tools\\' -or $f -match '\\functions\\' -or $f -match '\\skills\\' -or
        $f -ieq '配置双身份.py' -or $f -ieq '推送skill.py') { $needDb = $true; break }
}
if ($needDb) { Warn "改到了工具定义 → 应用后需要推库（DB 里的 tool/system 才会跟着更新）" }

if ($DryRun) {
    Say ""
    Say "DryRun 结束：以上是计划，没有动任何文件。" -ForegroundColor Yellow
    if ($tmpDir) { Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue }
    exit 0
}

if ($show.Count -eq 0 -and -not $needDb) {
    if ($tmpDir) { Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue }
    exit 0
}

# ------------------------------------------------------------
# 4. 备份并应用
# ------------------------------------------------------------
Step "4/6 备份并替换"

$ts = Get-Date -Format 'yyyyMMdd_HHmmss'
$backupDir = Join-Path $ProjRoot ("out\patch_backup_" + $ts)
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

$journal = New-Object System.Collections.Generic.List[object]

function Backup-One([string]$rel) {
    $srcF = Join-Path $ProjRoot $rel
    if (-not (Test-Path -LiteralPath $srcF)) { return }
    $dstF = Join-Path $backupDir $rel
    $d = Split-Path -Parent $dstF
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
    Copy-Item -LiteralPath $srcF -Destination $dstF -Force
    $journal.Add([pscustomobject]@{ Rel = $rel; Op = 'restore' })
}

try {
    # 覆盖/删除的先备份
    foreach ($rel in @($planOverwrite + $planDel)) { Backup-One $rel }

    # 替换与新增
    foreach ($e in $entries) {
        $dst = Join-Path $ProjRoot $e.Rel
        $d = Split-Path -Parent $dst
        if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
        Copy-Item -LiteralPath (Join-Path $fileRoot $e.Rel) -Destination $dst -Force
        if ($planNew -contains $e.Rel) { $journal.Add([pscustomobject]@{ Rel = $e.Rel; Op = 'delete' }) }
    }
    # 删除
    foreach ($rel in $planDel) {
        Remove-Item -LiteralPath (Join-Path $ProjRoot $rel) -Force -ErrorAction SilentlyContinue
    }
    Ok ("已处理 " + ($planNew.Count + $planOverwrite.Count + $planDel.Count) + " 个文件")
    Ok ("备份在 " + $backupDir.Replace($ProjRoot, '.'))

    # ---- 推库 ----
    if ($needDb -and -not $SkipDb) {
        Step "5/6 推库（工具定义变了）"
        $token = Join-Path $PkgRoot 'openwebui\.token'
        $pyExe = Join-Path $PkgRoot 'openwebui\venv\Scripts\python.exe'
        if (-not (Test-Path -LiteralPath $pyExe)) { $pyExe = Join-Path $ProjRoot '..\..\open-webui\venv\Scripts\python.exe' }

        $panelUp = $false
        try { $null = Invoke-RestMethod 'http://127.0.0.1:3000/health' -TimeoutSec 3; $panelUp = $true } catch { }
        if (-not $panelUp) {
            throw "面板没在跑，推库走 HTTP 需要它。请先运行 启动.bat，再重跑本脚本（文件已替换，可加 -SkipDb 只跳过推库）"
        }
        if (-not (Test-Path -LiteralPath $token)) { throw "找不到 token：$token" }

        $out = & $pyExe (Join-Path $ProjRoot '配置双身份.py') 2>&1
        $code = $LASTEXITCODE
        $out | ForEach-Object { Say ("    " + $_) }
        if ($code -ne 0) { throw "推库失败（exit $code）" }
        Ok "推库完成"
    } elseif ($needDb -and $SkipDb) {
        Warn "按参数跳过推库——DB 里的工具定义还是旧的，记得稍后手动跑 配置双身份.py"
    } else {
        Step "5/6 推库（本次没动工具定义，跳过）"
    }

    # ---- 体检 ----
    Step "6/6 体检"
    $fixer = Join-Path $PkgRoot 'ComfyUI助手\打包\修复环境.ps1'
    if (-not (Test-Path -LiteralPath $fixer)) { $fixer = Join-Path $ProjRoot '打包\修复环境.ps1' }
    $isPkg = ($PkgRoot -ne $ProjRoot)
    if (-not $isPkg) {
        Warn "当前不是整合包形态（没有 runtime\python311），跳过体检——开发机上这是正常的"
    } elseif (Test-Path -LiteralPath $fixer) {
        & powershell -NoProfile -ExecutionPolicy Bypass -File $fixer | ForEach-Object { Say ("  " + $_) }
        $hc = $LASTEXITCODE
        if ($hc -eq 1) { throw "体检发现致命问题（见上）" }
        if ($hc -eq 2) { Warn "体检有注意项（缺模型之类），不影响本次更新" }
    } else {
        Warn "找不到 修复环境.ps1，跳过体检"
    }

    # ---- 记版本 ----
    if ($ver) {
        $rec = [ordered]@{
            version    = $ver.version
            applied_at = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
            files      = ($planNew.Count + $planOverwrite.Count + $planDel.Count)
            backup     = $backupDir.Replace($ProjRoot, '.')
        }
        $cfgDir = Join-Path $ProjRoot 'config'
        if (-not (Test-Path -LiteralPath $cfgDir)) { New-Item -ItemType Directory -Path $cfgDir -Force | Out-Null }
        [System.IO.File]::WriteAllText((Join-Path $cfgDir 'installed.json'), ($rec | ConvertTo-Json -Depth 4), (New-Object System.Text.UTF8Encoding($false)))
        Ok ("已记录版本 " + $ver.version)
    }

    Say ""
    Say ("=" * 56)
    Say ("更新完成  " + $(if ($ver) { "v" + $ver.version } else { "" })) -ForegroundColor Green
    Say ("  回滚备份 : " + $backupDir)
    Say ("  回滚命令 : 把上面目录里的文件按原相对路径拷回，重启服务即可")
    Say ("=" * 56)

} catch {
    Say ""
    Bad $_.Exception.Message
    Say "  开始自动回滚…" -ForegroundColor Yellow
    $reverted = 0
    foreach ($j in $journal) {
        $dst = Join-Path $ProjRoot $j.Rel
        try {
            if ($j.Op -eq 'restore') {
                $srcF = Join-Path $backupDir $j.Rel
                if (Test-Path -LiteralPath $srcF) { Copy-Item -LiteralPath $srcF -Destination $dst -Force; $reverted++ }
            } elseif ($j.Op -eq 'delete') {
                if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Force; $reverted++ }
            }
        } catch { }
    }
    Say ("  已回滚 " + $reverted + " 个文件") -ForegroundColor Yellow
    if ($tmpDir) { Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue }
    exit 1
}

if ($tmpDir) { Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue }
exit 0