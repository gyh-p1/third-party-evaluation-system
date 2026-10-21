"""Agent protocol tests with execution replaced by fakes; never runs fixtures."""
import errno

import pytest
from fastapi.testclient import TestClient

import vm_agent.app.main as agent_main
from vm_agent.tests.test_agent_run import _canonical_run_payload


@pytest.fixture(autouse=True)
def no_process_launches(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("This maintenance regression must not create a process")
    monkeypatch.setattr(agent_main.subprocess, "Popen", forbidden)
    monkeypatch.setattr(agent_main, "run_with_process_evidence", forbidden)


def _success():
    return {"success": True, "exit_code": 0, "stdout": "", "stderr": "", "duration_ms": 1}


def _payload():
    value = _canonical_run_payload(job_id="mock-evaluator-optimization", run_role="source")
    value["schemaVersion"] = "1.3"
    value["manifest"] = {"buildCommand": ["mock-compiler", "file"], "runCommand": ["mock-program"],
        "buildTimeoutSeconds": 120, "runTimeoutSeconds": 30}
    return value


def test_agent_consumes_separate_phase_budgets_and_records_sources(tmp_path, monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs["timeout_seconds"]))
        return _success()
    monkeypatch.setattr(agent_main, "_run_command", run)
    response = TestClient(agent_main.create_app(workspaces_dir=tmp_path)).post("/run", json=_payload())
    assert response.status_code == 200
    assert [timeout for _, timeout in calls] == [120, 30]
    diagnostics = response.json()["collectorDiagnostics"]
    budget = next(item["detail"] for item in diagnostics if item["code"] == "PHASE_TIMEOUT_BUDGETS")
    assert budget["buildTimeoutSource"] == "manifest.buildTimeoutSeconds"
    assert budget["runTimeoutSource"] == "manifest.runTimeoutSeconds"


def test_build_timeout_is_not_mistaken_for_compiler_exit(tmp_path, monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return {"success": False, "exit_code": None, "stdout": "", "stderr": "", "timed_out": True}
    monkeypatch.setattr(agent_main, "_run_command", run)
    response = TestClient(agent_main.create_app(workspaces_dir=tmp_path)).post("/run", json=_payload())
    assert response.status_code == 200
    value = response.json()
    assert len(calls) == 1
    assert value["build"]["status"] == "failed" and value["build"]["exitCode"] is None
    assert value["execution"]["status"] == "blocked"
    assert any(item["code"] == "BUILD_TIMEOUT" for item in value["collectorDiagnostics"])


@pytest.mark.parametrize("cwd_exists,code,category", [
    (True, errno.ENOENT, "executable-not-found"), (False, errno.ENOENT, "working-directory-unavailable"),
    (True, errno.EACCES, "permission-denied"), (True, errno.ENOEXEC, "os-launch-error"),
])
def test_launch_failure_category_is_separate_from_build_status(tmp_path, monkeypatch, cwd_exists, code, category):
    def run(command, **kwargs):
        if command[0] == "mock-compiler":
            return _success()
        return {"success": False, "exit_code": None, "stdout": "", "stderr": "launch failed",
            "launch_failed": True, "launch_error_errno": code, "launch_error_cwd_exists": cwd_exists}
    monkeypatch.setattr(agent_main, "_run_command", run)
    response = TestClient(agent_main.create_app(workspaces_dir=tmp_path)).post("/run", json=_payload())
    value = response.json()
    assert value["build"]["status"] == "completed"
    assert value["execution"]["status"] == "launch-failed" and value["execution"]["exitCode"] is None
    failure = next(item for item in value["collectorDiagnostics"] if item["code"] == "COMMAND_LAUNCH_FAILED")
    assert failure["detail"]["phase"] == "run" and failure["detail"]["category"] == category


def test_literal_parser_argv_survives_agent_transport_without_claiming_file_consumption(tmp_path, monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return _success()
    monkeypatch.setattr(agent_main, "_run_command", run)
    payload = _payload()
    script = "$errors=$null; [Parser]::ParseFile('source.ps1',[ref]$null,[ref]$errors)"
    payload["manifest"]["buildCommand"] = ["mock-pwsh", "-Command", script]
    response = TestClient(agent_main.create_app(workspaces_dir=tmp_path)).post("/run", json=payload)
    assert response.status_code == 200 and calls[0][2] == script
    invocations = [item["detail"] for item in response.json()["collectorDiagnostics"] if item["code"] == "COMMAND_INVOCATION"]
    assert invocations[0]["shell"] is False
    assert invocations[0]["inputConsumption"] == "UNVERIFIED"
    assert invocations[0]["argvDigest"].startswith("sha256:")
    assert script not in str(invocations)


def test_build_only_13_never_runs_and_records_no_run_budget(tmp_path, monkeypatch):
    payload = _payload()
    payload["manifest"].update(evaluationMode="build-only")
    del payload["manifest"]["runCommand"], payload["manifest"]["runTimeoutSeconds"]
    payload["inputProfile"]["observationPolicy"]["dimensions"] = []
    from vm_agent.tests.test_agent_run import _refresh_request_hashes
    _refresh_request_hashes(payload)
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return _success()
    monkeypatch.setattr(agent_main, "_run_command", run)
    response = TestClient(agent_main.create_app(workspaces_dir=tmp_path)).post("/run", json=payload)
    assert response.status_code == 200 and len(calls) == 1
    assert response.json()["execution"]["status"] == "unavailable"
    budget = next(item["detail"] for item in response.json()["collectorDiagnostics"] if item["code"] == "PHASE_TIMEOUT_BUDGETS")
    assert budget["runTimeoutSeconds"] is None


def test_toolchain_inventory_uses_reported_family_not_gcc_alias():
    from vm_agent.app.capabilities import detect_agent_capabilities
    probes = []
    def probe(args):
        probes.append(args)
        return "Apple clang version 17.0.0\nTarget: arm64-apple-darwin"
    capabilities = detect_agent_capabilities(["c"], system_name="Darwin", machine_name="arm64",
        which=lambda name: "/mock/gcc" if name == "gcc" else None, probe_versions=True, version_probe=probe)
    assert probes == [["/mock/gcc", "--version"], ["/mock/gcc", "-print-target-triple"], ["/mock/gcc", "-print-prog-name=ld"]]
    entry = capabilities["toolchainInventory"][0]
    assert entry["compilerFamily"] == "clang" and entry["versionStatus"] == "reported"
    assert entry["abi"] is entry["sdk"] is entry["linker"] is None


def test_version_probe_is_opt_in_and_failure_does_not_invent_toolchain_identity():
    from vm_agent.app.capabilities import detect_agent_capabilities
    def forbidden(args):
        raise AssertionError("version probe must be opt-in")
    capabilities = detect_agent_capabilities(["go"], which=lambda name: name if name == "go" else None, version_probe=forbidden)
    assert capabilities["toolchainInventory"][0]["versionStatus"] == "not-requested"
    failed = detect_agent_capabilities(["c"], which=lambda name: name if name == "gcc" else None,
        probe_versions=True, version_probe=lambda args: None)
    entry = failed["toolchainInventory"][0]
    assert entry["versionStatus"] == "probe-failed" and entry["compilerFamily"] is None


def test_version_probe_capture_has_fixed_time_and_byte_limits(monkeypatch):
    from types import SimpleNamespace
    import vm_agent.app.capabilities as capabilities
    captured = {}
    process = SimpleNamespace(returncode=0, kill=lambda: None)
    def popen(args, **kwargs):
        captured.update(args=args, process_kwargs=kwargs)
        return process
    def communicate(process, **kwargs):
        captured.update(capture_kwargs=kwargs)
        stream = SimpleNamespace(content=b"gcc 14.1\n", complete=True)
        return stream, SimpleNamespace(content=b"", complete=True), False
    monkeypatch.setattr(capabilities.subprocess, "Popen", popen)
    monkeypatch.setattr("vm_agent.app.bounded_capture.communicate_bounded", communicate)
    assert capabilities._probe_tool_version(["mock-gcc", "--version"]) == "gcc 14.1\n"
    assert captured["process_kwargs"]["shell"] is False
    assert captured["capture_kwargs"]["timeout_seconds"] == 2
    assert captured["capture_kwargs"]["max_output_bytes"] == 4096
