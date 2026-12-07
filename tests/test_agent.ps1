$ErrorActionPreference = "Continue"
function Try-Url {
    param($Name, $Url, $Token)
    try {
        $h = @{}
        if ($Token) { $h["X-Device-Token"] = $Token }
        $r = Invoke-WebRequest -UseBasicParsing -Uri $Url -Headers $h -TimeoutSec 10 -Method GET
        $c = $r.Content
        if ($c.Length -gt 300) { $c = $c.Substring(0, 300) + "...(truncated)" }
        Write-Host "$Name => $($r.StatusCode) $c"
    } catch {
        Write-Host "$Name => ERR $($_.Exception.Message)"
    }
}

Write-Host "=== netstat 8765 ==="
$conn = Get-NetTCPConnection -LocalPort 8765 -ErrorAction SilentlyContinue
if ($conn) { $conn | Select-Object LocalAddress, LocalPort, State, OwningProcess | Format-Table -AutoSize | Out-String | Write-Host }
else { Write-Host "not listening" }

Try-Url "health" "http://127.0.0.1:8765/health" $null
Try-Url "noauth" "http://127.0.0.1:8765/info" $null
Try-Url "info" "http://127.0.0.1:8765/info" "tk_test"
Try-Url "ls" "http://127.0.0.1:8765/ls?path=C:%5CUsers%5CHP" "tk_test"

Write-Host "=== exec ==="
try {
    $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8765/exec" -Method POST -Headers @{ "X-Device-Token" = "tk_test" } -ContentType "application/json" -Body '{"cmd":"hostname"}' -TimeoutSec 15
    Write-Host "exec => $($r.Content)"
} catch { Write-Host "exec => ERR $($_.Exception.Message)" }

Write-Host "=== screenshot ==="
try {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8765/screenshot" -Headers @{ "X-Device-Token" = "tk_test" } -TimeoutSec 25
    $sw.Stop()
    Write-Host "screenshot => len=$($r.Content.Length) ms=$($sw.ElapsedMilliseconds) head=$($r.Content.Substring(0,80))"
} catch { Write-Host "screenshot => ERR $($_.Exception.Message)" }