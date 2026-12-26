# ============================================================
#  共用启动函数（被 一键启动.ps1 / 启动文字模型.ps1 等引用）
#
#  为什么要这么绕：服务必须同时满足三条，缺一条就出问题——
#    1) 不能挂到启动者（菜单窗口）的控制台上，否则窗口一关服务就被带走；
#    2) 不能弹出任何窗口。直接用 WMI 起 cmd，每个服务都会多出一个空的
#       黑窗口，而且那个窗口会一直挂到服务结束，开几次就攒一堆；
#    3) 日志仍要落到文件里。
#
#  做法：把「cmd /c ... 1> 日志 2> 错误日志」写进一个临时 .vbs，
#  用 wscript 以「隐藏、不等待」运行。wscript 是窗口程序、本身没有控制台，
#  所以服务既不继承任何控制台，也不会出现可见窗口；wscript 立即退出，
#  服务留在后台。
# ============================================================

function Start-DetachedService {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Arguments = @(),
        [string]$WorkingDirectory = '',
        [string]$LogOut = '',
        [string]$LogErr = ''
    )

    # 1) 拼出 cmd 要执行的那一行
    $inner = '"' + $Exe + '"'
    foreach ($a in $Arguments) {
        if ($null -eq $a -or '' -eq "$a") { continue }
        $inner += ' "' + (([string]$a) -replace '"', '\"') + '"'
    }
    if ($LogOut) { $inner += ' 1> "' + $LogOut + '"' }
    if ($LogErr) { $inner += ' 2> "' + $LogErr + '"' }

    $cmdLine = 'cmd /c "' + $inner + '"'

    # 2) 写进临时 vbs（vbs 字符串里的双引号要翻倍）；UTF-16 保存，中文路径不会乱码
    $vbsDir = Join-Path $env:LOCALAPPDATA 'ComfyUI助手\launchers'
    if (-not (Test-Path -LiteralPath $vbsDir)) { $null = New-Item -ItemType Directory -Path $vbsDir -Force }
    $vbs = Join-Path $vbsDir ('launch_' + [guid]::NewGuid().ToString('N').Substring(0, 8) + '.vbs')

    $vbsCmd = $cmdLine.Replace('"', '""')
    $lines = @('Set sh = CreateObject("WScript.Shell")')
    if ($WorkingDirectory) {
        $lines += 'sh.CurrentDirectory = "' + $WorkingDirectory.Replace('"', '""') + '"'
    }
    $lines += ('sh.Run "' + $vbsCmd + '", 0, False')
    [IO.File]::WriteAllText($vbs, ($lines -join "`r`n"), [Text.Encoding]::Unicode)

    # 3) 用 wscript 藏起来跑
    $params = @{ CommandLine = 'wscript.exe //nologo "' + $vbs + '"' }
    $result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments $params
    if ($result.ReturnValue -ne 0) {
        throw ("启动失败（WMI 返回码 {0}）：{1}" -f $result.ReturnValue, $Exe)
    }

    # 4) 等服务被拉起来后删掉临时脚本
    Start-Sleep -Milliseconds 1200
    try { Remove-Item -LiteralPath $vbs -Force -ErrorAction Stop } catch { }

    return [int]$result.ProcessId
}
