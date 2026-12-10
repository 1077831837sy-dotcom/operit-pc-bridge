# operit-pc-bridge / tunnel.ps1 2.0
# 把本机 agent 反向挂到中继，连上后自动登记心跳；多个中继地址依次回退。
#
#   powershell -ExecutionPolicy Bypass -File tunnel.ps1 -Relay "root@1.2.3.4,root@5.6.7.8" -Port 9101
#
# 可选：
#   -Device home-pc          设备 ID，默认取主机名
#   -LocalPort 8765         本机 agent 端口
#   -RegistryUrl http://127.0.0.1:8770
#   -RegistryToken xxx
#   -AgentToken xxx         用来向本机 agent 查地址
#   -Heartbeat 30           心跳秒数
param(
    [Parameter(Mandatory = $true)][string]$Relay,
    [int]$Port = 9101,
    [int]$LocalPort = 8765,
    [string]$SshKey = "",
    [string]$Device = "",
    [string]$RegistryUrl = "http://127.0.0.1:8770",
    [string]$RegistryToken = "",
    [string]$AgentToken = "",
    [int]$Heartbeat = 30
)

if (-not $SshKey) {
    foreach ($n in @("id_ed25519", "id_vps", "id_rsa")) {
        $p = "$env:USERPROFILE\.ssh\$n"
        if (Test-Path $p) { $SshKey = $p; break }
    }
}
if (-not $Device) { $Device = $env:COMPUTERNAME }

# 令牌来源：参数 > 环境变量 > 令牌文件（默认 %USERPROFILE%\.pcbridge-token）
function Resolve-Token([string]$value, [string]$envName, [string]$fileName) {
    if (-not [string]::IsNullOrEmpty($value)) { return $value }
    $fromEnv = [Environment]::GetEnvironmentVariable($envName)
    if (-not [string]::IsNullOrEmpty($fromEnv)) { return $fromEnv }
    $file = $env:PCBRIDGE_TOKEN_FILE
    if ([string]::IsNullOrEmpty($file)) { $file = Join-Path $env:USERPROFILE $fileName }
    if (Test-Path $file) {
        try { return (Get-Content -Path $file -Raw -ErrorAction Stop).Trim() } catch { }
    }
    return ""
}
$AgentToken = Resolve-Token $AgentToken "PCBRIDGE_TOKEN" ".pcbridge-token"
$RegistryToken = Resolve-Token $RegistryToken "PCBRIDGE_REGISTRY_TOKEN" ".pcbridge-registry-token"

$targets = $Relay -split ','

function Get-Addresses {
    if (-not $AgentToken) { return @() }
    try {
        $r = Invoke-RestMethod -Uri "http://127.0.0.1:$LocalPort/info" -TimeoutSec 4 `
            -Headers @{ "X-Device-Token" = $AgentToken }
        if ($r.addresses) { return $r.addresses }
    } catch { }
    return @()
}

function Register-Device([string]$target, $addresses) {
    $payload = @{
        device     = $Device
        port       = $Port
        agent_port = $LocalPort
        addresses  = $addresses
        version    = "2.0.0"
        note       = "tunnel.ps1"
    } | ConvertTo-Json -Compress -Depth 5
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($payload))
    $remote = "echo $b64 | base64 -d | curl -s -m 8 -X POST '$RegistryUrl/register' " +
              "-H 'Content-Type: application/json' -H 'X-Registry-Token: $RegistryToken' --data-binary @-"
    & ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new `
        -i $SshKey $target $remote 2>$null
}

$remoteForward = "127.0.0.1:${Port}:127.0.0.1:${LocalPort}"

while ($true) {
    foreach ($target in $targets) {
        $t = $target.Trim()
        if (-not $t) { continue }
        Write-Host "[pcbridge] connecting $t  $remoteForward  device=$Device"
        $sshArgs = @(
            "-N",
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-R", $remoteForward
        )
        if (Test-Path $SshKey) { $sshArgs += @("-i", $SshKey) }
        $sshArgs += $t
        $proc = Start-Process -FilePath "ssh" -ArgumentList $sshArgs -NoNewWindow -PassThru
        Start-Sleep -Seconds 3
        if ($proc.HasExited) {
            Write-Host "[pcbridge] $t failed, next"
            continue
        }
        Write-Host "[pcbridge] up via $t, registering"
        Register-Device $t (Get-Addresses)
        while (-not $proc.HasExited) {
            Start-Sleep -Seconds $Heartbeat
            if ($proc.HasExited) { break }
            Register-Device $t (Get-Addresses) | Out-Null
        }
        Write-Host "[pcbridge] tunnel down, retry in 5s"
        Start-Sleep -Seconds 5
    }
}