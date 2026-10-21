from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.runner_resolver import (
    RoleRuntimeRequirement,
    normalize_arch,
    normalize_language,
    normalize_os,
)


AGENT_REQUEST_GRACE_SECONDS = 60.0


class AgentUnavailableError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool,
        diagnostics: Mapping[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        # Structured, non-secret facts about the failure. Callers surface this
        # to operators so a mismatch can be diagnosed without re-probing every
        # agent by hand. Never put URLs, tokens, config bodies or raw response
        # payloads in here.
        self.diagnostics: dict[str, Any] = dict(diagnostics or {})


def _mismatch_diagnostics(
    profile: RunnerProfile,
    health: Mapping[str, Any],
    expected_contract_set_hash: str,
) -> dict[str, Any]:
    actual = health.get("contractSetHash")
    return {
        "runnerId": profile.id,
        "expectedContractSetHash": expected_contract_set_hash or None,
        "actualContractSetHash": actual if isinstance(actual, str) else None,
        "checkPhase": "live_identity",
        "reasonCode": "CONTRACT_MISMATCH",
        "checkedAt": _utc_now_iso(),
    }


def _utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def validate_live_identity(
    profile: RunnerProfile,
    health: Mapping[str, Any],
    *,
    expected_contract_set_hash: str,
) -> None:
    if health.get("status") != "ok":
        raise AgentUnavailableError(
            "agent health status is not ok",
            code="AGENT_UNAVAILABLE",
            retryable=True,
            diagnostics={
                "runnerId": profile.id,
                "checkPhase": "live_identity",
                "reasonCode": "AGENT_UNAVAILABLE",
                "checkedAt": _utc_now_iso(),
            },
        )
    if health.get("contractSetHash") != expected_contract_set_hash:
        raise AgentUnavailableError(
            "Agent contract set does not match Controller contract set",
            code="CONTRACT_MISMATCH",
            retryable=False,
            diagnostics=_mismatch_diagnostics(
                profile, health, expected_contract_set_hash
            ),
        )
    if not isinstance(health.get("version"), str) or not health["version"]:
        raise AgentUnavailableError(
            "Agent health version is missing",
            code="INVALID_EVIDENCE",
            retryable=False,
        )

    try:
        actual_os = normalize_os(str(health.get("os") or ""))
        actual_arch = normalize_arch(str(health.get("arch") or ""))
        profile_os = normalize_os(profile.os)
        profile_arch = normalize_arch(profile.arch)
    except ValueError as exc:
        raise AgentUnavailableError(
            f"Agent health identity is invalid: {exc}",
            code="INVALID_EVIDENCE",
            retryable=False,
        ) from exc
    if actual_os != profile_os or actual_arch != profile_arch:
        raise AgentUnavailableError(
            "live runtime does not match runner profile",
            code="RUNTIME_UNAVAILABLE",
            retryable=False,
        )


def validate_live_capabilities(
    profile: RunnerProfile,
    requirement: RoleRuntimeRequirement,
    health: Mapping[str, Any],
    *,
    expected_contract_set_hash: str,
) -> None:
    validate_live_identity(
        profile,
        health,
        expected_contract_set_hash=expected_contract_set_hash,
    )

    try:
        actual_os = normalize_os(str(health.get("os") or ""))
        actual_arch = normalize_arch(str(health.get("arch") or ""))
    except ValueError as exc:
        raise AgentUnavailableError(
            f"Agent health identity is invalid: {exc}",
            code="INVALID_EVIDENCE",
            retryable=False,
        ) from exc
    if actual_os != requirement.os or actual_arch != requirement.arch:
        raise AgentUnavailableError(
            "live runtime does not match role requirement",
            code="RUNTIME_UNAVAILABLE",
            retryable=False,
        )

    languages_value = health.get("languages")
    dimensions_value = health.get("supportedEvidenceDimensions")
    if (
        not isinstance(languages_value, list)
        or not all(isinstance(value, str) and value for value in languages_value)
        or not isinstance(dimensions_value, list)
        or not all(isinstance(value, str) and value for value in dimensions_value)
    ):
        raise AgentUnavailableError(
            "Agent health capability lists are invalid",
            code="INVALID_EVIDENCE",
            retryable=False,
        )
    languages = {normalize_language(str(value)) for value in languages_value}
    if requirement.artifact_language not in languages:
        raise AgentUnavailableError(
            "artifact language is unavailable on Agent",
            code="RUNTIME_UNAVAILABLE",
            retryable=False,
        )

    formal_dimensions = {"output", "filesystem", "processes"}
    supported_dimensions = set(dimensions_value)
    invalid_dimensions = sorted(
        (set(requirement.evidence_dimensions) | supported_dimensions)
        - formal_dimensions
    )
    if invalid_dimensions:
        raise AgentUnavailableError(
            "evidence dimensions are outside the current release scope: "
            + ",".join(invalid_dimensions),
            code="INVALID_EVIDENCE",
            retryable=False,
        )
    missing = sorted(
        dimension
        for dimension in requirement.evidence_dimensions
        if dimension not in supported_dimensions
    )
    if missing:
        raise AgentUnavailableError(
            "required evidence dimensions are unavailable: " + ",".join(missing),
            code="RUNTIME_UNAVAILABLE",
            retryable=False,
        )


class AgentClient:
    def __init__(
        self,
        *,
        timeout_seconds: float = 30,
        health_attempts: int = 3,
        health_retry_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._timeout = timeout_seconds
        self._health_attempts = max(1, int(health_attempts))
        self._health_retry_seconds = max(0.0, float(health_retry_seconds))
        self._sleep = sleep

    def get_capabilities(self, agent_url: str | None) -> dict[str, Any]:
        if not agent_url:
            raise AgentUnavailableError(
                "agent_url is not configured",
                code="AGENT_UNAVAILABLE",
                retryable=False,
            )
        health_url = f"{agent_url.rstrip('/')}/health"
        last_error: AgentUnavailableError | None = None
        for attempt in range(1, self._health_attempts + 1):
            try:
                response = httpx.get(health_url, timeout=self._timeout)
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise AgentUnavailableError(
                        "agent health response must be an object",
                        code="INVALID_EVIDENCE",
                        retryable=False,
                    )
                return payload
            except httpx.HTTPStatusError as exc:
                retryable = exc.response.status_code >= 500
                last_error = AgentUnavailableError(
                    f"agent health check returned HTTP {exc.response.status_code}",
                    code="AGENT_UNAVAILABLE",
                    retryable=retryable,
                )
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                last_error = AgentUnavailableError(
                    f"agent health check failed: {exc}",
                    code="AGENT_UNAVAILABLE",
                    retryable=True,
                )
            except httpx.HTTPError as exc:
                last_error = AgentUnavailableError(
                    f"agent health check failed: {exc}",
                    code="AGENT_UNAVAILABLE",
                    retryable=False,
                )
            except (TypeError, ValueError) as exc:
                raise AgentUnavailableError(
                    f"agent health returned invalid JSON: {exc}",
                    code="INVALID_EVIDENCE",
                    retryable=False,
                ) from exc

            assert last_error is not None
            if not last_error.retryable or attempt == self._health_attempts:
                raise last_error
            self._sleep(self._health_retry_seconds)
        raise RuntimeError("unreachable Agent health retry state")

    def health(self, agent_url: str) -> dict[str, Any]:
        capabilities = self.get_capabilities(agent_url.rstrip("/"))
        if capabilities.get("status") != "ok":
            raise AgentUnavailableError(
                "agent health check failed",
                code="AGENT_UNAVAILABLE",
                retryable=True,
            )
        return capabilities

    def run(
        self,
        *,
        job_id: str,
        case_id: str | None = None,
        job_dir: str,
        manifest: dict[str, Any],
        run_role: str,
        artifact_language: str = "unknown",
        runner_profile: RunnerProfile,
    ) -> dict[str, Any]:
        from remote_host_controller.app.core.atomic_io import atomic_write_text
        job_path = Path(job_dir)
        call_record = {"schemaVersion": "1.0", "kind": "codeconvert-agent-call-record", "jobId": job_id,
            "caseId": case_id or job_id, "runRole": run_role, "status": "PREPARING", "httpStatus": None,
            "responseBodyRef": None, "errorType": None, "updatedAt": _utc_now_iso()}

        def record_call(**facts: Any) -> None:
            call_record.update(facts, updatedAt=_utc_now_iso())
            atomic_write_text(job_path / "evidence" / (run_role + "-call.json"), json.dumps(call_record, ensure_ascii=False, indent=2))

        record_call()
        agent_url = runner_profile.agent_url
        if not agent_url:
            raise AgentUnavailableError(
                "agent_url is not configured",
                code="AGENT_UNAVAILABLE",
                retryable=False,
            )
        from evaluation_core.baseline_reference_builder import build_baseline_reference
        from evaluation_core.input_profile_builder import compute_input_profile_hash

        from remote_host_controller.app.services.job_staging import (
            role_staging_hash,
            verify_staging_manifest,
        )

        staging_manifest = verify_staging_manifest(job_path)
        input_profile = _load_input_profile(job_path)
        input_profile_hash = compute_input_profile_hash(input_profile)
        artifact_hash = role_staging_hash(staging_manifest, run_role)
        resolved_case_id = case_id or job_id
        snapshot = runner_profile.snapshot or "unmanaged"
        baseline_reference = build_baseline_reference(
            artifact_hash=artifact_hash,
            input_profile_hash=input_profile_hash,
            artifact_language=artifact_language,
            os=runner_profile.os,
            arch=runner_profile.arch,
            snapshot=snapshot,
            toolchain_fingerprint={},
            collector_version="0.0.0",
            agent_version="0.0.0",
        )
        files = _load_role_files(job_path, run_role, input_profile)
        verified_manifest = verify_staging_manifest(job_path, staging_manifest)
        if role_staging_hash(verified_manifest, run_role) != artifact_hash:
            from remote_host_controller.app.services.job_staging import StagingIntegrityError

            raise StagingIntegrityError("role staging hash changed before Agent request")
        payload = {
            "schemaVersion": "1.3" if any(name in manifest for name in ("buildTimeoutSeconds", "runTimeoutSeconds", "captureRawOutput", "buildValidation")) else "1.2" if manifest.get("evaluationMode") == "build-only" else (
                "1.1" if input_profile.get("schemaVersion") == "1.1" else "1.0"
            ),
            "kind": "codeconvert-agent-run-request",
            "jobId": job_id,
            "caseId": resolved_case_id,
            "runRole": run_role,
            "runId": f"{job_id}:{run_role}:{artifact_hash}",
            "manifest": _canonical_manifest(manifest),
            "files": files,
            "inputProfile": input_profile,
            "baselineReference": baseline_reference,
            "runtime": {
                "os": runner_profile.os,
                "arch": runner_profile.arch,
                "snapshot": snapshot,
                "selectedRunner": runner_profile.id,
            },
        }
        from evaluation_core.evaluation_contracts import (
            EvaluationContractError,
            validate_evaluation_contract,
        )
        try:
            payload = validate_evaluation_contract(payload)
        except EvaluationContractError as exc:
            raise AgentUnavailableError(
                f"invalid AgentRunRequest: {exc}",
                code="INVALID_EVIDENCE",
                retryable=False,
            ) from exc
        request_path = job_path / "evidence" / (run_role + "-request.json")
        atomic_write_text(request_path, json.dumps(payload, ensure_ascii=False, indent=2))
        if json.loads(request_path.read_text(encoding="utf-8")) != payload:
            raise ValueError("Agent request failed read-back")
        try:
            request_timeout = _agent_request_timeout_seconds(
                configured_timeout=self._timeout,
                manifest=payload["manifest"],
                input_profile=payload["inputProfile"],
            )
            record_call(status="SENDING")
            resp = httpx.post(
                f"{agent_url}/run",
                json=payload,
                timeout=request_timeout,
            )
            if isinstance(getattr(resp, "content", None), bytes):
                (job_path / "evidence" / (run_role + "-response.body")).write_bytes(resp.content)
            record_call(status="RESPONSE_RECEIVED", httpStatus=resp.status_code,
                responseBodyRef="evidence/" + run_role + "-response.body" if (job_path / "evidence" / (run_role + "-response.body")).is_file() else None)
            resp.raise_for_status()
            bundle = resp.json()
            # Persist before validation: rejected evidence is still original evidence.
            atomic_write_text(job_path / "evidence" / (run_role + "-response.json"), json.dumps(bundle, ensure_ascii=False, indent=2))
        except httpx.HTTPStatusError as exc:
            record_call(errorType="HTTPStatusError")
            detail = _typed_agent_error(exc.response)
            if detail:
                raise AgentUnavailableError(
                    f"agent /run failed: {detail}",
                    code="AGENT_UNAVAILABLE",
                    retryable=exc.response.status_code >= 500,
                ) from exc
            raise AgentUnavailableError(
                f"agent /run failed: {exc}",
                code="AGENT_UNAVAILABLE",
                retryable=exc.response.status_code >= 500,
            ) from exc
        except httpx.HTTPError as exc:
            record_call(status="TRANSPORT_ERROR", errorType=type(exc).__name__)
            raise AgentUnavailableError(
                f"agent /run failed: {exc}",
                code="AGENT_UNAVAILABLE",
                retryable=True,
            ) from exc
        except (TypeError, ValueError) as exc:
            record_call(errorType=type(exc).__name__)
            raise AgentUnavailableError(
                f"agent /run returned invalid JSON: {exc}",
                code="INVALID_EVIDENCE",
                retryable=False,
            ) from exc

        canonical = _validate_evidence_identity(
            bundle,
            job_id=job_id,
            case_id=resolved_case_id,
            run_role=run_role,
            baseline_reference=baseline_reference,
            runner_profile=runner_profile,
        )
        from remote_host_controller.app.services.raw_artifacts import persist_raw_artifacts
        try:
            from evaluation_core.build_validation_contract import parser_hashes_from_payload, verify_parser_evidence, is_legacy_powershell_parser
            plan = payload["manifest"].get("buildValidation")
            expected_parser_hashes = parser_hashes_from_payload(plan, payload["files"], {item["relativePath"] for item in input_profile.get("fixtures", [])}) if plan else None
            verify_parser_evidence(canonical, plan, expected_parser_hashes,
                legacy_parser=is_legacy_powershell_parser(payload["manifest"].get("buildCommand"), artifact_language))
            persist_raw_artifacts(job_path, canonical, payload["manifest"])
        except (ValueError, OSError, TypeError, KeyError) as exc:
            raise AgentUnavailableError("parser/raw stream evidence could not be verified or persisted",
                code="INVALID_EVIDENCE", retryable=False) from exc
        return canonical


def _load_role_files(
    job_dir: Path,
    run_role: str,
    input_profile: dict[str, Any],
) -> list[dict[str, str]]:
    if run_role not in {"source", "target"}:
        raise ValueError(f"unsupported run_role: {run_role}")
    role_root = job_dir / "workdir" / run_role
    if not role_root.is_dir():
        raise AgentUnavailableError(
            f"comparison capsule has no {run_role} files",
            code="INVALID_EVIDENCE",
            retryable=False,
        )

    files = [
        {
            "path": path.relative_to(role_root).as_posix(),
            "contentBase64": base64.b64encode(path.read_bytes()).decode("ascii"),
        }
        for path in sorted(candidate for candidate in role_root.rglob("*") if candidate.is_file())
    ]
    if not files:
        raise AgentUnavailableError(
            f"comparison capsule has no {run_role} files",
            code="INVALID_EVIDENCE",
            retryable=False,
        )
    known_paths = {item["path"] for item in files}
    workdir = (job_dir / "workdir").resolve()
    for fixture in input_profile.get("fixtures") or []:
        relative_path = str(fixture.get("relativePath") or "")
        source_ref = str(fixture.get("sourceArtifactRef") or "")
        source_path = (workdir / source_ref).resolve()
        if not relative_path or not source_ref or workdir not in source_path.parents:
            raise AgentUnavailableError(
                "input profile contains an unsafe fixture reference",
                code="INVALID_EVIDENCE",
                retryable=False,
            )
        if not source_path.is_file():
            raise AgentUnavailableError(
                f"fixture source is missing: {source_ref}",
                code="INVALID_EVIDENCE",
                retryable=False,
            )
        if relative_path in known_paths:
            raise AgentUnavailableError(
                f"fixture conflicts with artifact file: {relative_path}",
                code="INVALID_EVIDENCE",
                retryable=False,
            )
        content = source_path.read_bytes()
        expected_digest = str(fixture.get("contentDigest") or "")
        import hashlib
        actual_digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        if actual_digest != expected_digest or len(content) != fixture.get("sizeBytes"):
            raise AgentUnavailableError(
                f"fixture integrity check failed: {relative_path}",
                code="INVALID_EVIDENCE",
                retryable=False,
            )
        files.append({
            "path": relative_path,
            "contentBase64": base64.b64encode(content).decode("ascii"),
        })
        known_paths.add(relative_path)
    return files


def _typed_agent_error(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except (TypeError, ValueError):
        return None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        return None
    error = detail.get("error")
    reason = detail.get("reason")
    if not isinstance(error, str) or not isinstance(reason, str):
        return None
    return f"{error}: {reason}"[:1024]


def _load_input_profile(job_dir: Path) -> dict[str, Any]:
    profile_path = job_dir / "input_profile.json"
    if not profile_path.is_file():
        raise AgentUnavailableError(
            "comparison capsule has no input_profile.json",
            code="INVALID_EVIDENCE",
            retryable=False,
        )
    try:
        value = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentUnavailableError(
            f"input profile is unreadable: {exc}",
            code="INVALID_EVIDENCE",
            retryable=False,
        ) from exc
    if not isinstance(value, dict):
        raise AgentUnavailableError(
            "input profile must be an object",
            code="INVALID_EVIDENCE",
            retryable=False,
        )
    return value


def _canonical_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        name: manifest[name]
        for name in ("buildCommand", "runCommand", "timeoutSeconds", "buildTimeoutSeconds", "runTimeoutSeconds", "evaluationMode", "captureRawOutput", "buildValidation")
        if name in manifest
    }


def _agent_request_timeout_seconds(
    *,
    configured_timeout: float,
    manifest: Mapping[str, Any],
    input_profile: Mapping[str, Any],
) -> float:
    from evaluation_core.phase_timeouts import resolve_phase_timeouts
    budgets = resolve_phase_timeouts(manifest, input_profile)
    build_seconds = budgets["build"] if manifest.get("buildCommand") or manifest.get("buildValidation") else 0
    run_seconds = budgets["run"] if manifest.get("evaluationMode") != "build-only" else 0
    required_timeout = build_seconds + run_seconds + AGENT_REQUEST_GRACE_SECONDS
    return max(float(configured_timeout), required_timeout)


def _artifact_tree_digest(root: Path) -> str:
    from remote_host_controller.app.services.job_staging import artifact_tree_hash

    return artifact_tree_hash(root)


def _validate_evidence_identity(
    bundle: dict[str, Any],
    *,
    job_id: str,
    case_id: str,
    run_role: str,
    baseline_reference: dict[str, Any],
    runner_profile: RunnerProfile,
) -> dict[str, Any]:
    from evaluation_core.evaluation_contracts import (
        EvaluationContractError,
        validate_evaluation_contract,
    )

    try:
        canonical = validate_evaluation_contract(bundle)
    except EvaluationContractError as exc:
        raise AgentUnavailableError(
            f"agent returned invalid EvidenceBundle: {exc}",
            code="INVALID_EVIDENCE",
            retryable=False,
        ) from exc

    expected = {
        "jobId": job_id,
        "caseId": case_id,
        "runRole": run_role,
        "inputProfileHash": baseline_reference["inputProfileHash"],
    }
    actual = {name: canonical.get(name) for name in expected}
    baseline = canonical.get("baselineReference", {})
    runtime = canonical.get("runtime", {})
    expected_baseline = {
        name: baseline_reference[name]
        for name in ("artifactHash", "inputProfileHash", "artifactLanguage", "os", "arch", "snapshot")
    }
    actual_baseline = {name: baseline.get(name) for name in expected_baseline}
    expected_runtime = {
        "os": runner_profile.os,
        "arch": runner_profile.arch,
        "snapshot": runner_profile.snapshot or "unmanaged",
        "selectedRunner": runner_profile.id,
    }
    actual_runtime = {name: runtime.get(name) for name in expected_runtime}
    if actual != expected or actual_baseline != expected_baseline or actual_runtime != expected_runtime:
        raise AgentUnavailableError(
            "agent EvidenceBundle identity mismatch",
            code="INVALID_EVIDENCE",
            retryable=False,
        )
    return canonical
