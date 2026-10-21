"""Read-only index linking frozen assertions to actual assessment records."""
import json
from datetime import datetime, timezone
from pathlib import Path

from evaluation_core.evaluation_contracts import validate_evaluation_contract
from evaluation_core.functional_assessment import _profile_hash, validate_functional_profile
from evaluation_core.input_profile_builder import compute_input_profile_hash


def oracle_consumption(job_dir: Path, state: dict) -> dict:
    def load(relative):
        path = job_dir / relative
        if path.is_symlink() or not path.resolve().is_relative_to(job_dir.resolve()):
            raise ValueError("unsafe oracle evidence location")
        return validate_evaluation_contract(json.loads(path.read_bytes()))

    profile = load("input_profile.json")
    if profile["kind"] != "codeconvert-input-profile":
        raise ValueError("oracle consumption requires the original InputProfile")
    input_hash = compute_input_profile_hash(profile)
    frozen = profile.get("functionalProfile")
    result = {"schemaVersion": "1.0", "kind": "codeconvert-oracle-consumption",
        "jobId": state["job_id"], "caseId": state["case_id"], "inputProfileHash": input_hash,
        "functionalProfileHash": None, "consumptionStatus": "NOT_REQUESTED", "assessmentStatus": "UNVERIFIED",
        "reason": "independent functional profile was not requested", "assessmentRef": None,
        "obligationCount": 0, "criticalObligationCount": 0, "assertionCount": 0,
        "declaredDimensions": [], "inputCoverage": "UNVERIFIED", "branchCoverage": "UNVERIFIED",
        "checkedAt": datetime.now(timezone.utc).isoformat()}
    if frozen is None:
        return validate_evaluation_contract(result)
    result.update(consumptionStatus="UNVERIFIED", reason="no linked assessment record")
    try:
        frozen = validate_functional_profile(frozen)
        result.update(functionalProfileHash=_profile_hash(frozen), obligationCount=len(frozen["obligations"]),
            criticalObligationCount=sum(item["critical"] for item in frozen["obligations"]),
            assertionCount=sum(len(item["assertions"]) for item in frozen["obligations"]),
            declaredDimensions=sorted({dimension for item in frozen["obligations"] for dimension in item["requiredDimensions"]}))
        if frozen["caseId"] != state["case_id"]:
            raise ValueError("frozen oracle case mismatch")
        source = load("evidence/source.json")
        if (source["kind"] != "codeconvert-evidence-bundle" or source["runRole"] != "source"
                or source["jobId"] != state["job_id"] or source["caseId"] != state["case_id"]
                or source["inputProfileHash"] != input_hash or source["baselineReference"]["inputProfileHash"] != input_hash):
            raise ValueError("source input/oracle identity mismatch")
        if state.get("job_kind") == "source-preflight":
            report = load("evaluation_report.json")
            if report["kind"] != "codeconvert-source-preflight-report" or report["jobId"] != state["job_id"] or report["caseId"] != state["case_id"]:
                raise ValueError("source assessment record mismatch")
            assessment = report["baselineAssessment"]
            not_evaluated = any(reason in {"source-build-not-established", "source-execution-not-established"} for reason in assessment["reasons"])
            result.update(consumptionStatus="NOT_EVALUATED" if not_evaluated else "ASSESSED",
                assessmentStatus=assessment["status"], assessmentRef="evaluation_report.json",
                reason="source-only baseline assessment linked to the exact embedded oracle/input profile")
        else:
            target = load("evidence/target.json")
            record = load("functional_assessment.json")
            if (target["kind"] != "codeconvert-evidence-bundle" or target["runRole"] != "target"
                    or target["jobId"] != state["job_id"] or target["caseId"] != state["case_id"]
                    or target["inputProfileHash"] != input_hash or target["baselineReference"]["inputProfileHash"] != input_hash
                    or record["kind"] != "codeconvert-functional-assessment" or record["jobId"] != state["job_id"]
                    or record["caseId"] != state["case_id"] or record["profileId"] != frozen["profileId"]
                    or record["profileHash"] != result["functionalProfileHash"] or record["inputProfileHash"] != input_hash
                    or record["sourceBundleId"] != source["bundleId"] or record["targetBundleId"] != target["bundleId"]):
                raise ValueError("functional assessment identity mismatch")
            expected = {item["obligationId"]: item["critical"] for item in frozen["obligations"]}
            actual = {item["obligationId"]: item["critical"] for item in record["obligations"]}
            if actual != expected or len(record["obligations"]) != len(expected):
                raise ValueError("assessment does not cover the exact declared obligations")
            critical = [item for item in record["obligations"] if item["critical"]]
            passes = sum(item["status"] == "PASS" for item in critical)
            failures = sum(item["status"] == "FAIL" for item in critical)
            inconclusive = len(critical) - passes - failures
            summary = {"criticalCount": len(critical), "passCount": passes, "failCount": failures,
                "inconclusiveCount": inconclusive, "caseStatus": "FAIL" if failures else "INCONCLUSIVE" if inconclusive else "PASS"}
            if record["summary"] != summary:
                raise ValueError("assessment summary differs from its obligation results")
            result.update(consumptionStatus="ASSESSED", assessmentStatus=record["summary"]["caseStatus"],
                assessmentRef="functional_assessment.json", reason="canonical assessment linked to the exact profile, input, bundles and obligations")
    except (OSError, ValueError, KeyError, TypeError):
        result.update(consumptionStatus="UNVERIFIED", assessmentStatus="UNVERIFIED", assessmentRef=None,
            reason="assessment missing, invalid or not linked to the current frozen profile/evidence")
    return validate_evaluation_contract(result)
