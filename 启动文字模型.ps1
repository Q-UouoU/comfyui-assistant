# ComfyUI 助手 · 启动文字模型
#
# 关键参数说明：
#   --cpu-moe             MoE 专家权重放 CPU，显存只占约 5GB
#   （验证再加 -ncmoe 反而变慢，纯 cpu-moe 最快，别加）
#   --reasoning-budget 0  关掉"先思考一大段"，直接回答（这一项最省时间）
#   --jinja              走模型自带对话模板，工具调用（自动出图）依赖它
#   -fa on               开 Flash Attention，长上下文预填充更快
#   --log-file <路径>       验证无效：llama.cpp 把日志（含每轮 prompt/eval 耗时）
#                        全写到 stderr，--log-file 只会留一个 0 字节文件。
#                        正解：重定向 stderr 到日志文件（见文件末尾 -LogErr）
#   -b / -ub 4096/2048   ＜关键＞一次吃更多的提示词 token。
#                        验证 2 万 token 的上下文：默认 512 时 65 秒（出图同时跑只有 160 tok/s、
#                        要 118 秒）；改成 2048 后 26 秒（815 tok/s）。显存几乎不变，别改回小值。
#   -c 16384             ＜  变更＞原为 32768。Krea2 出图峰值与 35B 常驻合计贴到
#                        24GB 上限（余约 700MB），KV cache 减半可省 0.8~1.5GB。
#                        代价：上下文容量减半。若出现 Context Length Exceeded，
#                        改回 24576（折中）或 32768。
#
# 显存验证（RTX 3090 24GB，2026-12-26，见 使用说明 ）：
#   35B 常驻（-ngl 99 --cpu-moe）约 5~6GB
#   Krea2 编辑链增量 17.1GB（UNET 13.16 + Qwen3-VL 4B 4.52 + VAE 0.24）
#   两者合计约 23.8GB / 24.0GB，余量约 700MB。Windows WDDM 允许超订，不会崩，
#   但会走共享内存导致单轮耗时抖动（27~42 秒）。

$ErrorActionPreference = 'Stop'
# $LLAMA / $MODEL / $MMPROJ / $LLAMA_LOG 来自 config\paths.json
. (Join-Path $PSScriptRoot "paths.ps1")
$LOG    = $LLAMA_LOG
$port   = 8080

function Test-Llm {
    try { Invoke-RestMethod "http://127.0.0.1:$port/v1/models" -TimeoutSec 4 | Out-Null; return $true } catch { return $false }
}

if (Test-Llm) {
    Write-Host "文字模型已在运行（$port）" -ForegroundColor Green
    exit
}

if (-not (Test-Path $LLAMA)) { throw "找不到 llama-server: $LLAMA" }
if (-not (Test-Path $MODEL)) { throw "找不到模型: $MODEL" }

# 日志轮转，避免长期运行把盘写满
if (Test-Path $LOG) {
    $sz = (Get-Item -LiteralPath $LOG).Length
    if ($sz -gt 20MB) {
        Move-Item -LiteralPath $LOG -Destination "$LOG.1" -Force
        Write-Host "旧日志 $([math]::Round($sz/1MB,1))MB 已滚到 $LOG.1"
    }
}

$llamaArgs = @(
    '-m', $MODEL,
    '--mmproj', $MMPROJ,
    '-c', '16384',
    '-np', '1',
    '-ctk', 'q8_0',
    '-ctv', 'q8_0',
    '-ngl', '99',
    '--cpu-moe',
    '-fa', 'on',
    '-b', '4096',
    '-ub', '2048',
    '--reasoning-budget', '0',
    '--jinja',
    '--log-colors', 'off',
    '--alias', 'qwen4-35b',
    '--host', '127.0.0.1',
    '--port', "$port"
)

Write-Host "加载文字模型（约 40~70 秒）…"
# 用脱离控制台的方式启动，关掉本窗口也不会把模型进程带走
# llama 的日志全在 stderr，所以 stderr 必须重定向到 $LOG（原来只接 .err，主日志永远 0 字节）
. (Join-Path $PSScriptRoot "启动工具.ps1")
$null = Start-DetachedService -Exe $LLAMA -Arguments $llamaArgs -LogOut "$LOG.out" -LogErr $LOG

$deadline = (Get-Date).AddSeconds(200)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    if (Test-Llm) {
        $v = & "C:\Windows\System32\nvidia-smi.exe" --query-gpu=memory.used --format=csv,noheader
        Write-Host "就绪：qwen4-35b   显存 $v" -ForegroundColor Green
        exit
    }
    Write-Host "  …加载中"
}
throw "200 秒内没起来，看日志：$LOG"
