$ErrorActionPreference = 'Continue'
$env:HTTP_PROXY = 'http://127.0.0.1:7892'
$env:HTTPS_PROXY = 'http://127.0.0.1:7892'
. (Join-Path $PSScriptRoot 'paths.ps1')   # 路径来自 config\paths.json
$py = $COMFY_PY
$req = Join-Path $COMFY_DIR 'requirements.txt'
$log = Join-Path $PSScriptRoot 'download_logs\comfy_pip.log'
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null
& $py -m pip install -r $req -i https://pypi.org/simple --proxy http://127.0.0.1:7892 2>&1 | Tee-Object -FilePath $log
"PIP_EXIT=$LASTEXITCODE" | Add-Content -Path $log
