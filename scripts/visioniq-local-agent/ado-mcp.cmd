@echo off
rem Starts Microsoft's Azure DevOps MCP server for Claude Code, read-only.
rem   ado-mcp.cmd <token file> <organization> <package@version> <comment marker>
rem The token file is encrypted for this Windows user (DPAPI); the token is decrypted here and set
rem for this process and the server only, never in Claude Code's own environment. Started by Claude
rem Code from the configuration visioniq-local-agent.ps1 writes (New-AdoMcpConfig).
rem The helper gets empty input, so it can never read the messages Claude Code sends to the
rem server on this same input.
setlocal
set "PERSONAL_ACCESS_TOKEN="
for /f "usebackq delims=" %%T in (`powershell -NoProfile -ExecutionPolicy Bypass -NonInteractive -File "%~dp0ado-mcp-token.ps1" "%~1" ^<nul`) do set "PERSONAL_ACCESS_TOKEN=%%T"
if not defined PERSONAL_ACCESS_TOKEN (
  echo VisionIQ: the Azure DevOps token could not be read. 1>&2
  exit /b 1
)
rem VisionIQ's own comments (marker %4) are removed from what the server returns.
node "%~dp0ado-mcp-filter.js" "%~4" -- npx -y %3 %2 --authentication pat -d core work-items repositories
