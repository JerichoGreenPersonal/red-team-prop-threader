<#
.SYNOPSIS
    Shared Threader health checks. Dot-source this file; it defines functions only.
#>

# Limits for status files written before the writer stated its own (Threader 1.3.x).
$script:DefaultStaleSeconds = 90
$script:DefaultStallSeconds = 600
$script:DefaultLinksRoot = "R:\Departments\Artists\R5_RED\RED_Team_ReviewPrep\SyncedData\SG_Card_Links"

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
    $linksRoot = if ($env:REVIEWPREP_EXTERNAL_LINKS_ROOT -and $env:REVIEWPREP_EXTERNAL_LINKS_ROOT.Trim()) { $env:REVIEWPREP_EXTERNAL_LINKS_ROOT.Trim() } else { $script:DefaultLinksRoot }
    return [pscustomobject]@{
        HealthUrl        = if ($env:WATCHDOG_HEALTH_URL) { $env:WATCHDOG_HEALTH_URL.Trim() } else { "http://${webHost}:${webPort}/healthz" }
        WorkerPattern    = if ($env:WATCHDOG_WORKER_PATTERN) { $env:WATCHDOG_WORKER_PATTERN.Trim() } else { "prop-threader-worker" }
        WorkerStatusPath = Join-Path $linksRoot "threader-worker-status.json"
    }
}

function Format-HealthAge([double]$Seconds) {
    if ($Seconds -lt 60) { return ("{0}s" -f [int]$Seconds) }
    if ($Seconds -lt 3600) { return ("{0}m" -f [int][math]::Floor($Seconds / 60)) }
    return ("{0}h" -f [int][math]::Floor($Seconds / 3600))
}

function Get-LimitOrDefault($Json, [string]$Name, [int]$Default) {
    $value = $Json.$Name
    if ($null -ne $value -and [string]$value -match '^\d+$' -and [int]$value -gt 0) { return [int]$value }
    return $Default
}

function ConvertTo-UtcOrNull($Value) {
    if ($null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return $Value.ToUniversalTime() }
    try { return [datetimeoffset]::Parse([string]$Value, [Globalization.CultureInfo]::InvariantCulture).UtcDateTime }
    catch { return $null }
}

function Get-WorkerStatusVerdict([string]$Path) {
    # File age uses the share's clock (modified time); the stuck gap uses the worker's own clock.
    $result = { param($Ok, $Stuck, $Reason) [pscustomobject]@{ Ok = $Ok; Stuck = $Stuck; Reason = $Reason } }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return (& $result $false $false "worker status file missing") }
    try {
        $item = Get-Item -LiteralPath $Path
        $json = [System.IO.File]::ReadAllText($Path) | ConvertFrom-Json
        if ($null -eq $json) { throw "empty status file" }
    }
    catch {
        return (& $result $false $false "worker status file unreadable")
    }
    $age = [math]::Max(0, ((Get-Date) - $item.LastWriteTime).TotalSeconds)
    if ($age -gt (Get-LimitOrDefault $json "stale_after_seconds" $script:DefaultStaleSeconds)) {
        return (& $result $false $false ("worker status file stale ({0})" -f (Format-HealthAge $age)))
    }
    $checked = ConvertTo-UtcOrNull $json.checked_at
    $polled = ConvertTo-UtcOrNull $json.last_poll_at
    if ($null -ne $checked -and $null -ne $polled) {
        $gap = ($checked - $polled).TotalSeconds
        if ($gap -gt (Get-LimitOrDefault $json "stall_after_seconds" $script:DefaultStallSeconds)) {
            return (& $result $false $true ("worker stuck: no finished cycle for {0}" -f (Format-HealthAge $gap)))
        }
    }
    return (& $result $true $false "")
}

function Get-AlertText([string]$HostName, [string[]]$Reasons, [bool]$Stuck) {
    $word = if ($Stuck -and @($Reasons).Count -eq 1) { "STUCK" } else { "DOWN" }
    return ("RED Team Prop Threader {0} on {1} - {2}" -f $word, $HostName, ($Reasons -join " and "))
}
