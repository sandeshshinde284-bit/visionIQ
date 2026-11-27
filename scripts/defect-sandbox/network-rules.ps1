<#
.SYNOPSIS
  Firewall rules for the DEFECT test room (S11-02): no internet, Google APIs only.

.DESCRIPTION
  The test-room job runs with Direct VPC egress and the network tag below. The project's Cloud NAT
  would otherwise give it the internet, so two egress rules apply to that tag only:
    allow  tcp:443 to 199.36.153.8/30 (private.googleapis.com; the subnet has Private Google Access)
    deny   everything else
  Nothing without the tag is affected. Safe to run again: existing rules are left as they are.
#>
param(
    [string]$Project = 'gbr-mts-wgh-hkt-dev',
    [string]$Network = 'vpc-mts-wgh-hkt-mtswghhkt-dev',
    [string]$Tag = 'visioniq-sandbox',
    [string]$Gcloud = 'gcloud'
)
$ErrorActionPreference = 'Stop'

function Add-Rule([string]$name, [string[]]$arguments) {
    $existing = & $Gcloud compute firewall-rules list --project $Project --filter "name=$name" --format 'value(name)'
    if ($existing) { "exists: $name"; return }
    & $Gcloud compute firewall-rules create $name --project $Project --network $Network `
        --direction EGRESS --target-tags $Tag @arguments
    if ($LASTEXITCODE -ne 0) { throw "could not create $name" }
    "created: $name"
}

Add-Rule "$Tag-allow-google-apis" @('--priority', '900', '--action', 'ALLOW', '--rules', 'tcp:443',
    '--destination-ranges', '199.36.153.8/30',
    '--description', 'VisionIQ DEFECT test room: private Google APIs only')
Add-Rule "$Tag-deny-all" @('--priority', '1000', '--action', 'DENY', '--rules', 'all',
    '--destination-ranges', '0.0.0.0/0',
    '--description', 'VisionIQ DEFECT test room: no other egress')
