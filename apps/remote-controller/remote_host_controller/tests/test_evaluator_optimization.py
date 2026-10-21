"""HTTP and staging regressions with existing fake VM/Agent only."""
import json
import io
import zipfile

import pytest

from remote_host_controller.app.services.agent_client import _agent_request_timeout_seconds
from remote_host_controller.tests.admission_helpers import admission_data
from remote_host_controller.tests.fake_agent_client import FakeAgentClient
from remote_host_controller.tests.test_admission_gate import _app, _post
from remote_host_controller.tests.test_comparison_jobs import _comparison_capsule_bytes, _create_comparison_app, _rewrite_comparison_capsule
from remote_host_controller.tests.test_source_preflight import _capsule, _submit


def test_admission_error_returns_validation_utc_and_field_diagnostic(tmp_path):
    capsule = _comparison_capsule_bytes()
    data = admission_data(capsule, case_id="case-001")
    row = json.loads(data["classification"])
    row["case"] = "wrong-case"
    data["classification"] = json.dumps(row)
    response = _post(_app(tmp_path), capsule, data)
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["serverTimeUtc"].endswith("+00:00")
    assert detail["details"] == [{"field": "caseId", "code": "identity-value-mismatch"}]
    assert list((tmp_path / "jobs").iterdir()) == []


def test_direction_alias_is_admitted_without_changing_frozen_manifest(tmp_path):
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), lambda value: value["source"].update(artifactLanguage="dotnet"))
    data = admission_data(capsule, case_id="case-001")
    row = json.loads(data["classification"])
    row["dir"] = "csharp-to-python"
    data["classification"] = json.dumps(row)
    client = _app(tmp_path)
    response = _post(client, capsule, data)
    assert response.status_code == 200
    job_id = response.json()["jobId"]
    frozen = client.get(f"/api/jobs/{job_id}/artifacts/comparison_manifest.json").json()
    assert frozen["source"]["artifactLanguage"] == "dotnet"


def test_explicit_phase_budgets_are_forwarded_and_closure_links_exact_version(tmp_path):
    def change(value):
        value["schemaVersion"] = "1.1"
        for role in ("source", "target"):
            value[role].update(buildTimeoutSeconds=120, runTimeoutSeconds=30)
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), change)
    agent = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=agent)
    result = _post(client, capsule, admission_data(capsule, case_id="case-001"))
    assert result.status_code == 200
    assert all(call["manifest"]["buildTimeoutSeconds"] == 120 for call in agent.run_calls)
    assert all(call["manifest"]["runTimeoutSeconds"] == 30 for call in agent.run_calls)
    assert client.get(f"/api/jobs/{result.json()['jobId']}/closure").json()["complete"]


def test_legacy_manifest_cannot_silently_ignore_new_timeout_fields(tmp_path):
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), lambda value: value["source"].update(buildTimeoutSeconds=120))
    client = _app(tmp_path)
    result = _post(client, capsule, admission_data(capsule, case_id="case-001"))
    assert result.status_code == 400
    assert "schemaVersion 1.1" in result.json()["detail"]
    assert list((tmp_path / "jobs").iterdir()) == []


@pytest.mark.parametrize("manifest,expected", [
    ({"buildCommand": ["mock"], "runCommand": ["mock"], "buildTimeoutSeconds": 120, "runTimeoutSeconds": 30}, 210),
    ({"buildCommand": ["mock"], "evaluationMode": "build-only", "buildTimeoutSeconds": 120}, 180),
    ({"runCommand": ["mock"], "runTimeoutSeconds": 30}, 90),
])
def test_transport_budget_covers_only_requested_phases_plus_grace(manifest, expected):
    assert _agent_request_timeout_seconds(configured_timeout=5, manifest=manifest, input_profile={"timeoutSeconds": 10}) == expected


def test_source_only_readiness_marks_nonapplicable_artifacts(tmp_path):
    client = _create_comparison_app(tmp_path)
    response = _submit(client, _capsule())
    job_id = response.json()["jobId"]
    readiness = client.get(f"/api/jobs/{job_id}/artifact-readiness")
    assert readiness.status_code == 200
    value = readiness.json()
    assert value["closureComplete"] and value["cleanupConfirmed"]
    by_name = {item["name"]: item for item in value["artifacts"]}
    assert by_name["source-evidence"]["status"] == "available"
    for name in ("target-evidence", "comparison", "functional-assessment"):
        assert by_name[name]["status"] == "not-applicable"


def test_readiness_during_cleaning_does_not_turn_early_evidence_into_closure(tmp_path):
    client = _create_comparison_app(tmp_path)
    job_id = _submit(client, _capsule()).json()["jobId"]
    job_dir = tmp_path / "jobs" / job_id
    state_path = job_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(status="RUNNING", jobPhase="CLEANING")
    state_path.write_text(json.dumps(state), encoding="utf-8")
    (job_dir / "evaluation_report.json").unlink()
    (job_dir / "closure.json").unlink()
    value = client.get(f"/api/jobs/{job_id}/artifact-readiness").json()
    by_name = {item["name"]: item for item in value["artifacts"]}
    assert by_name["source-evidence"]["status"] == "available"
    assert by_name["report"]["status"] == "pending"
    assert by_name["closure"]["status"] == "pending"
    assert value["cleanupConfirmed"] is value["closureComplete"] is None


def test_corrupt_artifact_is_invalid_and_unknown_job_is_404(tmp_path):
    client = _create_comparison_app(tmp_path)
    job_id = _submit(client, _capsule()).json()["jobId"]
    (tmp_path / "jobs" / job_id / "closure.json").write_text("{bad", encoding="utf-8")
    value = client.get(f"/api/jobs/{job_id}/artifact-readiness").json()
    assert next(item for item in value["artifacts"] if item["name"] == "closure")["status"] == "invalid"
    assert value["cleanupConfirmed"] is None
    assert client.get("/api/jobs/unknown/artifact-readiness").status_code == 404


@pytest.mark.parametrize("mode", ["build-only", "build-and-run"])
def test_source_preflight_11_forwards_budget_and_closes(mode, tmp_path):
    original = _capsule(mode)
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(rewritten, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "source_preflight_manifest.json":
                value = json.loads(content)
                value["schemaVersion"] = "1.1"
                value["source"]["buildTimeoutSeconds"] = 120
                if mode == "build-and-run":
                    value["source"]["runTimeoutSeconds"] = 30
                content = json.dumps(value).encode("utf-8")
            target.writestr(item, content)
    agent = FakeAgentClient()
    if mode == "build-only":
        from remote_host_controller.tests.fake_agent_client import _make_default_run_response
        result = _make_default_run_response("source")
        result["execution"].update(status="unavailable", exitCode=None, stdout="", durationMs=0)
        result["observations"] = {name: {"status": "not-applicable", "events": [], "limitations": []}
            for name in ("output", "filesystem", "processes", "network", "registry")}
        result["collectorDiagnostics"] = [{"code": "BUILD_ONLY_EXECUTION_SKIPPED", "severity": "info", "dimension": None, "message": "mock only"}]
        agent = FakeAgentClient(source_response=result)
    client = _create_comparison_app(tmp_path, agent_client=agent)
    response = _submit(client, rewritten.getvalue())
    assert response.status_code == 200
    job_id = response.json()["jobId"]
    assert client.get(f"/api/jobs/{job_id}/closure").json()["complete"]
    assert agent.run_calls[0]["manifest"]["buildTimeoutSeconds"] == 120


def test_unsupported_agent_phase_protocol_is_not_dispatched(tmp_path):
    def change(value):
        value["schemaVersion"] = "1.1"
        value["source"]["buildTimeoutSeconds"] = 120
    capsule = _rewrite_comparison_capsule(_comparison_capsule_bytes(), change)
    agent = FakeAgentClient()
    agent.capabilities["supportedAgentRunRequestVersions"] = ["1.0", "1.1", "1.2"]
    client = _create_comparison_app(tmp_path, agent_client=agent)
    response = _post(client, capsule, admission_data(capsule, case_id="case-001"))
    assert response.status_code == 200
    assert response.json()["jobStatus"] == "INFRA_ERROR"
    assert agent.run_calls == []


@pytest.mark.parametrize("field", ["classification", "batchAuthorization"])
@pytest.mark.parametrize("value", ["[]", "null", '"text"'])
def test_non_object_admission_json_is_rejected_before_dispatch(tmp_path, field, value):
    capsule = _comparison_capsule_bytes()
    data = admission_data(capsule, case_id="case-001")
    data[field] = value
    response = _post(_app(tmp_path), capsule, data)
    assert response.status_code == 400
    assert list((tmp_path / "jobs").iterdir()) == []
