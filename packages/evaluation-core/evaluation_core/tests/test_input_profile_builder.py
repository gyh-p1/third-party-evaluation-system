import copy
import json
from pathlib import Path

import pytest

from evaluation_core.evaluation_contracts import validate_evaluation_contract

CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "evaluation-contracts"


def _load_fixture(name: str) -> dict:
    return json.loads((CONTRACTS_DIR / "fixtures" / name).read_text(encoding="utf-8"))


def test_build_input_profile_validates_against_schema():
    from evaluation_core.input_profile_builder import build_input_profile

    profile = build_input_profile(
        profile_id="safe-contract-fixture",
        argv=[],
        stdin=None,
        environment={},
        working_directory="workspace",
        timeout_seconds=30,
        fixtures=[],
        observation_policy={},
        comparison_policy={},
    )
    assert validate_evaluation_contract(profile) == profile


def test_compute_input_profile_hash_is_deterministic():
    from evaluation_core.input_profile_builder import (
        build_input_profile,
        compute_input_profile_hash,
    )

    profile = build_input_profile(
        profile_id="hash-test",
        argv=["arg1", "arg2"],
        stdin="hello",
        environment={"VAR": "val"},
        working_directory="ws",
        timeout_seconds=60,
        fixtures=[],
        observation_policy={"dimensions": ["output"]},
        comparison_policy={"output": {"stdoutMode": "exact"}},
    )
    h1 = compute_input_profile_hash(profile)
    h2 = compute_input_profile_hash(profile)
    assert h1 == h2
    assert h1.startswith("sha256:")


def test_compute_input_profile_hash_changes_when_comparison_policy_differs():
    from evaluation_core.input_profile_builder import (
        build_input_profile,
        compute_input_profile_hash,
    )

    base = build_input_profile(
        profile_id="hash-test",
        argv=[],
        stdin=None,
        environment={},
        working_directory="ws",
        timeout_seconds=30,
        fixtures=[],
        observation_policy={},
        comparison_policy={"output": {"stdoutMode": "exact"}},
    )
    changed = copy.deepcopy(base)
    changed["comparisonPolicy"]["output"]["stdoutMode"] = "normalized-text"

    assert compute_input_profile_hash(base) != compute_input_profile_hash(changed)


def test_compute_input_profile_hash_changes_when_observation_policy_differs():
    from evaluation_core.input_profile_builder import (
        build_input_profile,
        compute_input_profile_hash,
    )

    base = build_input_profile(
        profile_id="hash-test",
        argv=[],
        stdin=None,
        environment={},
        working_directory="ws",
        timeout_seconds=30,
        fixtures=[],
        observation_policy={"dimensions": ["output"]},
        comparison_policy={},
    )
    changed = copy.deepcopy(base)
    changed["observationPolicy"]["dimensions"] = ["output", "filesystem"]

    assert compute_input_profile_hash(base) != compute_input_profile_hash(changed)


def test_compute_input_profile_hash_ignores_field_order():
    from evaluation_core.input_profile_builder import (
        build_input_profile,
        compute_input_profile_hash,
    )

    p1 = build_input_profile(
        profile_id="order-test",
        argv=["a", "b"],
        stdin=None,
        environment={"X": "1", "Y": "2"},
        working_directory="ws",
        timeout_seconds=30,
        fixtures=[],
        observation_policy={},
        comparison_policy={},
    )
    # Same logical content, different construction order
    p2 = build_input_profile(
        profile_id="order-test",
        argv=["a", "b"],
        stdin=None,
        environment={"Y": "2", "X": "1"},
        working_directory="ws",
        timeout_seconds=30,
        fixtures=[],
        observation_policy={},
        comparison_policy={},
    )

    assert compute_input_profile_hash(p1) == compute_input_profile_hash(p2)


def test_build_input_profile_matches_minimal_fixture_structure():
    from evaluation_core.input_profile_builder import build_input_profile

    fixture = _load_fixture("minimal-input-profile.json")
    profile = build_input_profile(
        profile_id=fixture["profileId"],
        argv=fixture["argv"],
        stdin=fixture["stdin"],
        environment=fixture["environment"],
        working_directory=fixture["workingDirectory"],
        timeout_seconds=fixture["timeoutSeconds"],
        fixtures=fixture["fixtures"],
        observation_policy=fixture["observationPolicy"],
        comparison_policy=fixture["comparisonPolicy"],
    )

    assert profile == fixture
