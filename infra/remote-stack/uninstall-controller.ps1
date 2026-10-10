[CmdletBinding()]
param(
    [string]$InstallRoot = 'D:\CodeConvertRemote\Stack\Controller',
    [switch]$DryRun,
    [switch]$PurgeData
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$bundleRoot = $PSScriptRoot
$commonPath = Join-Path $bundleRoot 'installer\install-common.ps1'
if (-not (Test-Path -LiteralPath $commonPath)) { $commonPath = Join-Path $bundleRoot 'lib\install-common.ps1' }
. $commonPath
$cleanupPlanPath = Join-Path $InstallRoot 'cleanup-plan.json'
if ($DryRun) {
    Write-InstallResult @{ role = 'controller'; mode = 'dry-run'; operation = 'uninstall'; installRoot = $InstallRoot; cleanupPlan = $cleanupPlanPath; purgeData = [bool]$PurgeData; mutationsPlanned = $false }
    return
}
if (-not (Test-CodeConvertAdministrator)) { throw 'Controller uninstall requires an elevated PowerShell session' }
$receipt = Get-CodeConvertTrustedReceipt -InstallRoot $InstallRoot -Role controller
if ($receipt.launchName -ne 'CodeConvert-Remote-Controller') { throw 'receipt launch definition is not allowlisted' }
$jobsRoot = Join-Path $InstallRoot 'jobs'
$removeDefenderExclusion = $false
if ($receipt.PSObject.Properties.Name -contains 'runtimeSecurity') {
    $runtimeSecurity = $receipt.runtimeSecurity
    if ($runtimeSecurity.PSObject.Properties.Name -contains 'windowsDefenderPathExclusion') {
        $recorded = $runtimeSecurity.windowsDefenderPathExclusion
        if ([bool]$recorded.addedByInstaller) {
            $expected = Get-CodeConvertDefenderExclusionPath -Path $jobsRoot
            $actual = Get-CodeConvertDefenderExclusionPath -Path ([string]$recorded.path)
            if ($actual -ine $expected) { throw 'receipt Defender exclusion path does not match the Controller jobs root' }
            $removeDefenderExclusion = $true
        }
    }
}
$plan = New-CodeConvertUninstallPlan -InstallRoot $InstallRoot -Role controller -PurgeData:$PurgeData
$plan | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $cleanupPlanPath -Encoding UTF8
$task = Get-ScheduledTask -TaskName $receipt.launchName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $receipt.launchName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $receipt.launchName -Confirm:$false
}
Invoke-CodeConvertUninstallPlan -InstallRoot $InstallRoot -PlanPath $cleanupPlanPath
if ($removeDefenderExclusion) { Remove-CodeConvertDefenderPathExclusion -Path $jobsRoot | Out-Null }
Write-InstallResult @{ role = 'controller'; mode = 'uninstall'; status = 'uninstalled'; installRoot = $InstallRoot; purgeData = [bool]$PurgeData; mutationsPlanned = $true }
