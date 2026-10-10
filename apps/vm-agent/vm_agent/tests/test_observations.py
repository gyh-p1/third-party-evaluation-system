from __future__ import annotations

from vm_agent.app.observations import build_observations


def _build(tmp_path, **overrides):
    arguments = {
        "workspace": tmp_path,
        "dimensions": {"output"},
        "filesystem_before": None,
        "observation_policy": {},
        "initial_diagnostics": [],
        "process_result": None,
        "execution_result": {
            "stdout_capture_complete": True,
            "stderr_capture_complete": True,
        },
        "filesystem_initial_error": False,
        "max_observed_files": 128,
        "max_file_bytes": 1024,
        "max_snapshot_bytes": 4096,
    }
    arguments.update(overrides)
    return build_observations(**arguments)


def test_observations_always_have_the_five_strict_public_dimensions(tmp_path):
    observations, diagnostics = _build(tmp_path)

    assert set(observations) == {
        "output", "filesystem", "processes", "registry", "network"
    }
    assert diagnostics == []
    assert all(
        set(dimension) == {"status", "events", "limitations"}
        for dimension in observations.values()
    )


def test_registry_and_network_are_out_of_scope_even_when_requested(tmp_path):
    observations, _ = _build(
        tmp_path,
        dimensions={"output", "registry", "network"},
    )

    expected = {
        "status": "not-applicable",
        "events": [],
        "limitations": ["evidence dimension is outside the current release scope"],
    }
    assert observations["registry"] == expected
    assert observations["network"] == expected


def test_filesystem_failure_uses_limitation_and_sanitized_diagnostic(tmp_path):
    def unavailable_snapshot(*args, **kwargs):
        raise OSError(f"collector failed under {tmp_path}")

    observations, diagnostics = _build(
        tmp_path,
        dimensions={"output", "filesystem"},
        filesystem_before={},
        snapshotter=unavailable_snapshot,
    )

    assert observations["filesystem"] == {
        "status": "not-observed",
        "events": [],
        "limitations": ["workspace filesystem collector failed"],
    }
    assert diagnostics == [{
        "code": "FILESYSTEM_COLLECTOR_FAILED",
        "severity": "error",
        "dimension": "filesystem",
        "message": "collector failed under <workspace>",
    }]
    assert str(tmp_path) not in repr(diagnostics)


def test_incomplete_output_capture_is_not_observed_with_typed_diagnostic(tmp_path):
    observations, diagnostics = _build(
        tmp_path,
        execution_result={
            "stdout_capture_complete": False,
            "stderr_capture_complete": True,
        },
    )

    assert observations["output"]["status"] == "not-observed"
    assert diagnostics[0]["code"] == "OUTPUT_CAPTURE_INCOMPLETE"
    assert diagnostics[0]["dimension"] == "output"


def test_initial_diagnostics_are_copied_before_new_diagnostics(tmp_path):
    initial = [{
        "code": "INITIAL_FAILURE",
        "severity": "error",
        "dimension": "filesystem",
        "message": "already sanitized",
    }]

    _, diagnostics = _build(tmp_path, initial_diagnostics=initial)
    diagnostics[0]["message"] = "changed"

    assert initial[0]["message"] == "already sanitized"


def test_diagnostics_redact_common_credential_assignments(tmp_path):
    initial = [{
        "code": "COLLECTOR_FAILED",
        "severity": "error",
        "dimension": None,
        "message": (
            "password=hunter2 token:abc123 API_KEY='key-value' "
            "Authorization=Bearer-secret"
        ),
    }]

    _, diagnostics = _build(tmp_path, initial_diagnostics=initial)

    message = diagnostics[0]["message"]
    assert "hunter2" not in message
    assert "abc123" not in message
    assert "key-value" not in message
    assert "Bearer-secret" not in message
    assert message.count("<redacted>") == 4
