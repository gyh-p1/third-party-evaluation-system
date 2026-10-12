from __future__ import annotations

import hashlib
import json
from typing import Any


def compute_digest(text: str) -> str:
    """Hash the supplied UTF-8 text bytes without comparison normalization."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def build_stream_evidence(
    text: str,
    *,
    encoding: str = "utf-8",
    truncated: bool = False,
    full_text_for_digest: str | None = None,
) -> dict[str, Any]:
    source_for_digest = full_text_for_digest if full_text_for_digest is not None else text
    raw_bytes = source_for_digest.encode(encoding, errors="replace")

    structured_value = None
    if not truncated:
        try:
            structured_value = json.loads(text)
            if not isinstance(structured_value, (dict, list)):
                structured_value = None
        except (json.JSONDecodeError, ValueError):
            structured_value = None

    normalized_text = text.replace("\r\n", "\n")

    return {
        "rawArtifactRef": None,
        "normalizedText": normalized_text,
        "structuredValue": structured_value,
        # Match sizeBytes to the same pre-normalization encoded object. A
        # byte-capturing producer can replace both with its full-stream facts.
        "digest": "sha256:" + hashlib.sha256(raw_bytes).hexdigest(),
        "sizeBytes": len(raw_bytes),
        "truncated": truncated,
        "encoding": encoding,
    }


def build_execution_evidence(
    agent_run_step: dict[str, Any],
    *,
    timed_out: bool = False,
) -> dict[str, Any]:
    if timed_out:
        status = "timed-out"
    elif not agent_run_step.get("success", False) and agent_run_step.get("exit_code") is None:
        status = "launch-failed"
    else:
        status = "completed"

    stdout_text = agent_run_step.get("stdout", "")
    stderr_text = agent_run_step.get("stderr", "")

    return {
        "status": status,
        "exitCode": agent_run_step.get("exit_code"),
        "durationMs": agent_run_step.get("duration_ms", 0),
        "timedOut": timed_out,
        "stdout": build_stream_evidence(stdout_text),
        "stderr": build_stream_evidence(stderr_text),
    }


def build_build_evidence(agent_compile_step: dict[str, Any]) -> dict[str, Any]:
    success = agent_compile_step.get("success", False)
    status = "completed" if success else "failed"

    stdout_text = agent_compile_step.get("stdout", "")
    stderr_text = agent_compile_step.get("stderr", "")

    return {
        "status": status,
        "exitCode": agent_compile_step.get("exit_code"),
        "durationMs": agent_compile_step.get("duration_ms", 0),
        "stdout": build_stream_evidence(stdout_text),
        "stderr": build_stream_evidence(stderr_text),
    }


def build_evidence_bundle(
    *,
    job_id: str,
    case_id: str,
    run_role: str,
    input_profile_hash: str,
    baseline_reference: dict[str, Any],
    runtime: dict[str, Any],
    build: dict[str, Any],
    execution: dict[str, Any],
    observations: dict[str, Any],
    coverage: dict[str, Any],
    collector_diagnostics: list[dict[str, Any]],
    created_at: str,
    bundle_id: str | None = None,
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0",
        "kind": "codeconvert-evidence-bundle",
        "bundleId": bundle_id or f"evb-{run_role}-{job_id}",
        "jobId": job_id,
        "caseId": case_id,
        "runRole": run_role,
        "inputProfileHash": input_profile_hash,
        "baselineReference": baseline_reference,
        "runtime": runtime,
        "build": build,
        "execution": execution,
        "observations": observations,
        "coverage": coverage,
        "collectorDiagnostics": collector_diagnostics,
        "createdAt": created_at,
    }


def build_validated_evidence_bundle(
    *,
    job_id: str,
    case_id: str,
    run_role: str,
    input_profile_hash: str,
    baseline_reference: dict[str, Any],
    runtime: dict[str, Any],
    build: dict[str, Any],
    execution: dict[str, Any],
    observations: dict[str, Any],
    collector_diagnostics: list[dict[str, Any]],
    created_at: str,
    bundle_id: str | None = None,
) -> dict[str, Any]:
    from evaluation_core.evaluation_contracts import (
        validate_evaluation_contract,
    )

    coverage = {
        "dimensions": {
            name: dimension["status"]
            for name, dimension in observations.items()
        },
    }
    bundle = build_evidence_bundle(
        job_id=job_id,
        case_id=case_id,
        run_role=run_role,
        input_profile_hash=input_profile_hash,
        baseline_reference=baseline_reference,
        runtime=runtime,
        build=build,
        execution=execution,
        observations=observations,
        coverage=coverage,
        collector_diagnostics=collector_diagnostics,
        created_at=created_at,
        bundle_id=bundle_id,
    )
    return validate_evaluation_contract(bundle)
