Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-InstallResult {
    param([hashtable]$Value)
    $Value | ConvertTo-Json -Compress -Depth 12
}

function Test-CodeConvertAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-CodeConvertDefenderExclusionPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'Defender exclusion path is required' }
    return [IO.Path]::GetFullPath($Path).TrimEnd([char[]]'\\')
}

function Test-CodeConvertDefenderPathExclusion {
    param([string]$Path)
    if (-not (Get-Command Get-MpPreference -ErrorAction SilentlyContinue)) {
        throw 'Windows Defender Get-MpPreference is unavailable'
    }
    $target = Get-CodeConvertDefenderExclusionPath -Path $Path
    $preference = Get-MpPreference
    foreach ($configured in @($preference.ExclusionPath)) {
        if (-not [string]::IsNullOrWhiteSpace([string]$configured)) {
            $candidate = Get-CodeConvertDefenderExclusionPath -Path ([string]$configured)
            if ($candidate -ieq $target) { return $true }
        }
    }
    return $false
}

function Ensure-CodeConvertDefenderPathExclusion {
    param([string]$Path, [switch]$PreviouslyOwned)
    $target = Get-CodeConvertDefenderExclusionPath -Path $Path
    if (Test-CodeConvertDefenderPathExclusion -Path $target) {
        return [pscustomobject][ordered]@{
            path = $target
            configured = $true
            addedByInstaller = [bool]$PreviouslyOwned
            addedThisRun = $false
        }
    }
    if (-not (Get-Command Add-MpPreference -ErrorAction SilentlyContinue)) {
        throw 'Windows Defender Add-MpPreference is unavailable'
    }
    Add-MpPreference -ExclusionPath $target
    if (-not (Test-CodeConvertDefenderPathExclusion -Path $target)) {
        throw "Windows Defender did not retain the exact Controller jobs exclusion: $target"
    }
    return [pscustomobject][ordered]@{
        path = $target
        configured = $true
        addedByInstaller = $true
        addedThisRun = $true
    }
}

function Remove-CodeConvertDefenderPathExclusion {
    param([string]$Path)
    $target = Get-CodeConvertDefenderExclusionPath -Path $Path
    if (-not (Test-CodeConvertDefenderPathExclusion -Path $target)) { return $false }
    if (-not (Get-Command Remove-MpPreference -ErrorAction SilentlyContinue)) {
        throw 'Windows Defender Remove-MpPreference is unavailable'
    }
    Remove-MpPreference -ExclusionPath $target
    if (Test-CodeConvertDefenderPathExclusion -Path $target) {
        throw "Windows Defender retained the Controller jobs exclusion after removal: $target"
    }
    return $true
}

function Test-CodeConvertTcpPortOpen {
    param([int]$Port, [int]$TimeoutMilliseconds = 500)
    $client = New-Object Net.Sockets.TcpClient
    try {
        $pending = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne($TimeoutMilliseconds)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch { return $false }
    finally { $client.Dispose() }
}

function Test-CodeConvertPathWithin {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root
    )
    $candidate = [IO.Path]::GetFullPath($Path)
    $boundary = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    return $candidate.StartsWith($boundary + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Stop-CodeConvertOwnedListener {
    param(
        [Parameter(Mandatory = $true)][int]$Port,
        [Parameter(Mandatory = $true)][string]$InstallRoot,
        [Parameter(Mandatory = $true)][string]$ModulePattern
    )
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($listeners.Count -eq 0) { return }
    $releaseRoot = Join-Path $InstallRoot 'releases'
    $owned = @()
    foreach ($processId in @($listeners.OwningProcess | Select-Object -Unique)) {
        $process = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $processId) -ErrorAction Stop
        $executable = [string]$process.ExecutablePath
        if (
            -not $executable -or
            -not (Test-CodeConvertPathWithin -Path $executable -Root $releaseRoot) -or
            $process.CommandLine -notmatch $ModulePattern
        ) {
            throw "port $Port is held by an unverified process; refusing to stop it"
        }
        $owned += $process
    }
    foreach ($process in $owned) {
        Stop-Process -Id $process.ProcessId -Force
    }
}

function Assert-CodeConvertFreeSpace {
    param([string]$Path, [long]$MinimumBytes = 2147483648)
    $root = [IO.Path]::GetPathRoot([IO.Path]::GetFullPath($Path))
    $driveName = $root.TrimEnd('\').TrimEnd(':')
    $drive = Get-PSDrive -Name $driveName -ErrorAction Stop
    if ([long]$drive.Free -lt $MinimumBytes) { throw "at least $MinimumBytes free bytes are required on $root" }
}

function Get-CodeConvertManifest {
    param([Parameter(Mandatory = $true)][string]$BundleRoot)
    $manifestPath = Join-Path $BundleRoot 'release-manifest.json'
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "release-manifest.json is missing; run this entrypoint from an extracted release"
    }
    return Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
}

function ConvertTo-CodeConvertCanonicalJson {
    param($Value)
    if ($null -eq $Value) { return 'null' }
    if ($Value -is [string]) {
        # Windows PowerShell 5.1 HTML-escapes these characters, while the release
        # builder uses Python json.dumps(ensure_ascii=False). Normalize only the
        # JSON string escape sequences so both independent verifiers hash the
        # same canonical bytes.
        $jsonString = ConvertTo-Json -InputObject $Value -Compress
        return $jsonString.Replace('\u003c', '<').Replace('\u003e', '>').Replace('\u0026', '&').Replace('\u0027', "'")
    }
    if ($Value -is [bool]) { return $(if ($Value) { 'true' } else { 'false' }) }
    if ($Value -is [System.Collections.IDictionary]) {
        $parts = @()
        foreach ($key in @($Value.Keys | Sort-Object)) {
            $parts += (ConvertTo-Json -InputObject ([string]$key) -Compress) + ':' + (ConvertTo-CodeConvertCanonicalJson $Value[$key])
        }
        return '{' + ($parts -join ',') + '}'
    }
    if ($Value -is [PSCustomObject]) {
        $parts = @()
        foreach ($property in @($Value.PSObject.Properties | Sort-Object Name)) {
            $parts += (ConvertTo-Json -InputObject $property.Name -Compress) + ':' + (ConvertTo-CodeConvertCanonicalJson $property.Value)
        }
        return '{' + ($parts -join ',') + '}'
    }
    if ($Value -is [System.Collections.IEnumerable]) {
        $parts = @($Value | ForEach-Object { ConvertTo-CodeConvertCanonicalJson $_ })
        return '[' + ($parts -join ',') + ']'
    }
    return ([Convert]::ToString($Value, [Globalization.CultureInfo]::InvariantCulture))
}

function Test-CodeConvertReleaseIntegrity {
    param(
        [Parameter(Mandatory = $true)][string]$BundleRoot,
        [Parameter(Mandatory = $true)]$Manifest
    )
    if ($Manifest.schemaVersion -ne '1.0') { throw 'unsupported release manifest schema' }
    $unsigned = [ordered]@{}
    foreach ($property in $Manifest.PSObject.Properties) {
        if ($property.Name -ne 'manifestHash') { $unsigned[$property.Name] = $property.Value }
    }
    $canonical = ConvertTo-CodeConvertCanonicalJson $unsigned
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try { $manifestHash = 'sha256:' + ([BitConverter]::ToString($sha256.ComputeHash($utf8.GetBytes($canonical))).Replace('-', '').ToLowerInvariant()) }
    finally { $sha256.Dispose() }
    if ($manifestHash -ne [string]$Manifest.manifestHash) { throw 'release manifest hash mismatch' }
    $expected = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
    [void]$expected.Add('release-manifest.json')
    foreach ($entry in $Manifest.files) {
        if ([IO.Path]::IsPathRooted([string]$entry.path) -or ([string]$entry.path).Contains('\') -or ([string]$entry.path).Split('/') -contains '..') {
            throw "unsafe release path: $($entry.path)"
        }
        if (-not $expected.Add([string]$entry.path)) { throw "duplicate release path: $($entry.path)" }
        $source = Join-Path $BundleRoot ([string]$entry.path).Replace('/', [IO.Path]::DirectorySeparatorChar)
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "release file is missing: $($entry.path)" }
        if ((Get-Item -LiteralPath $source).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "release file is a reparse point: $($entry.path)" }
        $stream = [IO.File]::OpenRead($source)
        $fileHasher = [Security.Cryptography.SHA256]::Create()
        try { $actual = 'sha256:' + ([BitConverter]::ToString($fileHasher.ComputeHash($stream))).Replace('-', '').ToLowerInvariant() }
        finally { $fileHasher.Dispose(); $stream.Dispose() }
        if ($actual -ne [string]$entry.sha256) { throw "release file hash mismatch: $($entry.path)" }
        if ((Get-Item -LiteralPath $source).Length -ne [long]$entry.size) { throw "release file size mismatch: $($entry.path)" }
    }
    foreach ($actualFile in Get-ChildItem -LiteralPath $BundleRoot -Recurse -File -Force) {
        $relative = $actualFile.FullName.Substring(([IO.Path]::GetFullPath($BundleRoot).TrimEnd('\')).Length + 1).Replace('\', '/')
        if (-not $expected.Contains($relative)) { throw "unmanifested release file is present: $relative" }
    }
}

function Get-CodeConvertBundleStatus {
    param([Parameter(Mandatory = $true)][string]$BundleRoot)
    $errors = New-Object System.Collections.Generic.List[string]
    $version = $null
    try {
        $manifest = Get-CodeConvertManifest -BundleRoot $BundleRoot
        $version = [string]$manifest.releaseVersion
        Test-CodeConvertReleaseIntegrity -BundleRoot $BundleRoot -Manifest $manifest
    } catch {
        $errors.Add($_.Exception.Message)
    }
    return @{ ready = ($errors.Count -eq 0); releaseVersion = $version; errors = @($errors) }
}

function Get-CodeConvertKnownLegacyStatus {
    param([string]$BundleRoot, [string]$Role)
    $policyPath = Join-Path $BundleRoot 'installer\legacy-deployments.json'
    if (-not (Test-Path -LiteralPath $policyPath)) { $policyPath = Join-Path $BundleRoot 'legacy-deployments.json' }
    if (-not (Test-Path -LiteralPath $policyPath -PathType Leaf)) { return @() }
    $policy = Get-Content -LiteralPath $policyPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = @()
    foreach ($candidate in $policy.roles.$Role.knownCandidates) {
        $exists = Test-Path -LiteralPath $candidate -PathType Container
        $fingerprinted = $false
        if ($exists) {
            $fingerprinted = (Test-Path -LiteralPath (Join-Path $candidate 'install-receipt.json') -PathType Leaf) -or
                (Test-Path -LiteralPath (Join-Path $candidate '.codeconvert-deployment.json') -PathType Leaf)
        }
        $result += [ordered]@{ path = [string]$candidate; exists = $exists; hasFingerprint = $fingerprinted }
    }
    return $result
}

function New-CodeConvertTemporaryDirectory {
    param([Parameter(Mandatory = $true)][string]$Parent)
    if (-not (Test-Path -LiteralPath $Parent -PathType Container)) {
        New-Item -ItemType Directory -Path $Parent -Force | Out-Null
    }
    $temporary = Join-Path $Parent ('.codeconvert-install-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $temporary | Out-Null
    return $temporary
}

function Expand-CodeConvertWindowsRuntime {
    param(
        [Parameter(Mandatory = $true)][string]$BundleRoot,
        [Parameter(Mandatory = $true)][string]$Destination
    )
    $runtimeArchive = Join-Path $BundleRoot 'dependencies\windows-x64\python-runtime.zip'
    if (-not (Test-Path -LiteralPath $runtimeArchive -PathType Leaf)) { throw 'bundled Windows runtime is missing' }
    Expand-Archive -LiteralPath $runtimeArchive -DestinationPath $Destination -Force
    $python = Get-ChildItem -LiteralPath $Destination -Filter python.exe -Recurse -File | Select-Object -First 1
    if ($null -eq $python) { throw 'bundled Windows runtime does not contain python.exe' }
    return $python.FullName
}

function Install-CodeConvertOfflineRequirements {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$Wheelhouse,
        [Parameter(Mandatory = $true)][string]$LockFile
    )
    & $Python -m pip install --no-index --no-warn-script-location --find-links $Wheelhouse --requirement $LockFile
    if ($LASTEXITCODE -ne 0) { throw 'offline dependency installation failed' }
}

function New-CodeConvertCleanupPlan {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$BundleRoot,
        [Parameter(Mandatory = $true)][ValidateSet('controller','agent-windows')][string]$Role,
        [Parameter(Mandatory = $true)][string]$PlanPath,
        [switch]$PurgeAgentWorkspaces
    )
    $planner = Join-Path $BundleRoot 'installer\install_plan.py'
    $policy = Join-Path $BundleRoot 'installer\legacy-deployments.json'
    $arguments = @($planner, '--policy', $policy, '--role', $Role, '--output', $PlanPath)
    if ($PurgeAgentWorkspaces) { $arguments += '--purge-agent-workspaces' }
    & $Python @arguments | Out-Null
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $PlanPath -PathType Leaf)) {
        throw 'cleanup-plan.json generation failed'
    }
}

function Invoke-CodeConvertCleanupPlan {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$BundleRoot,
        [Parameter(Mandatory = $true)][ValidateSet('controller','agent-windows')][string]$Role,
        [Parameter(Mandatory = $true)][string]$PlanPath
    )
    $planner = Join-Path $BundleRoot 'installer\install_plan.py'
    $policy = Join-Path $BundleRoot 'installer\legacy-deployments.json'
    $validatedJson = & $Python $planner --policy $policy --role $Role --validate-plan $PlanPath
    if ($LASTEXITCODE -ne 0) { throw 'cleanup-plan.json revalidation failed' }
    $validated = $validatedJson | ConvertFrom-Json
    foreach ($path in $validated.delete) {
        $target = [IO.Path]::GetFullPath([string]$path)
        if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    }
}

function Copy-CodeConvertTree {
    param([string]$Source, [string]$Destination)
    if (-not (Test-Path -LiteralPath $Source -PathType Container)) { throw "payload directory is missing: $Source" }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    Copy-Item -Path (Join-Path $Source '*') -Destination $Destination -Recurse -Force
}

function Write-CodeConvertReceipt {
    param(
        [string]$InstallRoot,
        [string]$Role,
        [string]$ReleaseVersion,
        [string]$ManifestHash,
        [string]$LaunchName,
        [object]$RuntimeSecurity = $null
    )
    $receipt = [ordered]@{
        schemaVersion = '1.0'
        product = 'codeconvert-remote-stack'
        role = $Role
        releaseVersion = $ReleaseVersion
        manifestHash = $ManifestHash
        installRoot = [IO.Path]::GetFullPath($InstallRoot)
        launchName = $LaunchName
        installedAt = [DateTimeOffset]::UtcNow.ToString('o')
    }
    if ($null -ne $RuntimeSecurity) { $receipt['runtimeSecurity'] = $RuntimeSecurity }
    $receipt | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $InstallRoot 'install-receipt.json') -Encoding UTF8
    $receipt | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $InstallRoot '.codeconvert-deployment.json') -Encoding UTF8
}

function Remove-CodeConvertTemporaryDirectory {
    param([string]$Path)
    if ($Path -and (Test-Path -LiteralPath $Path)) {
        $temporary = [IO.Path]::GetFullPath($Path)
        if ([IO.Path]::GetFileName($temporary) -notlike '.codeconvert-install-*') { throw 'refusing unsafe temporary cleanup' }
        Remove-Item -LiteralPath $temporary -Recurse -Force
    }
}

function Get-CodeConvertTrustedReceipt {
    param([string]$InstallRoot, [string]$Role)
    $receiptPath = Join-Path $InstallRoot 'install-receipt.json'
    if (-not (Test-Path -LiteralPath $receiptPath -PathType Leaf)) { throw 'trusted install receipt is missing' }
    $receipt = Get-Content -LiteralPath $receiptPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($receipt.schemaVersion -ne '1.0' -or $receipt.product -ne 'codeconvert-remote-stack' -or $receipt.role -ne $Role) {
        throw 'install receipt identity mismatch'
    }
    if ([IO.Path]::GetFullPath([string]$receipt.installRoot) -ne [IO.Path]::GetFullPath($InstallRoot)) {
        throw 'install receipt root mismatch'
    }
    return $receipt
}

function New-CodeConvertUninstallPlan {
    param([string]$InstallRoot, [string]$Role, [switch]$PurgeData)
    $receipt = Get-CodeConvertTrustedReceipt -InstallRoot $InstallRoot -Role $Role
    $deleteNames = New-Object System.Collections.Generic.List[string]
    $deleteNames.Add('releases')
    if ($Role -eq 'controller') { $deleteNames.Add('start-controller.ps1') } else { $deleteNames.Add('start-agent.ps1') }
    if ($PurgeData) {
        $deleteNames.Add('config')
        if ($Role -eq 'controller') { $deleteNames.Add('jobs') } else { $deleteNames.Add('workspaces') }
    }
    $delete = @()
    foreach ($name in $deleteNames) {
        $candidate = Join-Path $InstallRoot $name
        if (Test-Path -LiteralPath $candidate) { $delete += [IO.Path]::GetFullPath($candidate) }
    }
    return [ordered]@{
        schemaVersion = '1.0'; role = $Role; installRoot = [IO.Path]::GetFullPath($InstallRoot)
        releaseVersion = [string]$receipt.releaseVersion; purgeData = [bool]$PurgeData
        delete = $delete; preserve = @('install-receipt.json','.codeconvert-deployment.json','cleanup-plan.json')
    }
}

function Invoke-CodeConvertUninstallPlan {
    param([string]$InstallRoot, [string]$PlanPath)
    $plan = Get-Content -LiteralPath $PlanPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $root = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\')
    if ([IO.Path]::GetFullPath([string]$plan.installRoot).TrimEnd('\') -ne $root) { throw 'cleanup-plan.json root mismatch' }
    $allowedNames = @('releases','start-controller.ps1','start-agent.ps1','config','jobs','workspaces')
    foreach ($path in $plan.delete) {
        $target = [IO.Path]::GetFullPath([string]$path)
        if (-not $target.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'uninstall target escapes install root' }
        $relative = $target.Substring($root.Length + 1)
        if ($relative.Contains('\') -or $allowedNames -notcontains $relative) { throw 'uninstall target is not an allowed top-level entry' }
        if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    }
}
