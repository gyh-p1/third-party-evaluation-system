"""Source-only and closure regressions using mock evidence, not live samples."""
import io
import json
import zipfile

import pytest

from remote_host_controller.tests.admission_helpers import admission_data
from remote_host_controller.tests.fake_agent_client import FakeAgentClient, _make_default_run_response
from remote_host_controller.tests.test_comparison_jobs import _create_comparison_app


def _capsule(mode="build-and-run", *, unexpected_target=False, functional_profile=None):
    manifest = {
        "schemaVersion": "1.0", "kind": "codeconvert-source-preflight-manifest", "caseId": "source-case",
        "conversionDirection": "cpp-to-python", "evaluationMode": mode, "inputProfileRef": "input_profile.json",
        "source": {"os": "windows", "arch": "x64", "artifactLanguage": "cpp", "buildCommand": ["mock-compile"]},
    }
    if mode == "build-and-run":
        manifest["source"]["runCommand"] = ["mock-program"]
    profile = {"schemaVersion": "1.0", "kind": "codeconvert-input-profile", "profileId": "source-case",
        "argv": [], "stdin": None, "environment": {}, "workingDirectory": "workspace", "timeoutSeconds": 20,
        "fixtures": [], "observationPolicy": {"dimensions": [] if mode == "build-only" else ["output"]},
        "comparisonPolicy": {}}
    if functional_profile is not None:
        profile.update(schemaVersion="1.1", functionalProfile=functional_profile)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("source_preflight_manifest.json", json.dumps(manifest))
        archive.writestr("input_profile.json", json.dumps(profile))
        archive.writestr("metadata.json", "{}")
        archive.writestr("source/main.cpp", "/* mock source identity, never compiled */")
        if unexpected_target:
            archive.writestr("target/fake.py", "# forbidden role")
    return buffer.getvalue()


def _submit(client, capsule, **fields):
    return client.post("/api/source-preflights", data={"caseId": "source-case", "sourceOs": "windows",
        "sourceLang": "cpp", **admission_data(capsule), **fields},
        files={"file": ("source.zip", capsule, "application/zip")})


@pytest.mark.parametrize("mode", ["build-only", "build-and-run"])
def test_source_only_returns_source_evidence_without_target_or_comparison(tmp_path, mode):
    response = _make_default_run_response("source")
    if mode == "build-only":
        response["execution"].update(status="unavailable", exitCode=None, stdout="", durationMs=0)
        response["observations"] = {name: {"status": "not-applicable", "events": [], "limitations": []}
            for name in ("output", "filesystem", "processes", "registry", "network")}
        response["collectorDiagnostics"] = [{"code": "BUILD_ONLY_EXECUTION_SKIPPED", "severity": "info",
            "dimension": None, "message": "mock execution skipped"}]
    agent = FakeAgentClient(source_response=response)
    client = _create_comparison_app(tmp_path, agent_client=agent)
    result = _submit(client, _capsule(mode))
    assert result.status_code == 200
    job_id = result.json()["jobId"]
    assert result.json()["jobStatus"] == "COMPLETED"
    assert [call["run_role"] for call in agent.run_calls] == ["source"]
    report = client.get(f"/api/jobs/{job_id}/report").json()
    assert report["kind"] == "codeconvert-source-preflight-report"
    assert report["buildAssessment"] == "passed"
    assert report["baselineAssessment"]["status"] == ("NOT_APPLICABLE" if mode == "build-only" else "UNVERIFIED")
    assert client.get(f"/api/jobs/{job_id}/evidence/target").status_code == 404
    assert client.get(f"/api/jobs/{job_id}/comparison").status_code == 404
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert closure["complete"] and closure["cleanupConfirmed"]
    assert set(closure["roles"]) == {"source"}
    oracle_status = "NOT_APPLICABLE" if mode == "build-only" else "UNVERIFIED"
    assert closure["oracleStatus"] == oracle_status
    assert f"- Frozen oracle assertions: {oracle_status}." in client.get(f"/api/jobs/{job_id}/report.md").text


@pytest.mark.parametrize("expected_exit, oracle_status", [(0, "PASS"), (1, "UNVERIFIED")])
def test_source_oracle_status_agrees_in_report_closure_and_markdown(tmp_path, expected_exit, oracle_status):
    profile = {
        "schemaVersion": "1.0", "kind": "codeconvert-functional-profile", "profileId": "source-oracle",
        "caseId": "source-case", "obligations": [{"obligationId": "exit", "critical": True,
            "requiredDimensions": ["output"],
            "assertions": [{"channel": "exitCode", "pointer": "", "expected": expected_exit}]}],
    }
    client = _create_comparison_app(tmp_path)
    result = _submit(client, _capsule(functional_profile=profile))
    assert result.status_code == 200
    job_id = result.json()["jobId"]
    report = client.get(f"/api/jobs/{job_id}/report").json()
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert report["baselineAssessment"]["status"] == oracle_status
    assert closure["complete"] and closure["cleanupConfirmed"]
    assert closure["oracleStatus"] == oracle_status
    assert f"- Frozen oracle assertions: {oracle_status}." in client.get(f"/api/jobs/{job_id}/report.md").text


def test_source_only_rejects_target_tree_and_blocked_classification_without_dispatch(tmp_path):
    agent = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=agent)
    assert _submit(client, _capsule(unexpected_target=True)).status_code == 400
    capsule = _capsule()
    blocked = admission_data(capsule, admission_status="BLOCKED", blocking_reason="input_error")
    assert _submit(client, capsule, **blocked).status_code == 403
    assert agent.run_calls == []


@pytest.mark.parametrize("classifier_sha", [
    "009a6f31177b08334663340321494ace1e430de13f8a5687e6843ab26839f3a4",
    "e81ceab16f237ffe5316e7fe0d5b6f3856ca53339ab35e46873d5f47522a6313",
])
def test_source_only_rejects_retired_or_unaccepted_classifier_without_dispatch(tmp_path, classifier_sha):
    agent = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=agent)
    capsule = _capsule("build-only")
    result = _submit(client, capsule, **admission_data(capsule, classifier_sha=classifier_sha))
    assert result.status_code == 403
    assert result.json()["detail"]["blockingReason"] == "untrusted_classifier"
    assert agent.run_calls == []


def test_idempotent_recovery_returns_original_job_and_changed_inputs_do_not_replay(tmp_path):
    agent = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=agent)
    capsule = _capsule()
    first = _submit(client, capsule, submissionId="source-attempt-1")
    second = _submit(client, capsule, submissionId="source-attempt-1")
    assert second.json() == first.json()
    assert len(agent.run_calls) == 1
    # Changing only the mode is a new frozen request, not an idempotent retry.
    assert _submit(client, _capsule("build-only"), submissionId="source-attempt-1").status_code == 400
    assert len(agent.run_calls) == 1


def test_unconfirmed_cleanup_blocks_closure_and_new_work(tmp_path):
    client = _create_comparison_app(tmp_path)
    client.app.state.job_service.dual_run_orchestrator._vm_lifecycle.fail_cleanup.add("source")
    result = _submit(client, _capsule())
    job_id = result.json()["jobId"]
    state = client.get(f"/api/jobs/{job_id}").json()
    assert state["closureBlocked"] and state["jobPhase"] == "CLEANING"
    assert state["jobStatus"] == "INFRA_ERROR"
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert not closure["complete"] and not closure["cleanupConfirmed"]
    assert _submit(client, _capsule()).json()["detail"]["jobCreated"] is False


def test_annotation_is_append_only_and_leaves_original_report_bytes_unchanged(tmp_path):
    client = _create_comparison_app(tmp_path)
    result = _submit(client, _capsule())
    job_id = result.json()["jobId"]
    path = tmp_path / "jobs" / job_id / "evaluation_report.json"
    original = path.read_bytes()
    first = client.post(f"/api/jobs/{job_id}/annotations", json={"author": "reviewer", "reason": "note error", "note": "corrected scope"}).json()
    client.post(f"/api/jobs/{job_id}/annotations", json={"author": "reviewer", "reason": "clarification", "note": "additional scope", "supersedes": first["annotationId"]})
    assert len(client.get(f"/api/jobs/{job_id}/annotations").json()) == 2
    assert path.read_bytes() == original


def test_missing_required_evidence_blocks_reclosing_and_new_jobs(tmp_path):
    from remote_host_controller.app.services.job_closure import finish_job
    client = _create_comparison_app(tmp_path)
    result = _submit(client, _capsule())
    job_id = result.json()["jobId"]
    job_dir = tmp_path / "jobs" / job_id
    (job_dir / "evidence/source-request.json").unlink()
    state = client.app.state.job_service.get_state(job_id)
    assert not finish_job(job_dir, state)
    assert state["closure_blocked"]
    assert state["jobPhase"] == "CLEANING"
    assert _submit(client, _capsule()).status_code == 409


def test_original_artifact_export_preserves_bytes_and_restricts_paths(tmp_path):
    client = _create_comparison_app(tmp_path)
    result = _submit(client, _capsule())
    job_id = result.json()["jobId"]
    root = tmp_path / "jobs" / job_id
    response = client.get(f"/api/jobs/{job_id}/artifacts/evidence/source-response.body")
    assert response.status_code == 200
    assert response.content == (root / "evidence/source-response.body").read_bytes()
    assert client.get(f"/api/jobs/{job_id}/artifacts/state.json").status_code == 400
    assert client.get(f"/api/jobs/{job_id}/artifacts/evidence/target-response.body").status_code == 404


@pytest.mark.parametrize("stage", ["PREPARING", "SENDING", "RESPONSE_RECEIVED", "TRANSPORT_ERROR"])
def test_failed_agent_call_requires_only_stage_applicable_originals(tmp_path, stage):
    class FailedAgent(FakeAgentClient):
        def run(self, *, job_id, job_dir, run_role, case_id, **kwargs):
            from pathlib import Path
            from evaluation_core.evaluation_contracts import CONTRACTS_DIR
            root = Path(job_dir) / "evidence"
            record = json.loads((CONTRACTS_DIR / "fixtures/agent-call-record.json").read_text(encoding="utf-8"))
            record.update(jobId=job_id, caseId=case_id, runRole=run_role, status=stage)
            if stage != "PREPARING":
                # The real client prepares a request before HTTP; reuse the
                # harmless mock producer solely to obtain that request fixture.
                super().run(job_id=job_id, job_dir=job_dir, run_role=run_role, case_id=case_id, **kwargs)
                (root / (run_role + "-response.body")).unlink()
            if stage == "RESPONSE_RECEIVED":
                record.update(httpStatus=400, responseBodyRef="evidence/" + run_role + "-response.body")
                (root / (run_role + "-response.body")).write_bytes(b'{"detail":"fixture refusal"}')
            (root / (run_role + "-call.json")).write_text(json.dumps(record), encoding="utf-8")
            raise RuntimeError("fixture call failure")

    client = _create_comparison_app(tmp_path, agent_client=FailedAgent())
    result = _submit(client, _capsule())
    job_id = result.json()["jobId"]
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert closure["cleanupConfirmed"]
    assert closure["complete"] is (stage != "SENDING")
    assert client.get(f"/api/jobs/{job_id}/evidence/source").status_code == 404
    assert client.get(f"/api/jobs/{job_id}/report.md").status_code == 200
    if stage == "SENDING":
        assert client.get(f"/api/jobs/{job_id}").json()["jobPhase"] == "CLEANING"


def test_raw_response_body_mismatch_cannot_close_from_parsed_bundle(tmp_path):
    from remote_host_controller.app.services.job_closure import finish_job
    client = _create_comparison_app(tmp_path)
    result = _submit(client, _capsule())
    job_id = result.json()["jobId"]
    root = tmp_path / "jobs" / job_id
    (root / "evidence/source-response.body").write_bytes(b"{}")
    state = client.app.state.job_service.get_state(job_id)
    assert not finish_job(root, state)
    assert state["closure_blocked"] and state["jobPhase"] == "CLEANING"
