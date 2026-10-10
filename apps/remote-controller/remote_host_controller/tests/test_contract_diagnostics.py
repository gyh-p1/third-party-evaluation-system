"""Contract-mismatch diagnostics (T02-c).

A bare ``CONTRACT_MISMATCH`` forces operators to re-probe every agent by hand to
learn which side drifted. These tests pin the additive expected/actual
diagnostics and, just as importantly, pin that no secret-bearing field can leak
through them.
"""
from datetime import datetime

import pytest

from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.agent_client import (
    AgentUnavailableError,
    validate_live_identity,
)

EXPECTED_HASH = "sha256:" + "a" * 64
ACTUAL_HASH = "sha256:" + "b" * 64

SECRET_MARKERS = ("token", "secret", "password", "authorization", "url", "config")


def _profile() -> RunnerProfile:
    return RunnerProfile(
        id="windows-vm-agent-x64",
        backend="agent",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        agent_url="http://192.168.195.128:9000",
        snapshot="CC-Eval-Windows-8Lang-R11",
    )


def _health(**overrides) -> dict:
    health = {
        "status": "ok",
        "version": "1.0.0",
        "contractSetHash": ACTUAL_HASH,
        "os": "windows",
        "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output"],
    }
    health.update(overrides)
    return health


def test_contract_mismatch_reports_expected_and_actual_hashes():
    with pytest.raises(AgentUnavailableError) as excinfo:
        validate_live_identity(
            _profile(), _health(), expected_contract_set_hash=EXPECTED_HASH
        )

    error = excinfo.value
    assert error.code == "CONTRACT_MISMATCH"
    assert error.retryable is False
    diagnostics = error.diagnostics

    assert diagnostics["runnerId"] == "windows-vm-agent-x64"
    assert diagnostics["expectedContractSetHash"] == EXPECTED_HASH
    assert diagnostics["actualContractSetHash"] == ACTUAL_HASH
    assert diagnostics["checkPhase"] == "live_identity"
    assert diagnostics["reasonCode"] == "CONTRACT_MISMATCH"
    datetime.fromisoformat(diagnostics["checkedAt"])


def test_contract_mismatch_with_absent_agent_hash_reports_null_not_empty():
    """A missing agent hash must be distinguishable from "agent has a hash".

    ``None`` says "the agent did not report one"; an empty string would be a
    claim about the agent's value and would mislead the operator.
    """
    health = _health()
    health.pop("contractSetHash")

    with pytest.raises(AgentUnavailableError) as excinfo:
        validate_live_identity(
            _profile(), health, expected_contract_set_hash=EXPECTED_HASH
        )

    assert excinfo.value.diagnostics["actualContractSetHash"] is None


def test_contract_mismatch_diagnostics_never_carry_secret_bearing_fields():
    """The diagnostics surface to operators; keep credentials and URLs out.

    This is a guard, not a proof: it fails loudly if a future edit adds a
    token/URL-shaped key to the diagnostic payload.
    """
    with pytest.raises(AgentUnavailableError) as excinfo:
        validate_live_identity(
            _profile(), _health(), expected_contract_set_hash=EXPECTED_HASH
        )

    for key, value in excinfo.value.diagnostics.items():
        lowered = key.lower()
        assert not any(marker in lowered for marker in SECRET_MARKERS), key
        if isinstance(value, str):
            assert "192.168." not in value
            assert "http://" not in value and "https://" not in value


def test_matching_contract_set_hash_produces_no_error():
    validate_live_identity(
        _profile(), _health(contractSetHash=EXPECTED_HASH),
        expected_contract_set_hash=EXPECTED_HASH,
    )


def test_unavailable_agent_reports_phase_and_reason_without_hash_claims():
    with pytest.raises(AgentUnavailableError) as excinfo:
        validate_live_identity(
            _profile(), _health(status="starting"),
            expected_contract_set_hash=EXPECTED_HASH,
        )

    diagnostics = excinfo.value.diagnostics
    assert excinfo.value.code == "AGENT_UNAVAILABLE"
    assert diagnostics["reasonCode"] == "AGENT_UNAVAILABLE"
    assert diagnostics["runnerId"] == "windows-vm-agent-x64"
    # This is not a contract comparison, so it must not assert hash facts.
    assert "expectedContractSetHash" not in diagnostics
    assert "actualContractSetHash" not in diagnostics
