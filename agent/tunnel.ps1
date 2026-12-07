# operit-pc-bridge / tunnel.ps1
# 把本机的 agent(127.0.0.1:8765) 反向挂到中继服务器上，让 AI 从中继这个固定入口进来。
# 断线自动重连。用法：
#   powershell -ExecutionPolicy Bypass -File tunnel.ps1 -Relay root@1.2.3.4 -Port 9101

param(
    [Parameter(Mandatory = $true)][string]$Relay,
    [int]$Port = 9101,
    [int]$LocalPort = 8765,
    [string]$SshKey = ""
)

# 不指定就用默认 ssh 行为；这里只是顺手挑一把存在的私钥。
if (-not $SshKey) {
    foreach ($n in @("id_ed25519", "id_vps", "id_rsa")) {
        $p = "$env:USERPROFILE\.ssh\$n"
        if (Test-Path $p) { $SshKey = $p; break }
    }
}

# 中继侧需要 GatewayPorts clientspecified 才能只绑回环以外的地址；这里只绑回环，更安全。
$remote = "127.0.0.1:${Port}:127.0.0.1:${LocalPort}"

while ($true) {
    $args = @(
        "-N",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-R", $remote
    )
    if (Test-Path $SshKey) { $args += @("-i", $SshKey) }
    $args += $Relay

    Write-Host "[pcbridge] connecting $Relay  $remote"
    & ssh @args
    Write-Host "[pcbridge] tunnel down, retry in 5s"
    Start-Sleep -Seconds 5
}
