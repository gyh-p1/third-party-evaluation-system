"""Mock transport/VM regressions for byte export and oracle consumption."""
import copy
import json
import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from evaluation_core.raw_streams import attach_raw_streams
from evaluation_core.tests.test_raw_streams import captured_bundle
from remote_host_controller.app.services.raw_artifacts import persist_raw_artifacts
from remote_host_controller.tests.admission_helpers import admission_data
from remote_host_controller.tests.fake_agent_client import FakeAgentClient
from remote_host_controller.tests.test_admission_gate import _post
from remote_host_controller.tests.test_comparison_jobs import (
    _comparison_capsule_bytes, _create_comparison_app, _rewrite_comparison_capsule,
    _with_functional_profile, _make_fake_source_response, _make_fake_target_response,
)
from remote_host_controller.tests.test_source_preflight import _capsule, _submit


def test_received_bytes_are_verified_read_back_and_immutable(tmp_path):
    bundle = captured_bundle()
    persist_raw_artifacts(tmp_path, bundle, {"captureRawOutput": True})
    path = tmp_path / "evidence/source-execution-stdout.bin"
    assert path.read_bytes() == b"one\r\n\xff"
    persist_raw_artifacts(tmp_path, bundle, {"captureRawOutput": True})
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="immutable"):
        persist_raw_artifacts(tmp_path, bundle, {"captureRawOutput": True})


class ByteFixtureAgent(FakeAgentClient):
    """Explicit byte fixture producer; these are test records, never VM evidence."""
    def run(self, **kwargs):
        bundle = super().run(**kwargs)
        if kwargs["manifest"].get("captureRawOutput"):
            raw = {"stdout_raw": bundle["execution"]["stdout"]["normalizedText"].encode(),
                "stdout_capture_complete": True, "stderr_raw": b"", "stderr_capture_complete": True}
            attach_raw_streams(role=kwargs["run_role"], phase="execution", raw=raw,
                step=bundle["execution"], diagnostics=bundle["collectorDiagnostics"])
            job_dir, role = Path(kwargs["job_dir"]), kwargs["run_role"]
            persist_raw_artifacts(job_dir, bundle, kwargs["manifest"])
            (job_dir / "evidence" / (role + "-response.body")).write_bytes(json.dumps(bundle).encode())
            (job_dir / "evidence" / (role + "-response.json")).write_text(json.dumps(bundle), encoding="utf-8")
        return bundle


def test_byte_download_readiness_and_closure_share_the_same_original(tmp_path):
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), lambda value: (
        value.update(schemaVersion="1.1"), value["source"].update(captureRawOutput=True), value["target"].update(captureRawOutput=True)))
    client = _create_comparison_app(tmp_path, agent_client=ByteFixtureAgent())
    response = _post(client, capsule, admission_data(capsule, case_id="case-001"))
    assert response.status_code == 200
    job_id = response.json()["jobId"]
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert closure["complete"], closure["issues"]
    assert "evidence/source-execution-stdout.bin" in closure["artifactDigests"]
    download = client.get(f"/api/jobs/{job_id}/artifacts/evidence/source-execution-stdout.bin")
    assert download.status_code == 200 and download.content == b"ok\n"
    readiness = client.get(f"/api/jobs/{job_id}/artifact-readiness").json()
    assert any(item["name"].startswith("raw-") and item["status"] == "available" for item in readiness["artifacts"])
    assert client.get(f"/api/jobs/{job_id}/artifacts/../../outside.bin").status_code != 200
    (tmp_path / "jobs" / job_id / "evidence/source-execution-stdout.bin").write_bytes(b"wrong")
    readiness = client.get(f"/api/jobs/{job_id}/artifact-readiness").json()
    assert next(item for item in readiness["artifacts"] if item["path"] == "evidence/source-execution-stdout.bin")["status"] == "invalid"


def test_actual_agent_client_extracts_raw_envelope_before_return(tmp_path, monkeypatch):
    from remote_host_controller.app.services.agent_client import AgentClient
    from remote_host_controller.tests.test_agent_client import _bundle_from_request, _make_profile, _write_input_profile
    (tmp_path / "workdir/source").mkdir(parents=True)
    (tmp_path / "workdir/source/main.txt").write_text("never executed", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json")
    captured = {}
    def post(url, *, json, timeout):
        bundle = _bundle_from_request(json)
        raw = {"stdout_raw": b"ok\n", "stdout_capture_complete": True, "stderr_raw": b"", "stderr_capture_complete": True}
        attach_raw_streams(role="source", phase="execution", raw=raw, step=bundle["execution"], diagnostics=bundle["collectorDiagnostics"])
        captured["bundle"] = bundle
        class Response:
            status_code = 200
            content = __import__("json").dumps(bundle).encode()
            def raise_for_status(self):
                return None
            def json(self):
                return bundle
        return Response()
    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", post)
    result = AgentClient().run(job_id="mock-raw", case_id="safe-agent-client-test", job_dir=str(tmp_path),
        manifest={"runCommand": ["mock"], "captureRawOutput": True}, run_role="source", artifact_language="python", runner_profile=_make_profile())
    assert result == captured["bundle"]
    assert (tmp_path / "evidence/source-execution-stdout.bin").read_bytes() == b"ok\n"


def test_oracle_consumption_is_not_requested_without_independent_profile(tmp_path):
    client = _create_comparison_app(tmp_path)
    job_id = _submit(client, _capsule()).json()["jobId"]
    record = client.get(f"/api/jobs/{job_id}/oracle-consumption").json()
    assert record["consumptionStatus"] == "NOT_REQUESTED"
    assert record["assessmentStatus"] == "UNVERIFIED"
    assert record["inputCoverage"] == record["branchCoverage"] == "UNVERIFIED"


def test_oracle_consumption_links_exact_profile_and_detects_stale_assessment(tmp_path):
    capsule = _with_functional_profile(_comparison_capsule_bytes())
    agent = FakeAgentClient(source_response=_make_fake_source_response(exit_code=0, stdout='{"ok":true}\n'),
        target_response=_make_fake_target_response(exit_code=0, stdout='{"ok":true}\n'))
    client = _create_comparison_app(tmp_path, agent_client=agent)
    job_id = _post(client, capsule, admission_data(capsule, case_id="case-001")).json()["jobId"]
    record = client.get(f"/api/jobs/{job_id}/oracle-consumption").json()
    assert record["consumptionStatus"] == "ASSESSED" and record["assessmentStatus"] == "PASS"
    assert record["assertionCount"] == record["criticalObligationCount"] == 1
    path = tmp_path / "jobs" / job_id / "functional_assessment.json"
    assessment = json.loads(path.read_text(encoding="utf-8"))
    assessment["profileHash"] = "sha256:" + "0" * 64
    path.write_text(json.dumps(assessment), encoding="utf-8")
    before = path.read_bytes()
    record = client.get(f"/api/jobs/{job_id}/oracle-consumption").json()
    assert record["consumptionStatus"] == "UNVERIFIED"
    assert path.read_bytes() == before


def test_source_only_oracle_record_does_not_invent_target_assessment(tmp_path):
    profile = {"schemaVersion": "1.0", "kind": "codeconvert-functional-profile", "profileId": "source-exit",
        "caseId": "source-case", "obligations": [{"obligationId": "exit", "critical": True,
            "requiredDimensions": ["output"], "assertions": [{"channel": "exitCode", "pointer": "", "expected": 0}]}]}
    client = _create_comparison_app(tmp_path)
    job_id = _submit(client, _capsule(functional_profile=profile)).json()["jobId"]
    record = client.get(f"/api/jobs/{job_id}/oracle-consumption").json()
    assert record["consumptionStatus"] == "ASSESSED" and record["assessmentRef"] == "evaluation_report.json"
    assert client.get(f"/api/jobs/{job_id}/functional-assessment").status_code == 404


def test_false_capture_and_legacy_empty_optional_build_roundtrip(tmp_path):
    def change(value):
        value["schemaVersion"] = "1.1"
        value["source"].update(buildCommand="", captureRawOutput=False)
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), change)
    client = _create_comparison_app(tmp_path)
    response = _post(client, capsule, admission_data(capsule, case_id="case-001"))
    job_id = response.json()["jobId"]
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert closure["complete"], closure["issues"]


def _parser_capsule():
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_capsule("build-only"))) as source, zipfile.ZipFile(buffer, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            name = item.filename
            if name == "source_preflight_manifest.json":
                value = json.loads(content)
                value.update(schemaVersion="1.1", conversionDirection="powershell-to-go")
                value["source"].pop("buildCommand")
                value["source"].update(artifactLanguage="powershell", buildValidation={"kind": "powershell-parser", "schemaVersion": "1.0", "files": ["script.ps1"]})
                content = json.dumps(value).encode()
            elif name == "source/main.cpp":
                name, content = "source/script.ps1", b"param($Value)\n$Value\n"
            target.writestr(name, content)
    return buffer.getvalue()


class ParserFixtureAgent(FakeAgentClient):
    def __init__(self, *, omit_witness=False):
        super().__init__()
        self.omit_witness = omit_witness

    def run(self, **kwargs):
        from evaluation_core.evidence_builder import build_stream_evidence
        from vm_agent.app.build_validation import finalize_powershell_validation
        bundle = super().run(**kwargs)
        root = Path(kwargs["job_dir"])
        expected = {path: "sha256:" + hashlib.sha256((root / "workdir/source" / path).read_bytes()).hexdigest()
            for path in kwargs["manifest"]["buildValidation"]["files"]}
        files = [{"relativePath": path, "sha256": digest, "errorCount": 0, "errors": []} for path, digest in expected.items()]
        stdout = json.dumps({"protocol": "codeconvert-powershell-parse", "version": "1.0", "files": files})
        raw = {"success": True, "exit_code": 0, "stdout": stdout, "stderr": "", "stdout_capture_complete": True}
        bundle["build"].update(status="completed", exitCode=0, stdout=build_stream_evidence(stdout), stderr=build_stream_evidence(""))
        bundle["execution"].update(status="unavailable", exitCode=None, durationMs=0, stdout=build_stream_evidence(""), stderr=build_stream_evidence(""))
        bundle["observations"] = {name: {"status": "not-applicable", "events": [], "limitations": []}
            for name in ("output", "filesystem", "processes", "network", "registry")}
        bundle["coverage"]["dimensions"] = {name: "not-applicable" for name in bundle["observations"]}
        bundle["collectorDiagnostics"] = [{"code": "BUILD_ONLY_EXECUTION_SKIPPED", "severity": "info", "dimension": None, "message": "mock build-only"}]
        if not self.omit_witness:
            bundle["collectorDiagnostics"].extend(finalize_powershell_validation(raw, expected)["validation_diagnostics"])
        role = kwargs["run_role"]
        (root / "evidence" / (role + "-response.body")).write_bytes(json.dumps(bundle).encode())
        (root / "evidence" / (role + "-response.json")).write_text(json.dumps(bundle), encoding="utf-8")
        return bundle


@pytest.mark.parametrize("omit_witness", [False, True])
def test_controller_independently_requires_parser_witness(tmp_path, omit_witness):
    client = _create_comparison_app(tmp_path, agent_client=ParserFixtureAgent(omit_witness=omit_witness))
    response = _submit(client, _parser_capsule(), sourceLang="powershell")
    assert response.status_code == 200
    job_id = response.json()["jobId"]
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["buildAssessment"] == ("inconclusive" if omit_witness else "passed")
    if omit_witness:
        assert report["jobStatus"] == "INFRA_ERROR"
    else:
        closure = client.get(f"/api/jobs/{job_id}/closure").json()
        assert closure["complete"], closure["issues"]
