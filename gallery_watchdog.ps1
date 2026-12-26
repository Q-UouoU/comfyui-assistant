# ============================================================
#  ComfyUI Assistant - Gallery service (3030) watchdog
#  - probe /health every 8s, restart server.py when it is down
#  - manual-stop flag: gallery\.manual_stop.flag
#    (created by one-click Stop-All; removed by Start / gallery launcher)
#  - single instance via named mutex
#  - auto-started at logon by Startup VBS; can also run manually:
#      powershell -NoProfile -ExecutionPolicy Bypass -File gallery_watchdog.ps1
# ============================================================

$ErrorActionPreference = 'Continue'

$ROOT = $PSScriptRoot
if (-not $ROOT) { $ROOT = Split-Path -Parent $MyInvocation.MyCommand.Path }
$GAL  = Join-Path $ROOT "gallery"
$SRV  = Join-Path $GAL "server.py"
# python 路径来自 config\paths.json（paths.ps1 读出来）
try { . (Join-Path $ROOT "paths.ps1") } catch { }
if (-not $OWUI_PY) { $OWUI_PY = Join-Path (Split-Path -Parent $ROOT) "open-webui\venv\Scripts\python.exe" }
$PY   = $OWUI_PY
$FLAG = Join-Path $GAL ".manual_stop.flag"
$LOG  = Join-Path $GAL "gallery.watchdog.log"
$HEALTH = "http://127.0.0.1:3030/health"

$mutex = New-Object System.Threading.Mutex($true, 'Local\ComfyUI_Gallery_Watchdog_v1')
if (-not $mutex.WaitOne(0)) { exit 0 }

function Write-WatchLog([string]$msg) {
    try {
        $line = "{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
        Add-Content -LiteralPath $LOG -Value $line -Encoding UTF8
    } catch { }
}

function Test-Gallery {
    try {
        $r = Invoke-WebRequest -Uri $HEALTH -TimeoutSec 3 -UseBasicParsing
        return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 500)
    } catch { return $false }
}

function Start-Gallery {
    if (-not (Test-Path $PY))  { Write-WatchLog "python not found: $PY"; return }
    if (-not (Test-Path $SRV)) { Write-WatchLog "server.py not found: $SRV"; return }
    try {
        Start-Process -FilePath $PY `
            -ArgumentList "`"$SRV`"" `
            -WorkingDirectory $GAL `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $GAL "gallery.log") `
            -RedirectStandardError  (Join-Path $GAL "gallery.err.log")
        Write-WatchLog "gallery process started."
    } catch {
        Write-WatchLog ("start failed: " + $_.Exception.Message)
    }
}

Write-WatchLog "watchdog start (PID $PID)."

while ($true) {
    try {
        if (Test-Path -LiteralPath $FLAG) {
            Start-Sleep -Seconds 5
            continue
        }

        if (-not (Test-Gallery)) {
            Write-WatchLog "3030 unhealthy, restarting gallery..."
            Start-Gallery

            $deadline = (Get-Date).AddSeconds(40)
            while ((Get-Date) -lt $deadline) {
                Start-Sleep -Milliseconds 1000
                if (Test-Gallery) { Write-WatchLog "gallery recovered."; break }
            }
            if (-not (Test-Gallery)) { Write-WatchLog "not recovered in 40s, retry next round." }
        }
    } catch {
        Write-WatchLog ("loop error: " + $_.Exception.Message)
    }

    Start-Sleep -Seconds 8
}
