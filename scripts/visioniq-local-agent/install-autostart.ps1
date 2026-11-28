<#
.SYNOPSIS
  Starts the VisionIQ local agent at Windows sign-in (S5), or removes that again.

.DESCRIPTION
  Registers a scheduled task for the current Windows user that runs start-agent.ps1 at sign-in.
  start-agent.ps1 keeps the agent running and starts it again when it stops; the task itself is
  restarted every minute if it fails. It runs while the user is signed in, as the user, so it uses
  the user's own Claude Code and gcloud sign-ins (see README.md, one-time setup). No administrator
  rights are needed.

  -Uninstall removes the task and stops every VisionIQ agent running on this machine for this
  user, including one started by hand.

  Environment variables the agent needs (OTEL_RESOURCE_ATTRIBUTES, ADO_READ_PAT, ...) must be set
  as user environment variables (System Properties, or setx), not only in a terminal: the task does
  not see a terminal's session variables.

.EXAMPLE
  .\install-autostart.ps1 -Bucket <fix-task bucket> -RepoPath C:\KIOSK_REPO\KIOSK_TVM -RepositoryId KIOSK_TVM -StartNow

.EXAMPLE
  .\install-autostart.ps1 -Uninstall
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Bucket,
    [string]$RepoPath,
    [string]$RepositoryId,
    [string]$TaskName = 'VisionIQ local agent',
    [string]$LogDir = (Join-Path $env:SystemDrive 'viq\logs'),
    [switch]$StartNow,
    [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'visioniq-local-agent.functions.ps1')

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        if ($PSCmdlet.ShouldProcess($TaskName, 'Stop and remove the scheduled task')) {
            Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Host "Removed the scheduled task '$TaskName'."
        }
    } else {
        Write-Host "No scheduled task '$TaskName'."
    }
    # Stopping the task does not stop the agent process it started.
    $running = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object { $_.CommandLine -match 'start-agent\.ps1|visioniq-local-agent\.ps1' -and $_.ProcessId -ne $PID })
    foreach ($process in $running) {
        if ($PSCmdlet.ShouldProcess("process $($process.ProcessId)", 'Stop the running agent')) {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    if ($running.Count) { Write-Host "Stopped $($running.Count) agent process(es)." }
    return
}

if (-not ($Bucket -and $RepoPath -and $RepositoryId)) {
    throw 'Give -Bucket, -RepoPath and -RepositoryId (as for visioniq-local-agent.ps1), or -Uninstall.'
}
if (-not (Test-Path (Join-Path $RepoPath '.git'))) { throw "Not a git checkout: $RepoPath" }
$RepoPath = (Resolve-Path $RepoPath).Path
# The task starts in the scripts folder; a relative log folder would land there.
$LogDir = [IO.Path]::GetFullPath($LogDir)
if ($PSScriptRoot -match '\s') { throw "Move the scripts to a path without spaces: $PSScriptRoot" }
foreach ($tool in 'git', 'gcloud', 'claude') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        Write-Warning "$tool is not on PATH for this user; the agent needs it (README.md, one-time setup)."
    }
}

if (-not [Environment]::GetEnvironmentVariable('ADO_READ_PAT', 'User')) {
    Write-Host 'Note: ADO_READ_PAT is not set as a user environment variable, so Claude Code will fix from the ticket text only (README.md, "Reading the whole ticket").'
}
$user = "$env:USERDOMAIN\$env:USERNAME"
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$arguments = ConvertTo-TaskArguments (Join-Path $PSScriptRoot 'start-agent.ps1') ([ordered]@{
        Bucket = $Bucket; RepoPath = $RepoPath; RepositoryId = $RepositoryId; LogDir = $LogDir })
$action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# No time limit, on battery too; restarted every minute if the task fails; one copy at a time.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

if ($PSCmdlet.ShouldProcess($TaskName, "Register a scheduled task at sign-in of $user")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description 'VisionIQ local agent (scripts/visioniq-local-agent): fixes VisionIQ tasks.' -Force | Out-Null
    Write-Host "Registered '$TaskName': starts at sign-in of $user. Logs: $LogDir"
    if ($StartNow) {
        Start-ScheduledTask -TaskName $TaskName
        Write-Host 'Started it now.'
    }
} else {
    Write-Host "Would run: $powershell $arguments"
}
