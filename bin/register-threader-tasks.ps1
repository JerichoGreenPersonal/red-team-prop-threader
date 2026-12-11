<#
.SYNOPSIS
    Register the Threader logon task and the watchdog task on this machine.

.DESCRIPTION
    \PropThreader\Ensure runs bin\ensure-threader.ps1 at logon, 30 seconds after the session starts.
    \PropThreader\Watchdog runs bin\watchdog.ps1 every 5 minutes whether or not anyone is logged in,
    so a Slack alert can fire after a reboot with nobody signed in. That task needs the account password.

.PARAMETER WatchdogCredential
    The account that runs the watchdog. Use (Get-Credential).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [pscredential]$WatchdogCredential,
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
$user = "$env:USERDOMAIN\$env:USERNAME"
$ensureScript = Join-Path $RepoRoot "bin\ensure-threader.ps1"
$watchdogScript = Join-Path $RepoRoot "bin\watchdog.ps1"

$ensureAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$ensureScript`"" -WorkingDirectory $RepoRoot
$ensureTrigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$ensureTrigger.Delay = "PT30S"
$ensureSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$ensurePrincipal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskPath "\PropThreader\" -TaskName "Ensure" -Action $ensureAction -Trigger $ensureTrigger -Settings $ensureSettings -Principal $ensurePrincipal -Force | Out-Null

$watchdogAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$watchdogScript`"" -WorkingDirectory $RepoRoot
$watchdogTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$watchdogSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
Register-ScheduledTask -TaskPath "\PropThreader\" -TaskName "Watchdog" -Action $watchdogAction -Trigger $watchdogTrigger -Settings $watchdogSettings -User $WatchdogCredential.UserName -Password $WatchdogCredential.GetNetworkCredential().Password -RunLevel Limited -Force | Out-Null

Write-Output "Registered \PropThreader\Ensure (at logon) and \PropThreader\Watchdog (every 5 minutes) for $RepoRoot."