<#
.SYNOPSIS
    Poll localhost /healthz, the worker process, and the worker status file; post Slack down/stuck/recovery/daily heartbeat messages.

.DESCRIPTION
    Intended to run every 5 minutes via Task Scheduler on the always-on host.
    Uses SLACK_BOT_TOKEN from .env and posts to WATCHDOG_CHANNEL_ID (default C0B4GJSA1G8).
    State is stored in local/watchdog-state.json so alerts are not spammed.

    The state also records when the web app and the worker were first seen
    missing. Those times show up in the log and in the Slack messages, so an
    outage has a start time even when the process exited before the watchdog
    ran. "First seen" is the first watchdog check that failed, not the exact
    moment the process exited.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

. (Join-Path $PSScriptRoot "load-env.ps1")
. (Join-Path $PSScriptRoot "threader-health.ps1")

$localDir = Join-Path $repoRoot "local"
$logDir = Join-Path $localDir "logs"
$statePath = Join-Path $localDir "watchdog-state.json"
New-Item -ItemType Directory -Force -Path $localDir, $logDir | Out-Null
$logPath = Join-Path $logDir "watchdog.log"

function Write-WatchdogLog([string]$Message) {
    $line = "{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $Message
    Add-Content -Path $logPath -Value $line -Encoding utf8
}

function Get-WatchdogConfig {
    $targets = Get-ThreaderTargets
    $failThreshold = 2
    if ($env:WATCHDOG_FAIL_THRESHOLD -match '^\d+$') {
        $failThreshold = [int]$env:WATCHDOG_FAIL_THRESHOLD
    }
    $heartbeatHour = 9
    if ($env:WATCHDOG_HEARTBEAT_HOUR -match '^\d+$') {
        $heartbeatHour = [int]$env:WATCHDOG_HEARTBEAT_HOUR
    }
    return [pscustomobject]@{
        BotToken       = if ($env:SLACK_BOT_TOKEN) { $env:SLACK_BOT_TOKEN.Trim() } else { "" }
        ChannelId      = if ($env:WATCHDOG_CHANNEL_ID) { $env:WATCHDOG_CHANNEL_ID.Trim() } else { "C0B4GJSA1G8" }
        HealthUrl      = $targets.HealthUrl
        WorkerPattern  = $targets.WorkerPattern
        WorkerStatus   = $targets.WorkerStatusPath
        FailThreshold  = $failThreshold
        HeartbeatHour  = $heartbeatHour
        Hostname       = $env:COMPUTERNAME
    }
}

function New-WatchdogState {
    return [pscustomobject]@{
        status             = "unknown"
        failCount          = 0
        lastHeartbeatDate  = ""
        alertedDown        = $false
        downSince          = ""
        webMissingSince    = ""
        workerMissingSince = ""
    }
}

function Read-WatchdogState {
    if (-not (Test-Path $statePath)) {
        return New-WatchdogState
    }
    try {
        $raw = Get-Content -Path $statePath -Raw -Encoding utf8
        $obj = $raw | ConvertFrom-Json
        return [pscustomobject]@{
            status             = if ($obj.status) { [string]$obj.status } else { "unknown" }
            failCount          = if ($null -ne $obj.failCount) { [int]$obj.failCount } else { 0 }
            lastHeartbeatDate  = if ($obj.lastHeartbeatDate) { [string]$obj.lastHeartbeatDate } else { "" }
            alertedDown        = [bool]$obj.alertedDown
            downSince          = if ($obj.downSince) { [string]$obj.downSince } else { "" }
            webMissingSince    = if ($obj.webMissingSince) { [string]$obj.webMissingSince } else { "" }
            workerMissingSince = if ($obj.workerMissingSince) { [string]$obj.workerMissingSince } else { "" }
        }
    }
    catch {
        Write-WatchdogLog "failed to read state file: $($_.Exception.Message)"
        return New-WatchdogState
    }
}

function Write-WatchdogState($State) {
    $json = (@{
            status             = $State.status
            failCount          = $State.failCount
            lastHeartbeatDate  = $State.lastHeartbeatDate
            alertedDown        = $State.alertedDown
            downSince          = $State.downSince
            webMissingSince    = $State.webMissingSince
            workerMissingSince = $State.workerMissingSince
        } | ConvertTo-Json -Compress)
    Set-Content -Path $statePath -Value $json -Encoding utf8
}

function Send-SlackMessage([string]$Token, [string]$ChannelId, [string]$Text) {
    $body = @{
        channel = $ChannelId
        text    = $Text
    } | ConvertTo-Json -Compress
    $headers = @{
        Authorization  = "Bearer $Token"
        "Content-Type" = "application/json; charset=utf-8"
    }
    try {
        $response = Invoke-RestMethod -Method Post -Uri "https://slack.com/api/chat.postMessage" -Headers $headers -Body $body
        if (-not $response.ok) {
            $err = if ($response.error) { $response.error } else { "unknown_error" }
            Write-WatchdogLog "chat.postMessage failed: $err"
            return $false
        }
        return $true
    }
    catch {
        Write-WatchdogLog "chat.postMessage request failed: $($_.Exception.Message)"
        return $false
    }
}

$config = Get-WatchdogConfig
if (-not $config.BotToken) {
    Write-WatchdogLog "SLACK_BOT_TOKEN missing; aborting"
    throw "SLACK_BOT_TOKEN must be set in .env"
}

$state = Read-WatchdogState
$web = Test-HealthzUrl $config.HealthUrl
$worker = Test-WorkerProcess $config.WorkerPattern
$workerFile = Get-WorkerStatusVerdict $config.WorkerStatus
$healthy = ($web -and $worker -and $workerFile.Ok)
$now = Get-Date
$today = $now.ToString("yyyy-MM-dd")
$stamp = $now.ToString("yyyy-MM-dd HH:mm:ss")

# Record when each component was first seen missing; clear it once it is back.
if ($web) {
    if ($state.webMissingSince) { Write-WatchdogLog "web /healthz back (first seen missing at $($state.webMissingSince))" }
    $state.webMissingSince = ""
}
elseif (-not $state.webMissingSince) {
    $state.webMissingSince = $stamp
}
if ($worker) {
    if ($state.workerMissingSince) { Write-WatchdogLog "worker process back (first seen missing at $($state.workerMissingSince))" }
    $state.workerMissingSince = ""
}
elseif (-not $state.workerMissingSince) {
    $state.workerMissingSince = $stamp
}

$reasons = @()
if (-not $web) { $reasons += "/healthz failed (first seen at $($state.webMissingSince))" }
if (-not $worker) { $reasons += "worker process missing (first seen at $($state.workerMissingSince))" }
if (-not $workerFile.Ok) { $reasons += $workerFile.Reason }
$reason = $reasons -join " and "

if ($healthy) {
    $state.failCount = 0
    $state.status = "up"

    if ($state.alertedDown) {
        $since = if ($state.downSince) { " (down since $($state.downSince))" } else { "" }
        $msg = "RED Team Prop Threader UP on $($config.Hostname) - web and worker are running again$since"
        if (Send-SlackMessage -Token $config.BotToken -ChannelId $config.ChannelId -Text $msg) {
            Write-WatchdogLog "posted recovery alert"
            $state.alertedDown = $false
        }
    }
    # The outage is over once the recovery alert is out (or never needed one).
    if (-not $state.alertedDown) { $state.downSince = "" }

    if ($now.Hour -ge $config.HeartbeatHour -and $state.lastHeartbeatDate -ne $today) {
        $msg = "RED Team Prop Threader heartbeat OK on $($config.Hostname) (web and worker up)"
        if (Send-SlackMessage -Token $config.BotToken -ChannelId $config.ChannelId -Text $msg) {
            Write-WatchdogLog "posted daily heartbeat"
            $state.lastHeartbeatDate = $today
        }
    }
}
else {
    $state.failCount = [int]$state.failCount + 1
    $state.status = "down"
    if (-not $state.downSince) { $state.downSince = $stamp }
    Write-WatchdogLog "health check failed (failCount=$($state.failCount)) $reason url=$($config.HealthUrl)"

    if (-not $state.alertedDown -and $state.failCount -ge $config.FailThreshold) {
        $msg = Get-AlertText -HostName $config.Hostname -Reasons $reasons -Stuck $workerFile.Stuck
        if (Send-SlackMessage -Token $config.BotToken -ChannelId $config.ChannelId -Text $msg) {
            Write-WatchdogLog "posted down alert"
            $state.alertedDown = $true
        }
    }
}

Write-WatchdogState $state
Write-WatchdogLog "done status=$($state.status) failCount=$($state.failCount) alertedDown=$($state.alertedDown) downSince=$($state.downSince)"
