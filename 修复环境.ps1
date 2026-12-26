# ============================================================
#  ComfyUI 助手整合包 · 环境自愈与体检
#  每次启动前跑一遍。它解决「解压到任何目录都能用」的三件事：
#    ① venv 的 pyvenv.cfg 里写死的是打包机的 python 路径
#    ② openwebui\cmp_home.txt 里写死的是打包机的项目位置
#    ③ config\paths.json 里写死的是打包机的各目录绝对路径
#  然后体检：目录是否齐、显存够不够、端口占没占、磁盘够不够。
#
#  用法：
#    .\修复环境.ps1              自愈 + 体检（启动.bat 默认调这个）
#    .\修复环境.ps1 -CheckOnly   只体检，不动任何文件
#    .\修复环境.ps1 -KeepPaths   不覆盖 config\paths.json（你自己改过路径时用）
#
#  退出码：0 = 全通；1 = 有致命问题（起不来）；2 = 有警告（能起但体验受损）
# ============================================================

[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$KeepPaths
)

$ErrorActionPreference = 'Stop'
$script:Fatal = @()
$script:Warn  = @()

function Say  ($m) { Write-Host $m }
function Ok   ($m) { Write-Host ("  [OK]   " + $m) -ForegroundColor Green }
function Bad  ($m) { Write-Host ("  [致命] " + $m) -ForegroundColor Red;    $script:Fatal += $m }
function Warn ($m) { Write-Host ("  [注意] " + $m) -ForegroundColor Yellow; $script:Warn  += $m }
function Step ($m) { Write-Host ""; Write-Host ("== " + $m) -ForegroundColor Cyan }

function WriteTextNoBom([string]$path, [string]$text) {
    $dir = Split-Path -Parent $path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
}

# ------------------------------------------------------------
# 0. 定位包根
# ------------------------------------------------------------
# 脚本可能出现在三个位置，不能靠固定层级推：
#   a) 包根          （交付包里的位置，启动.bat 就在旁边）
#   b) 打包\ 子目录   （开发机上的位置）
# 判据统一成：谁有 runtime\python311\python.exe，谁就是包根。
$PkgRoot = $null
$probe = $PSScriptRoot
for ($i = 0; $i -lt 4; $i++) {
    if (-not $probe) { break }
    if (Test-Path -LiteralPath (Join-Path $probe 'runtime\python311\python.exe')) {
        $PkgRoot = $probe
        break
    }
    $probe = Split-Path -Parent $probe
}
if (-not $PkgRoot) {
    # 开发机上没有 runtime，按老约定：脚本在 <项目根>\打包\ 里
    $projGuess = Split-Path -Parent $PSScriptRoot
    $pkgGuess  = if ($projGuess) { Split-Path -Parent $projGuess } else { '' }
    if (-not $pkgGuess) {
        Write-Host ""
        Write-Host "  [致命] 无法定位包根。" -ForegroundColor Red
        Write-Host "         请把 修复环境.ps1 放在包根目录（与 启动.bat 同级）再运行。" -ForegroundColor Red
        exit 1
    }
    $PkgRoot = $pkgGuess
}
$ProjRoot = Join-Path $PkgRoot 'ComfyUI助手'

Say ""
Say "ComfyUI 助手 · 环境自愈与体检"
Say ("  包根   : " + $PkgRoot)
Say ("  项目根 : " + $ProjRoot)
if ($CheckOnly) { Say "  模式   : 只体检，不改文件" }

# ------------------------------------------------------------
# 1. 目录完整性
# ------------------------------------------------------------
Step "1/5 目录完整性"

$need = @(
    @{ p = 'runtime\python311\python.exe';        d = 'Python 3.11 运行时'; f = $true },
    @{ p = 'openwebui\serve.py';                  d = '面板启动器';         f = $true },
    @{ p = 'openwebui\venv\Scripts\python.exe';   d = '面板依赖环境';       f = $true },
    @{ p = 'openwebui\data\webui.db';             d = '面板数据库';         f = $true },
    @{ p = 'comfy\ComfyUI\main.py';               d = 'ComfyUI 引擎';       f = $true },
    @{ p = 'comfy\python\python.exe';             d = 'ComfyUI 运行时';     f = $true },
    @{ p = 'ComfyUI助手\gallery\server.py';       d = '画廊服务';           f = $true },
    @{ p = 'ComfyUI助手\tools\comfy_flow.py';     d = '工具层';             f = $true }
)
foreach ($n in $need) {
    $full = Join-Path $PkgRoot $n.p
    if (Test-Path -LiteralPath $full) { Ok $n.d }
    else { Bad ("缺 " + $n.d + "：" + $full) }
}

# 模型是可后期下载的，缺了只是警告
$modelNeed = @(
    @{ p = 'comfy\ComfyUI\models\diffusion_models\Krea2-Kroma-v0.3.1-turbo-opd-int8_convrot.safetensors'; d = 'Krea2 编辑主模型 13.16 GB' },
    @{ p = 'comfy\ComfyUI\models\text_encoders\qwen3vl_4b_int8_convrot.safetensors';                     d = '文本编码器 4.52 GB' },
    @{ p = 'comfy\ComfyUI\models\vae\qwen_image_vae.safetensors';                                        d = 'VAE 0.24 GB' },
    @{ p = 'llm\models\Qwen4-35B-A3B-Uncensored-AD-IQ4_XS-00001-of-00002.gguf';                          d = '文字模型 分片1 21.08 GB' },
    @{ p = 'llm\models\Qwen4-35B-A3B-Uncensored-AD-IQ4_XS-00002-of-00002.gguf';                          d = '文字模型 分片2 11.92 GB' },
    @{ p = 'llm\models\mmproj-Qwen4-35B-A3B-F16.gguf';                                                   d = '视觉投影 0.84 GB' }
)
foreach ($n in $modelNeed) {
    if (Test-Path -LiteralPath (Join-Path $PkgRoot $n.p)) { Ok $n.d }
    else { Warn ("缺 " + $n.d + "（整合包不含模型，见 打包说明.md「模型怎么来」；纯界面演示可先不管）") }
}

# ------------------------------------------------------------
# 2. 自愈 venv 的 pyvenv.cfg
# ------------------------------------------------------------
Step "2/5 venv 路径自愈"
$cfgPath = Join-Path $PkgRoot 'openwebui\venv\pyvenv.cfg'
$rtDir   = Join-Path $PkgRoot 'runtime\python311'

if (-not (Test-Path -LiteralPath $cfgPath)) {
    Bad ("找不到 " + $cfgPath)
} elseif (-not (Test-Path -LiteralPath (Join-Path $rtDir 'python.exe'))) {
    Bad ("找不到包内 Python：" + (Join-Path $rtDir 'python.exe'))
} else {
    $lines = @(Get-Content -LiteralPath $cfgPath -Encoding UTF8)
    $curHome = ''
    foreach ($l in $lines) { if ($l -match '^\s*home\s*=\s*(.*)$') { $curHome = $Matches[1].Trim() } }

    $ver = '3.11.18'
    foreach ($l in $lines) { if ($l -match '^\s*version\s*=\s*(.*)$') { $ver = $Matches[1].Trim() } }

    if ($curHome -eq $rtDir) {
        Ok "pyvenv.cfg 已指向包内运行时"
    } elseif ($CheckOnly) {
        Warn ("pyvenv.cfg 的 home 指向 " + $curHome + "（应为 " + $rtDir + "），启动时才修")
    } else {
        $out = New-Object System.Collections.Generic.List[string]
        $out.Add("home = " + $rtDir)
        $out.Add("include-system-site-packages = false")
        $out.Add("version = " + $ver)
        $out.Add("executable = " + (Join-Path $rtDir 'python.exe'))
        WriteTextNoBom $cfgPath (($out -join "`r`n") + "`r`n")
        Ok "pyvenv.cfg 已改写指向包内运行时"
    }

    # 关键：pyvenv.cfg 对了不等于解释器对了。
    # uv 建的 venv 里 Scripts\python.exe 是个 46KB 的转发器，base_prefix 会指向打包机的 python。
    # 打包机上那个 python 还在，所以只测 sys.version 永远是通的 —— 换台机器才崩。
    # 必须直查 sys.base_prefix：标准库到底从哪加载。
    $vpy  = Join-Path $PkgRoot 'openwebui\venv\Scripts\python.exe'
    $venv = Join-Path $PkgRoot 'openwebui\venv'
    $rtPy = Join-Path $rtDir 'python.exe'

    if (Test-Path -LiteralPath $vpy) {
        # 让 python 自己判断，只回 1/0。
        # 两个坑：
        #   1) 不能把子进程输出里的中文路径抓回来跟 PowerShell 字符串比 ——
        #      控制台代码页一变（936/65001/437），同一路径会变成不同的字，误判成"指向包外"
        #   2) Windows PowerShell 5.1 把 -c 参数传给原生 exe 时会吃掉里面的双引号，
        #      所以这段 python 代码只能用单引号、不能出现双引号
        $chk = "import sys,os;p=os.path.normcase(sys.base_prefix);print(1 if p.endswith(os.sep+'runtime'+os.sep+'python311') else 0)"
        $r1 = ((& $vpy -c $chk 2>&1) -join '').Trim()
        if ($r1 -eq '1') {
            Ok "标准库确认从包内加载（base_prefix 落在包内 runtime）"
        } elseif ($CheckOnly) {
            Warn "标准库不在包内 runtime（启动时会用包内 runtime 重建解释器）"
        } else {
            Warn "解释器指向包外，正在用包内 runtime 重建 ..."
            # 用包内 runtime 的官方 venv 模块重建 launcher，site-packages 原样保留
            $null = & $rtPy -m venv --upgrade --without-pip $venv 2>&1
            $r2 = ((& $vpy -c $chk 2>&1) -join '').Trim()
            if ($r2 -eq '1') {
                Ok "已用包内 runtime 重建解释器，标准库现在从包内加载"
            } else {
                Bad "解释器重建失败，标准库仍不在包内 runtime（换机器会崩）"
            }
        }
    }
}

# ------------------------------------------------------------
# 3. 自愈 cmp_home.txt 与 paths.json
# ------------------------------------------------------------
Step "3/5 项目定位与路径表"

$hintPath = Join-Path $PkgRoot 'openwebui\cmp_home.txt'
$siblingOk = Test-Path -LiteralPath (Join-Path $PkgRoot 'ComfyUI助手\config\paths.json')
$curHint = ''
if (Test-Path -LiteralPath $hintPath) { $curHint = ((Get-Content -LiteralPath $hintPath -Raw -Encoding UTF8) -replace "`r`n", '').Trim() }

# serve.py 的查找顺序：CMP_HOME → cmp_home.txt → 同级 ComfyUI助手（认 config\paths.json）→ 同级
# 只要 openwebui 与 ComfyUI助手 同级，回退一定能命中，此时留 cmp_home.txt 反而多一个可能写错编码的变量。
if ($siblingOk) {
    if (Test-Path -LiteralPath $hintPath) {
        if ($CheckOnly) { Warn "cmp_home.txt 存在（可删，同级回退已能命中）" }
        else { Remove-Item -LiteralPath $hintPath -Force; Ok "已删除 cmp_home.txt，改由同级目录回退定位（不依赖编码）" }
    } else {
        Ok "靠同级目录回退定位，无需 cmp_home.txt"
    }
} else {
    $wantHint = '..\ComfyUI助手'
    if ($curHint -eq $wantHint) {
        Ok "cmp_home.txt 正确"
    } elseif ($CheckOnly) {
        Warn ("cmp_home.txt = '" + $curHint + "'（应为 '" + $wantHint + "'）")
    } else {
        WriteTextNoBom $hintPath ($wantHint + "`r`n")
        Ok ("cmp_home.txt 已改写为 " + $wantHint)
    }
}

$pathsJson = Join-Path $ProjRoot 'config\paths.json'
$tplJson   = Join-Path $PSScriptRoot 'paths.portable.json'
$needPaths = $true
if (Test-Path -LiteralPath $pathsJson) {
    $raw = Get-Content -LiteralPath $pathsJson -Raw -Encoding UTF8
    # 只要还残留盘符绝对路径，就说明是从打包机带过来的
    if ($raw -notmatch '[A-Za-z]:\\{1,2}[^\\]') { $needPaths = $false }
}
if (-not $needPaths) {
    Ok "paths.json 已是相对路径"
} elseif ($KeepPaths) {
    Warn "paths.json 含绝对路径，但你指定了 -KeepPaths，跳过"
} elseif ($CheckOnly) {
    Warn "paths.json 含绝对路径（启动时才改成相对模板）"
} elseif (Test-Path -LiteralPath $tplJson) {
    Copy-Item -LiteralPath $tplJson -Destination $pathsJson -Force
    Ok "paths.json 已换成相对路径模板"
} else {
    Bad ("找不到模板 " + $tplJson)
}

# ------------------------------------------------------------
# 4. 硬件与端口
# ------------------------------------------------------------
Step "4/5 硬件"

$smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $smi) {
    Bad "没找到 nvidia-smi：没有 NVIDIA 显卡驱动，ComfyUI 起不来"
} else {
    $line = & nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>$null | Select-Object -First 1
    if ($line -match '^(.*),\s*(\d+)\s*MiB') {
        $gpuName = $Matches[1].Trim()
        $vram    = [int]$Matches[2]
        if ($vram -ge 22528) {
            Ok ("显卡 " + $gpuName + "  " + $vram + " MiB（够跑 Krea2 编辑链）")
        } elseif ($vram -ge 16384) {
            Warn ("显卡 " + $gpuName + "  " + $vram + " MiB：低于 22 GB，Krea2 编辑链会非常慢甚至 OOM。建议只用文生图，或换 24 GB 卡")
        } else {
            Bad ("显卡 " + $gpuName + "  " + $vram + " MiB：低于 16 GB，跑不动这套模型")
        }
    } else {
        Warn "nvidia-smi 输出看不懂，跳过显存检查"
    }
}

$ramGB = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
if ($ramGB -lt 32) { Warn ("内存 " + $ramGB + " GB：建议 32 GB 以上（35B 的 MoE 专家层在内存里）") }
else { Ok ("内存 " + $ramGB + " GB") }

$drive = (Split-Path -Qualifier $PkgRoot)
$freeGB = [math]::Round((Get-PSDrive $drive.TrimEnd(':')).Free / 1GB, 1)
if ($freeGB -lt 20) { Warn ("包所在盘剩余 " + $freeGB + " GB：出图缓存会很快占满，建议留 50 GB 以上") }
else { Ok ("磁盘剩余 " + $freeGB + " GB") }

Step "5/5 端口"
# 端口被自己的服务占着是正常的；这里只报告，不当错误
foreach ($p in 3000, 3030, 8080, 8188) {
    $conn = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $procName = ''
        try { $procName = (Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue).ProcessName } catch {}
        Ok ("端口 " + $p + " 已被 " + $procName + " (PID " + $conn.OwningProcess + ") 占用——如果就是本程序，正常")
    } else {
        Say ("  [空闲] 端口 " + $p)
    }
}

# ------------------------------------------------------------
# 结论
# ------------------------------------------------------------
Say ""
Say ("=" * 56)
if ($script:Fatal.Count -eq 0 -and $script:Warn.Count -eq 0) {
    Say "体检通过，可以直接启动。" -ForegroundColor Green
    exit 0
} elseif ($script:Fatal.Count -eq 0) {
    Say ("体检通过，但有 " + $script:Warn.Count + " 条注意项（能启动，体验可能打折）：") -ForegroundColor Yellow
    foreach ($w in $script:Warn) { Say ("  - " + $w) -ForegroundColor Yellow }
    exit 2
} else {
    Say ("有 " + $script:Fatal.Count + " 个致命问题，先解决这些：") -ForegroundColor Red
    foreach ($f in $script:Fatal) { Say ("  - " + $f) -ForegroundColor Red }
    if ($script:Warn.Count) {
        Say ("另有 " + $script:Warn.Count + " 条注意项：") -ForegroundColor Yellow
        foreach ($w in $script:Warn) { Say ("  - " + $w) -ForegroundColor Yellow }
    }
    exit 1
}