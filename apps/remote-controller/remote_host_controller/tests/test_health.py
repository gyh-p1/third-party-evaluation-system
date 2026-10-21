from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from evaluation_core.contract_manifest import compute_contract_set_hash
from evaluation_core.submission_admission import SANCTIONED_CLASSIFIER_SHA256
from remote_host_controller.app.main import create_app
from remote_host_controller.app.services.job_service import ControllerNotReadyError


def test_health_reports_controller_identity():
    client = TestClient(create_app())

    response = client.get("/api/health")

    assert response.status_code == 200
    payload = response.json()
    # `checkedAt` is a per-request timestamp, so compare everything else exactly
    # and then validate the volatile field separately.
    readiness = payload.pop("runnerReadiness")
    admission = payload.pop("submissionReadiness")
    assert set(admission) == {"busy", "blockingJobs", "liveExecution", "maintenanceOperationId"}
    assert payload.pop("supportedMaintenanceActions") == ["release-cleaned", "restore-and-release"]
    identity = payload.pop("implementationIdentity")
    assert identity["available"] is True
    assert set(identity["components"]) == {"controller", "evaluationCore"}
    assert payload == {
        "status": "ok",
        "service": "remote-host-controller",
        "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "supportedEvaluationModes": ["build-and-run", "build-only"],
        "supportedJobKinds": ["comparison", "source-preflight"],
        "supportedComparisonManifestVersions": ["1.0", "1.1"],
        "supportedSourcePreflightManifestVersions": ["1.0", "1.1"],
        "supportedArtifactReadinessVersions": ["1.0"],
        "supportedRawStreamCaptureVersions": ["1.0"],
        "supportedBuildValidations": ["powershell-parser:1.0"],
        "supportedOracleConsumptionVersions": ["1.0"],
        "acceptedClassifierSha256": sorted(SANCTIONED_CLASSIFIER_SHA256),
        "runnerMode": "mock",
        "ready": True,
        "comparison": {
            "preset": "strict",
            "text_tokens": [],
            "system_noise_patterns": [],
            "tolerate_minor": True,
            "workspace_path_pairs": [],
        },
    }
    assert set(readiness) == {
        "executionReady",
        "readyRunnerCount",
        "blockedRunnerCount",
        "runnerCount",
        "checkedAt",
        "blockingReasons",
    }
    assert isinstance(readiness["executionReady"], bool)
    datetime.fromisoformat(readiness["checkedAt"])


def test_health_ready_stays_true_while_no_runner_is_dispatchable():
    """`ready` means "service + contract manifest are up", not "can dispatch".

    Adding `runnerReadiness` must not change that historical meaning, otherwise
    existing clients that only read `ready` would silently change behaviour.
    """
    app = create_app()
    client = TestClient(app)

    # A freshly created registry has every runner in PREPARING: nothing is
    # dispatchable, yet the historical `ready` flag is still true.
    payload = client.get("/api/health").json()

    assert payload["ready"] is True
    assert payload["runnerReadiness"]["executionReady"] is False
    assert payload["runnerReadiness"]["readyRunnerCount"] == 0
    assert payload["runnerReadiness"]["blockedRunnerCount"] >= 1
    assert any(
        reason.startswith("not_ready:")
        for reason in payload["runnerReadiness"]["blockingReasons"]
    )


def test_health_runner_readiness_tracks_ready_and_busy_states():
    from remote_host_controller.app.models.lifecycle import RunnerLifecycleState

    app = create_app()
    client = TestClient(app)
    registry = app.state.runner_registry
    runner_id = app.state.runner_profiles[0].id

    registry.set_state(
        runner_id, RunnerLifecycleState.READY, contaminated=False
    )
    payload = client.get("/api/health").json()["runnerReadiness"]

    assert payload["executionReady"] is True
    assert payload["readyRunnerCount"] == 1

    # BUSY is a normal transient state: it must not be reported as blocked.
    registry.acquire_ready(runner_id, "job-1", "source")
    payload = client.get("/api/health").json()["runnerReadiness"]

    assert payload["executionReady"] is False
    assert payload["readyRunnerCount"] == 0
    assert payload["blockedRunnerCount"] == 0
    assert payload["blockingReasons"] == ["busy:BUSY"]


def test_health_runner_readiness_reports_quarantine_reason():
    from remote_host_controller.app.models.lifecycle import RunnerLifecycleState

    app = create_app()
    client = TestClient(app)
    registry = app.state.runner_registry
    runner_id = app.state.runner_profiles[0].id

    registry.set_state(
        runner_id,
        RunnerLifecycleState.QUARANTINED,
        contaminated=True,
        failure_type="CONTRACT_MISMATCH",
        failure_reason="Agent contract set does not match Controller contract set",
    )
    payload = client.get("/api/health").json()["runnerReadiness"]

    assert payload["executionReady"] is False
    assert payload["blockedRunnerCount"] == 1
    assert (
        "quarantined:CONTRACT_MISMATCH:"
        "Agent contract set does not match Controller contract set"
        in payload["blockingReasons"]
    )


def test_invalid_contract_manifest_keeps_controller_not_ready():
    app = create_app(contract_manifest={})
    client = TestClient(app)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["ready"] is False
    assert response.json()["contractSetHash"] is None
    with pytest.raises(ControllerNotReadyError):
        app.state.job_service.submit_comparison_capsule(
            capsule_bytes=b"not-a-capsule",
            case_id="safe-contract-gate",
            target_os="linux",
            target_lang="python",
            classification={},
            batch_auth={},
        )


def test_app_can_load_jobs_dir_from_controller_config(tmp_path):
    jobs_dir = tmp_path / "configured-jobs"
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        f"""
storage:
  jobs_dir: "{jobs_dir.as_posix()}"
runner:
  mode: "mock"
""".strip(),
        encoding="utf-8",
    )

    client = TestClient(create_app(config_path=config_path))

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["runnerMode"] == "mock"
    assert jobs_dir.exists()


def test_app_can_load_vm_profiles_path_from_controller_config(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    profiles_path.write_text(
        """
linux:
  target_os: "linux"
  target_arch: "x64"
  supported_languages: ["python"]
""".strip(),
        encoding="utf-8",
    )
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        f"""
storage:
  jobs_dir: "{(tmp_path / "jobs").as_posix()}"
runner:
  mode: "mock"
vm:
  profiles_path: "{profiles_path.as_posix()}"
""".strip(),
        encoding="utf-8",
    )
    client = TestClient(create_app(config_path=config_path))

    response = client.get("/api/runners")

    assert response.status_code == 200
    assert response.json()["runners"][0]["id"] == "linux-vm-agent-x64"
