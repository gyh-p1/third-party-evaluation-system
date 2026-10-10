import pytest


def test_failure_code_contains_only_the_seven_public_root_causes():
    from remote_host_controller.app.models.failures import FailureCode

    assert {code.value for code in FailureCode} == {
        "CONTROLLER_UNAVAILABLE",
        "AGENT_UNAVAILABLE",
        "CONTRACT_MISMATCH",
        "RUNTIME_UNAVAILABLE",
        "INVALID_EVIDENCE",
        "WORKFLOW_ERROR",
        "CODE_RESULT",
    }


def test_classify_failure_maps_known_boundaries_without_aliases():
    from remote_host_controller.app.models.failures import classify_failure
    from remote_host_controller.app.services.agent_client import AgentUnavailableError
    from remote_host_controller.app.services.job_staging import StagingIntegrityError
    from remote_host_controller.app.services.vm_provider import VmOperationError

    cases = [
        (
            AgentUnavailableError(
                "agent offline",
                code="AGENT_UNAVAILABLE",
                retryable=True,
            ),
            "PREPARING_SOURCE",
            ("AGENT_UNAVAILABLE", "agent", True),
        ),
        (
            AgentUnavailableError(
                "contract differs",
                code="CONTRACT_MISMATCH",
                retryable=False,
            ),
            "PREPARING_SOURCE",
            ("CONTRACT_MISMATCH", "agent", False),
        ),
        (
            AgentUnavailableError(
                "runtime missing",
                code="RUNTIME_UNAVAILABLE",
                retryable=False,
            ),
            "PREPARING_SOURCE",
            ("RUNTIME_UNAVAILABLE", "runtime", False),
        ),
        (
            ValueError("EvidenceBundle identity mismatch"),
            "COLLECTING_TARGET",
            ("INVALID_EVIDENCE", "agent", False),
        ),
        (
            StagingIntegrityError("staging manifest mismatch"),
            "QUEUED",
            ("WORKFLOW_ERROR", "controller", False),
        ),
        (
            VmOperationError("SNAPSHOT_RESTORE_FAILED", "restore failed"),
            "RESTORING_TARGET",
            ("AGENT_UNAVAILABLE", "agent", False),
        ),
        (
            RuntimeError("unexpected persistence failure"),
            "COMPARING",
            ("WORKFLOW_ERROR", "controller", False),
        ),
    ]

    for error, phase, expected in cases:
        failure = classify_failure(error, phase=phase)
        assert (failure.code.value, failure.owner, failure.retryable) == expected
        assert failure.phase == phase
        assert failure.message == str(error)


def test_stack_failure_serialization_and_report_projection_keep_distinct_contracts():
    from remote_host_controller.app.models.failures import (
        FailureCode,
        StackFailure,
        failure_to_report,
    )

    failure = StackFailure(
        code=FailureCode.WORKFLOW_ERROR,
        message="staging changed after queueing",
        owner="controller",
        phase="QUEUED",
        retryable=False,
    )

    assert failure.to_dict() == {
        "code": "WORKFLOW_ERROR",
        "message": "staging changed after queueing",
        "owner": "controller",
        "phase": "QUEUED",
        "retryable": False,
    }
    assert failure_to_report(failure) == {
        "type": "WORKFLOW_ERROR",
        "category": "policy",
        "reason": "staging changed after queueing",
    }


def test_canonical_job_state_exposes_structured_last_error():
    from remote_host_controller.app.api.jobs import _canonical_state

    last_error = {
        "code": "INVALID_EVIDENCE",
        "message": "bundle identity mismatch",
        "owner": "agent",
        "phase": "COLLECTING_SOURCE",
        "retryable": False,
    }

    assert _canonical_state({"last_error": last_error})["lastError"] == last_error


@pytest.mark.parametrize(
    ("verdict", "behavior_verdict", "expected"),
    [
        ("passed", "matched", None),
        ("semantic_pass", "semantic_pass", None),
        ("limited-pass", "partial", "CODE_RESULT"),
        ("failed", "mismatched", "CODE_RESULT"),
        ("inconclusive", "inconclusive", "CODE_RESULT"),
    ],
)
def test_code_result_failure_covers_all_non_successful_report_verdicts(
    verdict,
    behavior_verdict,
    expected,
):
    from remote_host_controller.app.models.failures import code_result_failure

    failure = code_result_failure(
        code_verdict=verdict,
        behavior_verdict=behavior_verdict,
        message="canonical result",
        phase="COMPARING",
    )

    assert (failure.code.value if failure else None) == expected
