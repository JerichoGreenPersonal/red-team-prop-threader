<#
.SYNOPSIS
    Start the Threader web and worker when either is down. Meant to run at logon on EAV.

.PARAMETER HealthUrl
    Overrides the /healthz URL. Defaults come from the environment, then localhost:3000.

.PARAMETER WorkerPattern
    Overrides the worker process match text.

.PARAMETER CheckOnly
    Report what would happen and exit without starting anything.
#>
[CmdletBinding()]
param(
    [string]$HealthUrl = "",
    [string]$WorkerPattern = "",
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

. (Join-Path $PSScriptRoot "load-env.ps1")
. (Join-Path $PSScriptRoot "threader-health.ps1")

$targets = Get-ThreaderTargets
if (-not $HealthUrl) { $HealthUrl = $targets.HealthUrl }
if (-not $WorkerPattern) { $WorkerPattern = $targets.WorkerPattern }

$web = Test-HealthzUrl $HealthUrl
$worker = Test-WorkerProcess $WorkerPattern

if ($web -and $worker) {
    Write-Output "threader up; nothing to do"
    exit 0
}

$verb = if ($CheckOnly) { "would start" } else { "starting" }
Write-Output "threader down (web=$web worker=$worker); $verb"
if ($CheckOnly) { exit 0 }

& (Join-Path $PSScriptRoot "run-local.ps1")
