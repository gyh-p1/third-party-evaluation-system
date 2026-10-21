"""Source-only reports consumed by the Controller before model generation."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from evaluation_core.functional_assessment import (
    _json_equal, _read_assertion, _MISSING, validate_functional_profile,
)


def assess_build(bundle: dict | None) -> str:
    if any(item.get("code") in {"BUILD_VALIDATION_INVALID", "LEGACY_POWERSHELL_PARSER_UNVERIFIED"} for item in (bundle or {}).get("collectorDiagnostics", [])):
        return "inconclusive"
    build = (bundle or {}).get("build") or {}
    code = build.get("exitCode")
    if build.get("status") == "completed" and type(code) is int and code == 0:
        return "passed"
    if build.get("status") == "failed" and type(code) is int and code != 0:
        return "failed"
    return "inconclusive"


def assess_source_baseline(bundle: dict | None, profile: dict | None) -> dict:
    if not bundle or assess_build(bundle) != "passed":
        return {"status": "UNVERIFIED", "reasons": ["source-build-not-established"]}
    execution = bundle.get("execution") or {}
    if execution.get("status") != "completed" or type(execution.get("exitCode")) is not int or execution.get("timedOut"):
        return {"status": "UNVERIFIED", "reasons": ["source-execution-not-established"]}
    if profile is None:
        reasons = ["independent-frozen-oracle-not-provided"]
        observed = bundle.get("observations", {}).get("output", {})
        if (observed.get("status") != "observed" or observed.get("limitations")
                or bundle.get("coverage", {}).get("dimensions", {}).get("output") != "observed"
                or any(item.get("severity") == "error" and item.get("dimension") in (None, "output")
                       for item in bundle.get("collectorDiagnostics", []))):
            reasons.append("source-output-not-observed")
        if any(execution.get(channel, {}).get("truncated") for channel in ("stdout", "stderr")):
            reasons.append("source-output-content-truncated")
        return {"status": "UNVERIFIED", "reasons": reasons}
    profile = validate_functional_profile(profile)
    if profile["caseId"] != bundle.get("caseId"):
        raise ValueError("source oracle caseId differs from evidence")
    reasons = []
    for obligation in profile["obligations"]:
        if not obligation["critical"]:
            continue
        if set(obligation["requiredDimensions"]) != {"output"}:
            reasons.append(obligation["obligationId"] + ":unsupported-event-oracle")
            continue
        observed = bundle.get("observations", {}).get("output", {})
        if observed.get("status") != "observed" or observed.get("limitations") or bundle.get("coverage", {}).get("dimensions", {}).get("output") != "observed" or any(
            item.get("severity") == "error" and item.get("dimension") in (None, "output")
            for item in bundle.get("collectorDiagnostics", [])
        ):
            reasons.append(obligation["obligationId"] + ":output-not-observed")
            continue
        for assertion in obligation["assertions"]:
            value = _read_assertion(bundle, assertion)
            if value is _MISSING or not _json_equal(value, assertion["expected"]):
                reasons.append(obligation["obligationId"] + ":source-baseline-mismatch")
    return {"status": "UNVERIFIED" if reasons else "PASS", "reasons": reasons}


def build_source_preflight_report(*, job_id: str, case_id: str, manifest: dict,
                                  input_profile: dict, bundle: dict | None,
                                  cleanup: dict, failure: str | None = None) -> dict[str, Any]:
    from evaluation_core.evaluation_contracts import validate_evaluation_contract
    build_only = manifest.get("evaluationMode") == "build-only"
    execution = (bundle or {}).get("execution") or {}
    execution_valid = execution.get("status") == "completed" and type(execution.get("exitCode")) is int and not execution.get("timedOut")
    baseline = {"status": "NOT_APPLICABLE", "reasons": ["sample-execution-not-requested"]} if build_only else assess_source_baseline(bundle, input_profile.get("functionalProfile"))
    if cleanup.get("status") != "passed" and baseline["status"] == "PASS":
        baseline = {"status": "UNVERIFIED", "reasons": ["cleanup-not-confirmed"]}
    report = {
        "schemaVersion": "1.0", "kind": "codeconvert-source-preflight-report",
        "jobId": job_id, "caseId": case_id,
        "jobStatus": "INFRA_ERROR" if failure or cleanup.get("status") not in ("passed", "not-started") else "COMPLETED",
        "jobPhase": "FINISHED", "evaluationMode": "build-only" if build_only else "build-and-run",
        "sourceRuntime": {key: manifest.get("source", {}).get(key, "unknown") for key in ("os", "arch", "artifactLanguage")},
        "buildAssessment": assess_build(bundle),
        "executionAssessment": "not-requested" if build_only else "completed" if execution_valid else "inconclusive",
        "baselineAssessment": baseline,
        "evidenceBundleRef": "evidence/source.json" if bundle else None,
        "cleanup": cleanup, "failure": failure,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    return validate_evaluation_contract(report)


def render_source_preflight_markdown(report: dict) -> str:
    return "\n".join([
        "# Source preflight", "", f"Job: `{report['jobId']}`; case: `{report['caseId']}`.", "",
        f"- Build: {report['buildAssessment']}", f"- Execution: {report['executionAssessment']}",
        f"- Frozen source obligations: {report['baselineAssessment']['status']}",
        f"- Cleanup: {report['cleanup']['status']}", "",
        "This report contains source evidence only. It makes no target build or equivalence claim.",
        "Execution completion, observation validity and independent oracle satisfaction are separate. "
        "A missing oracle does not establish a source-build failure or invalidate independently inspected observations.",
        "PASS covers the supplied critical oracle assertions only; input forwarding inside an external driver, "
        "output provenance and broader path coverage still need independent evidence.", "",
        *[f"- {reason}" for reason in report['baselineAssessment']['reasons']], "",
        f"Failure: {report['failure'] or 'none'}", "",
    ])
