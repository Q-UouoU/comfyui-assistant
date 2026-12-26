# ============================================================
#  ComfyUI 助手 · 路径总闸（PowerShell 版，）
#  各启动脚本第一行：. (Join-Path $PSScriptRoot "paths.ps1")
#  路径全部来自 config\paths.json（与 tools\cmp_paths.py 共用同一份）：
#    - 值可写绝对路径，也可写相对项目根的相对路径（如 ..\ComfyUI），支持 %ENV% 展开
#    - 环境变量 CMP_COMFYUI_ROOT / CMP_OWUI_ROOT / CMP_LLAMA_EXE / CMP_LLM_MODEL … 可临时覆盖
#    - comfyui_python / comfyui_output / openwebui_python … 配置里不写就按根目录推导
#  读出来的变量：$CmpRoot $COMFY_DIR $COMFY_PY $COMFY_OUT $COMFY_LOG $ComfyExtra
#                $OWUI_BASE $OWUI_PY $LLAMA $MODEL $MMPROJ $LLAMA_LOG $LORA_DIRS
#  同时设置 $env:CMP_HOME（子进程 python / 画廊 / serve.py 靠它找项目根）
# ============================================================
$CmpHome = $PSScriptRoot
$__cmpCfgPath = Join-Path $CmpHome 'config\paths.json'
if (-not (Test-Path -LiteralPath $__cmpCfgPath)) {
    throw "找不到路径配置：$__cmpCfgPath（打包后请先在 config\paths.json 里填好各目录）"
}
$__cmpCfg = Get-Content -LiteralPath $__cmpCfgPath -Raw -Encoding UTF8 | ConvertFrom-Json

$__cmpRaw = @{}
foreach ($__p in $__cmpCfg.PSObject.Properties) {
    if ($__p.Name.StartsWith('_')) { continue }
    $__cmpRaw[$__p.Name] = $__p.Value
}
$__cmpEnvKeys = @{
    CMP_COMFYUI_ROOT        = 'comfyui_root'
    CMP_COMFYUI_PYTHON      = 'comfyui_python'
    CMP_COMFYUI_OUTPUT      = 'comfyui_output'
    CMP_OWUI_ROOT           = 'openwebui_root'
    CMP_OWUI_PYTHON         = 'openwebui_python'
    CMP_LLAMA_EXE           = 'llama_exe'
    CMP_LLM_MODEL           = 'llm_model'
    CMP_LLM_MMPROJ          = 'llm_mmproj'
    CMP_LLAMA_LOG           = 'llama_log'
    CMP_COMFYUI_EXTRA_MODELS = 'comfyui_extra_models'
}
foreach ($__k in $__cmpEnvKeys.Keys) {
    $__ev = [Environment]::GetEnvironmentVariable($__k)
    if ($__ev) { $__cmpRaw[$__cmpEnvKeys[$__k]] = $__ev }
}

function ConvertTo-CmpPath([object]$v) {
    if ($null -eq $v -or "$v".Trim() -eq '') { return '' }
    $s = [Environment]::ExpandEnvironmentVariables("$v".Trim())
    if (-not [IO.Path]::IsPathRooted($s)) { $s = Join-Path $CmpHome $s }
    return [IO.Path]::GetFullPath($s)
}
function Get-CmpCfg([string]$key) {
    if ($__cmpRaw.ContainsKey($key)) { return $__cmpRaw[$key] }
    return $null
}

# 子进程（python 工具、画廊、serve.py）都认这个项目根
$env:CMP_HOME = $CmpHome

$CmpRoot    = $CmpHome
$ComfyExtra = ConvertTo-CmpPath (Get-CmpCfg 'comfyui_extra_models')   # 例：…\Comfy UI（扩散模型 / Lora 外置目录）
$COMFY_DIR  = ConvertTo-CmpPath (Get-CmpCfg 'comfyui_root')
$COMFY_OUT  = ConvertTo-CmpPath (Get-CmpCfg 'comfyui_output')
$COMFY_PY   = ConvertTo-CmpPath (Get-CmpCfg 'comfyui_python')
$COMFY_LOG  = ConvertTo-CmpPath (Get-CmpCfg 'comfyui_log')
$OWUI_BASE  = ConvertTo-CmpPath (Get-CmpCfg 'openwebui_root')
$OWUI_PY    = ConvertTo-CmpPath (Get-CmpCfg 'openwebui_python')
$LLAMA      = ConvertTo-CmpPath (Get-CmpCfg 'llama_exe')
$MODEL      = ConvertTo-CmpPath (Get-CmpCfg 'llm_model')
$MMPROJ     = ConvertTo-CmpPath (Get-CmpCfg 'llm_mmproj')
$LLAMA_LOG  = ConvertTo-CmpPath (Get-CmpCfg 'llama_log')

# ---- 推导（配置里没写才推，规则与 tools\cmp_paths.py 一致）----
if ($COMFY_DIR) {
    $__v3 = Split-Path -Parent $COMFY_DIR          # 例：…\ComfyUI-aki-v3
    if (-not $ComfyExtra) { $ComfyExtra = Split-Path -Parent $__v3 }
    if (-not $COMFY_PY)   { $COMFY_PY  = Join-Path $__v3 'python\python.exe' }
    if (-not $COMFY_OUT)  { $COMFY_OUT = Join-Path $COMFY_DIR 'output' }
    if (-not $COMFY_LOG -and $ComfyExtra) { $COMFY_LOG = Join-Path $ComfyExtra 'comfyui.log' }
}
if (-not $COMFY_LOG) { $COMFY_LOG = Join-Path $CmpRoot 'out\comfyui.log' }
if (-not $OWUI_BASE) { throw "config\paths.json 里没填 openwebui_root（Open WebUI 目录）" }
if (-not $OWUI_PY)   { $OWUI_PY = Join-Path $OWUI_BASE 'venv\Scripts\python.exe' }
if (-not $LLAMA_LOG) { $LLAMA_LOG = Join-Path $CmpRoot 'out\llama-server.log' }

$LORA_DIRS = @()
$__ld = Get-CmpCfg 'lora_dirs'
if ($__ld) {
    foreach ($__x in @($__ld)) { if ("$__x".Trim()) { $LORA_DIRS += (ConvertTo-CmpPath $__x) } }
} elseif ($ComfyExtra) {
    $LORA_DIRS = @((Join-Path $ComfyExtra 'Lora'), (Join-Path $COMFY_DIR 'models\loras'))
}