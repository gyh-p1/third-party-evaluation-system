import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from evaluation_core.evaluation_contracts import validate_evaluation_contract

CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "evaluation-contracts"


def _load_fixture(name: str) -> dict:
    return json.loads((CONTRACTS_DIR / "fixtures" / name).read_text(encoding="utf-8"))


# ── compute_digest ──────────────────────────────────────────────────


def test_compute_digest_has_sha256_prefix():
    from evaluation_core.evidence_builder import compute_digest

    d = compute_digest("hello")
    assert d.startswith("sha256:")


def test_compute_digest_hex_is_lowercase():
    from evaluation_core.evidence_builder import compute_digest

    d = compute_digest("hello")
    hex_part = d[7:]
    assert hex_part == hex_part.lower()
    assert all(c in "0123456789abcdef" for c in hex_part)


def test_compute_digest_preserves_newlines_separate_from_comparison_text():
    from evaluation_core.evidence_builder import build_stream_evidence, compute_digest

    assert compute_digest("a\r\nb") != compute_digest("a\nb")
    assert build_stream_evidence("a\r\nb")["normalizedText"] == build_stream_evidence("a\nb")["normalizedText"]


# ── build_stream_evidence ───────────────────────────────────────────


def test_build_stream_evidence_json_stdout_has_structured_value():
    from evaluation_core.evidence_builder import build_stream_evidence

    se = build_stream_evidence('{"key": "value"}')
    assert se["structuredValue"] == {"key": "value"}


def test_build_stream_evidence_non_json_stdout_null_structured_value():
    from evaluation_core.evidence_builder import build_stream_evidence

    se = build_stream_evidence("plain text output")
    assert se["structuredValue"] is None


def test_build_stream_evidence_truncation_does_not_change_digest():
    from evaluation_core.evidence_builder import (
        build_stream_evidence,
        compute_digest,
    )

    full_text = "x" * 1000
    truncated_text = full_text[:100]

    # digest always from full original text
    full_digest = compute_digest(full_text)

    se_truncated = build_stream_evidence(truncated_text, truncated=True, full_text_for_digest=full_text)
    assert se_truncated["truncated"] is True
    assert se_truncated["digest"] == full_digest


def test_build_stream_evidence_empty_output_has_empty_digest():
    from evaluation_core.evidence_builder import build_stream_evidence

    se = build_stream_evidence("")
    expected_empty = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert se["digest"] == expected_empty
    assert se["sizeBytes"] == 0


def test_build_stream_evidence_includes_all_required_fields():
    from evaluation_core.evidence_builder import build_stream_evidence

    se = build_stream_evidence("output", encoding="utf-8")
    required = {"rawArtifactRef", "normalizedText", "structuredValue", "digest", "sizeBytes", "truncated", "encoding"}
    assert set(se.keys()) == required
    assert se["rawArtifactRef"] is None
    assert se["encoding"] == "utf-8"


# ── build_execution_evidence ────────────────────────────────────────


def test_build_execution_evidence_completed_status_for_nonzero_exit():
    from evaluation_core.evidence_builder import build_execution_evidence

    step = {"success": True, "exit_code": 7, "stdout": "err", "stderr": "", "duration_ms": 100}
    ev = build_execution_evidence(step, timed_out=False)
    assert ev["status"] == "completed"
    assert ev["exitCode"] == 7
    assert ev["timedOut"] is False


def test_build_execution_evidence_timed_out():
    from evaluation_core.evidence_builder import build_execution_evidence

    step = {"success": False, "exit_code": None, "stdout": "", "stderr": "timeout", "duration_ms": 5000}
    ev = build_execution_evidence(step, timed_out=True)
    assert ev["status"] == "timed-out"


def test_build_execution_evidence_launch_failed():
    from evaluation_core.evidence_builder import build_execution_evidence

    step = {"success": False, "exit_code": None, "stdout": "", "stderr": "not found", "duration_ms": 5}
    ev = build_execution_evidence(step, timed_out=False)
    assert ev["status"] == "launch-failed"


# ── build_build_evidence ────────────────────────────────────────────


def test_build_build_evidence_completed():
    from evaluation_core.evidence_builder import build_build_evidence

    step = {"success": True, "exit_code": 0, "stdout": "", "stderr": "", "duration_ms": 50}
    ev = build_build_evidence(step)
    assert ev["status"] == "completed"


def test_build_build_evidence_failed():
    from evaluation_core.evidence_builder import build_build_evidence

    step = {"success": False, "exit_code": 1, "stdout": "", "stderr": "error", "duration_ms": 30}
    ev = build_build_evidence(step)
    assert ev["status"] == "failed"


# ── build_evidence_bundle ───────────────────────────────────────────


def test_build_evidence_bundle_validates_against_schema():
    from evaluation_core.evidence_builder import (
        build_build_evidence,
        build_evidence_bundle,
        build_execution_evidence,
        build_stream_evidence,
    )
    from evaluation_core.baseline_reference_builder import (
        build_baseline_reference,
    )

    baseline = build_baseline_reference(
        artifact_hash="sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        input_profile_hash="sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        artifact_language="cpp",
        os="windows",
        arch="x64",
        snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        toolchain_fingerprint={},
        collector_version="1.0.0",
        agent_version="0.3.0",
    )

    build = build_build_evidence({"success": True, "exit_code": 0, "stdout": "", "stderr": "", "duration_ms": 12})
    stdout_se = build_stream_evidence("expected failure\n")
    stderr_se = build_stream_evidence("")
    exec_ev = build_execution_evidence(
        {"success": True, "exit_code": 7, "stdout": "expected failure\n", "stderr": "", "duration_ms": 21},
        timed_out=False,
    )
    exec_ev["stdout"] = stdout_se
    exec_ev["stderr"] = stderr_se
    build["stdout"] = build_stream_evidence("")
    build["stderr"] = build_stream_evidence("")

    observations = {
        "output": {"status": "observed", "events": [], "limitations": []},
        "filesystem": {"status": "not-observed", "events": [], "limitations": ["collector not enabled in Phase 0"]},
        "processes": {"status": "not-observed", "events": [], "limitations": ["collector not enabled in Phase 0"]},
        "registry": {"status": "not-observed", "events": [], "limitations": ["collector not enabled in Phase 0"]},
        "network": {"status": "not-observed", "events": [], "limitations": ["collector not enabled in Phase 0"]},
    }
    coverage = {
        "dimensions": {
            "output": "observed",
            "filesystem": "not-observed",
            "processes": "not-observed",
            "registry": "not-observed",
            "network": "not-observed",
        }
    }

    runtime = {
        "os": "windows",
        "arch": "x64",
        "snapshot": "CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        "selectedRunner": "windows-vm-agent-x64",
        "agentVersion": "0.3.0",
        "workspaceRef": "workspace",
    }

    bundle = build_evidence_bundle(
        job_id="eval-safe-contract",
        case_id="safe-contract-fixture",
        run_role="source",
        input_profile_hash="sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        baseline_reference=baseline,
        runtime=runtime,
        build=build,
        execution=exec_ev,
        observations=observations,
        coverage=coverage,
        collector_diagnostics=[],
        created_at="2026-07-10T00:00:00Z",
    )

    assert validate_evaluation_contract(bundle) == bundle


def test_build_validated_evidence_bundle_derives_coverage_from_observations():
    from evaluation_core.evidence_builder import (
        build_validated_evidence_bundle,
    )

    fixture = _load_fixture("minimal-source-bundle.json")
    bundle = build_validated_evidence_bundle(
        job_id=fixture["jobId"],
        case_id=fixture["caseId"],
        run_role=fixture["runRole"],
        input_profile_hash=fixture["inputProfileHash"],
        baseline_reference=fixture["baselineReference"],
        runtime=fixture["runtime"],
        build=fixture["build"],
        execution=fixture["execution"],
        observations=fixture["observations"],
        collector_diagnostics=fixture["collectorDiagnostics"],
        created_at=fixture["createdAt"],
        bundle_id=fixture["bundleId"],
    )

    assert bundle == fixture


def test_build_validated_evidence_bundle_rejects_private_observation_fields():
    from evaluation_core.evaluation_contracts import EvaluationContractError
    from evaluation_core.evidence_builder import (
        build_validated_evidence_bundle,
    )

    fixture = _load_fixture("minimal-source-bundle.json")
    fixture["observations"]["registry"]["note"] = "private field"

    with pytest.raises(EvaluationContractError, match="note"):
        build_validated_evidence_bundle(
            job_id=fixture["jobId"],
            case_id=fixture["caseId"],
            run_role=fixture["runRole"],
            input_profile_hash=fixture["inputProfileHash"],
            baseline_reference=fixture["baselineReference"],
            runtime=fixture["runtime"],
            build=fixture["build"],
            execution=fixture["execution"],
            observations=fixture["observations"],
            collector_diagnostics=fixture["collectorDiagnostics"],
            created_at=fixture["createdAt"],
            bundle_id=fixture["bundleId"],
        )


def test_build_evidence_bundle_source_matches_fixture():
    from evaluation_core.evidence_builder import build_evidence_bundle

    fixture = _load_fixture("minimal-source-bundle.json")
    bundle = build_evidence_bundle(
        job_id=fixture["jobId"],
        case_id=fixture["caseId"],
        run_role=fixture["runRole"],
        input_profile_hash=fixture["inputProfileHash"],
        baseline_reference=fixture["baselineReference"],
        runtime=fixture["runtime"],
        build=fixture["build"],
        execution=fixture["execution"],
        observations=fixture["observations"],
        coverage=fixture["coverage"],
        collector_diagnostics=fixture["collectorDiagnostics"],
        created_at=fixture["createdAt"],
        bundle_id=fixture["bundleId"],
    )
    assert bundle == fixture


def test_build_evidence_bundle_target_matches_fixture():
    from evaluation_core.evidence_builder import build_evidence_bundle

    fixture = _load_fixture("minimal-target-bundle.json")
    bundle = build_evidence_bundle(
        job_id=fixture["jobId"],
        case_id=fixture["caseId"],
        run_role=fixture["runRole"],
        input_profile_hash=fixture["inputProfileHash"],
        baseline_reference=fixture["baselineReference"],
        runtime=fixture["runtime"],
        build=fixture["build"],
        execution=fixture["execution"],
        observations=fixture["observations"],
        coverage=fixture["coverage"],
        collector_diagnostics=fixture["collectorDiagnostics"],
        created_at=fixture["createdAt"],
        bundle_id=fixture["bundleId"],
    )
    assert bundle == fixture
