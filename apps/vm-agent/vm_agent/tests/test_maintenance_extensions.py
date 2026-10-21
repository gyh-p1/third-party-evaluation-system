"""Product maintenance tests: no interpreter/compiler/sample process may start."""
import base64
import copy
import hashlib
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import vm_agent.app.main as main
from vm_agent.app.build_validation import finalize_powershell_validation, prepare_powershell_validation
from vm_agent.app.dependency_catalog import inspect_dependency_catalog
from vm_agent.app.observations import reported_stage_diagnostics
from vm_agent.tests.test_agent_run import _canonical_run_payload, _refresh_request_hashes
from evaluation_core.raw_streams import decode_raw_streams
from evaluation_core.source_preflight import assess_build


@pytest.fixture(autouse=True)
def no_processes(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("maintenance unit test must not launch processes")
    monkeypatch.setattr(main.subprocess, "Popen", forbidden)
    monkeypatch.setattr(main, "run_with_process_evidence", forbidden)


def _raw(content=b"one\r\n\xff"):
    return {"success": True, "exit_code": 0, "stdout": main._decode_process_output(content), "stderr": "", "duration_ms": 1,
        "stdout_raw": content, "stdout_digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        "stdout_size_bytes": len(content), "stdout_truncated": False, "stdout_capture_complete": True,
        "stderr_raw": b"", "stderr_digest": "sha256:" + hashlib.sha256(b"").hexdigest(),
        "stderr_size_bytes": 0, "stderr_truncated": False, "stderr_capture_complete": True}


def test_agent_returns_original_bytes_only_when_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "_run_command", lambda *args, **kwargs: _raw())
    payload = _canonical_run_payload(job_id="mock-raw", run_role="source")
    payload["schemaVersion"] = "1.3"
    payload["manifest"]["captureRawOutput"] = True
    response = TestClient(main.create_app(workspaces_dir=tmp_path)).post("/run", json=payload)
    assert response.status_code == 200
    bundle = response.json()
    assert decode_raw_streams(bundle)["evidence/source-execution-stdout.bin"] == b"one\r\n\xff"
    assert not (tmp_path / "mock-raw" / "source" / "evidence").exists()
    assert bundle["execution"]["stdout"]["digest"] == "sha256:" + hashlib.sha256(b"one\r\n\xff").hexdigest()


def _parser_raw(expected, *, errors=0, exit_code=None):
    files = [{"relativePath": path, "sha256": digest, "errorCount": errors,
        "errors": [{"errorId": "MissingEndCurlyBrace", "line": 1, "column": 1}] if errors else []}
        for path, digest in expected.items()]
    result = _raw(json.dumps({"protocol": "codeconvert-powershell-parse", "version": "1.0", "files": files}).encode())
    result.update(exit_code=(1 if errors else 0) if exit_code is None else exit_code, success=errors == 0)
    return result


@pytest.mark.parametrize("errors", [0, 1])
def test_parser_witness_binds_file_hash_and_real_error_result(errors):
    expected = {"script.ps1": "sha256:" + "a" * 64}
    raw = _parser_raw(expected, errors=errors)
    result = finalize_powershell_validation(raw, expected)
    assert result["success"] is (errors == 0)
    assert result["exit_code"] == errors
    witness = result["validation_diagnostics"][0]
    assert witness["code"] == "PLATFORM_PARSER_WITNESS"
    assert witness["detail"]["inputConsumption"] == "VERIFIED_FOR_PLATFORM_PARSER"


@pytest.mark.parametrize("change", ["empty", "wrong-hash", "duplicate", "inconsistent-exit", "truncated", "missing-file"])
def test_parser_exit_zero_without_complete_file_witness_is_not_pass(change):
    expected = {"script.ps1": "sha256:" + "a" * 64}
    raw = _parser_raw(expected)
    if change == "empty":
        raw["stdout"] = ""
    elif change == "truncated":
        raw["stdout_truncated"] = True
    elif change == "inconsistent-exit":
        raw["exit_code"] = 1
    else:
        body = json.loads(raw["stdout"])
        if change == "wrong-hash":
            body["files"][0]["sha256"] = "sha256:" + "b" * 64
        elif change == "duplicate":
            body["files"].append(copy.deepcopy(body["files"][0]))
        else:
            body["files"] = []
        raw["stdout"] = json.dumps(body)
    result = finalize_powershell_validation(raw, expected)
    assert not result["success"]
    assert result["exit_code"] == raw["exit_code"]
    assert result["validation_diagnostics"][0]["code"] == "BUILD_VALIDATION_INVALID"
    assert assess_build({"build": {"status": "failed", "exitCode": result["exit_code"]},
        "collectorDiagnostics": result["validation_diagnostics"]}) == "inconclusive"


def test_platform_parser_api_passes_filenames_as_data_and_skips_execution(tmp_path, monkeypatch):
    payload = _canonical_run_payload(job_id="mock-parser", run_role="source")
    content = b"param($Value)\n$Value\n"
    payload["files"] = [{"path": "script.ps1", "contentBase64": base64.b64encode(content).decode()}]
    payload["baselineReference"]["artifactLanguage"] = "powershell"
    payload["schemaVersion"] = "1.3"
    payload["manifest"] = {"evaluationMode": "build-only", "captureRawOutput": True,
        "buildValidation": {"kind": "powershell-parser", "schemaVersion": "1.0", "files": ["script.ps1"]}}
    payload["inputProfile"]["observationPolicy"]["dimensions"] = []
    _refresh_request_hashes(payload)
    monkeypatch.setattr("vm_agent.app.build_validation.shutil.which", lambda name: "/mock/pwsh" if name == "pwsh" else None)
    calls = []
    def runner(args, **kwargs):
        calls.append((args, kwargs))
        request = json.loads(kwargs["stdin_text"])
        assert request["files"][0]["relativePath"] == "script.ps1"
        return _parser_raw({"script.ps1": "sha256:" + hashlib.sha256(content).hexdigest()})
    monkeypatch.setattr(main, "_run_command", runner)
    response = TestClient(main.create_app(workspaces_dir=tmp_path)).post("/run", json=payload)
    assert response.status_code == 200 and len(calls) == 1
    assert calls[0][0][1:4] == ["-NoProfile", "-NonInteractive", "-EncodedCommand"]
    assert calls[0][1]["environment"] == {}
    bundle = response.json()
    assert bundle["build"]["status"] == "completed" and bundle["execution"]["status"] == "unavailable"
    assert any(item["code"] == "PLATFORM_PARSER_WITNESS" for item in bundle["collectorDiagnostics"])
    assert set(decode_raw_streams(bundle)) == {"evidence/source-build-stdout.bin", "evidence/source-build-stderr.bin"}


def test_parser_rejects_missing_files_and_cannot_read_outside_workspace(tmp_path):
    plan = {"kind": "powershell-parser", "schemaVersion": "1.0", "files": ["missing.ps1"]}
    with pytest.raises(ValueError):
        prepare_powershell_validation(plan, tmp_path, which=lambda name: "/mock/pwsh")
    plan["files"] = ["../outside.ps1"]
    with pytest.raises(ValueError):
        prepare_powershell_validation(plan, tmp_path, which=lambda name: "/mock/pwsh")


def _catalog(tmp_path, *, artifact_path="package.bin"):
    artifact = b"synthetic package fixture; not installable"
    (tmp_path / "package.bin").write_bytes(artifact)
    value = {"schemaVersion": "1.0", "kind": "codeconvert-offline-dependency-catalog", "entries": [{
        "manager": "go", "name": "example.invalid/fixture", "version": "fixture-1", "availability": "available",
        "artifactPath": artifact_path, "sha256": "sha256:" + hashlib.sha256(artifact).hexdigest()}]}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path, "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def test_offline_catalog_pin_and_artifacts_are_verified_without_installing(tmp_path):
    path, pin = _catalog(tmp_path)
    inventory = inspect_dependency_catalog(path, pin)
    assert inventory["status"] == "verified-catalog"
    assert inventory["entries"][0]["artifactStatus"] == "verified"
    assert inventory["entries"][0]["installationStatus"] == "UNVERIFIED"
    (tmp_path / "package.bin").write_bytes(b"changed")
    assert inspect_dependency_catalog(path, pin)["entries"][0]["artifactStatus"] == "hash-mismatch"
    assert inspect_dependency_catalog(path, "sha256:" + "0" * 64)["status"] == "unverified"


@pytest.mark.parametrize("path", ["../outside.bin", "C:/outside.bin", "/outside.bin", "a\\outside.bin"])
def test_catalog_cannot_read_arbitrary_artifact_paths(tmp_path, path):
    catalog, pin = _catalog(tmp_path, artifact_path=path)
    assert inspect_dependency_catalog(catalog, pin)["status"] == "unverified"


@pytest.mark.parametrize("language,phase,stderr,code", [
    ("python", "execution", "ModuleNotFoundError: No module named 'fixture'", "PYTHON_DEPENDENCY_LOAD_FAILURE_REPORTED"),
    ("ruby", "execution", "cannot load such file -- fixture (LoadError)", "RUBY_DEPENDENCY_LOAD_FAILURE_REPORTED"),
    ("powershell", "execution", "CommandNotFoundException", "POWERSHELL_DEPENDENCY_LOAD_FAILURE_REPORTED"),
    ("dotnet", "execution", "System.IO.FileNotFoundException: assembly", "DOTNET_DEPENDENCY_LOAD_FAILURE_REPORTED"),
    ("dotnet", "build", "error NU1301: source unavailable", "DOTNET_SDK_OR_RESTORE_FAILURE_REPORTED"),
    ("go", "build", "no required module provides package example.invalid/fixture", "GO_DEPENDENCY_FAILURE_REPORTED"),
])
def test_stage_signatures_remain_reported_evidence_not_attribution(language, phase, stderr, code):
    raw = {"exit_code": 1, "stderr": stderr, "stderr_capture_complete": True}
    result = reported_stage_diagnostics(raw, phase=phase, artifact_language=language)
    assert result[0]["code"] == code and result[0]["detail"]["attribution"] == "UNVERIFIED"
    assert reported_stage_diagnostics({**raw, "stderr_truncated": True}, phase=phase, artifact_language=language) == []


def test_launch_identity_comes_from_os_snapshot_not_the_command_name(tmp_path, monkeypatch):
    from vm_agent.app.launch_provenance import observe_launch
    executable = tmp_path / "actual-tool.bin"
    executable.write_bytes(b"mock executable bytes, never run")
    observed = SimpleNamespace(exe=lambda: str(executable), is_running=lambda: True)
    monkeypatch.setattr("vm_agent.app.launch_provenance.psutil.Process", lambda pid: observed)
    record = observe_launch(SimpleNamespace(pid=123), ["misleading-command"], tmp_path, "input")
    assert record["status"] == "OBSERVED"
    assert record["osExecutableSha256"] == "sha256:" + hashlib.sha256(executable.read_bytes()).hexdigest()
    assert record["stdinSizeBytes"] == 5
    observed.is_running = lambda: False
    assert observe_launch(SimpleNamespace(pid=123), ["misleading-command"], tmp_path, None)["status"] == "UNVERIFIED"


def test_toolchain_details_are_reported_by_fixed_queries_not_inferred_from_os():
    from vm_agent.app.capabilities import detect_agent_capabilities
    responses = {("/mock/gcc", "--version"): "gcc (GCC) 14.1.0", ("/mock/gcc", "-dumpmachine"): "x86_64-linux-gnu",
        ("/mock/gcc", "-print-prog-name=ld"): "/mock/bin/ld", ("/mock/dotnet", "--version"): "8.0.100",
        ("/mock/dotnet", "--list-sdks"): "8.0.100 [/mock/sdk]"}
    capabilities = detect_agent_capabilities(["c", "dotnet"], which=lambda name: "/mock/" + name if name in {"gcc", "dotnet"} else None,
        probe_versions=True, version_probe=lambda args: responses.get(tuple(args)))
    by_language = {item["language"]: item for item in capabilities["toolchainInventory"]}
    assert by_language["c"]["abi"] == "x86_64-linux-gnu"
    assert by_language["c"]["linker"] == "/mock/bin/ld"
    assert by_language["dotnet"]["sdk"] == ["8.0.100"]


def test_parser_plan_cannot_skip_a_staged_script(tmp_path, monkeypatch):
    payload = _canonical_run_payload(job_id="mock-parser-incomplete", run_role="source")
    payload["files"] = [{"path": name, "contentBase64": base64.b64encode(b"$value = 1").decode()} for name in ("one.ps1", "two.ps1")]
    payload["baselineReference"]["artifactLanguage"] = "powershell"
    payload["schemaVersion"] = "1.3"
    payload["manifest"] = {"evaluationMode": "build-only",
        "buildValidation": {"kind": "powershell-parser", "schemaVersion": "1.0", "files": ["one.ps1"]}}
    payload["inputProfile"]["observationPolicy"]["dimensions"] = []
    _refresh_request_hashes(payload)
    response = TestClient(main.create_app(workspaces_dir=tmp_path)).post("/run", json=payload)
    assert response.status_code == 400
    assert "cover all staged" in response.json()["detail"]["reason"]


def test_parser_does_not_fall_back_to_an_unfrozen_interpreter(tmp_path):
    (tmp_path / "script.ps1").write_text("$value = 1", encoding="utf-8")
    plan = {"kind": "powershell-parser", "schemaVersion": "1.0", "files": ["script.ps1"]}
    only_legacy = lambda name: "/mock/powershell" if name == "powershell" else None
    with pytest.raises(ValueError, match="unavailable"):
        prepare_powershell_validation(plan, tmp_path, which=only_legacy)
    args, _, _ = prepare_powershell_validation({**plan, "interpreter": "powershell"}, tmp_path, which=only_legacy)
    assert args[0].replace("\\", "/").endswith("/mock/powershell")


def test_windows_msvc_presence_is_not_confused_with_gnu_abi():
    from vm_agent.app.capabilities import detect_agent_capabilities
    calls = []
    def query(args):
        calls.append(args)
        return "Microsoft (R) C/C++ Optimizing Compiler Version 19.40 for x64"
    inventory = detect_agent_capabilities(["c", "cpp"], system_name="Windows", which=lambda name: "/mock/cl.exe" if name == "cl" else None,
        probe_versions=True, version_probe=query)
    assert inventory["languages"] == ["c", "cpp"]
    assert all(item["compilerFamily"] == "msvc" and item["abi"] is None for item in inventory["toolchainInventory"])
    assert all(args == ["/mock/cl.exe", "/Bv"] for args in calls)


def test_legacy_powershell_parser_exit_zero_remains_raw_fact_not_syntax_pass(tmp_path, monkeypatch):
    payload = _canonical_run_payload(job_id="legacy-parser-zero", run_role="source")
    payload["files"] = [{"path": "source.ps1", "contentBase64": base64.b64encode(b"$value = 1").decode()}]
    payload["baselineReference"]["artifactLanguage"] = "powershell"
    payload["manifest"]["buildCommand"] = ["pwsh", "-NoProfile", "-Command", "[Parser]::ParseFile('',[ref]$null,[ref]$null)"]
    _refresh_request_hashes(payload)
    monkeypatch.setattr(main, "_run_command", lambda *args, **kwargs: _raw(b""))
    response = TestClient(main.create_app(workspaces_dir=tmp_path)).post("/run", json=payload)
    assert response.status_code == 200
    bundle = response.json()
    assert bundle["build"]["status"] == "completed" and bundle["build"]["exitCode"] == 0
    assert assess_build(bundle) == "inconclusive"
    assert any(item["code"] == "LEGACY_POWERSHELL_PARSER_UNVERIFIED" for item in bundle["collectorDiagnostics"])


@pytest.mark.parametrize("process_observation", [False, True])
def test_slow_provenance_never_delays_command_timeout_or_output_capture(tmp_path, monkeypatch, process_observation):
    from vm_agent.app import launch_provenance, process_collector
    from vm_agent.app.bounded_capture import BoundedStream
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    process = SimpleNamespace(pid=123, returncode=None, kill=lambda: None)
    monkeypatch.setattr(main.subprocess, "Popen", lambda *args, **kwargs: process)
    def slow_inspection(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(timeout=1)
            return {"status": "OBSERVED", "osExecutableSha256": "sha256:" + "a" * 64}
        finally:
            finished.set()
    monkeypatch.setattr(launch_provenance, "observe_launch", slow_inspection)
    def capture(*args, **kwargs):
        assert entered.wait(timeout=0.5)
        assert not release.is_set(), "metadata must not gate the capture/deadline path"
        assert 0 < kwargs["timeout_seconds"] <= 1
        stream = BoundedStream(1024)
        stream.consume(b"partial output")
        stream.complete = True
        process.returncode = -9
        return stream, BoundedStream(1024), True
    module = process_collector if process_observation else main
    monkeypatch.setattr(module, "communicate_bounded", capture)
    if process_observation:
        monkeypatch.setattr(process_collector, "_record_process", lambda *args: None)
        monkeypatch.setattr(process_collector, "_observe_descendants", lambda *args: None)
        monkeypatch.setattr(process_collector, "_finalize_process_records", lambda *args: [])
    try:
        run = process_collector.run_with_process_evidence if process_observation else main._run_command
        result = run(["mock-never-executed"], cwd=tmp_path, timeout_seconds=1)
        assert result["timed_out"] and not result["success"] and result["exit_code"] is None
        assert result["stdout_raw"] == b"partial output"
        assert result["launch_provenance"]["status"] == "UNVERIFIED"
        assert result["launch_provenance"]["osExecutableSha256"] is None
    finally:
        release.set()
        assert finished.wait(timeout=0.5)


def test_exhausted_wall_budget_cannot_become_success_after_child_exit(tmp_path, monkeypatch):
    from vm_agent.app import launch_provenance
    from vm_agent.app.bounded_capture import BoundedStream
    clock = {"seconds": 0.0}
    process = SimpleNamespace(returncode=0, kill=lambda: None)
    monkeypatch.setattr(main.time, "perf_counter", lambda: clock["seconds"])
    monkeypatch.setattr(main.subprocess, "Popen", lambda *args, **kwargs: process)
    class DelayedLaunch:
        def __init__(self, *args):
            clock["seconds"] = 5.0
        def finish(self):
            return {"status": "UNVERIFIED"}
    monkeypatch.setattr(launch_provenance, "LaunchObservation", DelayedLaunch)
    monkeypatch.setattr(main, "communicate_bounded", lambda *args, **kwargs: (BoundedStream(0), BoundedStream(0), False))
    result = main._run_command(["mock-never-executed"], cwd=tmp_path, timeout_seconds=1)
    assert result["duration_ms"] == 5000
    assert result["timed_out"] and not result["success"] and result["exit_code"] is None


def test_provenance_observers_are_bounded_and_incomplete_results_not_certified(tmp_path, monkeypatch):
    from vm_agent.app import launch_provenance
    monkeypatch.setattr(launch_provenance, "_OBSERVATION_SLOTS", threading.BoundedSemaphore(1))
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def slow(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(timeout=1)
            return {"status": "OBSERVED", "osExecutableSha256": "sha256:" + "a" * 64}
        finally:
            finished.set()
    monkeypatch.setattr(launch_provenance, "observe_launch", slow)
    first = launch_provenance.LaunchObservation(SimpleNamespace(pid=123), [], tmp_path, None)
    try:
        assert entered.wait(timeout=0.5)
        second = launch_provenance.LaunchObservation(SimpleNamespace(pid=124), [], tmp_path, None)
        assert second.finish()["status"] == "UNVERIFIED"
        assert first.finish()["status"] == "UNVERIFIED"
    finally:
        release.set()
        assert finished.wait(timeout=0.5)


def test_finished_provenance_is_preserved_and_inspection_failure_is_optional(tmp_path, monkeypatch):
    from vm_agent.app import launch_provenance
    expected = {"status": "OBSERVED", "osExecutableSha256": "sha256:" + "b" * 64}
    monkeypatch.setattr(launch_provenance, "observe_launch", lambda *args, **kwargs: expected)
    capture = launch_provenance.LaunchObservation(SimpleNamespace(pid=123), [], tmp_path, None)
    assert capture._done.wait(timeout=0.5)
    assert capture.finish() == expected
    def broken(*args, **kwargs):
        raise OSError("mock inaccessible executable")
    monkeypatch.setattr(launch_provenance, "observe_launch", broken)
    capture = launch_provenance.LaunchObservation(SimpleNamespace(pid=123), [], tmp_path, None)
    assert capture._done.wait(timeout=0.5)
    assert capture.finish()["status"] == "UNVERIFIED"


def test_cancelled_provenance_does_not_access_os_process(tmp_path, monkeypatch):
    from vm_agent.app import launch_provenance
    def forbidden(*args):
        pytest.fail("cancelled metadata must not inspect a process")
    monkeypatch.setattr(launch_provenance.psutil, "Process", forbidden)
    result = launch_provenance.observe_launch(SimpleNamespace(pid=123), [], tmp_path, None, cancelled=lambda: True)
    assert result["status"] == "UNVERIFIED" and result["osExecutableSha256"] is None
