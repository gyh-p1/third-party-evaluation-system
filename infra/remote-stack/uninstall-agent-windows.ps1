[CmdletBinding()]
param(
    [string]$InstallRoot = 'C:\CodeConvertRemote\Stack\Agent',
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
    Write-InstallResult @{ role = 'agent-windows'; mode = 'dry-run'; operation = 'uninstall'; installRoot = $InstallRoot; cleanupPlan = $cleanupPlanPath; purgeData = [bool]$PurgeData; mutationsPlanned = $false }
    return
}
if (-not (Test-CodeConvertAdministrator)) { throw 'Windows Agent uninstall requires an elevated PowerShell session' }
$receipt = Get-CodeConvertTrustedReceipt -InstallRoot $InstallRoot -Role agent-windows
if ($receipt.launchName -ne 'CodeConvert-VM-Agent') { throw 'receipt launch definition is not allowlisted' }
$workspaceRoot = Join-Path $InstallRoot 'workspaces'
$removeDefenderExclusion = $false
if ($receipt.PSObject.Properties.Name -contains 'runtimeSecurity') {
    $runtimeSecurity = $receipt.runtimeSecurity
    if ($runtimeSecurity.PSObject.Properties.Name -contains 'windowsDefenderPathExclusion') {
        $recorded = $runtimeSecurity.windowsDefenderPathExclusion
        if ([bool]$recorded.addedByInstaller) {
            $expected = Get-CodeConvertDefenderExclusionPath -Path $workspaceRoot
            $actual = Get-CodeConvertDefenderExclusionPath -Path ([string]$recorded.path)
            if ($actual -ine $expected) { throw 'receipt Defender exclusion path does not match the Windows Agent workspace root' }
            $removeDefenderExclusion = $true
        }
    }
}
$plan = New-CodeConvertUninstallPlan -InstallRoot $InstallRoot -Role agent-windows -PurgeData:$PurgeData
$plan | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $cleanupPlanPath -Encoding UTF8
$task = Get-ScheduledTask -TaskName $receipt.launchName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $receipt.launchName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $receipt.launchName -Confirm:$false
}
Invoke-CodeConvertUninstallPlan -InstallRoot $InstallRoot -PlanPath $cleanupPlanPath
if ($removeDefenderExclusion) { Remove-CodeConvertDefenderPathExclusion -Path $workspaceRoot | Out-Null }
Write-InstallResult @{ role = 'agent-windows'; mode = 'uninstall'; status = 'uninstalled'; installRoot = $InstallRoot; purgeData = [bool]$PurgeData; mutationsPlanned = $true }
