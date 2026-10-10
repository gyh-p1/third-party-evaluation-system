[CmdletBinding()]
param(
    [string]$InstallRoot = 'D:\CodeConvertRemote\Stack\Controller',
    [int]$Port = 8443,
    [switch]$DryRun,
    [switch]$PurgeKnownLegacy,
    [switch]$ConfirmNoActiveJobs,
    [string]$ControllerConfigPath,
    [string]$RunnerProfilesPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$bundleRoot = $PSScriptRoot
$commonPath = Join-Path $bundleRoot 'installer\install-common.ps1'
if (-not (Test-Path -LiteralPath $commonPath)) { $commonPath = Join-Path $bundleRoot 'lib\install-common.ps1' }
. $commonPath
$cleanupPlanPath = Join-Path $InstallRoot 'cleanup-plan.json'
$jobsRoot = Join-Path $InstallRoot 'jobs'
$bundleStatus = Get-CodeConvertBundleStatus -BundleRoot $bundleRoot
$legacyStatus = Get-CodeConvertKnownLegacyStatus -BundleRoot $bundleRoot -Role controller

if ($DryRun) {
    Write-InstallResult @{
        role = 'controller'; mode = 'dry-run'; installRoot = $InstallRoot; port = $Port
        cleanupPlan = $cleanupPlanPath; releaseReady = $bundleStatus.ready
        releaseVersion = $bundleStatus.releaseVersion; errors = $bundleStatus.errors
        knownLegacyCandidates = $legacyStatus
        defenderExclusionPath = $jobsRoot
        mutationsPlanned = $false
    }
    return
}

if (-not (Test-CodeConvertAdministrator)) { throw 'Controller installation requires an elevated PowerShell session' }
if (-not $bundleStatus.ready) { throw ($bundleStatus.errors -join '; ') }
if (-not $ConfirmNoActiveJobs) { throw 'Pass -ConfirmNoActiveJobs after verifying that the Controller has no active jobs' }
if ($Port -lt 1 -or $Port -gt 65535) { throw 'Port must be between 1 and 65535' }
Assert-CodeConvertFreeSpace -Path $InstallRoot
$configTarget = Join-Path $InstallRoot 'config\controller.yaml'
$profilesTarget = Join-Path $InstallRoot 'config\vm_profiles.yaml'
$effectiveConfig = if ($ControllerConfigPath) { $ControllerConfigPath } else { $configTarget }
$effectiveProfiles = if ($RunnerProfilesPath) { $RunnerProfilesPath } else { $profilesTarget }
if (-not (Test-Path -LiteralPath $effectiveConfig -PathType Leaf) -or -not (Test-Path -LiteralPath $effectiveProfiles -PathType Leaf)) {
    throw 'provide -ControllerConfigPath and -RunnerProfilesPath on first installation'
}

$manifest = Get-CodeConvertManifest -BundleRoot $bundleRoot
$releaseRoot = Join-Path $InstallRoot (Join-Path 'releases' ([string]$manifest.releaseVersion))
$existingReceipt = $null
$previousDefenderOwnership = $false
$receiptPath = Join-Path $InstallRoot 'install-receipt.json'
if (Test-Path -LiteralPath $receiptPath -PathType Leaf) {
    $existingReceipt = Get-CodeConvertTrustedReceipt -InstallRoot $InstallRoot -Role controller
    if ($existingReceipt.PSObject.Properties.Name -contains 'runtimeSecurity') {
        $existingSecurity = $existingReceipt.runtimeSecurity
        if ($existingSecurity.PSObject.Properties.Name -contains 'windowsDefenderPathExclusion') {
            $recordedExclusion = $existingSecurity.windowsDefenderPathExclusion
            $hasOwnershipField = $recordedExclusion.PSObject.Properties.Name -contains 'addedByInstaller'
            if ($hasOwnershipField -and [bool]$recordedExclusion.addedByInstaller) {
                $expectedJobsRoot = Get-CodeConvertDefenderExclusionPath -Path $jobsRoot
                $recordedJobsRoot = Get-CodeConvertDefenderExclusionPath -Path ([string]$recordedExclusion.path)
                if ($recordedJobsRoot -ine $expectedJobsRoot) { throw 'receipt Defender exclusion path does not match the Controller jobs root' }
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
$taskName = 'CodeConvert-Remote-Controller'
$previousTaskXml = $null
$previousTaskWasRunning = $false
$taskChanged = $false
$hadConfig = Test-Path -LiteralPath $configTarget -PathType Leaf
$hadProfiles = Test-Path -LiteralPath $profilesTarget -PathType Leaf
$defenderExclusion = $null
try {
    $parent = Split-Path -Parent $InstallRoot
    $temporary = New-CodeConvertTemporaryDirectory -Parent $parent
    $stagedRelease = Join-Path $temporary 'release'
    New-Item -ItemType Directory -Path $stagedRelease -Force | Out-Null
    $stagedConfig = Join-Path $temporary 'controller.yaml.staged'
    $stagedProfiles = Join-Path $temporary 'vm_profiles.yaml.staged'
    Copy-Item -LiteralPath $effectiveConfig -Destination $stagedConfig
    Copy-Item -LiteralPath $effectiveProfiles -Destination $stagedProfiles
    if ($hadConfig) { Copy-Item -LiteralPath $configTarget -Destination (Join-Path $temporary 'controller.yaml.backup') }
    if ($hadProfiles) { Copy-Item -LiteralPath $profilesTarget -Destination (Join-Path $temporary 'vm_profiles.yaml.backup') }
    $python = Expand-CodeConvertWindowsRuntime -BundleRoot $bundleRoot -Destination (Join-Path $stagedRelease 'runtime')
    Copy-CodeConvertTree -Source (Join-Path $bundleRoot 'payload\controller') -Destination $stagedRelease
    Copy-CodeConvertTree -Source (Join-Path $bundleRoot 'payload\shared') -Destination $stagedRelease
    Copy-CodeConvertTree -Source (Join-Path $bundleRoot 'contracts') -Destination (Join-Path $stagedRelease 'contracts')
    $wheelhouse = Join-Path $bundleRoot ([string]$manifest.wheelhouses.'controller-windows-x64'.path).Replace('/', '\')
    $lockFile = Join-Path $bundleRoot ([string]$manifest.wheelhouses.'controller-windows-x64'.lockPath).Replace('/', '\')
    Install-CodeConvertOfflineRequirements -Python $python -Wheelhouse $wheelhouse -LockFile $lockFile
    Push-Location $stagedRelease
    try {
        & $python -c 'import sys; from remote_host_controller.app.core.config import load_runner_profiles,load_settings; s=load_settings(sys.argv[1]); load_runner_profiles(sys.argv[2],runner_mode=s.runner_mode); raise SystemExit(0 if s.port==int(sys.argv[3]) else 2)' $effectiveConfig $effectiveProfiles $Port
        $configExitCode = $LASTEXITCODE
    } finally { Pop-Location }
    if ($configExitCode -ne 0) { throw 'Controller configuration is invalid or its actual port does not match -Port' }

    $existingTask = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($existingTask) {
        $previousTaskXml = Export-ScheduledTask -TaskName $taskName
        $previousTaskWasRunning = $existingTask.State -eq 'Running'
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    }
    if (Test-CodeConvertTcpPortOpen -Port $Port) {
        Stop-CodeConvertOwnedListener -Port $Port -InstallRoot $InstallRoot -ModulePattern 'remote_host_controller\.serve'
    }
    for ($attempt = 0; $attempt -lt 10 -and (Test-CodeConvertTcpPortOpen -Port $Port); $attempt++) { Start-Sleep -Milliseconds 250 }
    if (Test-CodeConvertTcpPortOpen -Port $Port) {
        throw "port $Port is still in use; stop the exact legacy Controller process before installation"
    }

    $planInStaging = Join-Path $temporary 'cleanup-plan.json'
    New-CodeConvertCleanupPlan -Python $python -BundleRoot $bundleRoot -Role controller -PlanPath $planInStaging
    if (-not $PurgeKnownLegacy) {
        $plan = Get-Content -LiteralPath $planInStaging -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($plan.delete.Count -gt 0) { throw 'verified legacy files were found; inspect cleanup-plan.json and rerun with -PurgeKnownLegacy' }
    } else {
        Invoke-CodeConvertCleanupPlan -Python $python -BundleRoot $bundleRoot -Role controller -PlanPath $planInStaging
    }

    New-Item -ItemType Directory -Path (Join-Path $InstallRoot 'releases') -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $InstallRoot 'config') -Force | Out-Null
    New-Item -ItemType Directory -Path $jobsRoot -Force | Out-Null
    $defenderExclusion = Ensure-CodeConvertDefenderPathExclusion -Path $jobsRoot -PreviouslyOwned:$previousDefenderOwnership
    if (-not (Test-Path -LiteralPath $releaseRoot)) { Move-Item -LiteralPath $stagedRelease -Destination $releaseRoot }
    Copy-Item -LiteralPath $planInStaging -Destination $cleanupPlanPath -Force

    Copy-Item -LiteralPath $stagedConfig -Destination $configTarget -Force
    Copy-Item -LiteralPath $stagedProfiles -Destination $profilesTarget -Force

    $installedPython = Get-ChildItem -LiteralPath (Join-Path $releaseRoot 'runtime') -Filter python.exe -Recurse -File | Select-Object -First 1
    $launcher = Join-Path $InstallRoot 'start-controller.ps1'
    @"
`$env:REMOTE_HOST_CONTROLLER_CONFIG = '$($configTarget.Replace("'", "''"))'
Set-Location -LiteralPath '$($releaseRoot.Replace("'", "''"))'
& '$($installedPython.FullName.Replace("'", "''"))' -m remote_host_controller.serve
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
            $health = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/health" -f $Port) -TimeoutSec 2
            if ($health) { $healthy = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $healthy) { throw 'Controller did not become healthy on the configured local port' }
    $runtimeSecurity = [ordered]@{ windowsDefenderPathExclusion = $defenderExclusion }
    Write-CodeConvertReceipt -InstallRoot $InstallRoot -Role controller -ReleaseVersion $manifest.releaseVersion -ManifestHash $manifest.manifestHash -LaunchName $taskName -RuntimeSecurity $runtimeSecurity
    Write-InstallResult @{ role = 'controller'; mode = 'install'; status = 'installed'; installRoot = $InstallRoot; releaseVersion = $manifest.releaseVersion; defenderJobsExclusionConfigured = [bool]$defenderExclusion.configured; mutationsPlanned = $true }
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
        if ($hadConfig) { Copy-Item -LiteralPath (Join-Path $temporary 'controller.yaml.backup') -Destination $configTarget -Force }
        elseif (Test-Path -LiteralPath $configTarget) { Remove-Item -LiteralPath $configTarget -Force }
        if ($hadProfiles) { Copy-Item -LiteralPath (Join-Path $temporary 'vm_profiles.yaml.backup') -Destination $profilesTarget -Force }
        elseif (Test-Path -LiteralPath $profilesTarget) { Remove-Item -LiteralPath $profilesTarget -Force }
    }
    if ($defenderExclusion -and [bool]$defenderExclusion.addedThisRun) {
        Remove-CodeConvertDefenderPathExclusion -Path $jobsRoot | Out-Null
    }
    throw
} finally {
    Remove-CodeConvertTemporaryDirectory -Path $temporary
}
