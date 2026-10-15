import base64
import copy
import hashlib
import json
import os
import platform
import shutil
import threading
import time

import pytest
from fastapi.testclient import TestClient

from evaluation_core.evaluation_contracts import validate_evaluation_contract
from vm_agent.app.main import create_app
import vm_agent.app.main as agent_main


def _client(workspaces_dir) -> TestClient:
    return TestClient(create_app(workspaces_dir=workspaces_dir))


def _python_file(path: str, content_base64: str | None = None) -> dict:
    if content_base64 is None:
        content_base64 = base64.b64encode(
            "import sys; print('agent-ok'); sys.exit(0)".encode()
        ).decode("ascii")
    return {"path": path, "contentBase64": content_base64}


def _normalized_machine_arch() -> str:
    return {
        "amd64": "x64",
        "x86_64": "x64",
        "i386": "x86",
        "i686": "x86",
        "aarch64": "arm64",
    }.get(platform.machine().lower(), platform.machine().lower())


def _canonical_run_payload(*, job_id: str, run_role: str) -> dict:
    runtime_os = platform.system().lower()
    runtime_arch = _normalized_machine_arch()
    profile = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-input-profile",
        "profileId": "safe-agent-contract",
        "argv": [],
        "stdin": None,
        "environment": {},
        "workingDirectory": "workspace",
        "timeoutSeconds": 20,
        "fixtures": [],
        "observationPolicy": {"dimensions": ["output"]},
        "comparisonPolicy": {},
    }
    payload = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-agent-run-request",
        "jobId": job_id,
        "caseId": "safe-agent-contract",
        "runRole": run_role,
        "manifest": {"runCommand": ["python", "hello.py"]},
        "files": [{
            "path": "hello.py",
            "contentBase64": base64.b64encode(b"print('agent-ok')").decode("ascii"),
        }],
        "inputProfile": profile,
        "baselineReference": {
            "schemaVersion": "1.0",
            "kind": "codeconvert-baseline-reference",
            "artifactHash": "sha256:" + "0" * 64,
            "inputProfileHash": "sha256:" + "0" * 64,
            "artifactLanguage": "python",
            "os": runtime_os,
            "arch": runtime_arch,
            "snapshot": "safe-test-snapshot",
            "toolchainFingerprint": {},
            "collectorVersion": "1.0.0",
            "agentVersion": "0.3.1",
        },
        "runtime": {
            "os": runtime_os,
            "arch": runtime_arch,
            "snapshot": "safe-test-snapshot",
            "selectedRunner": "windows-vm-agent-x64",
        },
    }
    _refresh_request_hashes(payload)
    return payload


def _refresh_request_hashes(payload: dict) -> None:
    profile = payload["inputProfile"]
    profile_raw = json.dumps(profile, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    payload["baselineReference"]["inputProfileHash"] = (
        f"sha256:{hashlib.sha256(profile_raw.encode('utf-8')).hexdigest()}"
    )
    fixture_paths = {
        fixture["relativePath"] for fixture in profile.get("fixtures", [])
    }
    digest = hashlib.sha256()
    for item in sorted(payload["files"], key=lambda value: value["path"]):
        if item["path"] in fixture_paths:
            continue
        relative = item["path"].encode("utf-8")
        content = base64.b64decode(item["contentBase64"])
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    payload["baselineReference"]["artifactHash"] = f"sha256:{digest.hexdigest()}"


def _post_run(client: TestClient, payload: dict):
    complete = _canonical_run_payload(
        job_id=payload["jobId"], run_role=payload["runRole"]
    )
    supplied = copy.deepcopy(payload)
    if "inputProfile" in supplied:
        complete["inputProfile"].update(supplied.pop("inputProfile"))
    complete.update(supplied)
    _refresh_request_hashes(complete)
    return client.post("/run", json=complete)


@pytest.mark.parametrize("version", ["1.0"])
@pytest.mark.parametrize("exit_code,timed_out", [(0, False), (1, False), (None, True)])
def test_build_only_calls_only_build_command(tmp_path, monkeypatch, version, exit_code, timed_out):
    payload = _canonical_run_payload(job_id="eval-build-only", run_role="source")
    payload["schemaVersion"] = "1.2"
    payload["inputProfile"]["schemaVersion"] = version
    payload["manifest"] = {"evaluationMode": "build-only", "buildCommand": ["safe-compiler", "hello.py"]}
    payload["inputProfile"]["observationPolicy"]["dimensions"] = []
    _refresh_request_hashes(payload)
    calls = []

    def fake_command(command, **kwargs):
        calls.append(command)
        return {"success": exit_code == 0 and not timed_out, "exit_code": exit_code,
                "timed_out": timed_out, "duration_ms": 12,
                "stdout": "compiler output", "stderr": "compiler diagnostic"}

    def forbidden_collector(**kwargs):
        raise AssertionError("build-only must not collect sample behavior")

    monkeypatch.setattr(agent_main, "_run_command", fake_command)
    monkeypatch.setattr(agent_main, "build_observations", forbidden_collector)
    monkeypatch.setattr(agent_main, "inspect_build_prerequisites", lambda *args, **kwargs: [])
    response = _client(tmp_path).post("/run", json=payload)
    assert response.status_code == 200
    bundle = validate_evaluation_contract(response.json())
    assert calls == [["safe-compiler", "hello.py"]]
    assert bundle["build"]["exitCode"] == exit_code
    assert bundle["build"]["status"] == ("completed" if exit_code == 0 else "failed")
    assert bundle["build"]["stdout"]["normalizedText"] == "compiler output"
    assert bundle["execution"]["exitCode"] is None
    assert bundle["execution"]["status"] in ("unavailable", "blocked")
    assert all(item["status"] == "not-applicable" for item in bundle["observations"].values())
    assert any(item["code"] == "BUILD_ONLY_EXECUTION_SKIPPED" for item in bundle["collectorDiagnostics"])


def test_build_only_rejects_profile_11_without_executing_commands(tmp_path, monkeypatch):
    payload = _canonical_run_payload(job_id="eval-profile-11-build-only", run_role="source")
    payload["schemaVersion"] = "1.2"
    payload["manifest"] = {"evaluationMode": "build-only", "buildCommand": ["mock-compile"]}
    payload["inputProfile"].update(schemaVersion="1.1")
    payload["inputProfile"]["observationPolicy"]["dimensions"] = []
    _refresh_request_hashes(payload)
    monkeypatch.setattr(agent_main, "_run_command", lambda *args, **kwargs: pytest.fail("invalid profile must not execute"))
    assert _client(tmp_path).post("/run", json=payload).status_code == 400


@pytest.mark.parametrize("version", ["1.0", "1.1"])
@pytest.mark.parametrize("bad_setting", ["missing-build", "run-command", "observations", "runtime-input", "unknown-mode"])
def test_build_only_rejects_invalid_requests_before_commands(tmp_path, monkeypatch, version, bad_setting):
    payload = _canonical_run_payload(job_id="eval-invalid-build-only", run_role="source")
    payload["schemaVersion"] = "1.2"
    payload["inputProfile"]["schemaVersion"] = version
    payload["manifest"] = {"evaluationMode": "build-only", "buildCommand": ["safe-compiler"]}
    payload["inputProfile"]["observationPolicy"]["dimensions"] = []
    if bad_setting == "missing-build":
        payload["manifest"].pop("buildCommand")
    elif bad_setting == "run-command":
        payload["manifest"]["runCommand"] = ["must-never-run"]
    elif bad_setting == "observations":
        payload["inputProfile"]["observationPolicy"]["dimensions"] = ["output"]
    elif bad_setting == "runtime-input":
        payload["inputProfile"]["argv"] = ["runtime-argument"]
    else:
        payload["manifest"]["evaluationMode"] = "build-onyl"
    _refresh_request_hashes(payload)

    def forbidden_command(*args, **kwargs):
        raise AssertionError("invalid build-only request must not execute a command")

    monkeypatch.setattr(agent_main, "_run_command", forbidden_command)
    response = _client(tmp_path).post("/run", json=payload)
    assert response.status_code == 400


@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("preflight_failure", [False, True])
def test_actual_csharp_diagnostic_producer_and_fallback_are_schema_valid(tmp_path, monkeypatch, role, preflight_failure):
    from vm_agent.app.build_prerequisites import CSPROJ_MISSING

    payload = _canonical_run_payload(job_id="eval-csharp-diagnostic", run_role=role)
    payload["files"] = [{
        "path": "Program.cs",
        "contentBase64": base64.b64encode(b"class Program { static void Main() {} }").decode("ascii"),
    }]
    payload["baselineReference"]["artifactLanguage"] = "csharp"
    payload["manifest"] = {
        "buildCommand": ["safe-compiler", "Program.cs"],
        "runCommand": ["safe-program"],
    }
    _refresh_request_hashes(payload)
    calls = []

    def fake_command(command, **kwargs):
        calls.append(command)
        return {"success": True, "exit_code": 0, "timed_out": False,
                "duration_ms": 1, "stdout": "safe fixture output", "stderr": ""}

    def failed_preflight(*args, **kwargs):
        raise ValueError("safe prerequisite fixture failure")

    monkeypatch.setattr(agent_main, "_run_command", fake_command)
    if preflight_failure:
        monkeypatch.setattr(agent_main, "inspect_build_prerequisites", failed_preflight)
    response = _client(tmp_path).post("/run", json=payload)
    assert response.status_code == 200
    bundle = validate_evaluation_contract(response.json())
    code = "BUILD_PREREQUISITE_PREFLIGHT_FAILED" if preflight_failure else CSPROJ_MISSING
    finding = next(item for item in bundle["collectorDiagnostics"] if item["code"] == code)
    assert finding["dimension"] is None
    assert finding["severity"] == "warning"
    assert finding["detail"] == (
        {"error": "safe prerequisite fixture failure"} if preflight_failure else {"csFiles": ["Program.cs"], "csFileCount": 1}
    )
    assert calls == [["safe-compiler", "Program.cs"], ["safe-program"]]


@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("dimensions", [["output"], ["output", "processes"]])
@pytest.mark.parametrize("failure", ["host", "driver"])
def test_actual_execution_signature_producer_keeps_status_and_raw_streams(
    tmp_path, monkeypatch, role, dimensions, failure,
):
    payload = _canonical_run_payload(job_id="eval-reported-failure", run_role=role)
    payload["baselineReference"]["artifactLanguage"] = "csharp" if failure == "host" else "ruby"
    payload["manifest"] = {"buildCommand": ["mock-compiler"], "runCommand": ["python", "run_case.py"]}
    payload["files"] = [{"path": "run_case.py", "contentBase64": base64.b64encode(b"opaque mock-only fixture").decode("ascii")}]
    payload["inputProfile"]["observationPolicy"]["dimensions"] = dimensions
    _refresh_request_hashes(payload)
    calls = []
    captured = {}

    def fake_command(command, **kwargs):
        calls.append(command)
        if command == ["mock-compiler"]:
            return {"success": True, "exit_code": 0, "timed_out": False, "duration_ms": 1, "stdout": "", "stderr": ""}
        driver = (kwargs["cwd"] / "run_case.py").absolute().as_posix()
        stderr = (
            "App host version: 8.0.29\n.NET location: Not found\n"
            "Failed to resolve libhostfxr.dylib [not found]. Error code: 0x80008083\n"
            if failure == "host" else f'  File "{driver}", line 34\nSyntaxError: unterminated string literal\n'
        )
        result = {"success": False, "exit_code": 131 if failure == "host" else 1,
                  "timed_out": False, "duration_ms": 1, "stdout": "", "stderr": stderr}
        captured.update(result)
        return result

    monkeypatch.setattr(agent_main, "_run_command", fake_command)
    monkeypatch.setattr(agent_main, "run_with_process_evidence", fake_command)
    monkeypatch.setattr(agent_main, "inspect_build_prerequisites", lambda *args, **kwargs: [])
    response = _client(tmp_path).post("/run", json=payload)

    assert response.status_code == 200
    bundle = validate_evaluation_contract(response.json())
    assert calls == [["mock-compiler"], ["python", "run_case.py"]]
    assert bundle["build"]["exitCode"] == 0
    assert bundle["execution"]["status"] == "completed"
    assert bundle["execution"]["exitCode"] == captured["exit_code"]
    assert bundle["execution"]["stderr"]["normalizedText"] == captured["stderr"]
    assert bundle["observations"]["output"]["status"] == "observed"
    expected = "DOTNET_HOST_LOOKUP_FAILURE_REPORTED" if failure == "host" else "DRIVER_SYNTAX_ERROR_REPORTED"
    finding = next(item for item in bundle["collectorDiagnostics"] if item["code"] == expected)
    assert finding["severity"] == "warning" and finding["dimension"] is None


def test_run_returns_canonical_evidence_bundle(tmp_path):
    response = _client(tmp_path).post(
        "/run",
        json=_canonical_run_payload(job_id="eval-agent-contract", run_role="source"),
    )

    assert response.status_code == 200
    bundle = validate_evaluation_contract(response.json())
    assert bundle["kind"] == "codeconvert-evidence-bundle"
    assert bundle["jobId"] == "eval-agent-contract"
    assert bundle["caseId"] == "safe-agent-contract"
    assert bundle["runRole"] == "source"
    assert bundle["runtime"]["os"] == platform.system().lower()
    assert bundle["runtime"]["arch"] == _normalized_machine_arch()


def test_agent_accepts_versioned_functional_profile_without_executing_it(tmp_path):
    payload = _canonical_run_payload(job_id="eval-agent-functional", run_role="source")
    payload["schemaVersion"] = "1.1"
    payload["inputProfile"]["schemaVersion"] = "1.1"
    payload["inputProfile"]["functionalProfile"] = {
        "schemaVersion": "1.0", "kind": "codeconvert-functional-profile",
        "profileId": "safe-output-v1", "caseId": "safe-agent-contract",
        "obligations": [{
            "obligationId": "normal-output", "critical": True,
            "requiredDimensions": ["output"],
            "assertions": [{"channel": "stdout", "pointer": "", "expected": {"ok": True}}],
        }],
    }
    _refresh_request_hashes(payload)
    response = _client(tmp_path).post("/run", json=payload)
    assert response.status_code == 200
    bundle = validate_evaluation_contract(response.json())
    assert bundle["inputProfileHash"] == payload["baselineReference"]["inputProfileHash"]
    assert bundle["execution"]["stdout"]["normalizedText"].strip() == "agent-ok"


def test_run_accepts_mixed_case_file_names_with_canonical_artifact_hash(
    tmp_path, monkeypatch
):
    payload = _canonical_run_payload(job_id="eval-mixed-case-files", run_role="source")
    payload["files"] = [
        _python_file("hello.py"),
        _python_file(
            "WjCryptLib_Rc4.h",
            base64.b64encode(b"safe header fixture").decode("ascii"),
        ),
        _python_file(
            "rc4_decrypt_cli.c",
            base64.b64encode(b"safe source fixture").decode("ascii"),
        ),
    ]
    _refresh_request_hashes(payload)
    monkeypatch.setattr(
        agent_main,
        "_run_command",
        lambda *args, **kwargs: {
            "success": True,
            "exit_code": 0,
            "stdout": "safe fixture\n",
            "stderr": "",
            "duration_ms": 1,
            "timed_out": False,
        },
    )

    response = _client(tmp_path).post("/run", json=payload)

    assert response.status_code == 200, response.text
    assert response.json()["baselineReference"]["artifactHash"] == (
        payload["baselineReference"]["artifactHash"]
    )


def test_run_rejects_incorrect_mixed_case_artifact_hash_without_execution(
    tmp_path, monkeypatch
):
    payload = _canonical_run_payload(job_id="eval-bad-mixed-case-hash", run_role="source")
    payload["files"].append(
        _python_file(
            "WjCryptLib_Rc4.h",
            base64.b64encode(b"safe header fixture").decode("ascii"),
        )
    )
    _refresh_request_hashes(payload)
    payload["baselineReference"]["artifactHash"] = "sha256:" + "0" * 64
    monkeypatch.setattr(
        agent_main,
        "_run_command",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not execute")),
    )

    response = _client(tmp_path).post("/run", json=payload)

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "INVALID_PACKAGE"
    assert "artifactHash does not match" in response.json()["detail"]["reason"]


def test_health_remains_responsive_while_run_is_blocked(tmp_path, monkeypatch):
    run_started = threading.Event()
    release_run = threading.Event()
    run_response = {}
    health_response = {}

    def blocking_run_command(*_args, **_kwargs):
        run_started.set()
        if not release_run.wait(timeout=5):
            raise AssertionError("test did not release the blocked run")
        return {
            "success": True,
            "exit_code": 0,
            "stdout": "agent-ok\n",
            "stderr": "",
            "duration_ms": 1,
            "timed_out": False,
        }

    monkeypatch.setattr(agent_main, "_run_command", blocking_run_command)

    with _client(tmp_path) as client:
        run_thread = threading.Thread(
            target=lambda: run_response.setdefault(
                "response",
                client.post(
                    "/run",
                    json=_canonical_run_payload(
                        job_id="eval-agent-concurrent-health",
                        run_role="source",
                    ),
                ),
            )
        )
        health_thread = threading.Thread(
            target=lambda: health_response.setdefault(
                "response", client.get("/health")
            )
        )
        run_thread.start()
        assert run_started.wait(timeout=2), "run request did not reach command execution"
        health_thread.start()
        try:
            health_thread.join(timeout=0.5)
            assert not health_thread.is_alive(), (
                "health endpoint was starved by a blocking run request"
            )
        finally:
            release_run.set()
            run_thread.join(timeout=5)
            health_thread.join(timeout=5)

    assert run_response["response"].status_code == 200
    assert health_response["response"].status_code == 200


def test_run_rejects_legacy_snake_case_request_fields(tmp_path):
    response = _client(tmp_path).post(
        "/run",
        json={
            "job_id": "legacy-payload",
            "run_role": "source",
            "manifest": {"run_command": ["python", "hello.py"]},
            "files": [_python_file("hello.py")],
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "INVALID_PACKAGE"
    assert "unsupported evaluation contract kind" in response.json()["detail"]["reason"]


def test_run_rejects_non_object_json_through_contract_validation(tmp_path):
    response = _client(tmp_path).post("/run", json=[])

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "INVALID_PACKAGE"


def test_run_rejects_runtime_identity_that_does_not_match_agent(tmp_path, monkeypatch):
    payload = _canonical_run_payload(job_id="eval-agent-wrong-runtime", run_role="source")
    wrong_os = "linux" if platform.system().lower() != "linux" else "windows"
    payload["runtime"]["os"] = wrong_os
    payload["baselineReference"]["os"] = wrong_os
    monkeypatch.setattr(
        "vm_agent.app.main._run_command",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not execute")),
    )

    response = _client(tmp_path).post("/run", json=payload)

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "INVALID_PACKAGE"
    assert "does not match the VM Agent host" in response.json()["detail"]["reason"]


def test_run_bounds_output_during_capture_and_preserves_full_digest(tmp_path):
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        f"""
storage:
  workspaces_dir: "{(tmp_path / 'workspaces').as_posix()}"
evidence:
  max_output_bytes: 32
""".strip(),
        encoding="utf-8",
    )
    payload = _canonical_run_payload(job_id="eval-agent-output-limit", run_role="source")
    payload["files"][0]["contentBase64"] = base64.b64encode(
        b"print('x' * 100)"
    ).decode("ascii")

    response = _post_run(TestClient(create_app(config_path=config_path)), payload)

    assert response.status_code == 200
    stdout = response.json()["execution"]["stdout"]
    full_output = b"x" * 100 + os.linesep.encode("ascii")
    assert stdout["truncated"] is True
    assert len(stdout["normalizedText"].encode("utf-8")) <= 32
    assert stdout["sizeBytes"] == len(full_output)
    assert stdout["digest"] == f"sha256:{hashlib.sha256(full_output).hexdigest()}"


def test_output_observation_is_not_observed_when_pipe_capture_did_not_reach_eof(tmp_path):
    from vm_agent.app.observations import build_observations

    observations, diagnostics = build_observations(
        workspace=tmp_path,
        dimensions={"output"},
        filesystem_before=None,
        observation_policy={"dimensions": ["output"]},
        initial_diagnostics=[],
        process_result=None,
        execution_result={
            "stdout_capture_complete": False,
            "stderr_capture_complete": True,
        },
    )

    assert observations["output"]["status"] == "not-observed"
    assert diagnostics[0]["code"] == "OUTPUT_CAPTURE_INCOMPLETE"


def test_run_successful_python_program(tmp_path):
    client = _client(tmp_path)
    payload = {
        "jobId": "eval-agent-test",
        "runRole": "source",
        "manifest": {"runCommand": "python hello.py"},
        "files": [_python_file("hello.py")],
    }
    resp = _post_run(client, payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["jobId"] == "eval-agent-test"
    assert data["runRole"] == "source"
    assert data["execution"]["status"] == "completed"
    assert data["execution"]["exitCode"] == 0
    assert "agent-ok" in data["execution"]["stdout"]["normalizedText"]


def test_run_includes_required_fields(tmp_path):
    client = _client(tmp_path)
    payload = {
        "jobId": "eval-agent-fields",
        "runRole": "target",
        "manifest": {"runCommand": "python hello.py"},
        "files": [_python_file("hello.py")],
    }
    resp = _post_run(client, payload)
    assert resp.status_code == 200
    data = resp.json()
    assert "jobId" in data
    assert "runRole" in data
    assert data["kind"] == "codeconvert-evidence-bundle"
    assert "agentVersion" in data["runtime"]
    assert "workspaceRef" in data["runtime"]
    assert "build" in data
    assert "execution" in data
    assert "collectorDiagnostics" in data
    assert data["runRole"] == "target"


def test_run_includes_canonical_creation_timestamp(tmp_path):
    client = _client(tmp_path)
    payload = {
        "jobId": "eval-agent-phases",
        "runRole": "source",
        "manifest": {"runCommand": "python hello.py"},
        "files": [_python_file("hello.py")],
    }
    resp = _post_run(client, payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["createdAt"].endswith("Z")
    assert data["bundleId"] == "evb-source-eval-agent-phases"


def test_run_compile_failure_skips_execution(tmp_path):
    client = _client(tmp_path)
    payload = {
        "jobId": "eval-agent-compfail",
        "runRole": "source",
        "manifest": {
            "buildCommand": ["python", "-c", "import sys; sys.exit(1)"],
            "runCommand": "python hello.py",
        },
        "files": [_python_file("hello.py")],
    }
    resp = _post_run(client, payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["build"]["status"] == "failed"
    assert data["execution"]["status"] == "blocked"


def test_run_timeout(tmp_path):
    client = _client(tmp_path)
    timeout_code = base64.b64encode(
        "import time; time.sleep(5)".encode()
    ).decode("ascii")
    payload = {
        "jobId": "eval-agent-timeout",
        "runRole": "source",
        "manifest": {"runCommand": "python sleep.py", "timeoutSeconds": 1},
        "files": [_python_file("sleep.py", content_base64=timeout_code)],
    }
    resp = _post_run(client, payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["execution"]["status"] == "timed-out"
    assert data["execution"]["timedOut"] is True


def test_run_nonzero_exit_still_completed(tmp_path):
    client = _client(tmp_path)
    nonzero_code = base64.b64encode(
        "import sys; print('error output'); sys.exit(7)".encode()
    ).decode("ascii")
    payload = {
        "jobId": "eval-agent-nonzero",
        "runRole": "source",
        "manifest": {"runCommand": "python nonzero.py"},
        "files": [_python_file("nonzero.py", content_base64=nonzero_code)],
    }
    resp = _post_run(client, payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["execution"]["status"] == "completed"
    assert data["execution"]["exitCode"] == 7


def test_versioned_run_route_is_not_exposed(tmp_path):
    assert _client(tmp_path).post("/v2/run").status_code == 404


def test_health_includes_capabilities(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["version"] == "1.0.0"
    assert data["contractSetHash"].startswith("sha256:")
    assert data["supportedEvidenceDimensions"] == [
        "output", "filesystem", "processes"
    ]
    assert "registry" not in data["supportedEvidenceDimensions"]
    assert "network" not in data["supportedEvidenceDimensions"]


def test_run_collects_workspace_file_effects_after_injection(tmp_path):
    code = base64.b64encode(
        "from pathlib import Path; Path('result.txt').write_text('created')".encode()
    ).decode("ascii")
    payload = {
        "jobId": "eval-agent-filesystem",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "main.py"]},
        "inputProfile": {
            "observationPolicy": {
                "dimensions": ["output", "filesystem"],
                "filesystemInclude": ["**/*"],
                "filesystemExclude": [],
            },
            "comparisonPolicy": {},
        },
        "files": [_python_file("main.py", content_base64=code)],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200
    filesystem = response.json()["observations"]["filesystem"]
    assert filesystem["status"] == "observed"
    assert [event["data"]["relativePath"] for event in filesystem["events"]] == ["result.txt"]
    assert str(tmp_path) not in response.text


def test_run_marks_disabled_collectors_not_applicable(tmp_path):
    payload = {
        "jobId": "eval-agent-no-side-effects",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "hello.py"]},
        "inputProfile": {"observationPolicy": {"dimensions": ["output"]}},
        "files": [_python_file("hello.py")],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200
    observations = response.json()["observations"]
    assert observations["filesystem"]["status"] == "not-applicable"
    assert observations["processes"]["status"] == "not-applicable"
    expected = {
        "status": "not-applicable",
        "events": [],
        "limitations": ["evidence dimension is outside the current release scope"],
    }
    assert observations["registry"] == expected
    assert observations["network"] == expected


def test_run_keeps_registry_and_network_out_of_scope_when_requested(tmp_path):
    payload = {
        "jobId": "eval-agent-out-of-scope-dimensions",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "hello.py"]},
        "inputProfile": {
            "observationPolicy": {
                "dimensions": ["output", "registry", "network"],
            },
        },
        "files": [_python_file("hello.py")],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200
    for name in ("registry", "network"):
        dimension = response.json()["observations"][name]
        assert dimension["status"] == "not-applicable"
        assert set(dimension) == {"status", "events", "limitations"}


def test_run_collects_controlled_process_tree(tmp_path):
    child_code = "import time; time.sleep(0.8)"
    parent_code = (
        "import subprocess,sys; "
        f"p=subprocess.Popen([sys.executable,'-c',{child_code!r}]); p.wait()"
    )
    content = base64.b64encode(parent_code.encode()).decode("ascii")
    payload = {
        "jobId": "eval-agent-processes",
        "runRole": "target",
        "manifest": {"runCommand": ["python", "parent.py"]},
        "inputProfile": {
            "observationPolicy": {"dimensions": ["output", "processes"]},
        },
        "files": [_python_file("parent.py", content_base64=content)],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200
    processes = response.json()["observations"]["processes"]
    assert processes["status"] == "observed"
    assert len(processes["events"]) >= 2
    assert any(
        event["data"]["parentProcessIdRef"] == "p0"
        for event in processes["events"][1:]
    )


@pytest.mark.skipif(shutil.which("powershell") is None, reason="PowerShell is required")
def test_run_collects_all_supported_evidence_for_windows_powershell(tmp_path):
    script = b"""\
$ErrorActionPreference = \"Stop\"
$value = 21 * 2
Set-Content -LiteralPath \"result.txt\" -Value \"value=$value\" -Encoding ASCII
Write-Output \"phase2-hello value=$value\"
"""
    payload = {
        "jobId": "eval-agent-windows-all-evidence",
        "runRole": "source",
        "manifest": {
            "runCommand": [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                "main.ps1",
            ],
        },
        "inputProfile": {
            "observationPolicy": {
                "dimensions": ["output", "filesystem", "processes"],
                "filesystemInclude": ["**/*"],
                "filesystemExclude": [],
            },
            "comparisonPolicy": {
                "output": {"stdoutMode": "exact", "stderrMode": "exact"},
            },
        },
        "files": [{
            "path": "main.ps1",
            "contentBase64": base64.b64encode(script).decode("ascii"),
        }],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["execution"]["status"] == "completed"
    assert body["execution"]["stdout"]["normalizedText"] == "phase2-hello value=42\n"
    assert body["observations"]["output"]["status"] == "observed"
    assert body["observations"]["filesystem"]["status"] == "observed"
    assert body["observations"]["processes"]["status"] == "observed"


def test_run_rejects_fixture_digest_mismatch(tmp_path):
    payload = {
        "jobId": "eval-agent-bad-fixture",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "hello.py"]},
        "inputProfile": {
            "fixtures": [{
                "relativePath": "input.txt",
                "contentDigest": "sha256:" + "0" * 64,
                "sizeBytes": 3,
                "mediaType": "text/plain",
                "sourceArtifactRef": "fixtures/input.txt",
            }],
        },
        "files": [
            _python_file("hello.py"),
            {"path": "input.txt", "contentBase64": base64.b64encode(b"bad").decode("ascii")},
        ],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "INVALID_PACKAGE"


def test_run_marks_filesystem_not_observed_when_collector_fails(tmp_path, monkeypatch):
    calls = 0

    def flaky_snapshot(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {}
        raise OSError("collector unavailable")

    monkeypatch.setattr("vm_agent.app.main.snapshot_workspace", flaky_snapshot)
    payload = {
        "jobId": "eval-agent-collector-failure",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "hello.py"]},
        "inputProfile": {
            "observationPolicy": {"dimensions": ["output", "filesystem"]},
        },
        "files": [_python_file("hello.py")],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200
    body = response.json()
    assert body["observations"]["filesystem"]["status"] == "not-observed"
    assert body["coverage"]["dimensions"]["filesystem"] == "not-observed"
    assert body["collectorDiagnostics"][0]["code"] == "FILESYSTEM_COLLECTOR_FAILED"


def test_run_returns_typed_sanitized_error_for_unexpected_execution_failure(
    tmp_path, monkeypatch
):
    def broken_collector(*args, **kwargs):
        raise RuntimeError(f"collector failed under {tmp_path}")

    monkeypatch.setattr(
        "vm_agent.app.main.run_with_process_evidence",
        broken_collector,
    )
    payload = {
        "jobId": "eval-agent-unexpected-error",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "hello.py"]},
        "inputProfile": {
            "observationPolicy": {"dimensions": ["output", "processes"]},
        },
        "files": [_python_file("hello.py")],
    }

    response = _post_run(
        TestClient(create_app(workspaces_dir=tmp_path), raise_server_exceptions=False),
        payload,
    )

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["error"] == "AGENT_EXECUTION_ERROR"
    assert detail["reason"] == "RuntimeError: collector failed under <workspaces>"
    assert str(tmp_path) not in response.text


def test_run_idempotency_returns_cached_bundle_without_reexecution(
    tmp_path, monkeypatch
):
    calls = 0
    original = agent_main._run_command

    def counting_run(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(agent_main, "_run_command", counting_run)
    payload = _canonical_run_payload(job_id="eval-idempotent", run_role="source")
    payload["runId"] = "eval-idempotent:source:sha256:test"
    client = _client(tmp_path)

    first = client.post("/run", json=payload)
    second = client.post("/run", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert calls == 1


def test_run_id_conflict_is_rejected_without_reexecution(tmp_path, monkeypatch):
    calls = 0
    original = agent_main._run_command

    def counting_run(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(agent_main, "_run_command", counting_run)
    first_payload = _canonical_run_payload(
        job_id="eval-idempotency-conflict", run_role="source"
    )
    first_payload["runId"] = "eval-idempotency-conflict:source:sha256:test"
    conflicting_payload = copy.deepcopy(first_payload)
    conflicting_payload["inputProfile"]["argv"] = ["changed"]
    _refresh_request_hashes(conflicting_payload)
    client = _client(tmp_path)

    first = client.post("/run", json=first_payload)
    conflict = client.post("/run", json=conflicting_payload)

    assert first.status_code == 200
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["error"] == "RUN_ID_CONFLICT"
    assert calls == 1


def test_run_still_executes_when_initial_filesystem_snapshot_fails(tmp_path, monkeypatch):
    def unavailable_snapshot(*args, **kwargs):
        raise OSError("initial collector unavailable")

    monkeypatch.setattr("vm_agent.app.main.snapshot_workspace", unavailable_snapshot)
    payload = {
        "jobId": "eval-agent-initial-collector-failure",
        "runRole": "source",
        "manifest": {"runCommand": ["python", "hello.py"]},
        "inputProfile": {
            "observationPolicy": {"dimensions": ["output", "filesystem"]},
        },
        "files": [_python_file("hello.py")],
    }

    response = _post_run(_client(tmp_path), payload)

    assert response.status_code == 200
    body = response.json()
    assert body["execution"]["status"] == "completed"
    assert body["observations"]["filesystem"]["status"] == "not-observed"
    assert body["coverage"]["dimensions"]["filesystem"] == "not-observed"
    assert body["collectorDiagnostics"][0]["code"] == "FILESYSTEM_COLLECTOR_FAILED"


def _macos_input_profile() -> dict:
    return {
        "schemaVersion": "1.0",
        "kind": "codeconvert-input-profile",
        "profileId": "safe-agent-contract",
        "argv": [],
        "stdin": None,
        "environment": {},
        "workingDirectory": "workspace",
        "timeoutSeconds": 20,
        "fixtures": [],
        "observationPolicy": {"dimensions": ["output"]},
        "comparisonPolicy": {},
    }


def test_verify_request_identity_accepts_macos_when_host_reports_darwin(tmp_path, monkeypatch):
    # 控制器按契约下发规范化的 os="macos"；macOS 主机 platform.system() 返回 "Darwin"。
    # 身份校验必须先经 normalize_system_name 归一，否则 "macos" != "darwin" 误判 INVALID_PACKAGE。
    from evaluation_core.input_profile_builder import compute_input_profile_hash

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('agent-ok')", encoding="utf-8")
    input_profile = _macos_input_profile()
    baseline_reference = {
        "inputProfileHash": compute_input_profile_hash(input_profile),
        "artifactHash": agent_main._workspace_digest(workspace),
        "os": "macos",
        "arch": "arm64",
        "snapshot": "safe-test-snapshot",
    }
    monkeypatch.setattr(agent_main.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(agent_main.platform, "machine", lambda: "arm64")

    # 归一化正确时不抛异常；回归保护：darwin 主机接受 macos 目标。
    agent_main._verify_request_identity(
        workspace=workspace,
        input_profile=input_profile,
        baseline_reference=baseline_reference,
        runtime_context={"os": "macos", "arch": "arm64", "snapshot": "safe-test-snapshot"},
    )


def test_verify_request_identity_still_rejects_genuine_os_mismatch_on_darwin(tmp_path, monkeypatch):
    # 归一化不得放松真实不匹配：darwin 主机收到 windows 目标仍须拒绝。
    from evaluation_core.input_profile_builder import compute_input_profile_hash

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('agent-ok')", encoding="utf-8")
    input_profile = _macos_input_profile()
    baseline_reference = {
        "inputProfileHash": compute_input_profile_hash(input_profile),
        "artifactHash": agent_main._workspace_digest(workspace),
        "os": "windows",
        "arch": "arm64",
        "snapshot": "safe-test-snapshot",
    }
    monkeypatch.setattr(agent_main.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(agent_main.platform, "machine", lambda: "arm64")

    with pytest.raises(agent_main.HTTPException) as excinfo:
        agent_main._verify_request_identity(
            workspace=workspace,
            input_profile=input_profile,
            baseline_reference=baseline_reference,
            runtime_context={"os": "windows", "arch": "arm64", "snapshot": "safe-test-snapshot"},
        )
    assert "does not match the VM Agent host" in excinfo.value.detail["reason"]


def test_evidence_runtime_os_falls_back_to_macos_not_darwin(tmp_path, monkeypatch):
    # 无 runtime_context（直连/非托管运行）时，os 回退不得产生 "darwin"，
    # 否则违反 evidence-bundle.schema.json 的 os 枚举，校验直接失败。
    monkeypatch.setattr(agent_main.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(agent_main.platform, "machine", lambda: "arm64")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("print('agent-ok')", encoding="utf-8")
    empty_stream = {"status": "completed", "exitCode": 0, "durationMs": 1, "stdout": "", "stderr": ""}
    not_observed = {"status": "not-observed", "events": [], "limitations": ["collector not enabled"]}
    observations = {
        "output": {"status": "observed", "events": [], "limitations": []},
        "filesystem": dict(not_observed),
        "processes": dict(not_observed),
        "registry": dict(not_observed),
        "network": dict(not_observed),
    }

    bundle = agent_main._evidence_response(
        "eval-agent-macos-fallback",
        "safe-agent-contract",
        "source",
        dict(empty_stream),
        {**empty_stream, "timedOut": False},
        [],
        observations,
        baseline_reference=None,
        runtime_context=None,
        workspace=workspace,
    )

    # 校验通过（未抛异常）即证明 os 落入枚举；显式断言归一化结果。
    assert bundle["runtime"]["os"] == "macos"
    assert bundle["runtime"]["arch"] == "arm64"
    assert bundle["baselineReference"]["os"] == "macos"
