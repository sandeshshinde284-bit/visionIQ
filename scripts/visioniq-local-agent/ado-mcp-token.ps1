# S4: prints the Azure DevOps MCP token from a file encrypted for this Windows user (DPAPI), for
# ado-mcp.cmd only, and deletes the file at once. The server starts with the Claude Code call,
# before any test runs, so the tests Claude Code writes (code running as this same user, which
# DPAPI does not stop) never find the file. The agent writes it again before each call.
param([Parameter(Mandatory = $true)][string]$Path)
$ErrorActionPreference = 'Stop'
try {
    $secure = Get-Content -Raw -Path $Path | ConvertTo-SecureString
} finally {
    Remove-Item -Force -ErrorAction SilentlyContinue -Path $Path
}
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { [Console]::Out.Write([Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
