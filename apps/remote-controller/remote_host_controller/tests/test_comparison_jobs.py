import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from evaluation_core.contract_manifest import compute_contract_set_hash
from fastapi.testclient import TestClient

from remote_host_controller.app.main import create_app
from remote_host_controller.tests.admission_helpers import (
    admission_data,
    classification_for,
    valid_batch_authorization,
)
from remote_host_controller.tests.fakes import FakeVmProvider, FakeManagedLifecycle
from remote_host_controller.tests.fake_agent_client import FakeAgentClient


def _comparison_capsule_bytes(*, source_exit: int = 7, target_exit: int = 7,
                              source_stdout: str = "expected failure\n",
                              target_stdout: str = "expected failure\n",
                              source_fail_build: bool = False,
                              target_fail_launch: bool = False,
                              source_os: str = "windows",
                              target_os: str = "windows", build_only: bool = False) -> bytes:
    comp_manifest = {
        "kind": "codeconvert-comparison-manifest",
        "schemaVersion": "1.0",
        "caseId": "case-001",
        "source": {
            "artifactLanguage": "cpp", "os": source_os, "arch": "x64",
            "buildCommand": None, "runCommand": "source.exe",
        },
        "target": {
            "artifactLanguage": "python", "os": target_os, "arch": "x64",
            "buildCommand": None, "runCommand": "python target/main.py",
        },
        "inputProfileRef": "input_profile.json",
    }
    if source_fail_build:
        comp_manifest["source"]["buildCommand"] = "g++ broken.cpp"
    input_profile = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-input-profile",
        "profileId": "case-001",
        "argv": [],
        "stdin": None,
        "environment": {},
        "workingDirectory": "workspace",
        "timeoutSeconds": 30,
        "fixtures": [],
        "observationPolicy": {"dimensions": ["output"]},
        "comparisonPolicy": {"output": {"stdoutMode": "exact", "stderrMode": "exact"}},
    }
    if build_only:
        comp_manifest["evaluationMode"] = "build-only"
        for role in ("source", "target"):
            comp_manifest[role].pop("runCommand")
            comp_manifest[role]["buildCommand"] = ["compile-" + role]
        input_profile["observationPolicy"]["dimensions"] = []
        input_profile["comparisonPolicy"] = {}

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as zf:
        zf.writestr("comparison_manifest.json", json.dumps(comp_manifest))
        zf.writestr("source/main.cpp", "#include <iostream>\nint main() { return 7; }")
        zf.writestr("target/main.py", "import sys; print('expected failure'); sys.exit(7)")
        zf.writestr("input_profile.json", json.dumps(input_profile))
        zf.writestr("metadata.json", json.dumps({"project": "phase1-test"}))
    return buffer.getvalue()


# Admission form fields matching the standard capsule's source (constant content),
# so success-path posts pass the /api/jobs admission gate and queue a job.
_STD_ADMISSION = admission_data(_comparison_capsule_bytes(), case_id="case-001")
_STD_CLASSIFICATION = classification_for(_comparison_capsule_bytes(), case_id="case-001")
_STD_BATCH_AUTH = valid_batch_authorization()


def _rewrite_comparison_capsule(capsule: bytes, transform) -> bytes:
    source = io.BytesIO(capsule)
    rewritten = io.BytesIO()
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(rewritten, "w") as target:
        for item in original.infolist():
            content = original.read(item.filename)
            if item.filename == "comparison_manifest.json":
                manifest = json.loads(content)
                transform(manifest)
                content = json.dumps(manifest).encode("utf-8")
            target.writestr(item, content)
    return rewritten.getvalue()


def _with_functional_profile(capsule: bytes, *, case_id: str = "case-001", dimensions: list[str] | None = None) -> bytes:
    profile = {
        "schemaVersion": "1.0", "kind": "codeconvert-functional-profile",
        "profileId": "safe-json-v1", "caseId": case_id,
        "obligations": [{
            "obligationId": "normal-output", "critical": True,
            "requiredDimensions": dimensions or ["output"],
            "assertions": [{"channel": "stdout", "pointer": "/ok", "expected": True}],
        }],
    }
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(capsule)) as original, zipfile.ZipFile(rewritten, "w") as target:
        for item in original.infolist():
            content = original.read(item.filename)
            if item.filename == "input_profile.json":
                input_profile = json.loads(content)
                input_profile["schemaVersion"] = "1.1"
                input_profile["functionalProfile"] = profile
                input_profile["comparisonPolicy"]["output"]["stdoutMode"] = "json-structural"
                content = json.dumps(input_profile).encode("utf-8")
            target.writestr(item, content)
    return rewritten.getvalue()


def _with_harmless_mixed_case_source_files(capsule: bytes) -> bytes:
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(capsule)) as original, zipfile.ZipFile(rewritten, "w") as target:
        for item in original.infolist():
            target.writestr(item, original.read(item.filename))
        target.writestr("source/WjCryptLib_Rc4.c", "/* harmless, never compiled */\n")
        target.writestr("source/rc4_decrypt_cli.c", "/* harmless, never compiled */\n")
    return rewritten.getvalue()


def _make_fake_source_response(*, exit_code: int = 7, stdout: str = "expected failure\n",
                               build_failed: bool = False) -> dict:
    from remote_host_controller.tests.fake_agent_client import _make_default_run_response

    resp = dict(_make_default_run_response("source"))
    resp["execution"]["exitCode"] = exit_code
    resp["execution"]["stdout"] = stdout
    if build_failed:
        resp["build"]["status"] = "failed"
        resp["execution"]["status"] = "blocked"
    return resp


def _make_fake_target_response(*, exit_code: int = 7, stdout: str = "expected failure\n",
                               launch_failed: bool = False) -> dict:
    from remote_host_controller.tests.fake_agent_client import _make_default_run_response

    resp = dict(_make_default_run_response("target"))
    resp["execution"]["exitCode"] = exit_code
    resp["execution"]["stdout"] = stdout
    if launch_failed:
        resp["execution"]["status"] = "launch-failed"
        resp["execution"]["exitCode"] = None
    return resp


def _create_comparison_app(tmp_path: Path, *, agent_client: FakeAgentClient | None = None):
    if agent_client is None:
        agent_client = FakeAgentClient()

    vm_profiles_path = _write_test_profiles(tmp_path)

    app = create_app(
        jobs_dir=tmp_path / "jobs",
        vm_profiles_path=vm_profiles_path,
        agent_client=agent_client,
        start_background=False,
    )
    lifecycle = FakeManagedLifecycle()
    app.state.job_service.vm_lifecycle = lifecycle
    app.state.job_service.dual_run_orchestrator._vm_lifecycle = lifecycle
    return TestClient(app)


def _write_test_profiles(tmp_path: Path) -> Path:
    path = tmp_path / "vm_profiles.yaml"
    path.write_text("""
windows:
  id: windows-vm-agent-x64
  backend: vmware-workstation
  target_os: "windows"
  target_arch: "x64"
  vm_name: "windows-eval"
  snapshot: "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
  supported_languages: ["python", "cpp", "c", "go", "powershell", "dotnet"]
  supports_snapshot_rollback: true
  agent_url: "http://localhost:9000"
linux:
  id: linux-vm-agent-x64
  backend: mock
  target_os: "linux"
  target_arch: "x64"
  vm_name: "linux-eval"
  snapshot: "CC-LinuxEval-R1"
  supported_languages: ["python", "cpp", "c", "go"]
  supports_snapshot_rollback: true
  agent_url: "http://linux-agent:9000"
""".strip(), encoding="utf-8")
    return path


# ── Tests ───────────────────────────────────────────────────────────


def test_build_only_submission_keeps_admission_gate_and_returns_build_evidence(tmp_path):
    from remote_host_controller.tests.fake_agent_client import _make_default_run_response

    responses = []
    for role in ("source", "target"):
        response = _make_default_run_response(role)
        response["execution"].update(status="unavailable", exitCode=None, stdout="", durationMs=0)
        response["observations"] = {
            name: {"status": "not-applicable", "events": [], "limitations": []}
            for name in ("output", "filesystem", "processes", "registry", "network")
        }
        response["collectorDiagnostics"] = [{
            "code": "BUILD_ONLY_EXECUTION_SKIPPED", "severity": "info",
            "dimension": None, "message": "sample execution skipped",
        }]
        responses.append(response)
    agent = FakeAgentClient(source_response=responses[0], target_response=responses[1])
    client = _create_comparison_app(tmp_path, agent_client=agent)
    capsule = _comparison_capsule_bytes(build_only=True)
    request_data = {"caseId": "case-001", "targetOs": "windows", "targetLang": "python",
                    **admission_data(capsule, case_id="case-001")}
    blocked_classification = classification_for(capsule, case_id="case-001", admission_status="BLOCKED", blocking_reason="input_error")
    blocked = client.post("/api/jobs", data={**request_data, "classification": json.dumps(blocked_classification)},
                          files={"file": ("capsule.zip", capsule, "application/zip")})
    assert blocked.status_code == 403
    assert agent.run_calls == []
    accepted = client.post("/api/jobs", data=request_data, files={"file": ("capsule.zip", capsule, "application/zip")})
    assert accepted.status_code == 200
    assert accepted.json()["jobStatus"] == "COMPLETED"
    job_id = accepted.json()["jobId"]
    report = client.get("/api/jobs/" + job_id + "/report").json()
    assert report["evaluationMode"] == "build-only"
    assert report["buildAssessment"] == {"source": "passed", "target": "passed"}
    assert report["comparisonRef"] is None
    assert all(call["manifest"]["evaluationMode"] == "build-only" for call in agent.run_calls)
    for role in ("source", "target"):
        bundle = json.loads((tmp_path / "jobs" / job_id / "evidence" / (role + ".json")).read_text(encoding="utf-8"))
        assert bundle["build"]["exitCode"] == 0
        assert bundle["execution"]["status"] == "unavailable"


def test_job_state_exposes_source_and_target_runner_assignments(tmp_path):
    source = _make_fake_source_response(exit_code=0, stdout="ok\n")
    target = _make_fake_target_response(exit_code=0, stdout="ok\n")
    runner = FakeAgentClient(
        source_response=source,
        target_response=target,
        capabilities_by_url={
            "http://localhost:9000": {
                "status": "ok", "version": "1.0.0",
                "contractSetHash": compute_contract_set_hash(),
                "os": "windows", "arch": "x64",
                "languages": ["cpp"],
                "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
            },
            "http://linux-agent:9000": {
                "status": "ok", "version": "1.0.0",
                "contractSetHash": compute_contract_set_hash(),
                "os": "linux", "arch": "x64",
                "languages": ["python"],
                "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
            },
        },
    )
    client = _create_comparison_app(tmp_path, agent_client=runner)

    submitted = client.post(
        "/api/jobs",
        files={"file": (
            "comparison_capsule.zip",
            _comparison_capsule_bytes(source_os="windows", target_os="linux"),
            "application/zip",
        )},
        data={"caseId": "case-001", "targetOs": "linux", "targetLang": "python", **_STD_ADMISSION},
    ).json()

    state = client.get("/api/jobs/" + submitted["jobId"]).json()
    assert state["runnerAssignments"] == {
        "source": "windows-vm-agent-x64",
        "target": "linux-vm-agent-x64",
    }
    assert state["executionStrategy"] == "dual-runner"
    assert "selectedRunner" not in state


def test_managed_controller_rejects_submission_until_startup_recovery(tmp_path):
    client = TestClient(create_app(
        jobs_dir=tmp_path / "jobs",
        vm_profiles_path=_write_test_profiles(tmp_path),
        vm_provider=FakeVmProvider(),
        agent_client=FakeAgentClient(),
        start_background=False,
    ))

    response = client.post(
        "/api/jobs",
        files={"file": (
            "comparison_capsule.zip", _comparison_capsule_bytes(), "application/zip"
        )},
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "controller_not_ready"


def test_post_jobs_accepts_canonical_comparison_capsule(tmp_path):
    src = _make_fake_source_response(exit_code=7, stdout="expected failure\n")
    tgt = _make_fake_target_response(exit_code=7, stdout="expected failure\n")
    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("comparison_capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["jobId"] is not None
    assert data["jobStatus"] in ("COMPLETED", "QUEUED")
    assert client.get(f"/api/jobs/{data['jobId']}/functional-assessment").status_code == 404
    assert client.get(f"/api/jobs/{data['jobId']}/report").json()["schemaVersion"] == "3.0"


def test_controller_accepts_mixed_case_source_files_after_agent_identity_check(tmp_path):
    runner = FakeAgentClient(
        source_response=_make_fake_source_response(exit_code=0, stdout="safe\n"),
        target_response=_make_fake_target_response(exit_code=0, stdout="safe\n"),
    )
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _with_harmless_mixed_case_source_files(_comparison_capsule_bytes())
    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python",
              **admission_data(capsule, case_id="case-001")},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )
    assert response.status_code == 200
    job_id = response.json()["jobId"]
    assert client.get(f"/api/jobs/{job_id}").json()["jobStatus"] == "COMPLETED"
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["outcome"]["codeVerdict"] == "passed"
    assert len(runner.run_calls) == 2


def test_optional_functional_profile_persists_assessment_without_changing_verdict(tmp_path):
    stdout = '{"ok":true}'
    runner = FakeAgentClient(
        source_response=_make_fake_source_response(exit_code=0, stdout=stdout),
        target_response=_make_fake_target_response(exit_code=0, stdout=stdout),
    )
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _with_functional_profile(_comparison_capsule_bytes())
    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )
    assert response.status_code == 200
    job_id = response.json()["jobId"]
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assessment = json.loads((tmp_path / "jobs" / job_id / "functional_assessment.json").read_text(encoding="utf-8"))
    assert client.get(f"/api/jobs/{job_id}/functional-assessment").json() == assessment
    assert assessment["summary"]["caseStatus"] == "PASS"
    assert assessment["caseId"] == "case-001"
    assert report["schemaVersion"] == "3.1"
    assert report["outcome"]["behaviorVerdict"] == "matched"
    assert {"kind": "functional-assessment", "path": "functional_assessment.json", "digest": None} in report["artifacts"]
    assert client.get(f"/api/jobs/{job_id}/comparison").status_code == 200


def test_functional_profile_identity_is_rejected_before_agent_run(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _with_functional_profile(_comparison_capsule_bytes(), case_id="other-case")
    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )
    assert response.status_code == 400
    assert "functional profile caseId" in response.json()["detail"]
    assert runner.run_calls == []


def test_functional_profile_requires_observation_and_comparison_policy_before_run(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _with_functional_profile(_comparison_capsule_bytes(), dimensions=["output", "network"])
    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )
    assert response.status_code == 400
    assert "unrequested observation dimension" in response.json()["detail"]
    assert runner.run_calls == []


def test_stdout_mismatch(tmp_path):
    src = _make_fake_source_response(exit_code=0, stdout="hello")
    tgt = _make_fake_target_response(exit_code=0, stdout="world")
    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(
            source_exit=0, target_exit=0,
            source_stdout="hello", target_stdout="world",
        ), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    # Check report for behaviorVerdict
    state = client.get(f"/api/jobs/{job_id}").json()
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["outcome"]["behaviorVerdict"] == "mismatched"


def test_source_build_failed_target_not_executed(tmp_path):
    src = _make_fake_source_response(build_failed=True)
    runner = FakeAgentClient(source_response=src)
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(source_fail_build=True), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert report["outcome"]["runVerdict"] == "blocked"
    assert report["outcome"]["failure"] is not None


def test_target_program_launch_failed(tmp_path):
    src = _make_fake_source_response(exit_code=0, stdout="ok")
    tgt = _make_fake_target_response(launch_failed=True)
    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(
            source_exit=0, target_exit=0, source_stdout="ok", target_stdout="ok",
        ), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["outcome"]["runVerdict"] == "not-runnable"


def test_cleanup_environment_status(tmp_path):
    src = _make_fake_source_response(exit_code=7)
    tgt = _make_fake_target_response(exit_code=7)
    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["outcome"]["codeVerdict"] == "passed"
    # Without vm_lifecycle, both role environments are mock-clean.
    assert report["outcome"]["environmentStatus"] == "clean"
    assert report["runs"]["source"]["lifecycle"]["environmentStatus"] == "clean"
    assert report["runs"]["target"]["lifecycle"]["environmentStatus"] == "clean"


def test_report_no_legacy_fields(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    report = client.get(f"/api/jobs/{job_id}/report").json()
    legacy = {"finalVerdict", "finalStatus", "selected_runner", "runner_state_after"}
    for key in legacy:
        assert key not in report, f"legacy field {key} found in canonical report"


def test_human_report_exposes_comparison_without_reloading_workspace(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    job_id = response.json()["jobId"]

    human_report = client.get(f"/api/jobs/{job_id}/report.md")

    assert human_report.status_code == 200
    assert human_report.headers["content-type"].startswith("text/markdown")
    assert "# CodeConvert Evaluation Report" in human_report.text
    assert "## Evidence Matrix" in human_report.text


def test_evidence_source_exists(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    ev_resp = client.get(f"/api/jobs/{job_id}/evidence/source")
    assert ev_resp.status_code == 200
    data = ev_resp.json()
    assert data["runRole"] == "source"
    assert data["kind"] == "codeconvert-evidence-bundle"


def test_evidence_not_found_returns_404(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.get("/api/jobs/nonexistent/evidence/source")
    assert resp.status_code == 404


def test_rejects_input_profile_that_violates_canonical_contract(tmp_path):
    client = _create_comparison_app(tmp_path)
    buffer = io.BytesIO(_comparison_capsule_bytes())
    rewritten = io.BytesIO()
    with zipfile.ZipFile(buffer) as source, zipfile.ZipFile(rewritten, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "input_profile.json":
                profile = json.loads(content)
                profile["workingDirectory"] = "../host"
                content = json.dumps(profile).encode()
            target.writestr(item, content)

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", rewritten.getvalue(), "application/zip")},
    )

    assert response.status_code == 400
    assert "invalid codeconvert-input-profile" in response.json()["detail"]
    assert list((tmp_path / "jobs").glob("*")) == []


def test_rejects_capsule_without_both_role_artifact_trees(tmp_path):
    client = _create_comparison_app(tmp_path)
    source = io.BytesIO(_comparison_capsule_bytes())
    rewritten = io.BytesIO()
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(rewritten, "w") as target:
        for item in original.infolist():
            if not item.filename.startswith("target/"):
                target.writestr(item, original.read(item.filename))

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", rewritten.getvalue(), "application/zip")},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "comparison capsule missing artifact tree: target/"
    assert list((tmp_path / "jobs").glob("*")) == []


def test_rejects_capsule_with_symbolic_link_member(tmp_path):
    client = _create_comparison_app(tmp_path)
    rewritten = io.BytesIO(_comparison_capsule_bytes())
    link = zipfile.ZipInfo("source/link.py")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(rewritten, "a") as target:
        target.writestr(link, "main.py")

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", rewritten.getvalue(), "application/zip")},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "comparison capsule contains a symbolic link"
    assert list((tmp_path / "jobs").glob("*")) == []


def test_rejects_capsule_path_escape_without_writing_outside_job(tmp_path):
    client = _create_comparison_app(tmp_path)
    rewritten = io.BytesIO(_comparison_capsule_bytes())
    with zipfile.ZipFile(rewritten, "a") as target:
        target.writestr("../escaped.txt", "must-not-be-written")

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", rewritten.getvalue(), "application/zip")},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "capsule contains ambiguous or unsafe paths"
    assert not (tmp_path / "jobs" / "escaped.txt").exists()
    assert list((tmp_path / "jobs").glob("*")) == []


@pytest.mark.parametrize(
    ("transform", "form", "expected"),
    [
        (lambda manifest: manifest.update(caseId="manifest-case"),
         {"caseId": "request-case", "targetOs": "windows", "targetLang": "python"},
         "caseId conflicts"),
        (lambda manifest: manifest["target"].update(os="linux"),
         {"caseId": "case-001", "targetOs": "windows", "targetLang": "python"},
         "targetOs conflicts"),
        (lambda manifest: manifest["target"].update(artifactLanguage="go"),
         {"caseId": "case-001", "targetOs": "windows", "targetLang": "python"},
         "targetLang conflicts"),
    ],
)
def test_rejects_identity_or_runner_conflicts_before_execution(
    tmp_path, transform, form, expected,
):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), transform)

    response = client.post(
        "/api/jobs",
        data={**form, **_STD_ADMISSION},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )

    assert response.status_code == 400
    assert expected in response.json()["detail"]
    assert runner.run_calls == []
    assert list((tmp_path / "jobs").glob("*")) == []


def test_request_manifest_conflict_wins_over_unsupported_runner_classification(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "linux", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )

    assert response.status_code == 400
    assert "targetOs conflicts" in response.json()["detail"]
    assert runner.run_calls == []
    assert list((tmp_path / "jobs").glob("*")) == []


@pytest.mark.parametrize(
    ("transform", "expected"),
    [
        (lambda manifest: manifest["source"].update(arch="arm64"), "windows/arm64"),
        (lambda manifest: manifest["source"].update(artifactLanguage="rust"), "language=rust"),
    ],
)
def test_reports_source_baseline_unavailable_without_executing_target_runner(
    tmp_path, transform, expected,
):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), transform)

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python",
              **admission_data(capsule, case_id="case-001")},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )

    assert response.status_code == 200
    assert response.json()["jobStatus"] == "INFRA_ERROR"
    job_id = response.json()["jobId"]
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["kind"] == "codeconvert-evaluation-report"
    assert report["outcome"]["runVerdict"] == "blocked"
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert report["outcome"]["behaviorVerdict"] == "inconclusive"
    assert report["outcome"]["failure"]["type"] == "RUNTIME_UNAVAILABLE"
    assert report["outcome"]["failure"]["category"] == "environment"
    assert expected in report["outcome"]["failure"]["reason"]
    assert runner.run_calls == []
    assert client.get(f"/api/jobs/{job_id}/report.md").status_code == 200


def test_normalizes_csharp_source_to_dotnet_runner_capability(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)
    capsule = _rewrite_comparison_capsule(
        _comparison_capsule_bytes(),
        lambda manifest: manifest["source"].update(artifactLanguage="csharp"),
    )

    response = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python",
              **admission_data(capsule, case_id="case-001")},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )

    assert response.status_code == 200
    assert response.json()["jobStatus"] == "COMPLETED"
    assert [call["run_role"] for call in runner.run_calls] == ["source", "target"]


def test_state_has_canonical_job_phase(tmp_path):
    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    assert resp.status_code == 200
    job_id = resp.json()["jobId"]

    state = client.get(f"/api/jobs/{job_id}").json()
    assert state["jobPhase"] in ("FINISHED", "RUNNING_SOURCE", "CLEANING", "COMPARING")
    assert state["jobStatus"] == "COMPLETED"
    assert state["jobId"] == job_id
    assert not ({"status", "job_id", "case_id", "selected_runner"} & set(state))


def test_legacy_job_routes_are_not_exposed(tmp_path):
    client = _create_comparison_app(tmp_path)

    assert client.post("/api/v2/jobs").status_code == 404
    assert client.get("/api/jobs/nonexistent/result").status_code == 404


def test_controller_busy(tmp_path):
    # Manually create active job to simulate busy state
    active_dir = tmp_path / "jobs" / "eval-active"
    active_dir.mkdir(parents=True)
    (active_dir / "state.json").write_text(
        json.dumps({"job_id": "eval-active", "status": "RUNNING", "jobPhase": "RUNNING_SOURCE"}),
        encoding="utf-8",
    )

    runner = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=runner)

    resp = client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **_STD_ADMISSION},
        files={"file": ("capsule.zip", _comparison_capsule_bytes(), "application/zip")},
    )
    assert resp.status_code == 409


def test_service_queues_comparison_when_worker_is_available(tmp_path):
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.job_service import JobService

    class RecordingWorker:
        def __init__(self):
            self.calls = []

        def submit(self, function, *args):
            self.calls.append((function, args))

    worker = RecordingWorker()
    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[RunnerProfile(
            id="windows-vm-agent-x64", backend="agent", os="windows", arch="x64",
            supported_languages=["python", "cpp"], agent_url="http://agent:9000",
        )],
        job_worker=worker,
        dual_run_orchestrator=object(),
    )
    upload_path = tmp_path / "comparison-capsule.zip"
    upload_path.write_bytes(_comparison_capsule_bytes())

    result = service.submit_comparison_capsule(
        capsule_bytes=upload_path.read_bytes(),
        case_id="case-001", target_os="windows", target_lang="python",
        classification=_STD_CLASSIFICATION, batch_auth=_STD_BATCH_AUTH,
    )
    upload_path.unlink()

    assert result["jobStatus"] == "QUEUED"
    assert len(worker.calls) == 1
    state = service.get_state(result["jobId"])
    assert state["status"] == "QUEUED"
    assert state["jobPhase"] == "QUEUED"
    job_dir = service.jobs_dir / result["jobId"]
    request = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
    assert {key: request[key] for key in ("caseId", "targetOs", "targetLang")} == {
        "caseId": "case-001",
        "targetOs": "windows",
        "targetLang": "python",
    }
    assert request["controllerIdentity"]["available"]
    assert request["jobKind"] == "comparison"
    assert request["submissionIdentity"]["capsuleHash"].startswith("sha256:")
    from remote_host_controller.app.services.job_staging import verify_staging_manifest

    verify_staging_manifest(job_dir)


def test_service_classifies_unexpected_orchestrator_error_as_workflow_error(tmp_path):
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.job_service import JobService

    class ExplodingOrchestrator:
        def execute(self, **kwargs):
            raise RuntimeError("safe injected comparison failure")

    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[RunnerProfile(
            id="windows-vm-agent-x64",
            backend="agent",
            os="windows",
            arch="x64",
            supported_languages=["python", "cpp"],
            agent_url="http://agent:9000",
        )],
        dual_run_orchestrator=ExplodingOrchestrator(),
    )

    result = service.submit_comparison_capsule(
        capsule_bytes=_comparison_capsule_bytes(),
        case_id="case-001",
        target_os="windows",
        target_lang="python",
        classification=_STD_CLASSIFICATION,
        batch_auth=_STD_BATCH_AUTH,
    )

    assert result["jobStatus"] == "INFRA_ERROR"
    state = service.get_state(result["jobId"])
    assert state["last_error"] == {
        "code": "WORKFLOW_ERROR",
        "message": "safe injected comparison failure",
        "owner": "controller",
        "phase": "QUEUED",
        "retryable": False,
    }
    report = service.get_report(result["jobId"])
    assert report["outcome"]["failure"]["type"] == "WORKFLOW_ERROR"
    assert (service.jobs_dir / result["jobId"] / "evaluation_report.md").is_file()


def test_runtime_unavailable_is_preserved_in_a_canonical_report(tmp_path):
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.agent_client import AgentUnavailableError
    from remote_host_controller.app.services.job_service import JobService

    class RuntimeUnavailableOrchestrator:
        def execute(self, **kwargs):
            raise AgentUnavailableError(
                "python runtime is not installed",
                code="RUNTIME_UNAVAILABLE",
                retryable=False,
            )

    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[RunnerProfile(
            id="windows-vm-agent-x64",
            backend="agent",
            os="windows",
            arch="x64",
            supported_languages=["python", "cpp"],
            agent_url="http://agent:9000",
        )],
        dual_run_orchestrator=RuntimeUnavailableOrchestrator(),
    )

    result = service.submit_comparison_capsule(
        capsule_bytes=_comparison_capsule_bytes(),
        case_id="case-001",
        target_os="windows",
        target_lang="python",
        classification=_STD_CLASSIFICATION,
        batch_auth=_STD_BATCH_AUTH,
    )

    report = service.get_report(result["jobId"])
    state = service.get_state(result["jobId"])
    assert result["jobStatus"] == "INFRA_ERROR"
    assert state["last_error"]["code"] == "RUNTIME_UNAVAILABLE"
    assert report["outcome"]["failure"]["type"] == "RUNTIME_UNAVAILABLE"
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert (service.jobs_dir / result["jobId"] / "evaluation_report.md").is_file()


def test_report_persistence_failure_is_reclassified_as_workflow_error(tmp_path):
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.agent_client import AgentUnavailableError
    from remote_host_controller.app.services.job_service import JobService

    class RuntimeUnavailableOrchestrator:
        def execute(self, **kwargs):
            raise AgentUnavailableError(
                "python runtime is not installed",
                code="RUNTIME_UNAVAILABLE",
                retryable=False,
            )

    class ReportWriteFailureService(JobService):
        def _persist_canonical_report(self, job_dir, report):
            raise OSError("safe injected report write failure")

    service = ReportWriteFailureService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[RunnerProfile(
            id="windows-vm-agent-x64",
            backend="agent",
            os="windows",
            arch="x64",
            supported_languages=["python", "cpp"],
            agent_url="http://agent:9000",
        )],
        dual_run_orchestrator=RuntimeUnavailableOrchestrator(),
    )

    result = service.submit_comparison_capsule(
        capsule_bytes=_comparison_capsule_bytes(),
        case_id="case-001",
        target_os="windows",
        target_lang="python",
        classification=_STD_CLASSIFICATION,
        batch_auth=_STD_BATCH_AUTH,
    )

    state = service.get_state(result["jobId"])
    assert result["jobStatus"] == "INFRA_ERROR"
    assert state["jobPhase"] == "CLEANING"
    assert state["closure_blocked"] is True
    assert state["last_error"] == {
        "code": "WORKFLOW_ERROR",
        "message": "safe injected report write failure",
        "owner": "controller",
        "phase": "CLEANING",
        "retryable": False,
    }
    assert not (service.jobs_dir / result["jobId"] / "evaluation_report.json").exists()


def test_controller_failure_report_preserves_already_persisted_evidence_facts(tmp_path):
    from remote_host_controller.app.models.failures import FailureCode, StackFailure
    from remote_host_controller.app.models.lifecycle import RunnerLifecycleState
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.job_service import JobService
    from remote_host_controller.app.services.runner_registry import RunnerRegistry

    profile = RunnerProfile(
        id="windows-vm-agent-x64",
        backend="agent",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        agent_url="http://agent:9000",
        snapshot="clean-snapshot",
    )
    registry = RunnerRegistry([profile])
    registry.set_state(
        profile.id,
        RunnerLifecycleState.READY,
        contaminated=False,
    )
    jobs_dir = tmp_path / "jobs"
    job_dir = jobs_dir / "eval-partial-evidence"
    evidence_dir = job_dir / "evidence"
    evidence_dir.mkdir(parents=True)
    (evidence_dir / "source.json").write_text("{}", encoding="utf-8")
    (evidence_dir / "target.json").write_text("{}", encoding="utf-8")
    service = JobService(
        jobs_dir=jobs_dir,
        runner_profiles=[profile],
        runner_registry=registry,
    )

    report = service._build_controller_failure_report(
        job_id="eval-partial-evidence",
        state={"case_id": "case-partial"},
        source_runner=profile,
        target_runner=profile,
        comparison_manifest={
            "source": {"os": "windows", "arch": "x64", "artifactLanguage": "python"},
            "target": {"os": "windows", "arch": "x64", "artifactLanguage": "python"},
        },
        failure=StackFailure(
            code=FailureCode.WORKFLOW_ERROR,
            message="comparison result could not be persisted",
            owner="controller",
            phase="COMPARING",
            retryable=False,
        ),
    )

    assert report["runs"]["source"]["execution"]["evidenceBundleRef"] == "evidence/source.json"
    assert report["runs"]["target"]["execution"]["evidenceBundleRef"] == "evidence/target.json"
    assert report["comparisonRef"] is None
    assert report["runs"]["source"]["execution"]["performed"] is True
    # A registry READY flag does not establish this job's cleanup.
    assert report["runs"]["source"]["lifecycle"]["cleanup"]["status"] == "FAILED"
    assert [item["kind"] for item in report["artifacts"]] == [
        "input-profile",
        "source-bundle",
        "target-bundle",
    ]


@pytest.mark.parametrize(
    ("runner_state", "contaminated", "expected_cleanup", "expected_environment"),
    [
        ("READY", False, "PASSED", "clean"),
        ("QUARANTINED", True, "FAILED", "contaminated"),
    ],
)
def test_controller_failure_after_execution_attempt_reports_cleanup_outcome(
    tmp_path,
    runner_state,
    contaminated,
    expected_cleanup,
    expected_environment,
):
    from remote_host_controller.app.models.lifecycle import RunnerLifecycleState
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.agent_client import AgentUnavailableError
    from remote_host_controller.app.services.job_service import JobService
    from remote_host_controller.app.services.runner_registry import RunnerRegistry

    profile = RunnerProfile(
        id="windows-vm-agent-x64",
        backend="agent",
        os="windows",
        arch="x64",
        supported_languages=["python", "cpp"],
        agent_url="http://agent:9000",
        snapshot="clean-snapshot",
    )
    registry = RunnerRegistry([profile])
    registry.set_state(
        profile.id,
        RunnerLifecycleState.READY,
        contaminated=False,
    )

    class AgentFailureAfterAcquire:
        def execute(self, **kwargs):
            kwargs["state"]["jobPhase"] = "RUNNING_SOURCE"
            kwargs["state"]["acquired_roles"] = ["source"]
            kwargs["state"]["attempted_roles"] = ["source"]
            kwargs["state"]["cleanup_records"] = {"source": {"status": "failed" if contaminated else "passed",
                "runnerStateAfter": runner_state, "attempts": 1, "contaminated": contaminated,
                "reason": "cleanup failed" if contaminated else None}}
            registry.set_state(
                profile.id,
                RunnerLifecycleState(runner_state),
                contaminated=contaminated,
                failure_type="SNAPSHOT_RESTORE_FAILED" if contaminated else None,
                failure_reason="cleanup failed" if contaminated else None,
            )
            raise AgentUnavailableError(
                "safe injected agent failure",
                code="AGENT_UNAVAILABLE",
                retryable=False,
            )

    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[profile],
        runner_registry=registry,
        dual_run_orchestrator=AgentFailureAfterAcquire(),
    )

    result = service.submit_comparison_capsule(
        capsule_bytes=_comparison_capsule_bytes(),
        case_id="case-001",
        target_os="windows",
        target_lang="python",
        classification=_STD_CLASSIFICATION,
        batch_auth=_STD_BATCH_AUTH,
    )

    report = service.get_report(result["jobId"])
    environment = report["runs"]["source"]["lifecycle"]
    assert result["jobStatus"] == "INFRA_ERROR"
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert report["runs"]["source"]["execution"]["performed"] is True
    assert environment["cleanup"]["status"] == expected_cleanup
    assert environment["environmentStatus"] == expected_environment
    assert environment["runnerStateAfter"] == runner_state


class _CapabilityOrchestrator:
    """Minimal orchestrator exposing an agent client with fixed capabilities."""

    def __init__(self, dimensions):
        self._agent_client = _FixedCapabilityClient(dimensions)

    def execute(self, **kwargs):
        raise AssertionError("orchestrator must not run when the precheck blocks")


class _FixedCapabilityClient:
    def __init__(self, dimensions):
        self._dimensions = list(dimensions)

    def health(self, agent_url):
        return {
            "status": "ok",
            "version": "1.0.0",
            "contractSetHash": "sha256:" + "0" * 64,
            "os": "windows",
            "arch": "x64",
            "languages": ["python", "cpp"],
            "supportedEvidenceDimensions": self._dimensions,
        }


def _observation_capsule(*, dimensions, required):
    """Build a capsule requiring `required` dimensions while requesting `dimensions`."""
    capsule = _with_functional_profile(
        _comparison_capsule_bytes(), dimensions=required
    )
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(capsule)) as original, zipfile.ZipFile(
        rewritten, "w"
    ) as target:
        for item in original.infolist():
            content = original.read(item.filename)
            if item.filename == "input_profile.json":
                input_profile = json.loads(content)
                input_profile["observationPolicy"] = {"dimensions": list(dimensions)}
                for dimension in required:
                    if dimension != "output":
                        input_profile.setdefault("comparisonPolicy", {})[dimension] = {}
                content = json.dumps(input_profile).encode("utf-8")
            target.writestr(item, content)
    return rewritten.getvalue()


def test_submission_blocks_a_known_missing_observation_dimension(tmp_path):
    """A runner that demonstrably lacks a required dimension must stop the job.

    This is the T02-d point: the operator learns before the job is accepted,
    rather than after a source side has already executed.
    """
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.job_service import JobService

    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[RunnerProfile(
            id="windows-vm-agent-x64",
            backend="agent",
            os="windows",
            arch="x64",
            supported_languages=["cpp", "python"],
            agent_url="http://agent:9000",
        )],
        dual_run_orchestrator=_CapabilityOrchestrator(["output"]),
    )

    result = service.submit_comparison_capsule(
        capsule_bytes=_observation_capsule(
            dimensions=["output", "filesystem"], required=["output", "filesystem"]
        ),
        case_id="case-001",
        target_os="windows",
        target_lang="python",
        classification=_STD_CLASSIFICATION,
        batch_auth=_STD_BATCH_AUTH,
    )

    assert result["jobStatus"] == "INFRA_ERROR"
    state = service.get_state(result["jobId"])
    assert state["last_error"]["code"] == "RUNTIME_UNAVAILABLE"
    assert "observation obligations cannot be met" in state["last_error"]["message"]

    precheck = state["observationPrecheck"]
    assert precheck["observationReady"] is False
    # Both roles run on the same capability-limited runner, so both are blocked;
    # the per-role detail is what matters, not a single collapsed verdict.
    assert precheck["blockingRoles"] == ["source", "target"]
    for role in ("source", "target"):
        role_check = next(r for r in precheck["roles"] if r["role"] == role)
        assert role_check["missingDimensions"] == ["filesystem"]
        assert role_check["supportedDimensions"] == ["output"]


def test_submission_records_indeterminate_precheck_without_blocking(tmp_path):
    """No readable capabilities must be recorded as indeterminate, not a pass."""
    from remote_host_controller.app.models.runner import RunnerProfile
    from remote_host_controller.app.services.job_service import JobService

    class _NoClientOrchestrator:
        def execute(self, **kwargs):
            raise RuntimeError("stop before running")

    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[RunnerProfile(
            id="windows-vm-agent-x64",
            backend="agent",
            os="windows",
            arch="x64",
            supported_languages=["cpp", "python"],
            agent_url="http://agent:9000",
        )],
        dual_run_orchestrator=_NoClientOrchestrator(),
    )

    result = service.submit_comparison_capsule(
        capsule_bytes=_comparison_capsule_bytes(),
        case_id="case-001",
        target_os="windows",
        target_lang="python",
        classification=_STD_CLASSIFICATION,
        batch_auth=_STD_BATCH_AUTH,
    )

    # The job proceeds to the orchestrator (which then fails); the precheck did
    # not block, but it did record that the obligation was unverified.
    state = service.get_state(result["jobId"])
    precheck = state["observationPrecheck"]
    assert precheck["observationReady"] is True
    assert precheck["blockingRoles"] == []
    assert precheck["indeterminateRoles"] == ["source", "target"]
