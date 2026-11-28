# S4: prints the Azure DevOps MCP token from a file encrypted for this Windows user (DPAPI), for
# ado-mcp.cmd only. Another user, or another machine, cannot decrypt the file.
param([Parameter(Mandatory = $true)][string]$Path)
$ErrorActionPreference = 'Stop'
$secure = Get-Content -Raw -Path $Path | ConvertTo-SecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { [Console]::Out.Write([Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
