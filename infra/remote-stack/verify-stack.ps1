[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ControllerUrl,
    [Parameter(Mandatory = $true)][string]$WindowsAgentUrl,
    [Parameter(Mandatory = $true)][string]$LinuxAgentUrl,
    [string]$MacAgentUrl,
    [switch]$SubmitHarmlessCapsule,
    [switch]$SubmitThreeSystemCapsules,
    [string]$HarmlessCapsulePath,
    [ValidateRange(1, 30)][int]$RequestTimeoutSeconds = 3,
    [ValidateRange(10, 1800)][int]$JobTimeoutSeconds = 180
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$expectedComponentVersion = '1.0.0'
$expectedDimensions = @('output', 'filesystem', 'processes')

function Write-VerificationResult {
    param([hashtable]$Value)
    $Value | ConvertTo-Json -Compress -Depth 16
}

function Get-FileSha256 {
    param([string]$Path)
    $stream = [IO.File]::OpenRead($Path)
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-', '') }
    finally { $hasher.Dispose(); $stream.Dispose() }
}

function Stop-Verification {
    param([string]$Code, [string]$Message, [int]$ExitCode = 1)
    Write-VerificationResult @{ status = 'failed'; code = $Code; message = $Message }
    exit $ExitCode
}

function Get-BundleIdentity {
    $manifestPath = Join-Path $PSScriptRoot 'release-manifest.json'
    try {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        Stop-Verification -Code 'BUNDLE_MANIFEST_INVALID' -Message "release manifest cannot be read: $($_.Exception.Message)" -ExitCode 2
    }
    if (
        [string]$manifest.releaseVersion -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$' -or
        [string]$manifest.manifestHash -notmatch '^sha256:[0-9a-f]{64}$' -or
        [string]$manifest.contractSetHash -notmatch '^sha256:[0-9a-f]{64}$'
    ) {
        Stop-Verification -Code 'BUNDLE_MANIFEST_INVALID' -Message 'release manifest does not expose a valid releaseVersion, manifestHash and contractSetHash' -ExitCode 2
    }
    return @{
        releaseVersion = [string]$manifest.releaseVersion
        manifestHash = [string]$manifest.manifestHash
        contractSetHash = [string]$manifest.contractSetHash
    }
}

function Get-EndpointUri {
    param([string]$BaseUrl, [string]$Path)
    try { $uri = [Uri]$BaseUrl }
    catch { Stop-Verification -Code 'INVALID_URL' -Message "invalid URL: $BaseUrl" -ExitCode 2 }
    if (-not $uri.IsAbsoluteUri -or $uri.Scheme -notin @('http', 'https') -or $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment) {
        Stop-Verification -Code 'INVALID_URL' -Message "URL must be an absolute HTTP(S) origin: $BaseUrl" -ExitCode 2
    }
    return $BaseUrl.TrimEnd('/') + $Path
}

function Get-Health {
    param([string]$Role, [string]$Url, [string]$Path, [string]$UnavailableCode)
    $endpoint = Get-EndpointUri -BaseUrl $Url -Path $Path
    try { return Invoke-RestMethod -Method Get -Uri $endpoint -TimeoutSec $RequestTimeoutSeconds }
    catch { Stop-Verification -Code $UnavailableCode -Message "$Role health request failed: $($_.Exception.Message)" -ExitCode 10 }
}

function Assert-AgentHealth {
    param($Health, [string]$Role, [string]$ExpectedOs)
    if ($Health.status -ne 'ok' -or $Health.version -ne $expectedComponentVersion) {
        Stop-Verification -Code 'ROLE_VERSION_MISMATCH' -Message "$Role is not healthy component $expectedComponentVersion" -ExitCode 11
    }
    if (([string]$Health.os).ToLowerInvariant() -ne $ExpectedOs -or ([string]$Health.arch).ToLowerInvariant() -ne 'x64') {
        Stop-Verification -Code 'ROLE_PLATFORM_MISMATCH' -Message "$Role platform must be $ExpectedOs/x64" -ExitCode 12
    }
    if (@($Health.languages) -notcontains 'python') {
        Stop-Verification -Code 'ROLE_CAPABILITY_MISMATCH' -Message "$Role does not expose the Python runtime required by acceptance" -ExitCode 13
    }
    foreach ($dimension in $expectedDimensions) {
        if (@($Health.supportedEvidenceDimensions) -notcontains $dimension) {
            Stop-Verification -Code 'ROLE_CAPABILITY_MISMATCH' -Message "$Role is missing evidence dimension $dimension" -ExitCode 13
        }
    }
}

function Get-RunnerState {
    param([string]$Url, [string]$FailureCode)
    $response = Get-Health -Role controller-runners -Url $Url -Path '/api/runners' -UnavailableCode $FailureCode
    $required = @('windows-vm-agent-x64', 'linux-vm-agent-x64')
    if ($MacAgentUrl) { $required += 'macos-vm-agent-x64' }
    foreach ($runnerId in $required) {
        $runner = @($response.runners | Where-Object { [string]$_.id -eq $runnerId })
        if (
            $runner.Count -ne 1 -or [string]$runner[0].lifecycleState -ne 'READY' -or
            -not [bool]$runner[0].ready -or [bool]$runner[0].contaminated
        ) {
            Stop-Verification -Code $FailureCode -Message "runner $runnerId is not READY and clean" -ExitCode 15
        }
        if ($runnerId -eq 'macos-vm-agent-x64' -and (
            -not [bool]$runner[0].supportsSnapshotRollback -or
            -not [string]$runner[0].baselineSnapshot
        )) {
            Stop-Verification -Code 'MAC_SNAPSHOT_REQUIRED' -Message 'macOS runner needs a managed baseline snapshot' -ExitCode 15
        }
    }
    return $response
}

function Submit-ComparisonCapsule {
    param([string]$Url, [string]$CapsulePath, [string]$CaseId, [string]$TargetOs)
    Add-Type -AssemblyName System.Net.Http
    $client = New-Object Net.Http.HttpClient
    $client.Timeout = [TimeSpan]::FromSeconds($RequestTimeoutSeconds)
    $form = New-Object Net.Http.MultipartFormDataContent
    try {
        $fileBytes = [IO.File]::ReadAllBytes($CapsulePath)
        $fileContent = New-Object Net.Http.ByteArrayContent -ArgumentList (, $fileBytes)
        $fileContent.Headers.ContentType = [Net.Http.Headers.MediaTypeHeaderValue]::Parse('application/zip')
        $form.Add($fileContent, 'file', 'comparison_capsule.zip')
        $form.Add((New-Object Net.Http.StringContent($CaseId)), 'caseId')
        $form.Add((New-Object Net.Http.StringContent($TargetOs)), 'targetOs')
        $form.Add((New-Object Net.Http.StringContent('python')), 'targetLang')
        $response = $client.PostAsync((Get-EndpointUri -BaseUrl $Url -Path '/api/jobs'), $form).GetAwaiter().GetResult()
        $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        if (-not $response.IsSuccessStatusCode) { throw "Controller returned HTTP $([int]$response.StatusCode): $body" }
        return $body | ConvertFrom-Json
    } finally {
        $form.Dispose()
        $client.Dispose()
    }
}

$bundle = Get-BundleIdentity
if ($SubmitThreeSystemCapsules -and -not $MacAgentUrl) {
    Stop-Verification -Code 'MAC_AGENT_URL_REQUIRED' -Message 'Three-system acceptance requires -MacAgentUrl' -ExitCode 2
}
if ($SubmitThreeSystemCapsules -and $HarmlessCapsulePath) {
    Stop-Verification -Code 'CAPSULE_INVALID' -Message 'Three-system acceptance uses only generated fixed capsules' -ExitCode 2
}
$controller = Get-Health -Role controller -Url $ControllerUrl -Path '/api/health' -UnavailableCode 'CONTROLLER_UNAVAILABLE'
if (
    $controller.status -ne 'ok' -or $controller.service -ne 'remote-host-controller' -or
    $controller.version -ne $expectedComponentVersion -or $controller.runnerMode -ne 'agent' -or -not $controller.ready
) {
    Stop-Verification -Code 'CONTROLLER_NOT_READY' -Message "Controller is not ready component $expectedComponentVersion" -ExitCode 11
}
$windows = Get-Health -Role windows-agent -Url $WindowsAgentUrl -Path '/health' -UnavailableCode 'WINDOWS_AGENT_UNAVAILABLE'
$linux = Get-Health -Role linux-agent -Url $LinuxAgentUrl -Path '/health' -UnavailableCode 'LINUX_AGENT_UNAVAILABLE'
Assert-AgentHealth -Health $windows -Role windows-agent -ExpectedOs windows
Assert-AgentHealth -Health $linux -Role linux-agent -ExpectedOs linux
$mac = $null
if ($MacAgentUrl) {
    $mac = Get-Health -Role macos-agent -Url $MacAgentUrl -Path '/health' -UnavailableCode 'MAC_AGENT_UNAVAILABLE'
    Assert-AgentHealth -Health $mac -Role macos-agent -ExpectedOs macos
}
$runners = Get-RunnerState -Url $ControllerUrl -FailureCode 'RUNNERS_NOT_READY'
$roleHashes = @([string]$controller.contractSetHash, [string]$windows.contractSetHash, [string]$linux.contractSetHash)
if ($mac) { $roleHashes += [string]$mac.contractSetHash }
$contractHashes = @($roleHashes | Select-Object -Unique)
if ($contractHashes.Count -ne 1 -or $contractHashes[0] -notmatch '^sha256:[0-9a-f]{64}$') {
    Stop-Verification -Code 'CONTRACT_SET_MISMATCH' -Message 'Controller and Agents do not expose one valid contractSetHash' -ExitCode 14
}
if ($contractHashes[0] -ne $bundle.contractSetHash) {
    Stop-Verification -Code 'BUNDLE_CONTRACT_MISMATCH' -Message 'Remote roles do not expose the contractSetHash from this release bundle' -ExitCode 14
}

$checks = [ordered]@{
    controller = $controller
    windowsAgent = $windows
    linuxAgent = $linux
    runners = $runners
}
if ($mac) { $checks.macosAgent = $mac }
if (-not $SubmitHarmlessCapsule -and -not $SubmitThreeSystemCapsules) {
    Write-VerificationResult @{
        status = 'ok'; mode = 'health-only'; releaseVersion = $bundle.releaseVersion
        componentVersion = $expectedComponentVersion; manifestHash = $bundle.manifestHash
        contractSetHash = $contractHashes[0]; checks = $checks
    }
    exit 0
}

$temporaryCapsules = @()
try {
    $generator = Join-Path $PSScriptRoot 'acceptance\build_harmless_capsule.py'
    if (-not (Test-Path -LiteralPath $generator -PathType Leaf)) {
        Stop-Verification -Code 'CAPSULE_GENERATOR_MISSING' -Message 'build_harmless_capsule.py is missing' -ExitCode 20
    }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if (-not $python) { $python = Get-Command python3 -ErrorAction SilentlyContinue }
    if (-not $python) { Stop-Verification -Code 'PYTHON_UNAVAILABLE' -Message 'Python is required only to build the fixed harmless capsule' -ExitCode 20 }
    $scenarios = @(@{ source = 'windows'; target = 'linux'; caseId = 'acceptance-harmless-python' })
    if ($SubmitThreeSystemCapsules) {
        $scenarios += @{ source = 'windows'; target = 'macos'; caseId = 'acceptance-harmless-python-windows-to-macos' }
        $scenarios += @{ source = 'macos'; target = 'linux'; caseId = 'acceptance-harmless-python-macos-to-linux' }
    }
    $results = @()
    foreach ($scenario in $scenarios) {
        $temporaryCapsule = Join-Path ([IO.Path]::GetTempPath()) ('codeconvert-harmless-' + [guid]::NewGuid().ToString('N') + '.zip')
        $temporaryCapsules += $temporaryCapsule
        & $python.Source $generator --output $temporaryCapsule --source-os $scenario.source --target-os $scenario.target | Out-Null
        if ($LASTEXITCODE -ne 0) { Stop-Verification -Code 'CAPSULE_BUILD_FAILED' -Message 'harmless capsule generation failed' -ExitCode 20 }
        $capsule = if ($HarmlessCapsulePath) { $HarmlessCapsulePath } else { $temporaryCapsule }
        if (-not (Test-Path -LiteralPath $capsule -PathType Leaf) -or [IO.Path]::GetExtension($capsule) -ne '.zip') {
            Stop-Verification -Code 'CAPSULE_INVALID' -Message 'Harmless capsule path must reference a ZIP file' -ExitCode 20
        }
        if ((Get-FileSha256 -Path $capsule) -ne (Get-FileSha256 -Path $temporaryCapsule)) {
            Stop-Verification -Code 'CAPSULE_INVALID' -Message 'Harmless capsule differs from the bundled deterministic generator output' -ExitCode 20
        }
        try { $submission = Submit-ComparisonCapsule -Url $ControllerUrl -CapsulePath $capsule -CaseId $scenario.caseId -TargetOs $scenario.target }
        catch { Stop-Verification -Code 'CAPSULE_SUBMISSION_FAILED' -Message $_.Exception.Message -ExitCode 21 }
        if (-not $submission.jobId) { Stop-Verification -Code 'CAPSULE_SUBMISSION_FAILED' -Message 'Controller response has no jobId' -ExitCode 21 }
        $jobId = [string]$submission.jobId
        $deadline = [DateTimeOffset]::UtcNow.AddSeconds($JobTimeoutSeconds)
        $terminal = @('COMPLETED', 'FAILED_COMPILE', 'FAILED_RUNTIME', 'TIMEOUT', 'INFRA_ERROR')
        do {
            Start-Sleep -Milliseconds 500
            try {
                $state = Invoke-RestMethod -Method Get -Uri (Get-EndpointUri -BaseUrl $ControllerUrl -Path ("/api/jobs/{0}" -f $jobId)) -TimeoutSec $RequestTimeoutSeconds
            } catch { Stop-Verification -Code 'CAPSULE_POLL_FAILED' -Message $_.Exception.Message -ExitCode 22 }
            if ([DateTimeOffset]::UtcNow -ge $deadline) { Stop-Verification -Code 'CAPSULE_TIMEOUT' -Message "job $jobId did not finish" -ExitCode 22 }
        } while ($terminal -notcontains [string]$state.jobStatus)
        if ($state.jobStatus -ne 'COMPLETED') {
            Stop-Verification -Code 'CAPSULE_REMOTE_FAILED' -Message "job $jobId ended as $($state.jobStatus)" -ExitCode 23
        }
        try {
            $report = Invoke-RestMethod -Method Get -Uri (Get-EndpointUri -BaseUrl $ControllerUrl -Path ("/api/jobs/{0}/report" -f $jobId)) -TimeoutSec $RequestTimeoutSeconds
        } catch { Stop-Verification -Code 'CAPSULE_REPORT_FAILED' -Message $_.Exception.Message -ExitCode 24 }
        if ($report.outcome.codeVerdict -ne 'passed' -or $report.outcome.behaviorVerdict -ne 'matched' -or $report.outcome.environmentStatus -ne 'clean') {
            Stop-Verification -Code 'CAPSULE_VERDICT_FAILED' -Message "job $jobId did not produce passed/matched/clean" -ExitCode 24
        }
        if ($SubmitThreeSystemCapsules -and (
            $report.runs.source.runtime.os -ne $scenario.source -or
            $report.runs.target.runtime.os -ne $scenario.target -or
            -not $report.runs.source.execution.performed -or
            -not $report.runs.target.execution.performed
        )) {
            Stop-Verification -Code 'CAPSULE_IDENTITY_FAILED' -Message "job $jobId did not execute on $($scenario.source)->$($scenario.target)" -ExitCode 24
        }
        $cleanupRunners = Get-RunnerState -Url $ControllerUrl -FailureCode 'RUNNER_CLEANUP_FAILED'
        $results += @{ caseId = $scenario.caseId; jobId = $jobId; sourceOs = $scenario.source; targetOs = $scenario.target; outcome = $report.outcome }
    }
    Write-VerificationResult @{
        status = 'ok'; mode = $(if ($SubmitThreeSystemCapsules) { 'three-system-capsules' } else { 'harmless-capsule' }); releaseVersion = $bundle.releaseVersion
        componentVersion = $expectedComponentVersion; manifestHash = $bundle.manifestHash
        contractSetHash = $contractHashes[0]; jobId = $results[0].jobId; checks = $checks
        cleanupRunners = $cleanupRunners; outcome = $results[0].outcome; jobs = $results
    }
} finally {
    foreach ($temporaryCapsule in $temporaryCapsules) {
        if (Test-Path -LiteralPath $temporaryCapsule) { Remove-Item -LiteralPath $temporaryCapsule -Force }
    }
}
