#Requires -Version 5.1
<#
.SYNOPSIS
Creates a controlled Azure DevOps VisionIQ E2E Task by copying an existing work item.

.EXAMPLE
.\scripts\create-ado-e2e-task.ps1
.\scripts\create-ado-e2e-task.ps1 -Validate
.\scripts\create-ado-e2e-task.ps1 -Create -AssignedTo 'your-email@company.com'

Does not modify the source work item, switch the new Task to In Progress, or run VisionIQ.
#>
[CmdletBinding(DefaultParameterSetName = 'Preview')]
param(
    [Parameter()]
    [ValidateRange(1, [int]::MaxValue)]
    [int]$SourceWorkItemId = 115836,

    [Parameter()]
    [string]$Organization = 'WLMTS',

    [Parameter()]
    [string]$Project = 'Genoa Kiosk',

    [Parameter()]
    [string]$AssignedTo = '',

    [Parameter(ParameterSetName = 'Validate')]
    [switch]$Validate,

    [Parameter(ParameterSetName = 'Create')]
    [switch]$Create
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# This script lives at <VisionIQ root>\scripts\create-ado-e2e-task.ps1
$repoRoot = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $repoRoot '.env'

function Get-PrivateConfig {
    param([Parameter(Mandatory = $true)][string]$Key)

    $processValue = [Environment]::GetEnvironmentVariable($Key, 'Process')
    if (-not [string]::IsNullOrWhiteSpace($processValue)) {
        return $processValue
    }

    if (-not (Test-Path -LiteralPath $envFile)) { return '' }

    $regex = '^\s*' + [regex]::Escape($Key) + '=(.*)$'
    foreach ($line in [System.IO.File]::ReadAllLines($envFile)) {
        if ($line -match $regex) {
            return $Matches[1].Trim().Trim('"', "'")
        }
    }
    return ''
}

function Get-AdoHeaders {
    param([Parameter(Mandatory = $true)][string]$Pat)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(':' + $Pat))
    return @{ Authorization = 'Basic ' + $encoded; Accept = 'application/json' }
}

function Get-WorkItemField {
    param([Parameter(Mandatory = $true)]$Fields, [Parameter(Mandatory = $true)][string]$Name)
    $property = $Fields.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    return $property.Value
}

function Add-PatchField {
    param(
       [Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.ArrayList]$Operations,
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Value
    )
    [void]$Operations.Add([ordered]@{ op = 'add'; path = $Path; value = $Value })
}

function ConvertTo-JsonPatch {
    param([Parameter(Mandatory = $true)][AllowEmptyCollection()][System.Collections.ArrayList]$Operations)
    # PS 5.1's array enumeration can accidentally turn a one-operation patch into an object.
    # Explicit JSON-array serialization avoids that and always sends application/json-patch+json.
    $json = ConvertTo-Json -InputObject $Operations.ToArray() -Depth 30 -Compress
    if (-not $json.TrimStart().StartsWith('[')) {
        throw 'Invalid JSON Patch: the request body must be a JSON array.'
    }
    $parsed = ConvertFrom-Json -InputObject $json
    if (@($parsed).Count -lt 3) {
        throw 'Invalid JSON Patch: too few field operations.'
    }
    foreach ($operation in @($parsed)) {
        if ($operation.op -ne 'add' -or [string]::IsNullOrWhiteSpace($operation.path)) {
            throw 'Invalid JSON Patch: an operation lacks add or path.'
        }
    }
    return $json
}

$readPat = Get-PrivateConfig -Key 'ADO_READ_PAT'
if ([string]::IsNullOrWhiteSpace($readPat)) {
    throw 'ADO_READ_PAT is missing from the process environment and .env.'
}

$orgUrl = 'https://dev.azure.com/' + $Organization.Trim('/')
$projectSegment = [uri]::EscapeDataString($Project)
$projectApi = "$orgUrl/$projectSegment"
$sourceUrl = "$projectApi/_apis/wit/workitems/$($SourceWorkItemId)?api-version=7.1"

Write-Host "Reading work item #$SourceWorkItemId ..." -ForegroundColor Cyan
$source = Invoke-RestMethod -Method Get -Uri $sourceUrl -Headers (Get-AdoHeaders $readPat) -ErrorAction Stop

$fields = $source.fields
$title = [string](Get-WorkItemField -Fields $fields -Name 'System.Title')
if ([string]::IsNullOrWhiteSpace($title)) { throw 'Source work item has no title.' }

$description = [string](Get-WorkItemField -Fields $fields -Name 'System.Description')
$reproSteps = [string](Get-WorkItemField -Fields $fields -Name 'Microsoft.VSTS.TCM.ReproSteps')
$areaPath = [string](Get-WorkItemField -Fields $fields -Name 'System.AreaPath')
$iterationPath = [string](Get-WorkItemField -Fields $fields -Name 'System.IterationPath')
$sourceType = [string](Get-WorkItemField -Fields $fields -Name 'System.WorkItemType')
$sourceState = [string](Get-WorkItemField -Fields $fields -Name 'System.State')
$sourceLink = "$projectApi/_workitems/edit/$SourceWorkItemId"

$newTitle = '[VisionIQ E2E] ' + $title
if ($newTitle.Length -gt 255) { $newTitle = $newTitle.Substring(0, 255) }
$safeTitle = [System.Net.WebUtility]::HtmlEncode($title)

$parts = New-Object 'System.Collections.Generic.List[string]'
$parts.Add('<h3>VisionIQ E2E defect test</h3>')
$parts.Add('<p>Test copy of <a href="' + $sourceLink + '">work item #' + $SourceWorkItemId + '</a>. Original item is unchanged.</p>')
$parts.Add('<h4>Source title</h4><p>' + $safeTitle + '</p>')
if (-not [string]::IsNullOrWhiteSpace($description)) {
    $parts.Add('<h4>Source description</h4>' + $description)
}
if (-not [string]::IsNullOrWhiteSpace($reproSteps)) {
    $parts.Add('<h4>Source reproduction steps</h4>' + $reproSteps)
}
$parts.Add('<hr/><h4>VisionIQ test scope</h4><p>ADO repository: KIOSK_TVM<br/>Target branch: main_copy<br/>Purpose: LEARN / BRIEF / DEFECT / draft PR E2E validation.</p>')
$parts.Add('<p>Do not move this Task to In Progress until pickup and Pub/Sub preflight checks pass.</p>')
$newDescription = [string]::Join("`n", $parts)

$ops = New-Object System.Collections.ArrayList
Add-PatchField -Operations $ops -Path '/fields/System.Title' -Value $newTitle
Add-PatchField -Operations $ops -Path '/fields/System.Description' -Value $newDescription
Add-PatchField -Operations $ops -Path '/fields/System.Tags' -Value 'VisionIQ-E2E'
if (-not [string]::IsNullOrWhiteSpace($areaPath)) {
    Add-PatchField -Operations $ops -Path '/fields/System.AreaPath' -Value $areaPath
}
if (-not [string]::IsNullOrWhiteSpace($iterationPath)) {
    Add-PatchField -Operations $ops -Path '/fields/System.IterationPath' -Value $iterationPath
}

# Assignee is optional. A specified assignee overrides the source item's assignee.
$assignedName = $AssignedTo
if ([string]::IsNullOrWhiteSpace($assignedName)) {
    $assignedField = Get-WorkItemField -Fields $fields -Name 'System.AssignedTo'
    if ($null -ne $assignedField -and $null -ne $assignedField.PSObject.Properties['uniqueName']) {
        $assignedName = [string]$assignedField.uniqueName
    }
}
if (-not [string]::IsNullOrWhiteSpace($assignedName)) {
    Add-PatchField -Operations $ops -Path '/fields/System.AssignedTo' -Value $assignedName
}

# Linking the new Task to the source item only changes the NEW Task's relations.
[void]$ops.Add([ordered]@{
    op = 'add'
    path = '/relations/-'
    value = [ordered]@{
        rel = 'System.LinkTypes.Related'
        url = "$projectApi/_apis/wit/workItems/$SourceWorkItemId"
        attributes = [ordered]@{ comment = 'Source work item for VisionIQ E2E testing' }
    }
})

$body = ConvertTo-JsonPatch -Operations $ops

Write-Host ''
Write-Host '=== SOURCE ===' -ForegroundColor Cyan
Write-Host "ID: $SourceWorkItemId | Type: $sourceType | State: $sourceState"
Write-Host "Title: $title"
Write-Host '=== NEW TASK (planned) ===' -ForegroundColor Cyan
Write-Host "Title: $newTitle"
Write-Host "Area: $areaPath | Iteration: $iterationPath"
Write-Host "Assigned to: $assignedName"
Write-Host "JSON Patch operations: $($ops.Count)"
$ops | ForEach-Object { Write-Host ('  ' + $_.op + ' ' + $_.path) }
Write-Host 'Initial state: Azure DevOps Task default (not explicitly set)'

if (-not $Validate -and -not $Create) {
    Write-Host "`nPREVIEW ONLY. Nothing was created." -ForegroundColor Yellow
    Write-Host 'Run with -Validate to check the request server-side, then -Create to save the new Task.'
    return
}

$writePat = Get-PrivateConfig -Key 'ADO_BOT_PAT'
if ([string]::IsNullOrWhiteSpace($writePat)) {
    throw 'ADO_BOT_PAT is required for server-side validation and creation.'
}

# Use literal $Task. PowerShell expands $Task inside double-quoted strings.
$createUrl = "$projectApi/_apis/wit/workitems/" + '$Task' + '?api-version=7.1'
if ($Validate) {
    $createUrl += '&validateOnly=true'
    Write-Host "`nValidating with ADO (no Task will be saved)..." -ForegroundColor Cyan
}
else {
    Write-Host "`nCreating Task in ADO..." -ForegroundColor Cyan
}

# UTF-8 request bytes and explicit JSON Patch MIME type.
$bodyBytes = [Text.Encoding]::UTF8.GetBytes($body)
$response = Invoke-RestMethod -Uri $createUrl -Method Post `
    -Headers (Get-AdoHeaders $writePat) `
    -ContentType 'application/json-patch+json' `
    -Body $bodyBytes -ErrorAction Stop

if ($Validate) {
    Write-Host 'ADO validation succeeded. NO Task was created.' -ForegroundColor Green
    return
}

if ($null -eq $response.id -or [int]$response.id -le 0) {
    throw 'ADO returned no usable new work item ID; verify result before retrying to avoid duplicates.'
}
$newId = [int]$response.id
$newState = [string]$response.fields.'System.State'
Write-Host "`nVISIONIQ E2E TASK CREATED" -ForegroundColor Green
Write-Host "Task ID: $newId"
Write-Host "State: $newState"
Write-Host "URL: $projectApi/_workitems/edit/$newId"
Write-Host "Set PICKUP_ALLOWED_WORK_ITEM_IDS=$newId in your private .env."
if ($newState -eq 'In Progress') {
    Write-Warning 'This Task is already In Progress. Verify pickup status and avoid additional triggers.'
}
else {
    Write-Host 'Do not move the Task to In Progress until your VisionIQ services are ready.'
}
