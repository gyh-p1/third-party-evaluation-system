from __future__ import annotations

import hashlib
import json
from typing import Any

from evaluation_core.evaluation_contracts import validate_evaluation_contract


_MISSING = object()


def validate_functional_profile(value: dict[str, Any]) -> dict[str, Any]:
    """Validate the wire contract and constraints the JSON Schema cannot express."""
    profile = validate_evaluation_contract(value)
    if profile["kind"] != "codeconvert-functional-profile":
        raise ValueError("functional profile kind is invalid")
    if len(json.dumps(profile, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 64 * 1024:
        raise ValueError("functional profile exceeds 64 KiB")
    ids: set[str] = set()
    has_critical = False
    for obligation in profile["obligations"]:
        obligation_id = obligation["obligationId"]
        if obligation_id in ids:
            raise ValueError(f"duplicate functional obligationId: {obligation_id}")
        ids.add(obligation_id)
        has_critical = has_critical or obligation["critical"]
        if "output" not in obligation["requiredDimensions"]:
            raise ValueError(f"functional obligation {obligation_id} requires output evidence")
        for assertion in obligation["assertions"]:
            if assertion["channel"] == "exitCode" and assertion["pointer"] != "":
                raise ValueError("exitCode assertion pointer must be empty")
    if not has_critical:
        raise ValueError("functional profile requires at least one critical obligation")
    return profile


def _profile_hash(profile: dict[str, Any]) -> str:
    encoded = json.dumps(profile, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _pointer_value(value: Any, pointer: str) -> Any:
    if pointer == "":
        return value
    current = value
    for encoded_segment in pointer.split("/")[1:]:
        segment = encoded_segment.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict):
            if segment not in current:
                return _MISSING
            current = current[segment]
        elif isinstance(current, list) and segment.isdecimal():
            index = int(segment)
            if index >= len(current):
                return _MISSING
            current = current[index]
        else:
            return _MISSING
    return current


def _json_equal(actual: Any, expected: Any) -> bool:
    """Preserve JSON type identity (Python otherwise treats true as 1)."""
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, dict):
        return actual.keys() == expected.keys() and all(
            _json_equal(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, list):
        return len(actual) == len(expected) and all(
            _json_equal(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def _read_assertion(bundle: dict[str, Any], assertion: dict[str, Any]) -> Any:
    execution = bundle["execution"]
    channel = assertion["channel"]
    if channel == "exitCode":
        return execution["exitCode"] if execution["exitCode"] is not None else _MISSING
    stream = execution[channel]
    if stream["truncated"] or stream["structuredValue"] is None:
        return _MISSING
    return _pointer_value(stream["structuredValue"], assertion["pointer"])


def _result(obligation: dict[str, Any], status: str, reason: str, refs: list[str]) -> dict[str, Any]:
    return {
        "obligationId": obligation["obligationId"],
        "critical": obligation["critical"],
        "status": status,
        "reasonCode": reason,
        "evidenceRefs": sorted(set(refs)),
    }


def _assess_obligation(
    obligation: dict[str, Any],
    source: dict[str, Any],
    target: dict[str, Any],
    comparison: dict[str, Any],
) -> dict[str, Any]:
    refs = ["source/execution", "target/execution"]
    if source["build"]["status"] != "completed" or type(source["build"]["exitCode"]) is not int or source["build"]["exitCode"] != 0:
        return _result(obligation, "INCONCLUSIVE", "source-baseline-mismatch", ["source/build"])
    if target["build"]["status"] != "completed" or type(target["build"]["exitCode"]) is not int or target["build"]["exitCode"] != 0:
        return _result(obligation, "INCONCLUSIVE", "evidence-missing", ["target/build"])
    if source["execution"]["status"] != "completed" or source["execution"].get("timedOut") or type(source["execution"].get("exitCode")) is not int:
        return _result(obligation, "INCONCLUSIVE", "source-baseline-mismatch", refs)
    if target["execution"]["status"] != "completed" or target["execution"].get("timedOut") or type(target["execution"].get("exitCode")) is not int:
        return _result(obligation, "INCONCLUSIVE", "evidence-missing", refs)

    output = comparison["dimensions"]["output"]
    for role, bundle in (("source", source), ("target", target)):
        observed = bundle["observations"]["output"]
        refs.append(f"{role}/observations/output")
        coverage = bundle["coverage"]["dimensions"]["output"]
        output_error = any(
            item["dimension"] in (None, "output") and item["severity"] == "error"
            for item in bundle["collectorDiagnostics"]
        )
        if observed["status"] != "observed" or coverage != "observed" or observed["limitations"] or output_error:
            return _result(obligation, "INCONCLUSIVE", "dimension-unobserved", refs)
    refs.append("comparison/dimensions/output")
    if not output["applicable"] or not output["observed"]:
        return _result(obligation, "INCONCLUSIVE", "dimension-unobserved", refs)

    for assertion in obligation["assertions"]:
        channel = assertion["channel"]
        refs.extend((f"source/execution/{channel}", f"target/execution/{channel}"))
        source_value = _read_assertion(source, assertion)
        if source_value is _MISSING or not _json_equal(source_value, assertion["expected"]):
            return _result(obligation, "INCONCLUSIVE", "source-baseline-mismatch", refs)
        target_value = _read_assertion(target, assertion)
        if target_value is _MISSING:
            stream = target["execution"].get(channel, {})
            if isinstance(stream, dict) and (stream.get("truncated") or stream.get("structuredValue") is None):
                return _result(obligation, "INCONCLUSIVE", "evidence-missing", refs)
            return _result(obligation, "FAIL", "target-mismatch", refs)
        if not _json_equal(target_value, assertion["expected"]):
            return _result(obligation, "FAIL", "target-mismatch", refs)

    if output["status"] == "mismatched":
        return _result(obligation, "FAIL", "comparison-mismatch", refs)
    exit_only = all(assertion["channel"] == "exitCode" for assertion in obligation["assertions"])
    if output["status"] not in ("matched", "semantic-match") and not (exit_only and output["status"] == "inconclusive"):
        return _result(obligation, "INCONCLUSIVE", "dimension-unobserved", refs)

    # The current release has no event-level oracle for these dimensions. A
    # present but unsupported collector must never be mistaken for a PASS.
    for dimension in obligation["requiredDimensions"]:
        if dimension != "output":
            refs.append(f"comparison/dimensions/{dimension}")
            return _result(obligation, "INCONCLUSIVE", "dimension-unobserved", refs)
    return _result(obligation, "PASS", "matched", refs)


def assess_functional_profile(
    profile_value: dict[str, Any],
    source_bundle: dict[str, Any],
    target_bundle: dict[str, Any],
    comparison_result: dict[str, Any],
) -> dict[str, Any]:
    """Assess frozen positive assertions without changing canonical verdicts."""
    profile = validate_functional_profile(profile_value)
    source = validate_evaluation_contract(source_bundle)
    target = validate_evaluation_contract(target_bundle)
    comparison = validate_evaluation_contract(comparison_result)
    if source["kind"] != "codeconvert-evidence-bundle" or target["kind"] != "codeconvert-evidence-bundle":
        raise ValueError("functional assessment requires evidence bundles")
    if comparison["kind"] != "codeconvert-comparison-result":
        raise ValueError("functional assessment requires a comparison result")
    if source["caseId"] != profile["caseId"] or target["caseId"] != profile["caseId"]:
        raise ValueError("functional profile caseId does not match evidence")
    if source["jobId"] != target["jobId"] or source["inputProfileHash"] != target["inputProfileHash"]:
        raise ValueError("functional assessment source/target identity mismatch")
    for bundle in (source, target):
        if bundle["baselineReference"]["inputProfileHash"] != bundle["inputProfileHash"]:
            raise ValueError("functional assessment input profile identity mismatch")
    if source["runRole"] != "source" or target["runRole"] != "target":
        raise ValueError("functional assessment runRole mismatch")
    if comparison["sourceBundleId"] != source["bundleId"] or comparison["targetBundleId"] != target["bundleId"]:
        raise ValueError("functional assessment comparison identity mismatch")

    results = [
        _assess_obligation(item, source, target, comparison)
        for item in profile["obligations"]
    ]
    critical = [item for item in results if item["critical"]]
    passes = sum(item["status"] == "PASS" for item in critical)
    failures = sum(item["status"] == "FAIL" for item in critical)
    inconclusive = len(critical) - passes - failures
    case_status = "FAIL" if failures else "INCONCLUSIVE" if inconclusive else "PASS"
    assessment = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-functional-assessment",
        "jobId": source["jobId"],
        "caseId": profile["caseId"],
        "profileId": profile["profileId"],
        "profileHash": _profile_hash(profile),
        "inputProfileHash": source["inputProfileHash"],
        "sourceBundleId": source["bundleId"],
        "targetBundleId": target["bundleId"],
        "obligations": results,
        "summary": {
            "criticalCount": len(critical),
            "passCount": passes,
            "failCount": failures,
            "inconclusiveCount": inconclusive,
            "caseStatus": case_status,
        },
    }
    return validate_evaluation_contract(assessment)
