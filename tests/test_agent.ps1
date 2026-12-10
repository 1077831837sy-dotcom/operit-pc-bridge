# tests/test_agent.ps1 —— 本机自测 agent 2.0
# 用法：先起 agent，再 powershell -File tests\test_agent.ps1 [-Token tk_test] [-Port 8765]
param(
    [string]$Token = "tk_test",
    [int]$Port = 8765
)

$ErrorActionPreference = "Continue"
$base = "http://127.0.0.1:$Port"
$failed = 0

function Try-Url {
    param($Name, $Url, $Token, [switch]$ExpectFail)
    try {
        $h = @{}
        if ($Token) { $h["X-Device-Token"] = $Token }
        $r = Invoke-WebRequest -UseBasicParsing -Uri $Url -Headers $h -TimeoutSec 10 -Method GET
        $c = $r.Content
        if ($c.Length -gt 300) { $c = $c.Substring(0, 300) + "...(truncated)" }
        if ($ExpectFail) {
            Write-Host "$Name => UNEXPECTED OK $($r.StatusCode)"
            $script:failed++
        } else {
            Write-Host "$Name => $($r.StatusCode) $c"
        }
        return $r.Content
    } catch {
        if ($ExpectFail) {
            Write-Host "$Name => $($_.Exception.Message) (expected)"
        } else {
            Write-Host "$Name => ERR $($_.Exception.Message)"
            $script:failed++
        }
        return $null
    }
}

Write-Host "=== netstat $Port ==="
$conn = Get-NetTCPConnection -LocalPort $Port -ErrorAction SilentlyContinue
if ($conn) { $conn | Select-Object LocalAddress, LocalPort, State, OwningProcess | Format-Table -AutoSize | Out-String | Write-Host }
else { Write-Host "not listening"; $failed++ }

$h = Try-Url "health" "$base/health" $null
if ($h) {
    $j = $h | ConvertFrom-Json
    if ($j.version) { Write-Host "health.version => $($j.version)" } else { Write-Host "health.version => MISSING"; $failed++ }
    if ($null -ne $j.uptime) { Write-Host "health.uptime => $($j.uptime)" } else { Write-Host "health.uptime => MISSING"; $failed++ }
}

Try-Url "noauth" "$base/info" $null -ExpectFail | Out-Null

$i = Try-Url "info" "$base/info" $Token
if ($i) {
    $j = $i | ConvertFrom-Json
    if ($j.addresses) {
        Write-Host "info.addresses => $(($j.addresses | ForEach-Object { "$($_.ip)($($_.kind))" }) -join ', ')"
    } else {
        Write-Host "info.addresses => MISSING"; $failed++
    }
}

Try-Url "ls" "$base/ls?path=$([uri]::EscapeDataString($env:USERPROFILE))" $Token | Out-Null
Try-Url "ls-get-no-param" "$base/ls" $Token | Out-Null
Try-Url "read-missing" "$base/nope" $Token -ExpectFail | Out-Null

Write-Host "=== exec ==="
try {
    $r = Invoke-WebRequest -UseBasicParsing -Uri "$base/exec" -Method POST -Headers @{ "X-Device-Token" = $Token } -ContentType "application/json" -Body '{"cmd":"hostname"}' -TimeoutSec 15
    Write-Host "exec => $($r.Content)"
} catch { Write-Host "exec => ERR $($_.Exception.Message)"; $failed++ }

Write-Host "=== screenshot ==="
try {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-WebRequest -UseBasicParsing -Uri "$base/screenshot" -Headers @{ "X-Device-Token" = $Token } -TimeoutSec 25
    $sw.Stop()
    Write-Host "screenshot => len=$($r.Content.Length) ms=$($sw.ElapsedMilliseconds) head=$($r.Content.Substring(0,80))"
} catch { Write-Host "screenshot => ERR $($_.Exception.Message)"; $failed++ }

Write-Host "=== failed: $failed ==="
if ($failed -gt 0) { exit 1 }