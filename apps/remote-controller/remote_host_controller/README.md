# Remote Host Controller

The Controller owns comparison evaluation jobs and the lifecycle of configured VM runners. It does not translate or repair code.

For each accepted job it:

1. validates request, manifest, runtime, and runner identity;
2. restores and acquires the configured clean VM;
3. runs the source artifact and persists its `EvidenceBundle`;
4. restores the baseline, then runs and persists the target evidence;
5. compares both bundles and derives the canonical evaluation report;
6. restores the baseline again and records cleanup independently of the code verdict.

The checked-in profiles record the accepted Windows R10, Linux R10, and macOS R2 runner identities. The deployed Controller uses an explicitly supplied copy of those host-specific coordinates and the matching Agent contract.

## API

- `GET /api/health`: Controller process liveness.
- `GET /api/runners`: runner capabilities and lifecycle state.
- `POST /api/runners/{runnerId}/recover`: recover a quarantined runner.
- `POST /api/jobs`: submit one comparison capsule.
- `GET /api/jobs/{jobId}`: poll canonical job state.
- `GET /api/jobs/{jobId}/report`: authoritative canonical JSON report.
- `GET /api/jobs/{jobId}/report.md`: human-readable projection of the JSON report.
- `GET /api/jobs/{jobId}/evidence/source`: source `EvidenceBundle`.
- `GET /api/jobs/{jobId}/evidence/target`: target `EvidenceBundle`.
- `GET /api/jobs/{jobId}/comparison`: canonical `ComparisonResult`.
- `GET /api/jobs/{jobId}/functional-assessment`: optional per-obligation `FunctionalAssessment 1.0`; returns `404` for InputProfile 1.0 jobs.
- `GET /api/jobs/{jobId}/logs`: Controller lifecycle log.

The Controller exposes no target-only job API and no second report alias.

Managed runner states are:

```text
PREPARING -> READY -> BUSY -> CLEANING -> READY
                  \-> CLEANING -> QUARANTINED
QUARANTINED -> PREPARING -> READY
```

`QUARANTINED` means the environment may be contaminated. New jobs are rejected as infrastructure failures and their artifacts are not sent to the Agent.

## Comparison Capsule

`POST /api/jobs` accepts multipart fields:

- `file`: comparison capsule zip;
- `caseId`: case identity;
- `targetOs`: target operating system;
- `targetLang`: target language.

The zip contains:

```text
comparison_manifest.json
input_profile.json
metadata.json
source/**
target/**
fixtures/**              # optional
```

The Controller requires non-empty source and target trees, validates `input_profile.json`, and binds form identity to `comparison_manifest.json`. Conflicts return `400` before VM acquisition. An unavailable source runtime produces `SOURCE_BASELINE_RUNTIME_UNAVAILABLE` and `codeVerdict=inconclusive` without executing either artifact.

InputProfile 1.1 embeds a frozen `functionalProfile` and is carried by AgentRunRequest 1.1. The Controller checks its case identity and requested observation/comparison dimensions before VM execution. After both EvidenceBundles and ComparisonResult exist, it writes a supplemental tri-state assessment and an EvaluationReport 3.1 artifact reference; it does not change existing code or behavior verdicts. This first release supports complete structured stdout/stderr and exit-code assertions. Other required evidence dimensions remain inconclusive until their event-level oracles are implemented.

Submission returns `202` with `jobId` and `jobStatus=QUEUED`. Poll the state endpoint until a terminal status, then read the report and evidence endpoints for that same job ID.

## Persisted Artifacts

Each job is stored under `jobs_dir`:

```text
jobs/<jobId>/
  input.zip
  comparison_manifest.json
  input_profile.json
  metadata.json
  state.json
  controller.log
  evidence/source.json
  evidence/target.json
  comparison/result.json
  functional_assessment.json  # only when InputProfile 1.1 assessment completes
  evaluation_report.json
  evaluation_report.md
  workdir/
```

`evaluation_report.json` is authoritative. Markdown is generated only as a projection of the persisted JSON and comparison; it does not rescan the VM or derive another verdict. A job may have `codeVerdict=passed` while cleanup records `environmentStatus=contaminated` and `runnerStateAfter=QUARANTINED`.

## Configuration

Start the service with an explicit configuration file:

```powershell
$env:REMOTE_HOST_CONTROLLER_CONFIG="apps/remote-controller/remote_host_controller/configs/controller.yaml"
python -m remote_host_controller.serve
```

Essential Controller settings:

```yaml
server:
  host: "0.0.0.0"
  port: 8443

storage:
  jobs_dir: "../../../../.codeconvert-state/jobs"

runner:
  mode: "agent"

vm:
  provider: "vmware-workstation"
  profiles_path: "vm_profiles.yaml"
  startup_prepare: true
  cleanup_attempts: 3
  cleanup_retry_seconds: 5
  vmrun_path: "C:\\Program Files (x86)\\VMware\\VMware Workstation\\vmrun.exe"
  vmrun_password_env: "CODECONVERT_VMWARE_PASSWORD"
```

The enabled Windows profile declares the real VMX, snapshot, Agent endpoint, and supported languages:

```yaml
windows:
  enabled: true
  vm_name: "windows-eval"
  target_os: "windows"
  target_arch: "x64"
  supported_languages: ["python", "powershell", "c", "cpp", "go", "dotnet"]
  vmx_path: "D:\\Win11\\Windows 11 x64.vmx"
  snapshot: "CC-WinEval-RC2"
  agent_url: "http://192.168.195.128:9000"
  supports_snapshot_rollback: true
```

For encrypted VMs, store the password only in the remote host environment variable named by `vmrun_password_env`. Never put it in YAML, job input, reports, source control, or chat logs.

## Operations

The supported deployment route is the shared offline remote-stack ZIP. Copy the same ZIP to the Controller, Windows VM, and Linux VM; run only the local role entrypoint on each machine. The authoritative installation, legacy-cleanup, rollback, and acceptance procedure is [远程评估栈部署与回滚手册](../../../docs/development/%E8%BF%9C%E7%A8%8B%E8%AF%84%E4%BC%B0%E6%A0%88%E9%83%A8%E7%BD%B2%E4%B8%8E%E5%9B%9E%E6%BB%9A%E6%89%8B%E5%86%8C.md).

The packaged Controller defaults to `D:\CodeConvertRemote\Stack\Controller` and port `8443`. Installation requires explicit confirmation that no jobs are active, validates the real port loaded from `controller.yaml`, and refuses to clean unknown legacy content. Do not launch a second ad-hoc PowerShell Controller beside the scheduled task.

```powershell
Invoke-RestMethod http://127.0.0.1:8443/api/health | Format-List
Invoke-RestMethod http://127.0.0.1:8443/api/runners | ConvertTo-Json -Depth 8
```

Recover a quarantined Windows runner:

```powershell
Invoke-RestMethod `
  http://127.0.0.1:8443/api/runners/windows-vm-agent-x64/recover `
  -Method Post
```

Run harmless local tests without executing uploaded artifacts:

```powershell
pytest apps/remote-controller/remote_host_controller/tests -q
```

## Ownership Boundary

- VM Agent owns execution and raw observations.
- Controller owns job identity, VM lifecycle, persistence, comparison orchestration, and environment outcome.
- `evaluation_core` owns comparison and code-verdict derivation.
- `code-translator-mcp` owns conversion and repair decisions.

## Current Deployment Boundary

The local implementation now writes `EvaluationReport 3.0` for new jobs. A report groups canonical facts under `runs.source`, `runs.target`, and `outcome`. The Controller resolves source and target runners independently, prefers one compatible runner when possible, and otherwise performs the two roles sequentially on separate runners.

The Controller returns canonical JSON and a technical Markdown projection. It does not own the final user-facing narrative and does not ask Cline to derive a second verdict. Historical report 2.0 remains readable but is not written for new jobs. The frozen `/convert-test-batch` compatibility workflow is unchanged.

Windows/Linux remote execution has an accepted Phase 2.5 baseline, but a newly installed release is not accepted merely because its service starts. The component `/health.version` is `1.0.0`; the immutable release version is tracked separately. The Controller and Agents must share one `contractSetHash` and pass the read-only health check. The optional fixed harmless capsule is the packaged dynamic deployment acceptance input; ordinary red-team samples and converted artifacts remain remote-only and are never local deployment checks.

`verify-stack.ps1` accepts `-MacAgentUrl` to require matching macOS/x64 Agent health and a `READY/clean` macOS Runner with snapshot rollback. `-SubmitThreeSystemCapsules` submits fixed harmless Windows→Linux, Windows→macOS, and macOS→Linux comparisons through this Controller. Release `1.0.24` passed that real three-system acceptance with source/target evidence and cleanup; see the [scope and evidence record](../../../stages/03-质量收口与产品化/S14-scale-baseline/evidence/三系统评估接入范围与核对-2026-10-04.md). This acceptance does not establish conversion quality for ordinary artifacts.
