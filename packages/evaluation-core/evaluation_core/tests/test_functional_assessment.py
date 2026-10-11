from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from evaluation_core.evaluation_contracts import validate_evaluation_contract
from evaluation_core.functional_assessment import (
    assess_functional_profile,
    validate_functional_profile,
)
from evaluation_core.input_profile_builder import build_input_profile


FIXTURES = Path(__file__).resolve().parents[3] / "evaluation-contracts" / "fixtures"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _profile(*, dimensions: list[str] | None = None) -> dict:
    return {
        "schemaVersion": "1.0",
        "kind": "codeconvert-functional-profile",
        "profileId": "safe-output-v1",
        "caseId": "safe-contract-fixture",
        "obligations": [{
            "obligationId": "normal-output",
            "critical": True,
            "requiredDimensions": dimensions or ["output"],
            "assertions": [{"channel": "stdout", "pointer": "/ok", "expected": True}],
        }],
    }


def _evidence() -> tuple[dict, dict, dict]:
    source = _fixture("minimal-source-bundle.json")
    target = _fixture("minimal-target-bundle.json")
    comparison = _fixture("matched-comparison.json")
    for bundle in (source, target):
        bundle["execution"]["stdout"]["structuredValue"] = {"ok": True}
        bundle["execution"]["stdout"]["normalizedText"] = '{"ok":true}'
    return source, target, comparison


def _status(profile: dict, source: dict, target: dict, comparison: dict) -> tuple[str, str]:
    result = assess_functional_profile(profile, source, target, comparison)
    return result["summary"]["caseStatus"], result["obligations"][0]["reasonCode"]


def test_positive_obligation_passes_with_independent_oracle_and_complete_evidence():
    source, target, comparison = _evidence()
    result = assess_functional_profile(_profile(), source, target, comparison)
    assert result["summary"] == {
        "criticalCount": 1, "passCount": 1, "failCount": 0,
        "inconclusiveCount": 0, "caseStatus": "PASS",
    }
    assert result["profileHash"].startswith("sha256:")
    assert "source/execution/stdout" in result["obligations"][0]["evidenceRefs"]
    validate_evaluation_contract(result)


def test_source_baseline_uses_independent_assertions_and_does_not_require_zero_exit():
    from evaluation_core.source_preflight import assess_source_baseline
    source, _, _ = _evidence()
    source["execution"]["exitCode"] = 7
    assert assess_source_baseline(source, _profile())["status"] == "PASS"
    assert assess_source_baseline(source, None)["status"] == "UNVERIFIED"
    source["execution"]["stdout"]["structuredValue"] = {"ok": False}
    assert assess_source_baseline(source, _profile())["status"] == "UNVERIFIED"


def test_global_collector_error_does_not_satisfy_oracle():
    source, target, comparison = _evidence()
    target["collectorDiagnostics"].append({"code": "CAPTURE_FAILED", "severity": "error", "dimension": None, "message": "capture failed"})
    assert _status(_profile(), source, target, comparison) == ("INCONCLUSIVE", "dimension-unobserved")


def test_explicit_exit_oracle_can_assess_valid_silent_execution():
    source, target, comparison = _evidence()
    profile = _profile()
    profile["obligations"][0]["assertions"] = [{"channel": "exitCode", "pointer": "", "expected": source["execution"]["exitCode"]}]
    target["execution"]["exitCode"] = source["execution"]["exitCode"]
    comparison["dimensions"]["output"]["status"] = "inconclusive"
    assert _status(profile, source, target, comparison) == ("PASS", "matched")


def test_target_field_change_and_omission_are_failures():
    source, target, comparison = _evidence()
    target["execution"]["stdout"]["structuredValue"] = {"ok": False}
    assert _status(_profile(), source, target, comparison) == ("FAIL", "target-mismatch")
    target["execution"]["stdout"]["structuredValue"] = {}
    assert _status(_profile(), source, target, comparison) == ("FAIL", "target-mismatch")


def test_missing_capture_and_source_oracle_conflict_are_inconclusive():
    source, target, comparison = _evidence()
    target["execution"]["stdout"]["truncated"] = True
    assert _status(_profile(), source, target, comparison) == ("INCONCLUSIVE", "evidence-missing")
    target["execution"]["stdout"]["truncated"] = False
    source["execution"]["stdout"]["structuredValue"] = {"ok": False}
    assert _status(_profile(), source, target, comparison) == ("INCONCLUSIVE", "source-baseline-mismatch")


def test_unimplemented_network_dimension_never_passes():
    source, target, comparison = _evidence()
    assert _status(_profile(dimensions=["output", "network"]), source, target, comparison) == (
        "INCONCLUSIVE", "dimension-unobserved"
    )
    target["execution"]["stdout"]["structuredValue"] = {"ok": False}
    assert _status(_profile(dimensions=["output", "network"]), source, target, comparison) == (
        "FAIL", "target-mismatch"
    )


def test_collector_coverage_gap_cannot_pass_from_matching_output():
    source, target, comparison = _evidence()
    target["coverage"]["dimensions"]["output"] = "not-observed"
    assert _status(_profile(), source, target, comparison) == ("INCONCLUSIVE", "dimension-unobserved")
    target["coverage"]["dimensions"]["output"] = "observed"
    target["build"]["exitCode"] = 1
    assert _status(_profile(), source, target, comparison) == ("INCONCLUSIVE", "evidence-missing")


def test_comparison_mismatch_and_json_type_difference_are_not_hidden():
    source, target, comparison = _evidence()
    comparison["dimensions"]["output"]["status"] = "mismatched"
    assert _status(_profile(), source, target, comparison) == ("FAIL", "comparison-mismatch")
    comparison["dimensions"]["output"]["status"] = "matched"
    target["execution"]["stdout"]["structuredValue"] = {"ok": 1}
    assert _status(_profile(), source, target, comparison) == ("FAIL", "target-mismatch")


def test_profile_semantics_and_identity_fail_closed():
    profile = _profile()
    profile["obligations"].append(copy.deepcopy(profile["obligations"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        validate_functional_profile(profile)
    oversized = _profile()
    oversized["obligations"][0]["assertions"][0]["expected"] = "x" * (64 * 1024)
    with pytest.raises(ValueError, match="64 KiB"):
        validate_functional_profile(oversized)
    source, target, comparison = _evidence()
    target["jobId"] = "other-job"
    with pytest.raises(ValueError, match="identity mismatch"):
        assess_functional_profile(_profile(), source, target, comparison)
    target["jobId"] = source["jobId"]
    target["baselineReference"]["inputProfileHash"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="input profile identity mismatch"):
        assess_functional_profile(_profile(), source, target, comparison)


def test_input_profile_11_embeds_profile_without_changing_10_default():
    kwargs = dict(
        profile_id="safe", argv=[], stdin=None, environment={},
        working_directory=".", timeout_seconds=10, fixtures=[],
        observation_policy={"dimensions": ["output"]},
        comparison_policy={"output": {"stdoutMode": "json-structural"}},
    )
    old = build_input_profile(**kwargs)
    new = build_input_profile(**kwargs, functional_profile=_profile())
    assert old["schemaVersion"] == "1.0"
    assert new["schemaVersion"] == "1.1"
    assert "functionalProfile" not in old
    validate_evaluation_contract(old)
    validate_evaluation_contract(new)
