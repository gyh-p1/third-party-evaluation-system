"""Original byte evidence invariants; all inputs are in-memory test data."""
import copy
import hashlib
import json

import pytest

from evaluation_core.evidence_builder import build_stream_evidence
from evaluation_core.raw_streams import attach_raw_streams, decode_raw_streams, verify_raw_capture_request
from evaluation_core.build_validation_contract import validate_build_validation
from evaluation_core.evaluation_contracts import CONTRACTS_DIR, validate_evaluation_contract, EvaluationContractError


def captured_bundle(content=b"one\r\n\xff", *, full_content=None, complete=True):
    entire = content if full_content is None else full_content
    stream = build_stream_evidence(content.decode("utf-8", errors="replace"), truncated=len(content) != len(entire))
    stream.update(digest="sha256:" + hashlib.sha256(entire).hexdigest(), sizeBytes=len(entire))
    step = {"status": "completed", "exitCode": 0, "timedOut": False,
        "stdout": stream, "stderr": build_stream_evidence("")}
    bundle = {"runRole": "source", "build": copy.deepcopy(step), "execution": step, "collectorDiagnostics": []}
    raw = {"stdout_raw": content, "stdout_capture_complete": complete,
        "stdout_truncated": len(content) != len(entire), "stderr_raw": b"", "stderr_capture_complete": True}
    attach_raw_streams(role="source", phase="execution", raw=raw, step=step, diagnostics=bundle["collectorDiagnostics"])
    return bundle


def test_complete_bytes_roundtrip_without_reencoding_text():
    bundle = captured_bundle()
    records = decode_raw_streams(bundle)
    assert records["evidence/source-execution-stdout.bin"] == b"one\r\n\xff"
    assert records["evidence/source-execution-stderr.bin"] == b""
    assert bundle["execution"]["stdout"]["rawArtifactRef"].endswith("stdout.bin")


@pytest.mark.parametrize("complete,entire", [(True, b"abcdef"), (False, None)])
def test_prefix_or_incomplete_pipe_cannot_claim_full_raw_reference(complete, entire):
    bundle = captured_bundle(b"abc", full_content=entire, complete=complete)
    records = decode_raw_streams(bundle)
    assert records["evidence/source-execution-stdout.prefix.bin"] == b"abc"
    assert bundle["execution"]["stdout"]["rawArtifactRef"] is None


@pytest.mark.parametrize("change", [
    {"artifactRef": "../../outside.bin"}, {"artifactRef": "evidence/target-execution-stdout.bin"},
    {"capturedDigest": "sha256:" + "0" * 64}, {"capturedSizeBytes": True},
    {"streamSizeBytes": 0}, {"contentBase64": "not base64"}, {"extra": "unexpected"},
])
def test_raw_stream_tampering_is_rejected(change):
    bundle = captured_bundle()
    bundle["collectorDiagnostics"][0]["detail"].update(change)
    with pytest.raises(ValueError):
        decode_raw_streams(bundle)


def test_duplicate_records_and_unbacked_references_are_rejected():
    bundle = captured_bundle()
    bundle["collectorDiagnostics"].append(copy.deepcopy(bundle["collectorDiagnostics"][0]))
    with pytest.raises(ValueError):
        decode_raw_streams(bundle)
    bundle = captured_bundle()
    bundle["collectorDiagnostics"] = []
    with pytest.raises(ValueError):
        decode_raw_streams(bundle)


def test_capture_is_opt_in_and_missing_requested_streams_are_not_synthesized():
    bundle = captured_bundle()
    with pytest.raises(ValueError, match="not frozen"):
        verify_raw_capture_request(bundle, {})
    assert len(verify_raw_capture_request(bundle, {"captureRawOutput": True, "runCommand": ["mock"]})) == 2
    bundle["collectorDiagnostics"] = []
    bundle["execution"]["stdout"]["rawArtifactRef"] = None
    bundle["execution"]["stderr"]["rawArtifactRef"] = None
    with pytest.raises(ValueError, match="no requested"):
        verify_raw_capture_request(bundle, {"captureRawOutput": True})


def test_legacy_opaque_reference_is_not_fetched_or_certified():
    bundle = captured_bundle()
    bundle["collectorDiagnostics"] = []
    bundle["execution"]["stdout"]["rawArtifactRef"] = "legacy-opaque-reference"
    assert verify_raw_capture_request(bundle, {}) == {}


@pytest.mark.parametrize("path", ["../a.ps1", "/a.ps1", "C:/a.ps1", "a\\b.ps1", "a//b.ps1", "a/./b.ps1", "a.py"])
def test_parser_plan_paths_are_explicit_and_bounded(path):
    with pytest.raises(ValueError):
        validate_build_validation({"schemaVersion": "1.0", "kind": "powershell-parser", "files": [path]})


def test_parser_plan_requires_nonempty_unique_files_and_supported_version():
    for files in ([], ["a.ps1", "a.ps1"]):
        with pytest.raises(ValueError):
            validate_build_validation({"schemaVersion": "1.0", "kind": "powershell-parser", "files": files})
    validate_build_validation({"schemaVersion": "1.0", "kind": "powershell-parser", "files": ["source/a.ps1"]})


def test_invalid_parser_witness_is_not_a_conversion_failure_or_pass():
    from evaluation_core.evaluation_engine import derive_evaluation_verdict
    source = {"build": {"status": "completed"}, "execution": {"status": "completed"}}
    target = {"build": {"status": "failed", "exitCode": 0}, "execution": {"status": "blocked"},
        "collectorDiagnostics": [{"code": "BUILD_VALIDATION_INVALID"}]}
    result = derive_evaluation_verdict(source, target, {"behaviorVerdict": "matched"})
    assert result["codeVerdict"] == "inconclusive"


@pytest.mark.parametrize("name", ["independent-error-input-profile-1.1", "source-preflight-parser-1.1", "offline-dependency-catalog"])
def test_new_capability_examples_use_real_wire_contracts(name):
    fixture = json.loads((CONTRACTS_DIR / "fixtures" / (name + ".json")).read_text(encoding="utf-8"))
    assert validate_evaluation_contract(fixture) == fixture


def test_parser_or_capture_cannot_be_smuggled_into_old_agent_schema():
    value = json.loads((CONTRACTS_DIR / "fixtures/minimal-agent-run-request-1.2.json").read_text(encoding="utf-8"))
    for field, content in (("captureRawOutput", True), ("buildValidation", {"kind": "powershell-parser", "schemaVersion": "1.0", "files": ["a.ps1"]})):
        candidate = copy.deepcopy(value)
        candidate["manifest"][field] = content
        with pytest.raises(EvaluationContractError):
            validate_evaluation_contract(candidate)


def test_error_oracle_example_consumes_array_json_pointer_and_expected_nonzero_exit():
    from evaluation_core.source_preflight import assess_source_baseline
    from evaluation_core.tests.test_functional_assessment import _evidence
    profile = json.loads((CONTRACTS_DIR / "fixtures/independent-error-input-profile-1.1.json").read_text(encoding="utf-8"))["functionalProfile"]
    bundle, _, _ = _evidence()
    bundle["caseId"] = profile["caseId"]
    bundle["execution"]["exitCode"] = 2
    bundle["execution"]["stdout"]["structuredValue"] = {"ok": False, "errors": [{"field": "host.name"}]}
    assert assess_source_baseline(bundle, profile)["status"] == "PASS"
    bundle["execution"]["stdout"]["structuredValue"]["errors"][0]["field"] = "wrong"
    assert assess_source_baseline(bundle, profile)["status"] == "UNVERIFIED"


def test_legacy_parser_zero_exit_cannot_certify_input_consumption():
    from evaluation_core.build_validation_contract import is_legacy_powershell_parser, verify_parser_evidence, LEGACY_PARSER_DIAGNOSTIC
    from evaluation_core.source_preflight import assess_build
    command = ["pwsh", "-NoProfile", "-Command", "[Parser]::ParseFile('',[ref]$null,[ref]$null)"]
    assert is_legacy_powershell_parser(command, "powershell")
    assert not is_legacy_powershell_parser(["gcc", "source.c"], "c")
    bundle = captured_bundle()
    with pytest.raises(ValueError):
        verify_parser_evidence(bundle, None, legacy_parser=True)
    bundle["collectorDiagnostics"].append({"code": LEGACY_PARSER_DIAGNOSTIC, "severity": "error"})
    verify_parser_evidence(bundle, None, legacy_parser=True)
    assert bundle["build"]["exitCode"] == 0 and assess_build(bundle) == "inconclusive"
