import json
from pathlib import Path

from evaluation_core.evaluation_contracts import validate_evaluation_contract

CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "evaluation-contracts"


def _load_fixture(name: str) -> dict:
    return json.loads((CONTRACTS_DIR / "fixtures" / name).read_text(encoding="utf-8"))


def test_build_baseline_reference_validates_against_schema():
    from evaluation_core.baseline_reference_builder import (
        build_baseline_reference,
    )

    ref = build_baseline_reference(
        artifact_hash="sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        input_profile_hash="sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        artifact_language="python",
        os="windows",
        arch="x64",
        snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        toolchain_fingerprint={},
        collector_version="1.0.0",
        agent_version="0.3.0",
    )
    assert validate_evaluation_contract(ref) == ref


def test_compute_artifact_hash_format():
    from evaluation_core.baseline_reference_builder import (
        compute_artifact_hash,
    )

    h = compute_artifact_hash("hello world")
    assert h.startswith("sha256:")
    assert len(h) == 7 + 64  # "sha256:" + 64 hex chars
    # All hex chars must be lowercase
    assert h[7:].islower()
    assert all(c in "0123456789abcdef" for c in h[7:])


def test_compute_artifact_hash_same_content_same_hash():
    from evaluation_core.baseline_reference_builder import (
        compute_artifact_hash,
    )

    assert compute_artifact_hash("abc") == compute_artifact_hash("abc")
    assert compute_artifact_hash(b"abc") == compute_artifact_hash("abc")


def test_compute_artifact_hash_different_content_different_hash():
    from evaluation_core.baseline_reference_builder import (
        compute_artifact_hash,
    )

    assert compute_artifact_hash("abc") != compute_artifact_hash("abd")


def test_build_baseline_reference_matches_minimal_fixture():
    from evaluation_core.baseline_reference_builder import (
        build_baseline_reference,
    )

    fixture = _load_fixture("minimal-baseline-reference.json")
    ref = build_baseline_reference(
        artifact_hash=fixture["artifactHash"],
        input_profile_hash=fixture["inputProfileHash"],
        artifact_language=fixture["artifactLanguage"],
        os=fixture["os"],
        arch=fixture["arch"],
        snapshot=fixture["snapshot"],
        toolchain_fingerprint=fixture["toolchainFingerprint"],
        collector_version=fixture["collectorVersion"],
        agent_version=fixture["agentVersion"],
    )

    assert ref == fixture
