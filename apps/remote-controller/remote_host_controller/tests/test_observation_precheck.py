"""Observation-obligation precheck (T02-d).

The precedent these tests protect: an unsupported dimension must be discovered
*before* the job is accepted, and an unreadable capability must never be
reported as satisfied.
"""
import pytest

from remote_host_controller.app.services.observation_precheck import (
    OBLIGATION_INDETERMINATE,
    OBLIGATION_OUT_OF_SCOPE,
    OBLIGATION_SATISFIED,
    OBLIGATION_UNSATISFIED,
    check_role_observation_obligation,
    summarize_observation_precheck,
)


def _health(*dimensions: str) -> dict:
    return {"supportedEvidenceDimensions": list(dimensions or ("output",))}


def test_supported_dimensions_are_satisfied():
    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output", "processes"],
        health=_health("output", "processes", "filesystem"),
        runner_id="linux-vm-agent-x64",
    )

    assert check.status == OBLIGATION_SATISFIED
    assert check.blocks_submission is False
    assert check.missingDimensions == []


def test_missing_dimension_blocks_and_names_it():
    check = check_role_observation_obligation(
        role="target",
        required_dimensions=["output", "network"],
        health=_health("output"),
    )

    # `network` is outside release scope, so it must be classified that way
    # rather than as a plain per-runner gap.
    assert check.status == OBLIGATION_OUT_OF_SCOPE
    assert check.outOfScopeDimensions == ["network"]
    assert check.blocks_submission is True
    assert "outside the current release scope" in check.message


def test_in_scope_but_unsupported_dimension_is_unsatisfied():
    check = check_role_observation_obligation(
        role="target",
        required_dimensions=["output", "filesystem"],
        health=_health("output"),
        runner_id="macos-vm-agent-x64",
    )

    assert check.status == OBLIGATION_UNSATISFIED
    assert check.missingDimensions == ["filesystem"]
    assert check.blocks_submission is True
    assert "cannot be answered" in check.message


def test_missing_capability_is_indeterminate_and_defers_to_midrun_check():
    """No facts must not read as "satisfied", but must not block submission either.

    The mid-run preflight fails closed, so blocking here would duplicate that
    decision in the weaker place and would break mock/offline submission paths.
    """
    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output", "processes"],
        health=None,
    )

    assert check.status == OBLIGATION_INDETERMINATE
    assert check.blocks_submission is False
    assert "unverified" in check.message
    assert "do not treat this as supported" in check.message


def test_malformed_capability_list_is_indeterminate_without_blocking():
    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output"],
        health={"supportedEvidenceDimensions": "output"},
    )

    assert check.status == OBLIGATION_INDETERMINATE
    assert check.blocks_submission is False


def test_capability_list_with_non_string_entry_is_indeterminate():
    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output"],
        health={"supportedEvidenceDimensions": ["output", 7]},
    )

    assert check.status == OBLIGATION_INDETERMINATE
    assert check.blocks_submission is False


def test_unknown_dimension_reported_by_runner_is_refused_without_blocking():
    """A newer agent advertising an unknown dimension must not be guessed at."""
    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output"],
        health=_health("output", "registry"),
    )

    assert check.status == OBLIGATION_INDETERMINATE
    assert check.outOfScopeDimensions == ["registry"]
    assert "does not understand" in check.message
    assert check.blocks_submission is False


def test_absent_capability_key_yields_empty_set_not_crash():
    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output"],
        health={},
    )

    # Empty capability list is a real claim ("collects nothing"): honoured.
    assert check.status == OBLIGATION_UNSATISFIED
    assert check.missingDimensions == ["output"]


def test_no_required_dimensions_is_trivially_satisfied():
    check = check_role_observation_obligation(
        role="source", required_dimensions=[], health=_health("output")
    )

    assert check.status == OBLIGATION_SATISFIED


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------


def test_summary_reports_gaps_per_role_without_masking():
    source = check_role_observation_obligation(
        role="source", required_dimensions=["output"], health=_health("output")
    )
    target = check_role_observation_obligation(
        role="target", required_dimensions=["output", "filesystem"],
        health=_health("output"),
    )

    summary = summarize_observation_precheck([source, target])

    assert summary["observationReady"] is False
    assert summary["blockingRoles"] == ["target"]
    assert [entry["role"] for entry in summary["roles"]] == ["source", "target"]


def test_summary_is_ready_only_when_every_role_is_satisfied():
    checks = [
        check_role_observation_obligation(
            role=role, required_dimensions=["output"], health=_health("output")
        )
        for role in ("source", "target")
    ]

    summary = summarize_observation_precheck(checks)

    assert summary["observationReady"] is True
    assert summary["blockingRoles"] == []


def test_summary_surfaces_indeterminate_roles_without_blocking():
    check = check_role_observation_obligation(
        role="target", required_dimensions=["output"], health=None
    )

    summary = summarize_observation_precheck([check])

    assert summary["observationReady"] is True
    assert summary["blockingRoles"] == []
    assert summary["indeterminateRoles"] == ["target"]


def test_role_check_serialises_to_plain_json_types():
    import json

    check = check_role_observation_obligation(
        role="source",
        required_dimensions=["output", "processes"],
        health=_health("output"),
        runner_id="windows-vm-agent-x64",
    )

    payload = json.loads(json.dumps(check.to_dict()))
    assert payload["role"] == "source"
    assert payload["runnerId"] == "windows-vm-agent-x64"
    assert payload["missingDimensions"] == ["processes"]
