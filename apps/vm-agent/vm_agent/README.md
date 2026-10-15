# VM Agent

The VM Agent is a fixed execution and evidence service inside an evaluation VM. It is not an LLM agent: it does not call a model, translate code, repair code, compare source and target behavior, or decide the final verdict.

It only:

- creates an isolated per-run workspace;
- validates and writes the supplied files and fixtures;
- runs the requested build and execution commands with `shell=False` and timeouts;
- captures bounded stdout, stderr, exit, duration, filesystem changes, and the controlled process tree;
- returns one canonical `EvidenceBundle`.

## API

### `GET /health`

Returns Agent identity and evidence capabilities. `supportsAgentRun`, `supportsFilesystemEvidence`, and `supportsProcessEvidence` describe the implemented boundary. Registry and network collection remain unsupported.

### `POST /run`

Accepts the canonical camelCase `AgentRunRequest` defined by [agent-run-request.schema.json](../../../packages/evaluation-contracts/agent-run-request.schema.json). The request includes:

- immutable job, case, role, artifact, input-profile, runner, and baseline identity;
- selected role files using `contentBase64`;
- argv-based build and run commands;
- stdin, environment, timeout, and observation policy.

The Agent validates fixture digests, recomputes `inputProfileHash` and the role artifact-tree hash, applies the requested execution profile, and returns an `EvidenceBundle` defined by [evidence-bundle.schema.json](../../../packages/evaluation-contracts/evidence-bundle.schema.json). Snake-case request aliases and alternate execution routes are rejected.

InputProfile 1.1 carries a `functionalProfile` inside AgentRunRequest 1.1; it participates in the same identity hash. The Agent does not interpret or execute assertions. Controller/Evaluation Core produces the optional FunctionalAssessment after both sides return evidence.

For the artifact-tree hash, files are ordered by their relative POSIX path strings with case preserved, matching Controller staging on every host OS. Windows `Path` object ordering is case-insensitive and must not determine hash order; a mismatch is rejected before build or execution.

The evidence boundary is:

```text
build/run exit and launch status
bounded stdout and stderr with complete-stream digest/size
duration and timeout
policy-scoped workspace create/modify/delete/rename
launched root process and sampled descendants
typed diagnostics and collection limitations
```

On Windows, an explicitly addressed executable inside the current run workspace (for example `source/program.exe` or `.\program.exe`) is resolved to its contained absolute path before `Popen`. Bare commands continue to use PATH. This normalization is internal: commands remain argv arrays, `shell=False` remains mandatory, and paths that resolve outside the run workspace are not normalized.

Evidence ceilings are configured under `evidence` in `apps/vm-agent/vm_agent/configs/agent.yaml`: `max_output_bytes`, `max_observed_files`, `max_file_bytes`, and `max_snapshot_bytes`. Incomplete collection becomes `not-observed` with a typed diagnostic; it never becomes empty successful evidence.

The 2026-10-13 source revision adds advisory warnings for two complete stderr
signatures: `DOTNET_HOST_LOOKUP_FAILURE_REPORTED` and
`DRIVER_SYNTAX_ERROR_REPORTED`. They report text evidence requiring review,
without establishing output provenance or root cause, rewriting exit/streams,
changing observation status or repairing the runtime/driver. They do not alter
the existing verdict rules. This revision is not tested or deployed;
see [the verification scope](../../../docs/key-pitfalls-hardening-2026-10-13.md).

## Run

The supported deployment route is the shared offline remote-stack ZIP. Windows uses `install-agent-windows.ps1`; Linux uses `install-agent-linux.sh` and non-root `codeconvert-agent.service`; macOS/x64 uses `install-agent-macos.sh` and the `d9lab` LaunchAgent with user-managed CPython 3.12.10 and pinned uv 0.12.22. The [three-system acceptance record](../../../stages/03-质量收口与产品化/S14-scale-baseline/evidence/三系统评估接入范围与核对-2026-10-04.md) covers release 1.0.24. The older [deployment manual](../../../docs/development/%E8%BF%9C%E7%A8%8B%E8%AF%84%E4%BC%B0%E6%A0%88%E9%83%A8%E7%BD%B2%E4%B8%8E%E5%9B%9E%E6%BB%9A%E6%89%8B%E5%86%8C.md) is specific to historical release 1.0.12.

On the Intel macOS VM, run the role entrypoint from the verified, extracted ZIP as `d9lab` (without sudo). For a first install use `bash install-agent-macos.sh --dry-run` followed by `bash install-agent-macos.sh --confirm-no-active-jobs`. For a later immutable release use `bash install-agent-macos.sh --upgrade --dry-run` followed by `bash install-agent-macos.sh --upgrade --confirm-no-active-jobs`. The installer stages code and locked wheels offline, verifies the current LaunchAgent before upgrade, and restores its previous `current` link if the new Agent fails health checks. The Controller profile must point to a VMware snapshot taken after installation; a healthy Agent alone does not make the runner clean.

```powershell
$env:VM_AGENT_CONFIG="apps/vm-agent/vm_agent/configs/agent.yaml"
python -m vm_agent.serve
```

Inside the VM, bind to `0.0.0.0` and restrict port `9000` to the Controller host or host-only network:

```yaml
server:
  host: "0.0.0.0"
  port: 9000

storage:
  workspaces_dir: "../../../../.codeconvert-state/workspaces"
```

Relative paths are resolved from the configuration file directory.

## Safety

- Files are written only inside the per-run workspace.
- Absolute paths and traversal are rejected.
- Commands use argument arrays and `shell=False`.
- Build and execution are time-bounded.
- Evidence retention is byte- and count-bounded.
- The Agent should be reachable only from the Controller.

Harmless local tests may exercise generated fixtures and mock processes. Red-team samples and converted artifacts must run only through the evaluator sandbox.

## Current Deployment Boundary

The Agent health contract now declares its configured artifact languages so the Controller can validate source and target role capabilities before `/run`. The same Agent API serves either role; role selection and same-runner/dual-runner sequencing belong to the Controller.

Windows and Linux have accepted Phase 2.5 baselines. Release 1.0.24 additionally passed fixed harmless Windows→macOS and macOS→Linux comparison jobs with both role EvidenceBundles and clean snapshot recovery. Every newly deployed Agent release must be revalidated against the Controller. `/health` is authoritative for the installed OS, architecture, available languages, evidence dimensions, version, and `contractSetHash`. Local mock tests prove contracts and orchestration only; they never replace remote acceptance evidence for a new deployment.
