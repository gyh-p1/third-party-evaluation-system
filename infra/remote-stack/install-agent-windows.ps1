[CmdletBinding()]
param(
    [string]$InstallRoot = 'C:\CodeConvertRemote\Stack\Agent',
    [int]$Port = 9000,
    [switch]$DryRun,
    [switch]$ConfirmNoActiveJobs,
    [bool]$PurgeKnownLegacyWorkspaces = $true,
    [string[]]$Languages = @('python','powershell','c','cpp','go','dotnet')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$bundleRoot = $PSScriptRoot
$commonPath = Join-Path $bundleRoot 'installer\install-common.ps1'
if (-not (Test-Path -LiteralPath $commonPath)) { $commonPath = Join-Path $bundleRoot 'lib\install-common.ps1' }
. $commonPath
$cleanupPlanPath = Join-Path $InstallRoot 'cleanup-plan.json'
$workspaceRoot = Join-Path $InstallRoot 'workspaces'
$bundleStatus = Get-CodeConvertBundleStatus -BundleRoot $bundleRoot
$legacyStatus = Get-CodeConvertKnownLegacyStatus -BundleRoot $bundleRoot -Role agent-windows

if ($DryRun) {
    Write-InstallResult @{
        role = 'agent-windows'; mode = 'dry-run'; installRoot = $InstallRoot; port = $Port
        cleanupPlan = $cleanupPlanPath; releaseReady = $bundleStatus.ready
        releaseVersion = $bundleStatus.releaseVersion; errors = $bundleStatus.errors
        knownLegacyCandidates = $legacyStatus
        defenderExclusionPath = $workspaceRoot
        purgeKnownLegacyWorkspaces = $PurgeKnownLegacyWorkspaces; mutationsPlanned = $false
    }
    return
}

if (-not (Test-CodeConvertAdministrator)) { throw 'Windows Agent installation requires an elevated PowerShell session' }
if (-not $bundleStatus.ready) { throw ($bundleStatus.errors -join '; ') }
if (-not $ConfirmNoActiveJobs) { throw 'Pass -ConfirmNoActiveJobs after verifying that the Agent has no active run' }
if ($Port -lt 1 -or $Port -gt 65535) { throw 'Port must be between 1 and 65535' }
Assert-CodeConvertFreeSpace -Path $InstallRoot
$manifest = Get-CodeConvertManifest -BundleRoot $bundleRoot
$releaseRoot = Join-Path $InstallRoot (Join-Path 'releases' ([string]$manifest.releaseVersion))
$existingReceipt = $null
$previousDefenderOwnership = $false
$receiptPath = Join-Path $InstallRoot 'install-receipt.json'
if (Test-Path -LiteralPath $receiptPath -PathType Leaf) {
    $existingReceipt = Get-CodeConvertTrustedReceipt -InstallRoot $InstallRoot -Role agent-windows
    if ($existingReceipt.PSObject.Properties.Name -contains 'runtimeSecurity') {
        $existingSecurity = $existingReceipt.runtimeSecurity
        if ($existingSecurity.PSObject.Properties.Name -contains 'windowsDefenderPathExclusion') {
            $recordedExclusion = $existingSecurity.windowsDefenderPathExclusion
            $hasOwnershipField = $recordedExclusion.PSObject.Properties.Name -contains 'addedByInstaller'
            if ($hasOwnershipField -and [bool]$recordedExclusion.addedByInstaller) {
                $expectedWorkspaceRoot = Get-CodeConvertDefenderExclusionPath -Path $workspaceRoot
                $recordedWorkspaceRoot = Get-CodeConvertDefenderExclusionPath -Path ([string]$recordedExclusion.path)
                if ($recordedWorkspaceRoot -ine $expectedWorkspaceRoot) { throw 'receipt Defender exclusion path does not match the Windows Agent workspace root' }
                $previousDefenderOwnership = $true
            }
        }
    }
}
if (Test-Path -LiteralPath $releaseRoot) {
    if ($null -eq $existingReceipt) { throw 'existing release has no trusted install receipt' }
    if ($existingReceipt.manifestHash -ne $manifest.manifestHash) { throw 'same release version already exists with a different manifest' }
}
$temporary = $null
$taskName = 'CodeConvert-VM-Agent'
$previousTaskXml = $null
$previousTaskWasRunning = $false
$taskChanged = $false
$defenderExclusion = $null
$configTarget = Join-Path $InstallRoot 'config\agent.yaml'
$hadConfig = Test-Path -LiteralPath $configTarget -PathType Leaf
try {
    $temporary = New-CodeConvertTemporaryDirectory -Parent (Split-Path -Parent $InstallRoot)
    $stagedRelease = Join-Path $temporary 'release'
    New-Item -ItemType Directory -Path $stagedRelease -Force | Out-Null
    if ($hadConfig) { Copy-Item -LiteralPath $configTarget -Destination (Join-Path $temporary 'agent.yaml.backup') }
    $python = Expand-CodeConvertWindowsRuntime -BundleRoot $bundleRoot -Destination (Join-Path $stagedRelease 'runtime')
    Copy-CodeConvertTree -Source (Join-Path $bundleRoot 'payload\agent') -Destination $stagedRelease
    Copy-CodeConvertTree -Source (Join-Path $bundleRoot 'payload\shared') -Destination $stagedRelease
    Copy-CodeConvertTree -Source (Join-Path $bundleRoot 'contracts') -Destination (Join-Path $stagedRelease 'contracts')
    $wheelhouse = Join-Path $bundleRoot ([string]$manifest.wheelhouses.'agent-windows-x64'.path).Replace('/', '\')
    $lockFile = Join-Path $bundleRoot ([string]$manifest.wheelhouses.'agent-windows-x64'.lockPath).Replace('/', '\')
    Install-CodeConvertOfflineRequirements -Python $python -Wheelhouse $wheelhouse -LockFile $lockFile
    $existingTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($existingTask) {
        $previousTaskXml = Export-ScheduledTask -TaskName $taskName
        $previousTaskWasRunning = $existingTask.State -eq 'Running'
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    }
    if (Test-CodeConvertTcpPortOpen -Port $Port) {
        Stop-CodeConvertOwnedListener -Port $Port -InstallRoot $InstallRoot -ModulePattern 'vm_agent\.serve'
    }
    for ($attempt = 0; $attempt -lt 10 -and (Test-CodeConvertTcpPortOpen -Port $Port); $attempt++) { Start-Sleep -Milliseconds 250 }
    if (Test-CodeConvertTcpPortOpen -Port $Port) {
        throw "port $Port is still in use; stop the exact legacy Agent process before installation"
    }
    $planInStaging = Join-Path $temporary 'cleanup-plan.json'
    New-CodeConvertCleanupPlan -Python $python -BundleRoot $bundleRoot -Role agent-windows -PlanPath $planInStaging -PurgeAgentWorkspaces:$PurgeKnownLegacyWorkspaces
    Invoke-CodeConvertCleanupPlan -Python $python -BundleRoot $bundleRoot -Role agent-windows -PlanPath $planInStaging

    New-Item -ItemType Directory -Path (Join-Path $InstallRoot 'releases') -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $InstallRoot 'config') -Force | Out-Null
    New-Item -ItemType Directory -Path $workspaceRoot -Force | Out-Null
    $defenderExclusion = Ensure-CodeConvertDefenderPathExclusion -Path $workspaceRoot -PreviouslyOwned:$previousDefenderOwnership
    if (-not (Test-Path -LiteralPath $releaseRoot)) { Move-Item -LiteralPath $stagedRelease -Destination $releaseRoot }
    Copy-Item -LiteralPath $planInStaging -Destination $cleanupPlanPath -Force
    $languageYaml = ($Languages | ForEach-Object { "    - `"$($_.Replace('`"',''))`"" }) -join [Environment]::NewLine
    @"
server:
  host: "0.0.0.0"
  port: $Port
storage:
  workspaces_dir: "$($workspaceRoot.Replace('\','\\'))"
capabilities:
  languages:
$languageYaml
evidence:
  max_output_bytes: 1048576
  max_observed_files: 4096
  max_file_bytes: 16777216
  max_snapshot_bytes: 67108864
security:
  enable_token: false
  token: ""
"@ | Set-Content -LiteralPath $configTarget -Encoding UTF8

    $installedPython = Get-ChildItem -LiteralPath (Join-Path $releaseRoot 'runtime') -Filter python.exe -Recurse -File | Select-Object -First 1
    $launcher = Join-Path $InstallRoot 'start-agent.ps1'
    @"
`$env:VM_AGENT_CONFIG = '$($configTarget.Replace("'", "''"))'
Set-Location -LiteralPath '$($releaseRoot.Replace("'", "''"))'
& '$($installedPython.FullName.Replace("'", "''"))' -m vm_agent.serve
exit `$LASTEXITCODE
"@ | Set-Content -LiteralPath $launcher -Encoding UTF8
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`"" -f $launcher) -WorkingDirectory $releaseRoot
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Days 0)
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    $taskChanged = $true
    Start-ScheduledTask -TaskName $taskName
    $healthy = $false
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            $health = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/health" -f $Port) -TimeoutSec 2
            if ($health) { $healthy = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $healthy) { throw 'Windows Agent did not become healthy on the configured local port' }
    $runtimeSecurity = [ordered]@{ windowsDefenderPathExclusion = $defenderExclusion }
    Write-CodeConvertReceipt -InstallRoot $InstallRoot -Role agent-windows -ReleaseVersion $manifest.releaseVersion -ManifestHash $manifest.manifestHash -LaunchName $taskName -RuntimeSecurity $runtimeSecurity
    Write-InstallResult @{ role = 'agent-windows'; mode = 'install'; status = 'installed'; installRoot = $InstallRoot; releaseVersion = $manifest.releaseVersion; defenderWorkspaceExclusionConfigured = [bool]$defenderExclusion.configured; mutationsPlanned = $true }
} catch {
    if ($taskChanged) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    }
    if ($previousTaskXml) {
        Register-ScheduledTask -TaskName $taskName -Xml $previousTaskXml -Force | Out-Null
        if ($previousTaskWasRunning) { Start-ScheduledTask -TaskName $taskName }
    }
    if ($temporary) {
        if ($hadConfig) { Copy-Item -LiteralPath (Join-Path $temporary 'agent.yaml.backup') -Destination $configTarget -Force }
        elseif (Test-Path -LiteralPath $configTarget) { Remove-Item -LiteralPath $configTarget -Force }
    }
    if ($defenderExclusion -and [bool]$defenderExclusion.addedThisRun) {
        Remove-CodeConvertDefenderPathExclusion -Path $workspaceRoot | Out-Null
    }
    throw
} finally {
    Remove-CodeConvertTemporaryDirectory -Path $temporary
}
