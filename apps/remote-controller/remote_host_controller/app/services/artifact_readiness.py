"""Read-only per-artifact inventory; never closes jobs or revises verdicts."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from evaluation_core.evaluation_contracts import validate_evaluation_contract
from evaluation_core.raw_streams import decode_raw_streams


def build_artifact_readiness(job_dir: Path, state: dict) -> dict:
    source_only = state.get("job_kind") == "source-preflight"
    build_only = state.get("evaluation_mode") == "build-only"
    finished = state.get("status") in {"COMPLETED", "FAILED", "INFRA_ERROR", "CANCELLED"} and (
        state.get("jobPhase") or state.get("phase")) == "FINISHED"
    profile = {}
    try:
        profile = json.loads((job_dir / "input_profile.json").read_bytes())
    except (OSError, ValueError):
        pass
    has_oracle = isinstance(profile, dict) and profile.get("functionalProfile") is not None
    entries = [
        ("report", "evaluation_report.json", True, True),
        ("human-report", "evaluation_report.md", True, False),
        ("source-evidence", "evidence/source.json", True, True),
        ("target-evidence", "evidence/target.json", not source_only, True),
        ("comparison", "comparison/result.json", not source_only and not build_only, True),
        ("functional-assessment", "functional_assessment.json", has_oracle and not source_only and not build_only, True),
        ("closure", "closure.json", True, True),
    ]
    raw_records = {}
    for role in (("source",) if source_only else ("source", "target")):
        try:
            bundle_path = job_dir / "evidence" / (role + ".json")
            if bundle_path.is_symlink() or not bundle_path.resolve().is_relative_to(job_dir.resolve()):
                continue
            bundle = validate_evaluation_contract(json.loads(bundle_path.read_bytes()))
            if bundle.get("runRole") != role or bundle.get("jobId") != state["job_id"]:
                continue
            records = decode_raw_streams(bundle) if any(item.get("code") == "RAW_STREAM_CAPTURE" for item in bundle.get("collectorDiagnostics", [])) else {}
            for relative, raw in records.items():
                raw_records[relative] = raw
                entries.append(("raw-" + relative.rsplit("/", 1)[-1], relative, True, False))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    artifacts, closure = [], None
    for name, relative, applicable, structured in entries:
        status, reason = "not-applicable", "not requested for this job kind/mode/profile"
        path = job_dir / relative
        if applicable:
            if path.is_symlink() or not path.resolve().is_relative_to(job_dir.resolve()):
                status, reason = "invalid", "unsafe artifact location"
            elif not path.is_file():
                status = "missing" if finished else "pending"
                reason = "not produced; inspect stage failure/closure before treating as a missing obligation" if finished else "not available yet; no verdict or cleanup inference"
            else:
                try:
                    content = path.read_bytes()
                    if not content and relative not in raw_records:
                        raise ValueError("empty artifact")
                    if relative in raw_records and content != raw_records[relative]:
                        raise ValueError("raw byte artifact differs from original response")
                    if structured:
                        value = validate_evaluation_contract(json.loads(content))
                        if name == "comparison":
                            expected_kind = "codeconvert-comparison-result"
                        else:
                            expected_kind = {"report": "codeconvert-source-preflight-report" if source_only else "codeconvert-evaluation-report",
                                "source-evidence": "codeconvert-evidence-bundle", "target-evidence": "codeconvert-evidence-bundle",
                                "functional-assessment": "codeconvert-functional-assessment", "closure": "codeconvert-job-closure"}[name]
                        if value["kind"] != expected_kind or ("jobId" in value and value["jobId"] != state["job_id"]) or (
                            "caseId" in value and value["caseId"] != state["case_id"]):
                            raise ValueError("artifact identity mismatch")
                        if name.endswith("-evidence") and value.get("runRole") != name.split("-")[0]:
                            raise ValueError("evidence role mismatch")
                        if name.endswith("-evidence") and any(item.get("code") == "RAW_STREAM_CAPTURE" for item in value.get("collectorDiagnostics", [])):
                            decode_raw_streams(value)
                        if name == "closure":
                            closure = value
                    status, reason = "available", "readable; schema/identity checked for structured artifacts; not proof of delivery closure"
                except (OSError, ValueError, KeyError, TypeError):
                    status, reason = "invalid", "artifact unreadable or schema/identity invalid; retrieve original evidence for diagnosis"
        artifacts.append({"name": name, "path": relative, "applicable": applicable, "status": status, "reason": reason})
    return validate_evaluation_contract({
        "schemaVersion": "1.0", "kind": "codeconvert-job-artifact-readiness",
        "jobId": state["job_id"], "caseId": state["case_id"],
        "jobStatus": state.get("status", "UNKNOWN"), "jobPhase": state.get("jobPhase") or state.get("phase") or "UNKNOWN",
        "closureBlocked": bool(state.get("closure_blocked")),
        "closureComplete": closure.get("complete") if closure else None,
        "cleanupConfirmed": closure.get("cleanupConfirmed") if closure else None,
        "artifacts": artifacts, "checkedAt": datetime.now(timezone.utc).isoformat(),
    })
