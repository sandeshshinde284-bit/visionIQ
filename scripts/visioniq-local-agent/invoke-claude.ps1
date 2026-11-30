<#
.SYNOPSIS
  One Claude Code call for visioniq-local-agent.ps1, in a process of its own so the agent can stop
  it, and everything it started, when its time runs out (found in review: a review or revision
  already running could use up the time the referee needs).

.DESCRIPTION
  The prompt and the arguments come from files the agent writes in the run's folder (not under
  logs/, which is sent to VisionIQ). The prompt file is deleted once read. Claude Code's output goes
  to -OutFile as it comes, its errors to -ErrFile.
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
# Written line by line as Claude Code streams (found in review: kept in memory, a call stopped at
# its time limit left no log of what it had done).
$writer = [IO.StreamWriter]::new($OutFile, $false, [Text.UTF8Encoding]::new($false))
$writer.AutoFlush = $true
# The time of the first file edit, so the agent can tell investigation from writing the change.
$edit = @{ seen = $false }
try {
    $prompt | & $Claude @arguments 2> $ErrFile | ForEach-Object {
        $writer.WriteLine("$_")
        if (-not $edit.seen -and "$_" -match '"type":"tool_use"[^{}]*"name":"(Edit|MultiEdit|Write|NotebookEdit)"') {
            $edit.seen = $true
            [IO.File]::WriteAllText("$OutFile.first-edit", [DateTime]::UtcNow.ToString('o'))
        }
    }
}
finally { $writer.Dispose() }
