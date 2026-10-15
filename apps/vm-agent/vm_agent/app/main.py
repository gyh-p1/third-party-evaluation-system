import base64
import hashlib
import json
import locale
import logging
import os
import platform
import shlex
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from vm_agent.app.config import load_settings
from vm_agent.app.bounded_capture import communicate_bounded
from vm_agent.app.build_prerequisites import inspect_build_prerequisites
from vm_agent.app.command_resolution import resolve_workspace_executable
from vm_agent.app.filesystem_collector import snapshot_workspace
from vm_agent.app.observations import build_observations, reported_execution_diagnostics
from vm_agent.app.process_collector import run_with_process_evidence
from vm_agent.app.capabilities import detect_agent_capabilities, normalize_system_name
from evaluation_core.contract_manifest import build_contract_set_manifest


AGENT_VERSION = "1.0.0"
COLLECTOR_VERSION = "1.0.0"
LOGGER = logging.getLogger(__name__)
MAX_IDEMPOTENCY_CACHE_ENTRIES = 256


def create_app(
    workspaces_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    capability_detector: Callable[[tuple[str, ...]], dict[str, Any]] | None = None,
) -> FastAPI:
    settings = load_settings(config_path)
    resolved_workspaces_dir = Path(workspaces_dir) if workspaces_dir is not None else settings.workspaces_dir
    resolved_workspaces_dir.mkdir(parents=True, exist_ok=True)
    capabilities = (capability_detector or detect_agent_capabilities)(settings.languages)
    contract_set_hash = build_contract_set_manifest()["contractSetHash"]
    from evaluation_core.implementation_identity import implementation_identity
    startup_identity = implementation_identity("vmAgent", Path(__file__).resolve().parents[1])

    app = FastAPI(title="CodeConvert VM Agent", version=AGENT_VERSION)
    app.state.workspaces_dir = resolved_workspaces_dir
    idempotency_cache: dict[str, tuple[str, dict[str, Any]]] = {}

    @app.exception_handler(Exception)
    async def unexpected_execution_error(_request: Request, exc: Exception) -> JSONResponse:
        LOGGER.error(
            "Unhandled VM Agent execution error",
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "error": "AGENT_EXECUTION_ERROR",
                    "reason": _sanitized_error_reason(exc, resolved_workspaces_dir),
                }
            },
        )

    @app.get("/health")
    def health() -> dict:
        current = implementation_identity("vmAgent", Path(__file__).resolve().parents[1])
        return {
            "status": "ok",
            "version": AGENT_VERSION,
            "implementationIdentity": {**startup_identity, "restartRequired": not current["available"] or current != startup_identity},
            "contractSetHash": contract_set_hash,
            "supportedEvaluationModes": ["build-and-run", "build-only"],
            "os": capabilities["os"],
            "arch": capabilities["arch"],
            "languages": list(capabilities["languages"]),
            "supportedEvidenceDimensions": list(
                capabilities["supportedEvidenceDimensions"]
            ),
        }

    @app.post("/run")
    def run_job(request_payload: Any = Body(...)) -> dict:
        from evaluation_core.evaluation_contracts import (
            EvaluationContractError,
            validate_evaluation_contract,
        )

        try:
            payload = validate_evaluation_contract(request_payload)
        except EvaluationContractError as exc:
            _invalid_package(str(exc))
        run_id = payload.get("runId")
        request_hash = _canonical_request_hash(payload)
        if isinstance(run_id, str):
            cached = idempotency_cache.get(run_id)
            if cached is not None:
                cached_request_hash, cached_bundle = cached
                if cached_request_hash != request_hash:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "error": "RUN_ID_CONFLICT",
                            "reason": "runId was already used for a different request",
                        },
                    )
                return cached_bundle
        current_identity = implementation_identity("vmAgent", Path(__file__).resolve().parents[1])
        if not current_identity["available"] or current_identity != startup_identity:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "AGENT_IMPLEMENTATION_CHANGED_RESTART_REQUIRED",
                    "reason": "Agent product files changed after startup; restart before accepting new runs",
                },
            )
        job_id = _require_text(payload, "jobId")
        case_id = payload.get("caseId") or job_id
        if not isinstance(case_id, str) or not case_id:
            raise HTTPException(status_code=400, detail="caseId is required")
        run_role = _require_text(payload, "runRole")
        if run_role not in {"source", "target"}:
            raise HTTPException(status_code=400, detail="runRole must be source or target")
        manifest = payload.get("manifest")
        if not isinstance(manifest, dict):
            raise HTTPException(status_code=400, detail="manifest is required")
        build_only = manifest.get("evaluationMode") == "build-only"

        phase_events: list[dict] = []
        collector_diagnostics: list[dict] = []
        input_profile = payload.get("inputProfile") or {}
        if not isinstance(input_profile, dict):
            raise HTTPException(status_code=400, detail="inputProfile must be an object")

        baseline_reference = payload.get("baselineReference")
        runtime_context = payload.get("runtime")
        if baseline_reference is not None and not isinstance(baseline_reference, dict):
            raise HTTPException(status_code=400, detail="baselineReference must be an object")
        if runtime_context is not None and not isinstance(runtime_context, dict):
            raise HTTPException(status_code=400, detail="runtime must be an object")

        workspace = _create_workspace(resolved_workspaces_dir, f"{job_id}/{run_role}")
        _write_files(workspace, payload.get("files") or [])
        _verify_fixtures(workspace, input_profile.get("fixtures") or [])
        _verify_request_identity(
            workspace=workspace,
            input_profile=input_profile,
            baseline_reference=baseline_reference,
            runtime_context=runtime_context,
        )
        observation_policy = input_profile.get("observationPolicy") or {}
        dimensions = set() if build_only else set(observation_policy.get("dimensions") or ["output"])
        process_result: dict[str, Any] | None = None
        execution_result: dict[str, Any] | None = None
        filesystem_before = None
        filesystem_initial_error = False
        if "filesystem" in dimensions:
            try:
                filesystem_before = snapshot_workspace(
                    workspace,
                    include=observation_policy.get("filesystemInclude") or ["**/*"],
                    exclude=observation_policy.get("filesystemExclude") or [],
                    max_observed_files=settings.max_observed_files,
                    max_file_bytes=settings.max_file_bytes,
                    max_snapshot_bytes=settings.max_snapshot_bytes,
                )
            except (OSError, ValueError) as exc:
                filesystem_initial_error = True
                collector_diagnostics.append({
                    "code": "FILESYSTEM_COLLECTOR_FAILED",
                    "severity": "error",
                    "dimension": "filesystem",
                    "message": str(exc),
                })

        def respond(build: dict, execution: dict) -> dict:
            if build_only:
                observations = {
                    name: {"status": "not-applicable", "events": [],
                           "limitations": ["behavior not evaluated in build-only mode"]}
                    for name in ("output", "filesystem", "processes", "registry", "network")
                }
                diagnostics = list(collector_diagnostics)
                diagnostics.append({
                    "code": "BUILD_ONLY_EXECUTION_SKIPPED", "severity": "info",
                    "dimension": None, "message": "Sample execution and behavior collection were not requested.",
                })
            else:
                observations, diagnostics = build_observations(
                    workspace=workspace,
                    dimensions=dimensions,
                    filesystem_before=filesystem_before,
                    observation_policy=observation_policy,
                    initial_diagnostics=collector_diagnostics,
                    process_result=process_result,
                    execution_result=execution_result,
                    filesystem_initial_error=filesystem_initial_error,
                    max_observed_files=settings.max_observed_files,
                    max_file_bytes=settings.max_file_bytes,
                    max_snapshot_bytes=settings.max_snapshot_bytes,
                    snapshotter=snapshot_workspace,
                )
            result = _evidence_response(
                job_id, case_id, run_role, build, execution,
                diagnostics, observations,
                baseline_reference=baseline_reference,
                runtime_context=runtime_context,
                workspace=workspace,
            )
            if isinstance(run_id, str):
                if len(idempotency_cache) >= MAX_IDEMPOTENCY_CACHE_ENTRIES:
                    idempotency_cache.pop(next(iter(idempotency_cache)))
                idempotency_cache[run_id] = (request_hash, result)
            return result

        timeout_seconds = int(
            manifest.get("timeoutSeconds") or input_profile.get("timeoutSeconds") or 20
        )
        execution_cwd = _resolve_execution_cwd(
            workspace, input_profile.get("workingDirectory") or "workspace"
        )

        build_command = manifest.get("buildCommand")
        if build_command:
            # Detect undeclared build prerequisites before running the verbatim
            # contract command. Findings are advisory: the build still runs so
            # real compiler diagnostics are preserved, but a missing build shell
            # no longer looks like a translation defect.
            try:
                prerequisite_findings = [
                    finding.to_dict()
                    for finding in inspect_build_prerequisites(
                        workspace,
                        build_command=build_command,
                        target_os=str(runtime_context.get("os") or "")
                        if isinstance(runtime_context, dict)
                        else "",
                    )
                ]
            except Exception as exc:  # noqa: BLE001 - preflight must never break a run
                prerequisite_findings = [
                    {
                        "code": "BUILD_PREREQUISITE_PREFLIGHT_FAILED",
                        "severity": "warning",
                        "dimension": None,
                        "message": "build-prerequisite preflight could not complete",
                        "detail": {"error": str(exc)},
                    }
                ]
            collector_diagnostics.extend(prerequisite_findings)

            build_start = _utc_now()
            build_raw = _run_command(
                build_command, cwd=execution_cwd, timeout_seconds=timeout_seconds,
                environment=input_profile.get("environment") or {},
                max_output_bytes=settings.max_output_bytes,
            )
            build_end = _utc_now()
            phase_events.append({"phase": "BUILDING_" + run_role.upper(), "startedAt": build_start, "endedAt": build_end})

            if build_raw.get("timed_out"):
                execution = _evidence_execution(status="blocked", exit_code=None, duration_ms=0, timed_out=False,
                                           stdout="", stderr="build timed out")
                build = _evidence_build(build_raw, status="failed")
                return respond(build, execution)

            if not build_raw["success"]:
                execution = _evidence_execution(status="blocked", exit_code=None, duration_ms=0, timed_out=False,
                                           stdout="", stderr="build failed")
                build = _evidence_build(build_raw, status="failed")
                return respond(build, execution)

            build = _evidence_build(build_raw, status="completed")
        else:
            build_start = _utc_now()
            build_end = _utc_now()
            phase_events.append({"phase": "BUILDING_" + run_role.upper(), "startedAt": build_start, "endedAt": build_end})
            build = _evidence_build(_successful_skipped_step(), status="completed")

        if build_only:
            execution = _evidence_execution(
                status="unavailable", exit_code=None, duration_ms=0, timed_out=False,
                stdout="", stderr="",
            )
            return respond(build, execution)

        run_command = manifest.get("runCommand")
        if not run_command:
            execution = _evidence_execution(status="blocked", exit_code=None, duration_ms=0, timed_out=False,
                                       stdout="", stderr="run_command is required")
            return respond(build, execution)

        run_start = _utc_now()
        run_args = _command_args(run_command) + list(input_profile.get("argv") or [])
        if "processes" in dimensions:
            process_result = run_with_process_evidence(
                run_args,
                cwd=execution_cwd,
                timeout_seconds=timeout_seconds,
                environment=input_profile.get("environment") or {},
                stdin_text=input_profile.get("stdin"),
                max_output_bytes=settings.max_output_bytes,
            )
            run_raw = process_result
        else:
            run_raw = _run_command(
                run_args,
                cwd=execution_cwd,
                timeout_seconds=timeout_seconds,
                environment=input_profile.get("environment") or {},
                stdin_text=input_profile.get("stdin"),
                max_output_bytes=settings.max_output_bytes,
            )
        execution_result = run_raw
        collector_diagnostics.extend(reported_execution_diagnostics(
            run_raw,
            artifact_language=str((baseline_reference or {}).get("artifactLanguage") or ""),
            run_args=run_args,
            cwd=execution_cwd,
        ))
        run_end = _utc_now()
        phase_events.append({"phase": "RUNNING_" + run_role.upper(), "startedAt": run_start, "endedAt": run_end})

        timed_out = run_raw.get("timed_out", False)
        if timed_out:
            exec_status = "timed-out"
        elif not run_raw["success"] and run_raw.get("exit_code") is None:
            exec_status = "launch-failed"
        else:
            exec_status = "completed"

        execution = _evidence_execution(
            status=exec_status,
            exit_code=run_raw.get("exit_code"),
            duration_ms=run_raw.get("duration_ms", 0),
            timed_out=timed_out,
            stdout=run_raw.get("stdout", ""),
            stderr=run_raw.get("stderr", ""),
            stdout_digest=run_raw.get("stdout_digest"),
            stdout_size_bytes=run_raw.get("stdout_size_bytes"),
            stdout_truncated=run_raw.get("stdout_truncated", False),
            stderr_digest=run_raw.get("stderr_digest"),
            stderr_size_bytes=run_raw.get("stderr_size_bytes"),
            stderr_truncated=run_raw.get("stderr_truncated", False),
        )

        return respond(build, execution)

    return app


app = create_app(config_path=os.environ.get("VM_AGENT_CONFIG"))


# Request and execution helpers


def _require_text(payload: dict[str, Any], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=400, detail=f"{field} is required")
    return value


def _canonical_request_hash(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(serialized).hexdigest()}"


def _create_workspace(root: Path, job_id: str) -> Path:
    workspace = (root / job_id).resolve()
    root_resolved = root.resolve()
    if root_resolved != workspace and root_resolved not in workspace.parents:
        raise HTTPException(status_code=400, detail="invalid job_id")
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def _write_files(
    workspace: Path,
    files: list[Any],
) -> None:
    if not isinstance(files, list):
        _invalid_package("files must be a list")
    for item in files:
        if not isinstance(item, dict):
            _invalid_package("file entry must be an object")
        relative_path = _require_text(item, "path")
        target_path = (workspace / relative_path).resolve()
        if workspace != target_path and workspace not in target_path.parents:
            _invalid_package("unsafe file path")
        encoded_content = item.get("contentBase64")
        if not isinstance(encoded_content, str) or not encoded_content:
            _invalid_package("contentBase64 is required")
        try:
            content = base64.b64decode(encoded_content.encode("ascii"), validate=True)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail={"error": "INVALID_PACKAGE", "reason": "invalid file contentBase64"},
            ) from exc
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(content)


def _verify_fixtures(workspace: Path, fixtures: list[Any]) -> None:
    if not isinstance(fixtures, list):
        _invalid_package("fixtures must be a list")
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            _invalid_package("fixture entry must be an object")
        relative_path = _require_text(fixture, "relativePath")
        path = (workspace / relative_path).resolve()
        if workspace != path and workspace not in path.parents:
            _invalid_package("unsafe fixture path")
        if not path.is_file():
            _invalid_package(f"fixture is missing: {relative_path}")
        content = path.read_bytes()
        digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        if digest != fixture.get("contentDigest") or len(content) != fixture.get("sizeBytes"):
            _invalid_package(f"fixture integrity check failed: {relative_path}")


def _resolve_execution_cwd(workspace: Path, configured: str) -> Path:
    if configured in {"workspace", "."}:
        return workspace
    candidate = (workspace / configured).resolve()
    if workspace not in candidate.parents or not candidate.is_dir():
        _invalid_package("workingDirectory must reference an existing workspace directory")
    return candidate


def _run_command(
    command: Any,
    *,
    cwd: Path,
    timeout_seconds: int,
    environment: dict[str, str] | None = None,
    stdin_text: str | None = None,
    max_output_bytes: int = 1024 * 1024,
) -> dict:
    args = _command_args(command)
    args = resolve_workspace_executable(args, cwd=cwd)
    start = time.perf_counter()
    try:
        process = subprocess.Popen(
            args,
            cwd=str(cwd),
            stdin=subprocess.PIPE if stdin_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env={**os.environ, **(environment or {})},
        )
        stdout, stderr, timed_out = communicate_bounded(
            process,
            input_bytes=stdin_text.encode("utf-8") if stdin_text is not None else None,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            terminate=process.kill,
        )
        duration_ms = int((time.perf_counter() - start) * 1000)
        return {
            "success": process.returncode == 0 and not timed_out,
            "exit_code": None if timed_out else process.returncode,
            "stdout": _decode_process_output(stdout.content),
            "stderr": _decode_process_output(stderr.content) or ("command timed out" if timed_out else ""),
            "duration_ms": duration_ms,
            "timed_out": timed_out,
            "stdout_digest": stdout.digest,
            "stdout_size_bytes": stdout.size_bytes,
            "stdout_truncated": stdout.truncated,
            "stdout_capture_complete": stdout.complete,
            "stderr_digest": stderr.digest,
            "stderr_size_bytes": stderr.size_bytes,
            "stderr_truncated": stderr.truncated,
            "stderr_capture_complete": stderr.complete,
        }
    except OSError as exc:
        duration_ms = int((time.perf_counter() - start) * 1000)
        return {
            "success": False,
            "exit_code": None,
            "stdout": "",
            "stderr": str(exc),
            "duration_ms": duration_ms,
            "launch_failed": True,
        }


def _decode_process_output(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _normalize_newlines(value)
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            return _normalize_newlines(value.decode(encoding))
        except UnicodeDecodeError:
            continue
    return _normalize_newlines(value.decode("utf-8", errors="replace"))


def _normalize_newlines(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _command_args(command: Any) -> list[str]:
    if isinstance(command, list) and all(isinstance(item, str) for item in command):
        return command
    if isinstance(command, str):
        return shlex.split(command, posix=platform.system() != "Windows")
    raise HTTPException(status_code=400, detail="command must be a string or string list")


def _successful_skipped_step() -> dict:
    return {
        "success": True,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "duration_ms": 0,
    }


def _invalid_package(reason: str) -> None:
    raise HTTPException(
        status_code=400,
        detail={"error": "INVALID_PACKAGE", "reason": reason},
    )


def _sanitized_error_reason(exc: Exception, workspaces_dir: Path) -> str:
    reason = f"{type(exc).__name__}: {exc}".replace("\r", " ").replace("\n", " ")
    workspace_text = str(workspaces_dir.resolve())
    for candidate in {workspace_text, workspace_text.replace("\\", "/")}:
        reason = reason.replace(candidate, "<workspaces>")
    return reason[:512]


# Evidence bundle helpers


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _evidence_build(raw: dict, *, status: str) -> dict:
    return {
        "status": status,
        "exitCode": raw.get("exit_code"),
        "durationMs": raw.get("duration_ms", 0),
        "stdout": raw.get("stdout", ""),
        "stderr": raw.get("stderr", ""),
        "stdoutDigest": raw.get("stdout_digest"),
        "stdoutSizeBytes": raw.get("stdout_size_bytes"),
        "stdoutTruncated": raw.get("stdout_truncated", False),
        "stderrDigest": raw.get("stderr_digest"),
        "stderrSizeBytes": raw.get("stderr_size_bytes"),
        "stderrTruncated": raw.get("stderr_truncated", False),
    }


def _evidence_execution(
    *,
    status: str,
    exit_code: int | None,
    duration_ms: int,
    timed_out: bool,
    stdout: str,
    stderr: str,
    stdout_digest: str | None = None,
    stdout_size_bytes: int | None = None,
    stdout_truncated: bool = False,
    stderr_digest: str | None = None,
    stderr_size_bytes: int | None = None,
    stderr_truncated: bool = False,
) -> dict:
    return {
        "status": status,
        "exitCode": exit_code,
        "durationMs": duration_ms,
        "timedOut": timed_out,
        "stdout": stdout,
        "stderr": stderr,
        "stdoutDigest": stdout_digest,
        "stdoutSizeBytes": stdout_size_bytes,
        "stdoutTruncated": stdout_truncated,
        "stderrDigest": stderr_digest,
        "stderrSizeBytes": stderr_size_bytes,
        "stderrTruncated": stderr_truncated,
    }


def _evidence_response(
    job_id: str,
    case_id: str,
    run_role: str,
    build: dict,
    execution: dict,
    collector_diagnostics: list[dict],
    observations: dict[str, dict[str, Any]],
    *,
    baseline_reference: dict[str, Any] | None,
    runtime_context: dict[str, Any] | None,
    workspace: Path,
) -> dict:
    from evaluation_core.baseline_reference_builder import build_baseline_reference
    from evaluation_core.evidence_builder import (
        build_validated_evidence_bundle,
        build_stream_evidence,
    )

    runtime_source = dict(runtime_context or {})
    normalized_arch = _normalize_arch(runtime_source.get("arch") or platform.machine())
    runtime = {
        "os": normalize_system_name(runtime_source.get("os") or platform.system()),
        "arch": normalized_arch,
        "snapshot": str(runtime_source.get("snapshot") or "unmanaged"),
        "selectedRunner": str(runtime_source.get("selectedRunner") or "unmanaged-agent"),
        "agentVersion": AGENT_VERSION,
        "workspaceRef": f"workspace/{run_role}",
    }

    if baseline_reference is None:
        empty_digest = f"sha256:{hashlib.sha256(b'').hexdigest()}"
        baseline = build_baseline_reference(
            artifact_hash=_workspace_digest(workspace),
            input_profile_hash=empty_digest,
            artifact_language="unknown",
            os=runtime["os"],
            arch=runtime["arch"],
            snapshot=runtime["snapshot"],
            toolchain_fingerprint={},
            collector_version=COLLECTOR_VERSION,
            agent_version=AGENT_VERSION,
        )
    else:
        baseline = dict(baseline_reference)
        baseline["collectorVersion"] = COLLECTOR_VERSION
        baseline["agentVersion"] = AGENT_VERSION

    if (
        baseline.get("os") != runtime["os"]
        or baseline.get("arch") != runtime["arch"]
        or baseline.get("snapshot") != runtime["snapshot"]
    ):
        raise HTTPException(
            status_code=400,
            detail="baselineReference identity does not match runtime",
        )

    canonical_build = {
        "status": build.get("status", "unavailable"),
        "exitCode": build.get("exitCode"),
        "durationMs": build.get("durationMs", 0),
        "stdout": _bounded_stream_evidence(build, "stdout", build_stream_evidence),
        "stderr": _bounded_stream_evidence(build, "stderr", build_stream_evidence),
    }
    canonical_execution = {
        "status": execution.get("status", "unavailable"),
        "exitCode": execution.get("exitCode"),
        "durationMs": execution.get("durationMs", 0),
        "timedOut": execution.get("timedOut", False),
        "stdout": _bounded_stream_evidence(execution, "stdout", build_stream_evidence),
        "stderr": _bounded_stream_evidence(execution, "stderr", build_stream_evidence),
    }
    return build_validated_evidence_bundle(
        job_id=job_id,
        case_id=case_id,
        run_role=run_role,
        input_profile_hash=baseline["inputProfileHash"],
        baseline_reference=baseline,
        runtime=runtime,
        build=canonical_build,
        execution=canonical_execution,
        observations=observations,
        collector_diagnostics=collector_diagnostics,
        created_at=_utc_now(),
    )


def _normalize_arch(value: Any) -> str:
    normalized = str(value).lower()
    return {
        "amd64": "x64",
        "x86_64": "x64",
        "i386": "x86",
        "i686": "x86",
        "aarch64": "arm64",
    }.get(normalized, normalized)


def _bounded_stream_evidence(
    step: dict[str, Any],
    stream_name: str,
    builder: Any,
) -> dict[str, Any]:
    text = step.get(stream_name, "")
    truncated = bool(step.get(f"{stream_name}Truncated", False))
    evidence = builder(text, truncated=truncated)
    digest = step.get(f"{stream_name}Digest")
    size_bytes = step.get(f"{stream_name}SizeBytes")
    if digest and isinstance(size_bytes, int) and (size_bytes > 0 or not text):
        evidence["digest"] = digest
        evidence["sizeBytes"] = size_bytes
    return evidence


def _workspace_digest(
    workspace: Path,
    *,
    excluded_paths: set[str] | None = None,
) -> str:
    digest = hashlib.sha256()
    excluded = excluded_paths or set()
    for path in sorted(
        (candidate for candidate in workspace.rglob("*") if candidate.is_file()),
        key=lambda candidate: candidate.relative_to(workspace).as_posix(),
    ):
        relative_text = path.relative_to(workspace).as_posix()
        if relative_text in excluded:
            continue
        relative = relative_text.encode("utf-8")
        content = path.read_bytes()
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return f"sha256:{digest.hexdigest()}"


def _verify_request_identity(
    *,
    workspace: Path,
    input_profile: dict[str, Any],
    baseline_reference: dict[str, Any],
    runtime_context: dict[str, Any],
) -> None:
    from evaluation_core.input_profile_builder import compute_input_profile_hash

    fixture_paths = {
        str(fixture.get("relativePath"))
        for fixture in input_profile.get("fixtures") or []
        if fixture.get("relativePath")
    }
    expected_profile_hash = compute_input_profile_hash(input_profile)
    if baseline_reference.get("inputProfileHash") != expected_profile_hash:
        _invalid_package("baselineReference inputProfileHash does not match inputProfile")
    expected_artifact_hash = _workspace_digest(workspace, excluded_paths=fixture_paths)
    if baseline_reference.get("artifactHash") != expected_artifact_hash:
        _invalid_package("baselineReference artifactHash does not match uploaded artifact")
    for field in ("os", "arch", "snapshot"):
        if baseline_reference.get(field) != runtime_context.get(field):
            _invalid_package(f"baselineReference {field} does not match runtime")
    actual_os = normalize_system_name(platform.system())
    actual_arch = _normalize_arch(platform.machine())
    if runtime_context.get("os") != actual_os or runtime_context.get("arch") != actual_arch:
        _invalid_package(
            "requested runtime does not match the VM Agent host: "
            f"requested {runtime_context.get('os')}/{runtime_context.get('arch')}, "
            f"agent is {actual_os}/{actual_arch}"
        )
