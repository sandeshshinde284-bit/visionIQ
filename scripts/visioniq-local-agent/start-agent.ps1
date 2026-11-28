<#
.SYNOPSIS
  Keeps the VisionIQ local agent running: starts it, writes its output to a log, and starts it
  again when it stops.

.DESCRIPTION
  Started by the scheduled task install-autostart.ps1 registers, at Windows sign-in. Laptop-only
  fixing has no cloud backup, so an agent that is not running means a ticket waits an hour and ends
  with no fix. One agent runs per machine: a second start (the task and a hand-started copy) exits.

  Each start writes its own log under -LogDir (agent-<date>-<time>.log and .err); logs older than
  -KeepLogDays are removed.

.EXAMPLE
  .\start-agent.ps1 -Bucket <fix-task bucket> -RepoPath <repository checkout> -RepositoryId <repository id>
#>
param(
    [Parameter(Mandatory = $true)][string]$Bucket,
    [Parameter(Mandatory = $true)][string]$RepoPath,
    [Parameter(Mandatory = $true)][string]$RepositoryId,
    [string]$LogDir = (Join-Path $env:SystemDrive 'viq\logs'),
    [int]$KeepLogDays = 14
)
$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'visioniq-local-agent.functions.ps1')
$agent = Join-Path $PSScriptRoot 'visioniq-local-agent.ps1'
# The agent is written for Windows PowerShell 5.1, whatever started this script.
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$supervisorLog = Join-Path $LogDir 'supervisor.log'
function Write-Supervisor([string]$text) {
    Add-Content -Path $supervisorLog -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $text) -Encoding UTF8
}

# One supervisor per Windows session (the agent itself locks its work folder across sessions). A lock
# left by a supervisor that was killed (the task stopped) is free.
$mutex = Enter-SessionLock 'Local\VisionIQLocalAgent'
if (-not $mutex) {
    Write-Supervisor 'another supervisor is already running on this machine; this start ends'
    exit 0
}
$quickFailures = 0
Write-Supervisor "supervisor started (process $PID)"
try {
    while ($true) {
        if ((Test-Path $supervisorLog) -and (Get-Item $supervisorLog).Length -gt 1MB) {
            Move-Item -Force -Path $supervisorLog -Destination (Join-Path $LogDir 'supervisor.old.log')
        }
        # Stopping the task ends this script but not the agent it started; started again, it would
        # start a second agent. An agent already running (left behind, or started by hand) is waited for.
        $running = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe' OR Name = 'pwsh.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -match 'visioniq-local-agent\.ps1' })
        if ($running.Count) {
            Write-Supervisor "an agent is already running (process $(@($running.ProcessId) -join ', ')); waiting for it to end"
            Wait-Process -Id @($running.ProcessId) -ErrorAction SilentlyContinue
            continue
        }
        Get-ChildItem -Path $LogDir -Filter 'agent-*' -File -ErrorAction SilentlyContinue |
            Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepLogDays) } |
            Remove-Item -Force -ErrorAction SilentlyContinue
        $stamp = '{0:yyyyMMdd-HHmmss}' -f (Get-Date)
        $out = Join-Path $LogDir "agent-$stamp.log"
        $err = Join-Path $LogDir "agent-$stamp.err"
        $arguments = ConvertTo-TaskArguments $agent ([ordered]@{ Bucket = $Bucket; RepoPath = $RepoPath; RepositoryId = $RepositoryId; SupervisorPid = $PID })
        Write-Supervisor "starting the agent (log $out)"
        $started = Get-Date
        $code = $null
        try {
            $process = Start-Process -FilePath $powershell -ArgumentList $arguments -WorkingDirectory $PSScriptRoot `
                -RedirectStandardOutput $out -RedirectStandardError $err -WindowStyle Hidden -PassThru
            $null = $process.Handle  # keeps the exit code readable after the process ends
            $process.WaitForExit()
            $code = $process.ExitCode
        } catch {
            Write-Supervisor "the agent could not be started: $($_.Exception.Message)"
        }
        $minutes = ((Get-Date) - $started).TotalMinutes
        if ($code -eq 2) {
            # The agent found its work folder in use, perhaps by an agent in another Windows
            # session that this one cannot see: wait, not a crash loop.
            Write-Supervisor 'another agent is using the work folder (perhaps in another Windows session); trying again in 600 s'
            Start-Sleep -Seconds 600
            continue
        }
        $quickFailures = if ($minutes -ge 10) { 0 } else { $quickFailures + 1 }
        $delay = Get-RestartDelay $quickFailures
        Write-Supervisor ("the agent stopped (exit {0}) after {1:N1} min; starting it again in {2} s" -f $code, $minutes, $delay)
        Start-Sleep -Seconds $delay
    }
} finally {
    Write-Supervisor "supervisor stopping (process $PID)"
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
