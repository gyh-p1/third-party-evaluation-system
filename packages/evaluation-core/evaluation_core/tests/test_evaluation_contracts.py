import json
from pathlib import Path

import jsonschema
import pytest
from referencing import Registry, Resource

from evaluation_core.evaluation_contracts import (
    EvaluationContractError,
    canonicalize_legacy_evaluation_fields,
    validate_evaluation_contract,
)


CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "evaluation-contracts"


def test_enum_contract_defines_canonical_verdicts_and_states():
    schema = json.loads(
        (CONTRACTS_DIR / "enums.schema.json").read_text(encoding="utf-8")
    )

    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$defs"]["codeVerdict"]["enum"] == [
        "passed",
        "semantic_pass",
        "limited-pass",
        "failed",
        "inconclusive",
    ]
    assert schema["$defs"]["behaviorVerdict"]["enum"] == [
        "matched",
        "semantic_pass",
        "partial",
        "mismatched",
        "inconclusive",
    ]
    assert schema["$defs"]["environmentStatus"]["enum"] == [
        "clean",
        "contaminated",
        "unavailable",
    ]


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _validator(schema_name: str) -> jsonschema.Draft202012Validator:
    schema = _read_json(CONTRACTS_DIR / schema_name)
    registry = Registry()
    for schema_path in CONTRACTS_DIR.glob("*.schema.json"):
        contents = _read_json(schema_path)
        registry = registry.with_resource(
            contents["$id"],
            Resource.from_contents(contents),
        )
    return jsonschema.Draft202012Validator(schema, registry=registry)


def _validate_fixture(schema_name: str, fixture_name: str) -> None:
    fixture = _read_json(CONTRACTS_DIR / "fixtures" / fixture_name)
    _validator(schema_name).validate(fixture)


def test_minimal_input_profile_fixture_validates():
    _validate_fixture("input-profile.schema.json", "minimal-input-profile.json")


def test_minimal_agent_run_request_fixture_validates():
    _validate_fixture("agent-run-request.schema.json", "minimal-agent-run-request.json")


def test_build_only_contract_fixtures_validate():
    _validate_fixture("agent-run-request-1.2.schema.json", "minimal-agent-run-request-1.2.json")
    _validate_fixture("evaluation-report-3.2.schema.json", "build-only-report-3.2.json")


@pytest.mark.parametrize("name", ["source-preflight-manifest", "source-preflight-report", "job-closure", "job-annotation", "agent-call-record"])
def test_platform_addition_fixtures_use_actual_loader(name):
    fixture = _read_json(CONTRACTS_DIR / "fixtures" / (name + ".json"))
    assert validate_evaluation_contract(fixture) == fixture


def test_closure_contract_rejects_complete_without_confirmed_cleanup():
    fixture = _read_json(CONTRACTS_DIR / "fixtures/job-closure.json")
    fixture.update(complete=True, cleanupConfirmed=False, issues=[])
    with pytest.raises(EvaluationContractError):
        validate_evaluation_contract(fixture)


@pytest.mark.parametrize("invalid_claim", ["none", "execution", "behavior", "comparison", "coverage", "missing-assessment"])
def test_build_only_report_contract_rejects_behavior_claims(invalid_claim):
    schema_name = "evaluation-report-3.2.schema.json"
    report = _read_json(CONTRACTS_DIR / "fixtures" / "build-only-report-3.2.json")
    report["schemaVersion"] = "3.2"
    report["evaluationMode"] = "build-only"
    report["buildAssessment"] = {"source": "passed", "target": "failed"}
    report["comparisonRef"] = None
    report["outcome"].update(runVerdict="not-evaluated", codeVerdict="inconclusive", behaviorVerdict="inconclusive")
    for run in report["runs"].values():
        run["execution"]["performed"] = False
    if invalid_claim == "execution":
        report["runs"]["source"]["execution"]["performed"] = True
    elif invalid_claim == "behavior":
        report["outcome"]["behaviorVerdict"] = "matched"
    elif invalid_claim == "comparison":
        report["comparisonRef"] = "comparison/result.json"
    elif invalid_claim == "coverage":
        report["outcome"]["evidenceCoverage"]["matchedDimensions"] = 1
    elif invalid_claim == "missing-assessment":
        report.pop("buildAssessment")
    if invalid_claim == "none":
        _validator(schema_name).validate(report)
    else:
        with pytest.raises(jsonschema.ValidationError):
            _validator(schema_name).validate(report)


def test_minimal_baseline_reference_fixture_validates():
    _validate_fixture(
        "baseline-reference.schema.json",
        "minimal-baseline-reference.json",
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda profile: profile["criticalCapabilities"][0].__setitem__(
            "capabilityId", "Credential_Query"
        ),
        lambda profile: profile["criticalCapabilities"][0].__setitem__(
            "critical", False
        ),
    ],
)
def test_diagnostic_profile_rejects_invalid_capability_authority(mutate):
    profile = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-diagnostic-profile.json"
    )
    mutate(profile)

    with pytest.raises(jsonschema.ValidationError):
        _validator("diagnostic-profile.schema.json").validate(profile)


def test_baseline_reference_rejects_legacy_source_hash():
    schema = _read_json(CONTRACTS_DIR / "baseline-reference.schema.json")
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-baseline-reference.json"
    )
    fixture["sourceHash"] = fixture.pop("artifactHash")

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(fixture)


def test_minimal_source_evidence_bundle_fixture_validates():
    _validate_fixture(
        "evidence-bundle.schema.json",
        "minimal-source-bundle.json",
    )


def test_minimal_target_evidence_bundle_fixture_validates():
    _validate_fixture(
        "evidence-bundle.schema.json",
        "minimal-target-bundle.json",
    )


def test_matched_comparison_fixture_validates():
    _validate_fixture(
        "comparison-result.schema.json",
        "matched-comparison.json",
    )


def test_mismatch_comparison_fixture_validates():
    _validate_fixture(
        "comparison-result.schema.json",
        "mismatch-comparison.json",
    )


def test_evaluation_report_contract_accepts_only_schema_version_3():
    report_3 = _read_json(
        CONTRACTS_DIR / "fixtures" / "dual-runner-report-3.0.json"
    )

    assert validate_evaluation_contract(report_3)["schemaVersion"] == "3.0"

    report_2 = {
        "schemaVersion": "2.0",
        "kind": "codeconvert-evaluation-report",
    }
    with pytest.raises(EvaluationContractError, match="unsupported schemaVersion"):
        validate_evaluation_contract(report_2)


def test_evidence_bundle_requires_observation_status():
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-source-bundle.json"
    )
    del fixture["observations"]["filesystem"]["status"]

    with pytest.raises(jsonschema.ValidationError):
        _validator("evidence-bundle.schema.json").validate(fixture)


def test_evidence_bundle_rejects_legacy_snake_case_fields():
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-source-bundle.json"
    )
    fixture["runner_state_after"] = "READY"

    with pytest.raises(jsonschema.ValidationError):
        _validator("evidence-bundle.schema.json").validate(fixture)


def test_evidence_bundle_allows_build_prerequisite_diagnostic_with_detail():
    # Regression: every C# target job died with INFRA_ERROR because
    # build-prerequisite findings carry a `detail` payload and a null
    # `dimension`. The diagnostic schema must accept both — `detail` as an
    # allowed object property, and `dimension` present but null.
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-source-bundle.json"
    )
    fixture["collectorDiagnostics"] = [
        {
            "code": "CSPROJ_MISSING",
            "severity": "warning",
            "dimension": None,
            "message": "no .csproj found for C# sources",
            "detail": {"csFiles": ["Program.cs"]},
        }
    ]

    _validator("evidence-bundle.schema.json").validate(fixture)


def test_evidence_bundle_diagnostic_still_requires_dimension():
    # The fix must not weaken the schema: `dimension` stays required, so a
    # diagnostic that omits it (the original producer bug) is still rejected.
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-source-bundle.json"
    )
    fixture["collectorDiagnostics"] = [
        {"code": "X", "severity": "warning", "message": "m", "detail": {}}
    ]

    with pytest.raises(jsonschema.ValidationError):
        _validator("evidence-bundle.schema.json").validate(fixture)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("caseId", "case-001"),
        (
            "evidenceCoverage",
            {
                "applicableDimensions": 1,
                "observedDimensions": 1,
                "matchedDimensions": 1,
                "mismatchedDimensions": 0,
                "inconclusiveDimensions": 0,
                "coverageRatio": 1.0,
            },
        ),
        ("criticalMismatches", []),
        ("allowedDifferences", []),
        ("score", None),
    ],
)
def test_comparison_rejects_removed_projection_fields(field, value):
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "matched-comparison.json"
    )
    fixture[field] = value

    with pytest.raises(jsonschema.ValidationError):
        _validator("comparison-result.schema.json").validate(fixture)


def test_python_loader_validates_every_canonical_fixture():
    fixture_names = [
        "minimal-agent-run-request.json",
        "minimal-input-profile.json",
        "minimal-baseline-reference.json",
        "minimal-source-bundle.json",
        "minimal-target-bundle.json",
        "matched-comparison.json",
        "mismatch-comparison.json",
        "same-runner-report-3.0.json",
        "dual-runner-report-3.0.json",
        "dual-runner-contaminated-report-3.0.json",
        "source-unavailable-report-3.0.json",
    ]

    for fixture_name in fixture_names:
        fixture = _read_json(CONTRACTS_DIR / "fixtures" / fixture_name)
        assert validate_evaluation_contract(fixture) == fixture


def test_evaluation_report_3_rejects_legacy_top_level_runner_fields():
    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "dual-runner-report-3.0.json"
    )
    fixture["selectedRunner"] = "windows-vm-agent-x64"

    with pytest.raises(EvaluationContractError, match="selectedRunner"):
        validate_evaluation_contract(fixture)


def test_python_legacy_adapter_maps_known_fields_without_dual_write():
    legacy = {
        "job_id": "eval-1",
        "case_id": "case-1",
        "status": "COMPLETED",
        "phase": "FINISHED",
        "finalVerdict": "passed",
        "selected_runner": "windows-vm-agent-x64",
        "environment": {
            "runner_state_after": "READY",
            "baseline_snapshot": "clean-baseline",
            "contaminated": False,
        },
        "compile": {"status": "completed"},
    }

    canonical = canonicalize_legacy_evaluation_fields(legacy)

    assert canonical["jobId"] == "eval-1"
    assert canonical["caseId"] == "case-1"
    assert canonical["jobStatus"] == "COMPLETED"
    assert canonical["jobPhase"] == "FINISHED"
    assert canonical["codeVerdict"] == "passed"
    assert canonical["selectedRunner"] == "windows-vm-agent-x64"
    assert canonical["environment"]["runnerStateAfter"] == "READY"
    assert canonical["environment"]["baselineSnapshot"] == "clean-baseline"
    assert canonical["compile"] == {"status": "completed"}
    assert "finalVerdict" not in canonical
    assert "runner_state_after" not in canonical["environment"]
    assert legacy["job_id"] == "eval-1"
    assert legacy["environment"]["runner_state_after"] == "READY"


def test_python_legacy_adapter_rejects_alias_conflicts():
    with pytest.raises(
        EvaluationContractError,
        match="finalVerdict.*codeVerdict",
    ):
        canonicalize_legacy_evaluation_fields(
            {
                "finalVerdict": "failed",
                "codeVerdict": "passed",
            }
        )


def test_python_loader_reports_unknown_kind_and_validation_path():
    with pytest.raises(EvaluationContractError, match="unsupported.*unknown"):
        validate_evaluation_contract({"kind": "unknown"})

    fixture = _read_json(
        CONTRACTS_DIR / "fixtures" / "minimal-input-profile.json"
    )
    fixture["timeoutSeconds"] = 0
    with pytest.raises(EvaluationContractError, match=r"\$\.timeoutSeconds"):
        validate_evaluation_contract(fixture)
