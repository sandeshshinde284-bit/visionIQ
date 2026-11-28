<#
.SYNOPSIS
  One Claude Code call for visioniq-local-agent.ps1, in a process of its own so the agent can stop
  it, and everything it started, when its time runs out (found in review: a review or revision
  already running could use up the time the referee needs).

.DESCRIPTION
  The prompt and the arguments come from files the agent writes in the run's folder (not under
  logs/, which is sent to VisionIQ). The prompt file is deleted once read. Claude Code's output goes
  to -OutFile, its errors to -ErrFile.
#>
param(
    [Parameter(Mandatory = $true)][string]$Claude,
    [Parameter(Mandatory = $true)][string]$PromptFile,
    [Parameter(Mandatory = $true)][string]$ArgsFile,
    [Parameter(Mandatory = $true)][string]$OutFile,
    [Parameter(Mandatory = $true)][string]$ErrFile
)
$ErrorActionPreference = 'Continue'
# As in the agent: a ticket with accents or symbols must not reach Claude Code as question marks.
$OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
# Windows PowerShell 5.1 returns a JSON array as one object: unrolled here, or every argument would
# reach Claude Code as a single "System.Object[]".
$arguments = @((Get-Content -Raw -Encoding UTF8 $ArgsFile | ConvertFrom-Json) | ForEach-Object { "$_" })
$prompt = Get-Content -Raw -Encoding UTF8 $PromptFile
Remove-Item -Force -ErrorAction SilentlyContinue $PromptFile
$answer = $prompt | & $Claude @arguments 2> $ErrFile
[IO.File]::WriteAllLines($OutFile, [string[]]@($answer | ForEach-Object { "$_" }), [Text.UTF8Encoding]::new($false))
