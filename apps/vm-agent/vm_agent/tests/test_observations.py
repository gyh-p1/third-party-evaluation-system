from __future__ import annotations

import copy

import pytest

from vm_agent.app.observations import build_observations, reported_execution_diagnostics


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


def _host_lookup_failure():
    return {"exit_code": 131, "stdout": "", "stderr":
            "App host version: 8.0.29\n.NET location: Not found\n"
            "Failed to resolve libhostfxr.dylib [not found]. Error code: 0x80008083\n"}


def test_reported_dotnet_failure_keeps_evidence_and_observation_status(tmp_path):
    result = _host_lookup_failure()
    original = copy.deepcopy(result)
    findings = reported_execution_diagnostics(result, artifact_language="csharp", run_args=["python", "run_case.py"], cwd=tmp_path)
    assert result == original
    observations, diagnostics = _build(tmp_path, execution_result=result, initial_diagnostics=findings)
    assert observations["output"]["status"] == "observed"
    assert diagnostics[0]["code"] == "DOTNET_HOST_LOOKUP_FAILURE_REPORTED"
    assert diagnostics[0]["severity"] == "warning"
    assert "root cause is not established" in diagnostics[0]["message"]


@pytest.mark.parametrize("override", [
    {"exit_code": 0}, {"exit_code": 1}, {"exit_code": "131"},
    {"timed_out": True}, {"stdout": "business output"},
    {"stderr_capture_complete": False}, {"stderr_truncated": True},
    {"stderr": "libhostfxr.dylib not found"}, {"stderr": "usage: cut"},
])
def test_reported_host_lookup_failure_requires_complete_known_signature(tmp_path, override):
    result = {**_host_lookup_failure(), **override}
    assert reported_execution_diagnostics(result, artifact_language="csharp", run_args=["program"], cwd=tmp_path) == []


def test_host_error_text_from_other_language_is_not_classified_as_dotnet(tmp_path):
    assert reported_execution_diagnostics(_host_lookup_failure(), artifact_language="ruby", run_args=["ruby", "main.rb"], cwd=tmp_path) == []


def test_syntax_error_at_exact_invoked_driver_is_advisory(tmp_path):
    driver = (tmp_path / "run_case.py").absolute().as_posix()
    result = {"exit_code": 1, "stdout": "", "stderr": f'  File "{driver}", line 34\nSyntaxError: unterminated string literal\n'}
    original = copy.deepcopy(result)
    findings = reported_execution_diagnostics(result, artifact_language="ruby", run_args=["python", "run_case.py"], cwd=tmp_path)
    assert result == original
    assert findings[0]["code"] == "DRIVER_SYNTAX_ERROR_REPORTED"
    assert findings[0]["severity"] == "warning"


@pytest.mark.parametrize("command,error_file", [
    (["python", "main.py"], "main.py"),
    (["python", "run_case.py"], "main.py"),
    (["python", "run_case.py"], "imported/run_case.py"),
    (["ruby", "run_case.py"], "run_case.py"),
    (["python", "-c", "run_case.py"], "run_case.py"),
])
def test_sample_syntax_error_or_different_entry_is_not_driver_failure(tmp_path, command, error_file):
    location = (tmp_path / error_file).absolute().as_posix()
    result = {"exit_code": 1, "stdout": "", "stderr": f'  File "{location}", line 1\nSyntaxError: invalid syntax\n'}
    assert reported_execution_diagnostics(result, artifact_language="python", run_args=command, cwd=tmp_path) == []
