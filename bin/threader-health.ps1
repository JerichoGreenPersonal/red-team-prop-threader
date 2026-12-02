<#
.SYNOPSIS
    Shared Threader health checks. Dot-source this file; it defines functions only.
#>

function Test-HealthzUrl([string]$Url) {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5
        return ($response.StatusCode -ge 200 -and $response.StatusCode -lt 300)
    }
    catch {
        return $false
    }
}

function Test-WorkerProcess([string]$Pattern) {
    # skip this shell: its own command line can contain the pattern
    $self = $PID
    $found = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ProcessId -ne $self -and ([string]$_.Name -like "*$Pattern*" -or [string]$_.CommandLine -like "*$Pattern*")
    }
    return (@($found).Count -gt 0)
}

function Get-ThreaderTargets {
    $webHost = if ($env:WEB_HOST) { $env:WEB_HOST.Trim() } else { "127.0.0.1" }
    $webPort = if ($env:WEB_PORT) { $env:WEB_PORT.Trim() } else { "3000" }
    return [pscustomobject]@{
        HealthUrl     = if ($env:WATCHDOG_HEALTH_URL) { $env:WATCHDOG_HEALTH_URL.Trim() } else { "http://${webHost}:${webPort}/healthz" }
        WorkerPattern = if ($env:WATCHDOG_WORKER_PATTERN) { $env:WATCHDOG_WORKER_PATTERN.Trim() } else { "prop-threader-worker" }
    }
}
