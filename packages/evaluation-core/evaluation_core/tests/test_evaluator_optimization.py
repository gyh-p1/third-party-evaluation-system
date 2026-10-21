"""Data-only regressions for dataset-4 evaluator findings; no programs run."""
import copy
import json

import pytest

from evaluation_core.evaluation_contracts import CONTRACTS_DIR, EvaluationContractError, validate_evaluation_contract
from evaluation_core.evidence_comparator import ComparisonOptions, compare_streams
from evaluation_core.phase_timeouts import resolve_phase_timeouts
from evaluation_core.submission_admission import AllowedTask, BlockedTask, admit_single
from evaluation_core.tests.test_submission_admission import NOW, _batch_auth, _row, _task


@pytest.mark.parametrize("classified,submitted", [
    ("csharp-to-python", "dotnet-to-python"), ("python-to-csharp", "python-to-dotnet"),
    ("c#-to-go", "dotnet-to-go"), ("cpp-to-python", "c++-to-python"),
])
def test_documented_aliases_share_direction_identity(classified, submitted):
    task = _task(direction=submitted)
    row = _row(task)
    row["dir"] = classified
    assert isinstance(admit_single(task, row, _batch_auth(), NOW), AllowedTask)


@pytest.mark.parametrize("change,field", [
    ({"dir": "c-to-python"}, "direction"), ({"case": "different"}, "caseId"), ({"id": "different"}, "taskId"),
])
def test_aliases_never_hide_other_identity_differences(change, field):
    task = _task(direction="dotnet-to-python")
    row = _row(task)
    row.update(change)
    decision = admit_single(task, row, _batch_auth(), NOW)
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "identity_mismatch"
    assert field in [item["field"] for item in decision.details]


def test_changed_missing_and_added_files_are_diagnosed_without_source_text():
    task = _task(hashes={"same.cs": "ab" * 32, "new.cs": "ab" * 32})
    row = _row(task, hashes={"same.cs": "cd" * 32, "removed.cs": "ef" * 32})
    decision = admit_single(task, row, _batch_auth(), NOW)
    detail = decision.details[0]
    assert detail["changedFiles"] == ["same.cs"]
    assert detail["missingFiles"] == ["removed.cs"]
    assert detail["extraFiles"] == ["new.cs"]
    assert detail["missingContentCount"] == detail["extraContentCount"] == 2
    assert detail["submittedFileCount"] == 2


def test_duplicate_content_counts_cannot_be_hidden_by_aliases():
    task = _task(direction="dotnet-to-python", hashes={"a.cs": "ab" * 32, "b.cs": "ab" * 32})
    row = _row(task, hashes={"a.cs": "ab" * 32})
    row["dir"] = "csharp-to-python"
    decision = admit_single(task, row, _batch_auth(), NOW)
    assert decision.blocking_reason == "identity_mismatch"
    assert decision.details[0]["extraContentCount"] == 1


@pytest.mark.parametrize("value,expected", [
    (None, "authorizedAt is missing or unparseable"),
    ("not-a-time", "authorizedAt is missing or unparseable"),
    ("2027-01-01T00:00:00Z", "authorizedAt is in the future"),
])
def test_auth_time_error_is_specific_and_never_relaxed(value, expected):
    task = _task()
    decision = admit_single(task, _row(task), _batch_auth(authorizedAt=value), NOW)
    assert isinstance(decision, BlockedTask)
    assert expected in decision.reason


def test_phase_budgets_separate_cold_build_from_run_and_keep_legacy_precedence():
    assert resolve_phase_timeouts({"buildTimeoutSeconds": 120}, {"timeoutSeconds": 30}) == {
        "build": 120, "buildSource": "manifest.buildTimeoutSeconds",
        "run": 30, "runSource": "inputProfile.timeoutSeconds",
    }
    assert resolve_phase_timeouts({"timeoutSeconds": 45}, {"timeoutSeconds": 30})["run"] == 45
    assert resolve_phase_timeouts({}, {})["build"] == 20


@pytest.mark.parametrize("value", [0, -1, True, 3601, "30", None])
def test_invalid_phase_budget_is_rejected(value):
    with pytest.raises(ValueError):
        resolve_phase_timeouts({"buildTimeoutSeconds": value}, {})


def _request_fixture(build_only=False):
    name = "minimal-agent-run-request-1.2.json" if build_only else "minimal-agent-run-request.json"
    value = json.loads((CONTRACTS_DIR / "fixtures" / name).read_text(encoding="utf-8"))
    value["schemaVersion"] = "1.3"
    value["manifest"]["buildTimeoutSeconds"] = 120
    return value


@pytest.mark.parametrize("build_only", [False, True])
def test_new_budget_request_validates_without_changing_old_schema(build_only):
    value = _request_fixture(build_only)
    assert validate_evaluation_contract(value) == value
    value["schemaVersion"] = "1.2" if build_only else "1.0"
    with pytest.raises(EvaluationContractError):
        validate_evaluation_contract(value)


def test_new_build_only_request_cannot_smuggle_runtime_or_oracle():
    value = _request_fixture(True)
    for owner, key, forbidden in (
        ("manifest", "runCommand", ["mock-program"]), ("manifest", "runTimeoutSeconds", 20),
        ("inputProfile", "stdin", "input"), ("inputProfile", "argv", ["input"]),
    ):
        candidate = copy.deepcopy(value)
        candidate[owner][key] = forbidden
        with pytest.raises(EvaluationContractError):
            validate_evaluation_contract(candidate)


@pytest.mark.parametrize("suffix", ["/needed.txt", "needed.txt", "/wrong.txt", "/nested/needed.txt"])
def test_v2_preserves_suffix_and_missing_separator(suffix):
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v2", "text_tokens": ["temporary-paths"],
        "workspace_path_pairs": [["/tmp/source/run/", "/tmp/target/run/"]]})
    source = {"normalizedText": "created /tmp/source/run/needed.txt"}
    target = {"normalizedText": "created /tmp/target/run" + suffix}
    originals = copy.deepcopy((source, target))
    diffs = compare_streams(source, target, {"mode": "normalized-text"}, options=options)
    assert diffs[0]["criticality"] == ("minor" if suffix == "/needed.txt" else "major")
    assert (source, target) == originals


def test_v2_unmapped_temp_paths_and_fixed_ports_remain_business_differences():
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v2", "text_tokens": ["temporary-paths"],
        "workspace_path_pairs": [["/tmp/source/run/", "/tmp/target/run/"]]})
    for source, target in (("/tmp/unknown/a.txt", "/tmp/unknown/b.txt"), ("port 443", "port 444")):
        diffs = compare_streams({"normalizedText": source}, {"normalizedText": target}, {"mode": "normalized-text"}, options=options)
        assert diffs[0]["criticality"] == "major"


def test_missing_oracle_and_invalid_observation_have_independent_reasons():
    from evaluation_core.source_preflight import assess_source_baseline
    from evaluation_core.tests.test_functional_assessment import _evidence
    source, _, _ = _evidence()
    assert assess_source_baseline(source, None) == {"status": "UNVERIFIED", "reasons": ["independent-frozen-oracle-not-provided"]}
    source["observations"]["output"]["status"] = "not-observed"
    source["execution"]["stdout"]["truncated"] = True
    result = assess_source_baseline(source, None)
    assert result["status"] == "UNVERIFIED"
    assert set(result["reasons"]) == {"independent-frozen-oracle-not-provided", "source-output-not-observed", "source-output-content-truncated"}


def test_two_equal_wrong_outputs_do_not_satisfy_independent_oracle():
    from evaluation_core.tests.test_functional_assessment import _evidence, _profile
    from evaluation_core.functional_assessment import assess_functional_profile
    source, target, comparison = _evidence()
    for bundle in (source, target):
        bundle["execution"]["stdout"]["structuredValue"] = {"ok": False}
    result = assess_functional_profile(_profile(), source, target, comparison)
    assert comparison["behaviorVerdict"] == "matched"
    assert result["summary"]["caseStatus"] != "PASS"


def test_v3_never_defaults_to_whole_temp_path_masking():
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v3"})
    assert "temporary-paths" not in options.text_tokens
    diffs = compare_streams({"normalizedText": "/tmp/a/suffix"}, {"normalizedText": "/tmp/b/wrong"}, {"mode": "normalized-text"}, options=options)
    assert diffs[0]["criticality"] == "major"
    with pytest.raises(ValueError, match="workspace_path_pairs"):
        ComparisonOptions.from_mapping({"preset": "noise-tolerant-v3", "text_tokens": ["temporary-paths"]})


def test_v3_maps_only_declared_roots_and_protects_relationships_and_suffixes():
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v3", "text_tokens": ["temporary-paths"],
        "workspace_path_pairs": [["/tmp/source/run/", "C:\\Temp\\target\\run\\"]]})
    source = {"normalizedText": "open /tmp/source/run/out.dat then /tmp/source/run/out.dat"}
    good = {"normalizedText": "open C:\\Temp\\target\\run\\out.dat then C:\\Temp\\target\\run\\out.dat"}
    bad = {"normalizedText": "open C:\\Temp\\target\\run\\out.dat then C:\\Temp\\target\\runout.dat"}
    assert compare_streams(source, good, {"mode": "normalized-text"}, options=options)[0]["criticality"] == "minor"
    assert compare_streams(source, bad, {"mode": "normalized-text"}, options=options)[0]["criticality"] == "major"


@pytest.mark.parametrize("name", ["minimal-agent-run-request-1.3", "source-preflight-manifest-1.1", "job-artifact-readiness"])
def test_new_protocol_fixtures_validate(name):
    value = json.loads((CONTRACTS_DIR / "fixtures" / (name + ".json")).read_text(encoding="utf-8"))
    assert validate_evaluation_contract(value) == value


@pytest.mark.parametrize("second_digest", ["ab" * 32, "cd" * 32])
def test_same_basename_in_different_directories_preserves_every_classified_digest(second_digest):
    task = _task(hashes={"a/main.cs": "ab" * 32, "b/main.cs": second_digest})
    row = _row(task)
    row["details"]["files"] = [{"name": "main.cs", "path": path, "sha256": digest, "credentialFindings": []}
        for path, digest in task.source_file_hashes.items()]
    assert isinstance(admit_single(task, row, _batch_auth(), NOW), AllowedTask)


def test_upload_cannot_drop_one_of_two_same_named_classified_files():
    task = _task(hashes={"main.cs": "ab" * 32})
    row = _row(task)
    row["details"]["files"] = [{"name": "main.cs", "path": path, "sha256": "ab" * 32, "credentialFindings": []}
        for path in ("a/main.cs", "b/main.cs")]
    result = admit_single(task, row, _batch_auth(), NOW)
    assert isinstance(result, BlockedTask) and result.blocking_reason == "identity_mismatch"
    assert result.details[0]["classifiedFileCount"] == 2
    assert result.details[0]["missingContentCount"] == 1


def test_ambiguous_duplicate_classifier_records_are_not_silently_collapsed():
    task = _task()
    row = _row(task)
    row["details"]["files"].append(copy.deepcopy(row["details"]["files"][0]))
    result = admit_single(task, row, _batch_auth(), NOW)
    assert isinstance(result, BlockedTask) and result.blocking_reason == "missing_classification"


@pytest.mark.parametrize("configured", ["false", "true", 1, None, []])
def test_network_isolation_requires_a_real_boolean_not_truthy_json(configured):
    task = _task()
    result = admit_single(task, _row(task, network_scope="public"),
        _batch_auth(networkIsolation={"configured": configured}), NOW)
    assert isinstance(result, BlockedTask) and result.blocking_reason == "batch_authorization_invalid"
    assert "configured must be boolean" in result.reason


@pytest.mark.parametrize("network", [True, "configured", ["configured"]])
def test_malformed_network_authorization_is_rejected_without_exception(network):
    task = _task()
    result = admit_single(task, _row(task, network_scope="public"), _batch_auth(networkIsolation=network), NOW)
    assert isinstance(result, BlockedTask) and result.blocking_reason == "batch_authorization_invalid"


@pytest.mark.parametrize("source,target", [(443, 444), (32768, 32769), (50000, 50001), (65534, 65535)])
def test_v3_default_preserves_fixed_business_ports_even_in_ephemeral_range(source, target):
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v3"})
    diffs = compare_streams({"normalizedText": f"configured service port {source}"},
        {"normalizedText": f"configured service port {target}"}, {"mode": "normalized-text"}, options=options)
    assert diffs and diffs[0]["criticality"] == "major"


@pytest.mark.parametrize("preset", ["noise-tolerant-v1", "noise-tolerant-v2", "noise-tolerant-v3"])
def test_declared_port_noise_and_legacy_defaults_remain_compatible(preset):
    config = {"preset": preset}
    if preset == "noise-tolerant-v3":
        config["text_tokens"] = ["ephemeral-ports"]
    options = ComparisonOptions.from_mapping(config)
    diffs = compare_streams({"normalizedText": "allocated port 50000; same port 50000"},
        {"normalizedText": "allocated port 50001; same port 50001"}, {"mode": "normalized-text"}, options=options)
    assert diffs and diffs[0]["criticality"] == "minor"
    wrong = compare_streams({"normalizedText": "allocated port 50000; same port 50000"},
        {"normalizedText": "allocated port 50001; same port 50002"}, {"mode": "normalized-text"}, options=options)
    assert wrong and wrong[0]["criticality"] == "major"
