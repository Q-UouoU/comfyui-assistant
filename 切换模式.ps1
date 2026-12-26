# ComfyUI 助手 · 显存模式切换
#
# 正常情况下两个模型同时待着就够用（文字模型 --cpu-moe 只占约 5GB），
# 这个脚本只在需要腾地方时用：
#   聊天模式：卸掉 ComfyUI 的模型缓存，确认文字模型在跑（没跑就按 启动文字模型.ps1 起）
#   出图模式：卸掉 ComfyUI 缓存；文字模型默认不动（只占 5GB，留着不碍事）
#
# 工具层会在出图收尾时看一眼占用，超过 19GB（Kroma 这种 13GB 底模的活）才自动 /free，
# 普通出图不卸模型，下一张仍然快。
#
# 用法：
#   .\切换模式.ps1 chat        # 要给文字模型腾最大空间
#   .\切换模式.ps1 draw        # 要出图（文字模型留着）
#   .\切换模式.ps1 draw -Hard  # 出图最快：连文字模型也停掉（之后要聊得等它重启）
#   .\切换模式.ps1 status      # 只看当前状态

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('chat', 'draw', 'status')]
    [string]$Mode,
    [switch]$Hard
)

$ErrorActionPreference = 'Stop'

# $LLAMA / $MODEL / $MMPROJ / $LLAMA_LOG 来自 config\paths.json
. (Join-Path $PSScriptRoot "paths.ps1")
$COMFY     = "http://127.0.0.1:8188"
$LLM       = "http://127.0.0.1:8080"

function Get-Vram {
    $out = & "C:\Windows\System32\nvidia-smi.exe" --query-gpu=memory.used,memory.total --format=csv,noheader,nounits
    $p = $out -split ',\s*'
    return @{ used = [int]$p[0]; total = [int]$p[1] }
}

function Show-Vram($label) {
    $v = Get-Vram
    Write-Host ("  {0,-8} 显存 {1} / {2} MiB" -f $label, $v.used, $v.total)
}

function Stop-Llm {
    $procs = Get-Process llama-server -ErrorAction SilentlyContinue
    if ($procs) {
        $procs | ForEach-Object { Write-Host "  停止 llama-server (pid $($_.Id))"; $_.Kill() }
        Start-Sleep -Seconds 3
    } else {
        Write-Host "  llama-server 未运行"
    }
}

function Free-Comfy {
    try {
        Invoke-RestMethod "$COMFY/free" -Method Post `
            -Body '{"unload_models":true,"free_memory":true}' `
            -ContentType 'application/json' -TimeoutSec 30 | Out-Null
        Write-Host "  已让 ComfyUI 卸载模型缓存"
    } catch {
        Write-Host "  ComfyUI 没响应（可能没开），跳过释放"
    }
}

function Start-Llm {
    # 启动参数只保留一处：启动文字模型.ps1（--cpu-moe 显存只占约 5GB、32k 上下文、
    # -ub 2048、reasoning-budget 0）。这里过去自己拼一组 -c 8192、不带 --cpu-moe 的
    # 旧参数，一旦从这条路径起模型，显存吃到 20GB 以上、上下文还只有 8k，长对话直接
    # 报 Context Length Exceeded。统一交给它，别再本地复制一份。
    if (Get-Process llama-server -ErrorAction SilentlyContinue) {
        Write-Host "  llama-server 已在运行，不重复启动"
        return
    }
    $starter = Join-Path $PSScriptRoot "启动文字模型.ps1"
    if (-not (Test-Path $starter)) { throw "找不到启动脚本: $starter" }
    & $starter
}

Write-Host ""
Write-Host "==== ComfyUI 助手 · 模式切换 ====" -ForegroundColor Cyan

switch ($Mode) {
    'status' {
        Show-Vram "当前"
        $llmUp = [bool](Get-Process llama-server -ErrorAction SilentlyContinue)
        $comfyUp = $false
        try { Invoke-RestMethod "$COMFY/system_stats" -TimeoutSec 5 | Out-Null; $comfyUp = $true } catch { }
        $webUp = $false
        try { Invoke-RestMethod "http://127.0.0.1:3000/health" -TimeoutSec 5 | Out-Null; $webUp = $true } catch { }
        Write-Host ("  文字模型  {0}" -f $(if ($llmUp) { '运行中' } else { '未启动' }))
        Write-Host ("  ComfyUI   {0}" -f $(if ($comfyUp) { '运行中' } else { '未启动' }))
        Write-Host ("  面板      {0}" -f $(if ($webUp) { 'http://127.0.0.1:3000' } else { '未启动' }))
    }

    'chat' {
        Write-Host "[1/3] 释放 ComfyUI 显存"
        Free-Comfy
        Write-Host "[2/3] 启动文字模型"
        Start-Llm
        Write-Host "[3/3] 完成"
        Show-Vram "现在"
        Write-Host ""
        Write-Host "  聊天已可用：http://127.0.0.1:3000" -ForegroundColor Green
        Write-Host "  要出图时记得切回来：.\切换模式.ps1 draw" -ForegroundColor Yellow
    }

    'draw' {
        if ($Hard) {
            Write-Host "[1/3] 停止文字模型（-Hard：出图最快，之后要聊得等它重启）"
            Stop-Llm
        } else {
            Write-Host "[1/3] 文字模型保留（--cpu-moe 约 5GB，不影响出图）"
        }
        Write-Host "[2/3] 释放 ComfyUI 缓存"
        Free-Comfy
        Write-Host "[3/3] 完成"
        Show-Vram "现在"
        Write-Host ""
        Write-Host "  出图已可用：http://127.0.0.1:3000" -ForegroundColor Green
        if (-not $Hard) {
            Write-Host "  每张图跑完工具会自动 /free，把显存交还给文字模型" -ForegroundColor DarkGray
            Write-Host "  要是这次要连着出很多张、想出得更快：.\切换模式.ps1 draw -Hard" -ForegroundColor Yellow
        } else {
            Write-Host "  要聊天时：.\切换模式.ps1 chat" -ForegroundColor Yellow
        }
    }
}

Write-Host ""
