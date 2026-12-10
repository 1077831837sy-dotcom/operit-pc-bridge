# operit-pc-bridge / agent.ps1
# Windows 原生版 agent，不依赖 Python。PowerShell 5.1 起可用，普通用户权限。
# 只监听回环地址，外部无法直接访问，必须经反向隧道。
# 用 TcpListener 自己解析 HTTP，避开 HttpListener 的 URLACL 与 Host 校验限制。

param(
    [int]$Port = 8765,
    [string]$Token = "",
    [string]$Bind = "127.0.0.1",
    [switch]$NoExec,
    [string]$LogFile = ""
)

# 令牌来源优先级：-Token 参数 > 环境变量 PCBRIDGE_TOKEN > 令牌文件
# 令牌文件默认 %USERPROFILE%\.pcbridge-token，可用环境变量 PCBRIDGE_TOKEN_FILE 覆盖
if ([string]::IsNullOrEmpty($Token)) { $Token = $env:PCBRIDGE_TOKEN }
if ([string]::IsNullOrEmpty($Token)) {
    $tokenFile = $env:PCBRIDGE_TOKEN_FILE
    if ([string]::IsNullOrEmpty($tokenFile)) { $tokenFile = Join-Path $env:USERPROFILE ".pcbridge-token" }
    if (Test-Path $tokenFile) {
        try { $Token = (Get-Content -Path $tokenFile -Raw -ErrorAction Stop).Trim() } catch { }
    }
}

$ErrorActionPreference = "Continue"
if ([string]::IsNullOrEmpty($LogFile)) {
    $LogFile = Join-Path (Join-Path $env:LOCALAPPDATA "pcbridge") "agent.log"
}
$script:LogPath = $null
try {
    $logDir = Split-Path -Parent $LogFile
    if ($logDir -and -not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $script:LogPath = $LogFile
} catch { }
function Write-Log {
    param([string]$Line)
    if (-not $script:LogPath) { return }
    try {
        if ((Test-Path -LiteralPath $script:LogPath) -and ((Get-Item -LiteralPath $script:LogPath).Length -gt 5242880)) {
            Move-Item -LiteralPath $script:LogPath -Destination ($script:LogPath + ".1") -Force
        }
        Add-Content -LiteralPath $script:LogPath -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-ddTHH:mm:ssK"), $Line) -Encoding UTF8
    } catch { }
}
$script:LastCode = 0
$Version = "2.0.0"
$StartTime = Get-Date

function Get-LocalAddresses {
    $out = @()
    try {
        foreach ($a in Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop) {
            $ip = $a.IPAddress
            if ($ip -like "127.*") { continue }
            $kind = "other"
            if ($ip -like "100.*") { $kind = "tailscale" }
            elseif ($ip -like "192.168.*" -or $ip -like "10.*" -or $ip -match '^172\.(1[6-9]|2[0-9]|3[01])\.') { $kind = "lan" }
            $out += @{ ip = $ip; kind = $kind }
        }
    } catch { }
    return @($out | Sort-Object { if ($_.kind -eq "tailscale") { 0 } elseif ($_.kind -eq "lan") { 1 } else { 2 } })
}

function Get-Screenshot {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $b = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size)
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    $b64 = [Convert]::ToBase64String($ms.ToArray())
    $ms.Dispose()
    return $b64
}

function Send-Resp {
    param($Stream, $Text, [int]$Code = 200)
    $payload = [System.Text.Encoding]::UTF8.GetBytes($Text)
    $reason = switch ($Code) { 200 { "OK" } 400 { "Bad Request" } 401 { "Unauthorized" } 403 { "Forbidden" } 404 { "Not Found" } 500 { "Internal Server Error" } default { "OK" } }
    $head = "HTTP/1.1 $Code $reason`r`nContent-Type: application/json; charset=utf-8`r`nContent-Length: $($payload.Length)`r`nConnection: close`r`n`r`n"
    $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
    $Stream.Write($hb, 0, $hb.Length)
    $Stream.Write($payload, 0, $payload.Length)
    $Stream.Flush()
    $script:LastCode = $Code
}

function Json { param($Obj) return ($Obj | ConvertTo-Json -Depth 6 -Compress) }

$listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Parse($Bind), $Port)
try { $listener.Start() } catch {
    Write-Host "FATAL: cannot bind ${Bind}:$Port - $_"
    exit 1
}
Write-Host "pcbridge agent $Version listening on ${Bind}:$Port (exec=$(-not $NoExec))"
Write-Log ("listen {0}:{1} pid={2} exec={3} log={4}" -f $Bind, $Port, $PID, (-not $NoExec), $script:LogPath)

while ($true) {
    $reqStart = Get-Date
    $method = $null
    $target = "-"
    $script:LastCode = 0
    try {
        $client = $listener.AcceptTcpClient()
    } catch {
        # 客户端连上就断（RST）时 Accept 会抛异常，不能让它把整个服务带走
        Write-Log ("accept error: {0}" -f $_.Exception.Message)
        Start-Sleep -Milliseconds 100
        continue
    }
    try {
        $stream = $client.GetStream()
        $stream.ReadTimeout = 15000
    } catch { try { $client.Close() } catch {}; continue }
    try {
        $ms = New-Object System.IO.MemoryStream
        $buf = New-Object byte[] 8192
        $headerEnd = -1
        while ($true) {
            $n = $stream.Read($buf, 0, $buf.Length)
            if ($n -le 0) { break }
            $ms.Write($buf, 0, $n)
            $arr = $ms.ToArray()
            for ($i = 0; $i -le $arr.Length - 4; $i++) {
                if ($arr[$i] -eq 13 -and $arr[$i + 1] -eq 10 -and $arr[$i + 2] -eq 13 -and $arr[$i + 3] -eq 10) { $headerEnd = $i; break }
            }
            if ($headerEnd -ge 0) { break }
            if ($arr.Length -gt 65536) { break }
        }
        if ($headerEnd -lt 0) { $client.Close(); continue }

        $all = $ms.ToArray()
        $headText = [System.Text.Encoding]::UTF8.GetString($all, 0, $headerEnd)
        $lines = $headText -split "`r`n"
        $parts = $lines[0] -split " "
        $method = $parts[0]
        $target = $parts[1]

        $contentLength = 0
        foreach ($l in $lines[1..($lines.Length - 1)]) {
            if ($l -match '^(?i)Content-Length:\s*(\d+)') { $contentLength = [int]$Matches[1] }
        }

        $bodyStart = $headerEnd + 4
        while (($all.Length - $bodyStart) -lt $contentLength) {
            $n = $stream.Read($buf, 0, $buf.Length)
            if ($n -le 0) { break }
            $ms.Write($buf, 0, $n)
            $all = $ms.ToArray()
        }
        $bodyText = ""
        if ($contentLength -gt 0 -and $all.Length -gt $bodyStart) {
            $take = [Math]::Min($contentLength, $all.Length - $bodyStart)
            $bodyText = [System.Text.Encoding]::UTF8.GetString($all, $bodyStart, $take)
        }
        $ms.Dispose()

        $qIdx = $target.IndexOf("?")
        if ($qIdx -ge 0) { $path = $target.Substring(0, $qIdx); $query = $target.Substring($qIdx + 1) } else { $path = $target; $query = "" }
        $headers = @{}
        foreach ($l in $lines[1..($lines.Length - 1)]) {
            $c = $l.IndexOf(":")
            if ($c -gt 0) { $headers[$l.Substring(0, $c).Trim().ToLower()] = $l.Substring($c + 1).Trim() }
        }

        $body = $null
        if (-not [string]::IsNullOrWhiteSpace($bodyText)) {
            try { $body = $bodyText | ConvertFrom-Json } catch { $body = $null }
        }

        if ($path -eq "/health") {
            Send-Resp $stream (Json @{ ok = $true; agent = "pcbridge-ps"; version = $Version; exec = (-not $NoExec); uptime = [int]((Get-Date) - $StartTime).TotalSeconds })
            $client.Close(); continue
        }
        if (-not [string]::IsNullOrEmpty($Token) -and $headers["x-device-token"] -ne $Token) {
            Send-Resp $stream (Json @{ error = "unauthorized" }) 401
            $client.Close(); continue
        }

        switch ($path) {
            "/info" {
                Send-Resp $stream (Json @{
                    hostname = $env:COMPUTERNAME
                    system   = "Windows"
                    release  = [System.Environment]::OSVersion.VersionString
                    machine  = $env:PROCESSOR_ARCHITECTURE
                    user     = $env:USERNAME
                    cwd       = (Get-Location).Path
                    pid       = $PID
                    version   = $Version
                    addresses = (Get-LocalAddresses)
                })
            }
            "/screenshot" {
                try { Send-Resp $stream (Json @{ image = (Get-Screenshot); format = "png" }) }
                catch { Send-Resp $stream (Json @{ error = "screenshot failed: $($_.Exception.Message)" }) 500 }
            }
            "/exec" {
                if ($NoExec) { Send-Resp $stream (Json @{ error = "exec disabled" }) 403 }
                elseif (-not $body -or -not $body.cmd) { Send-Resp $stream (Json @{ error = "missing cmd" }) 400 }
                else {
                    $sw = [System.Diagnostics.Stopwatch]::StartNew()
                    $out = & powershell -NoProfile -NonInteractive -Command $body.cmd 2>&1 | Out-String
                    $code = $LASTEXITCODE; if ($null -eq $code) { $code = 0 }
                    $sw.Stop()
                    if ($out.Length -gt 1048576) { $out = $out.Substring(0, 1048576) }
                    Send-Resp $stream (Json @{ exit = $code; stdout = $out; ms = [int]$sw.ElapsedMilliseconds })
                }
            }
            "/ls" {
                $p = "."
                if ($query -match '(?i)(?:^|&)path=([^&]*)') { $p = [System.Uri]::UnescapeDataString($Matches[1]) }
                try {
                    $items = @(Get-ChildItem -LiteralPath $p -ErrorAction Stop | Select-Object -First 500 | ForEach-Object {
                        @{ name = $_.Name; dir = $_.PSIsContainer; size = $(if ($_.PSIsContainer) { 0 } else { $_.Length }); mtime = $_.LastWriteTimeUtc.ToString("o") }
                    })
                    Send-Resp $stream (Json @{ path = $p; items = $items })
                } catch { Send-Resp $stream (Json @{ error = $_.Exception.Message }) 500 }
            }
            "/read" {
                if (-not $body -or -not $body.path) { Send-Resp $stream (Json @{ error = "missing path" }) 400 }
                else {
                    try {
                        $c = Get-Content -LiteralPath $body.path -Raw -Encoding UTF8 -ErrorAction Stop
                        if ($c.Length -gt 1048576) { $c = $c.Substring(0, 1048576) }
                        Send-Resp $stream (Json @{ path = $body.path; content = $c })
                    } catch { Send-Resp $stream (Json @{ error = $_.Exception.Message }) 500 }
                }
            }
            "/write" {
                if (-not $body -or -not $body.path) { Send-Resp $stream (Json @{ error = "missing path" }) 400 }
                else {
                    try {
                        $dir = Split-Path -Parent $body.path
                        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
                        [System.IO.File]::WriteAllText($body.path, [string]$body.content, (New-Object System.Text.UTF8Encoding($false)))
                        Send-Resp $stream (Json @{ ok = $true; path = $body.path })
                    } catch { Send-Resp $stream (Json @{ error = $_.Exception.Message }) 500 }
                }
            }
            default { Send-Resp $stream (Json @{ error = "not found" }) 404 }
        }
    } catch {
        try { Send-Resp $stream (Json @{ error = "$($_.Exception.Message)" }) 500 } catch {}
    } finally {
        if ($null -ne $method) {
            $ms = [int]((Get-Date) - $reqStart).TotalMilliseconds
            Write-Log ("{0} {1} -> {2} {3}ms" -f $method, $target, $script:LastCode, $ms)
        }
        try { $client.Close() } catch {}
    }
}