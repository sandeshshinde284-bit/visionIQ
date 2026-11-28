<#
.SYNOPSIS
  Saves the read-only Azure DevOps token the local agent uses to read the whole ticket.

.DESCRIPTION
  Asks for the token without showing it and saves it encrypted with Windows DPAPI, so only this
  Windows user on this machine can read it back, in %LOCALAPPDATA%\VisionIQ\ado-read-token.dpapi.
  The agent reads it from there (README.md, "Reading the whole ticket"). Give the token only
  Work Items: Read and Code: Read.

  -Remove deletes the saved token: Claude Code then fixes from the ticket text only.

.EXAMPLE
  .\set-ado-token.ps1
  .\set-ado-token.ps1 -Remove
#>
param([switch]$Remove)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'visioniq-local-agent.functions.ps1')
$path = Get-AdoTokenPath

if ($Remove) {
    if (Test-Path -LiteralPath $path) { Remove-Item -Force -LiteralPath $path; Write-Host "Removed $path." }
    else { Write-Host 'No token is saved.' }
    return
}
$secure = Read-Host -AsSecureString 'Azure DevOps token (Work Items: Read, Code: Read)'
if ($secure.Length -eq 0) { throw 'No token given; nothing saved.' }
$null = New-Item -ItemType Directory -Force (Split-Path $path)
[IO.File]::WriteAllText($path, (ConvertFrom-SecureString $secure), [Text.UTF8Encoding]::new($false))
Write-Host "Saved, encrypted for $env:USERNAME on this machine: $path"
if ([Environment]::GetEnvironmentVariable('ADO_READ_PAT', 'User')) {
    Write-Host "Now remove the old variable: [Environment]::SetEnvironmentVariable('ADO_READ_PAT', `$null, 'User')"
}
Write-Host 'Restart the agent to use it.'
