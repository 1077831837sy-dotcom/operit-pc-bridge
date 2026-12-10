# operit-pc-bridge / install-autostart.ps1
# 把 agent（可选 tunnel）装成开机自启。默认放「启动」文件夹，不需要管理员权限。
#
# 装：
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Relay "root@1.2.3.4"
# 卸：
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Uninstall
#
# 可选：
#   -AgentPort 8765        agent 监听端口
#   -RelayPort 9101        中继侧端口
#   -Device home-pc        设备 ID，默认主机名
#   -RegistryUrl http://127.0.0.1:8770
#   -NoExec                不注册 agent 的命令执行能力
#   -UseTask               注册成计划任务（自动重启，需管理员）
#   -Start                 装完立即启动
param(
    [string]$Relay = "",
    [int]$AgentPort = 8765,
    [int]$RelayPort = 9101,
    [string]$Device = "",
    [string]$RegistryUrl = "http://127.0.0.1:8770",
    [switch]$NoExec,
    [switch]$UseTask,
    [switch]$Start,
    [switch]$Uninstall
)

$ErrorActionPreference = "Continue"
$TaskAgent = "pcbridge-agent"
$TaskTunnel = "pcbridge-tunnel"
$Root = if ((Split-Path -Leaf $PSScriptRoot) -eq "scripts") { Split-Path -Parent $PSScriptRoot } else { $PSScriptRoot }
$AgentPs1 = Join-Path $Root "agent\agent.ps1"
$TunnelPs1 = Join-Path $Root "agent\tunnel.ps1"
# 兼容脚本平铺在同一目录的部署方式
if (-not (Test-Path $AgentPs1)) { $AgentPs1 = Join-Path $Root "agent.ps1" }
if (-not (Test-Path $TunnelPs1)) { $TunnelPs1 = Join-Path $Root "tunnel.ps1" }

function Remove-All {
    foreach ($t in @($TaskAgent, $TaskTunnel)) {
        cmd /c "schtasks /end /tn $t >nul 2>nul"
        cmd /c "schtasks /delete /tn $t /f >nul 2>nul"
    }
    $startup = [Environment]::GetFolderPath("Startup")
    foreach ($n in @("pcbridge-agent.lnk", "pcbridge-tunnel.lnk")) {
        $p = Join-Path $startup $n
        if (Test-Path $p) { Remove-Item $p -Force }
    }
    Write-Host "已卸载自启项。"
}

if ($Uninstall) {
    Remove-All
    return
}

if (-not (Test-Path $AgentPs1)) { throw "找不到 $AgentPs1，请在仓库目录里运行本脚本。" }

# ---- 令牌文件 ----
$tokenFile = Join-Path $env:USERPROFILE ".pcbridge-token"
if (-not (Test-Path $tokenFile)) {
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
    [IO.File]::WriteAllText($tokenFile, $token, (New-Object Text.UTF8Encoding($false)))
    Write-Host "已生成设备令牌：$tokenFile"
} else {
    Write-Host "设备令牌已存在：$tokenFile"
}

if (-not $Device) { $Device = $env:COMPUTERNAME }
if ($Relay) {
    $regTokenFile = Join-Path $env:USERPROFILE ".pcbridge-registry-token"
    if (-not (Test-Path $regTokenFile)) {
        Write-Host "提醒：$regTokenFile 不存在，tunnel 起不来会跳过登记（直连仍可用）。"
    }
}

$psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$agentArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$AgentPs1`" -Port $AgentPort"
if ($NoExec) { $agentArgs += " -NoExec" }

$tunnelArgs = ""
if ($Relay) {
    $tunnelArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$TunnelPs1`" " +
        "-Relay `"$Relay`" -Port $RelayPort -LocalPort $AgentPort -Device `"$Device`" -RegistryUrl `"$RegistryUrl`""
}

Remove-All

if ($UseTask) {
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

    Register-ScheduledTask -TaskName $TaskAgent -Action (New-ScheduledTaskAction -Execute $psExe -Argument $agentArgs) `
        -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    Write-Host "已注册计划任务：$TaskAgent"

    if ($tunnelArgs) {
        Register-ScheduledTask -TaskName $TaskTunnel -Action (New-ScheduledTaskAction -Execute $psExe -Argument $tunnelArgs) `
            -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
        Write-Host "已注册计划任务：$TaskTunnel"
    }
    if ($Start) {
        Start-ScheduledTask -TaskName $TaskAgent
        if ($tunnelArgs) { Start-ScheduledTask -TaskName $TaskTunnel }
    }
} else {
    $startup = [Environment]::GetFolderPath("Startup")
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut((Join-Path $startup "pcbridge-agent.lnk"))
    $lnk.TargetPath = $psExe
    $lnk.Arguments = $agentArgs
    $lnk.WorkingDirectory = $Root
    $lnk.WindowStyle = 7
    $lnk.Save()
    Write-Host "已创建启动项：pcbridge-agent.lnk"

    if ($tunnelArgs) {
        $lnk2 = $shell.CreateShortcut((Join-Path $startup "pcbridge-tunnel.lnk"))
        $lnk2.TargetPath = $psExe
        $lnk2.Arguments = $tunnelArgs
        $lnk2.WorkingDirectory = $Root
        $lnk2.WindowStyle = 7
        $lnk2.Save()
        Write-Host "已创建启动项：pcbridge-tunnel.lnk"
    }

    if ($Start) {
        Start-Process -FilePath $psExe -ArgumentList $agentArgs -WindowStyle Hidden
        if ($tunnelArgs) { Start-Process -FilePath $psExe -ArgumentList $tunnelArgs -WindowStyle Hidden }
        Write-Host "已启动。"
    }
}

Write-Host "完成。agent 端口 $AgentPort，设备 ID $Device。"
