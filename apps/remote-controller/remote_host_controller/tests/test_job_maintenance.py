"""Recovery fault injection with mock VM/Agent only; no sample execution."""
import json
import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from remote_host_controller.app.models.lifecycle import EnvironmentOutcome
from remote_host_controller.app.services.job_closure import finish_job
from remote_host_controller.app.services.job_maintenance import JobMaintenance
from remote_host_controller.tests.test_comparison_jobs import _create_comparison_app
from remote_host_controller.tests.test_source_preflight import _capsule, _submit


TOKEN = "test-maintenance-token-only-0000000000000000"
AUTH = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("CODECONVERT_MAINTENANCE_TOKEN", TOKEN)
    client = _create_comparison_app(tmp_path)
    job_id = _submit(client, _capsule(), submissionId="original-attempt").json()["jobId"]
    service = client.app.state.job_service
    root = tmp_path / "jobs" / job_id
    # Reproduce the incident after the real mocked execution + cleanup sequence.
    (root / "metadata.json").write_bytes(b'{"broken":')
    assert not finish_job(root, service.get_state(job_id))
    return client, service, root


def plan(client, root):
    response = client.get(f"/api/maintenance/jobs/{root.name}", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


def recover(client, root, action="release-cleaned", **changes):
    body = {"action": action, "reviewToken": plan(client, root)["reviewToken"],
            "operator": "test-admin", "reason": "reviewed mock incident"}
    body.update(changes)
    return client.post(f"/api/maintenance/jobs/{root.name}/recover", json=body, headers=AUTH)


def originals(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
            and "maintenance" not in p.relative_to(root).parts and p.name != "maintenance-release.json"}


def test_release_preserves_evidence_failure_dedup_and_restart(blocked):
    client, service, root = blocked
    before = originals(root)
    assert plan(client, root)["releaseEligible"]
    result = recover(client, root)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "SUCCEEDED"
    assert originals(root) == before
    status = client.get(f"/api/jobs/{root.name}").json()
    assert status["schedulingReleased"] and status["closureBlocked"]
    assert status["jobStatus"] == "INFRA_ERROR"
    assert not client.get(f"/api/jobs/{root.name}/closure").json()["complete"]
    replay = _submit(client, (root / "input.zip").read_bytes(), submissionId="original-attempt")
    assert replay.json() == {"jobId": root.name, "jobStatus": "INFRA_ERROR"}
    from remote_host_controller.app.services.job_service import JobService
    service = JobService(service.jobs_dir, runner_profiles=service.runner_profiles,
                         dual_run_orchestrator=service.dual_run_orchestrator)
    client.app.state.job_service = service  # recreate all process-local service state
    service.reconcile_interrupted_jobs()
    assert originals(root) == before
    assert not service._has_active_job()
    assert recover(client, root).json()["operationId"] == result.json()["operationId"]
    assert _submit(client, _capsule(), submissionId="new-attempt").status_code == 200


@pytest.mark.parametrize("auth", [None, "Bearer wrong", TOKEN])
def test_recovery_requires_separate_admin_credential(blocked, auth):
    client, service, root = blocked
    before = originals(root)
    headers = {} if auth is None else {"Authorization": auth}
    for path in ("/api/maintenance/blockers", f"/api/maintenance/jobs/{root.name}"):
        assert client.get(path, headers=headers).status_code == 403
    assert client.post(f"/api/maintenance/jobs/{root.name}/recover", json={}, headers=headers).status_code == 403
    assert service._has_active_job() and originals(root) == before


def test_disabled_without_configured_token(blocked, monkeypatch):
    client, _, root = blocked
    monkeypatch.delenv("CODECONVERT_MAINTENANCE_TOKEN")
    assert client.get(f"/api/maintenance/jobs/{root.name}", headers=AUTH).status_code == 503


@pytest.mark.parametrize("name", ["state.json", "request.json", "closure.json", "lifecycle.jsonl",
                                  "evidence/source-call.json"])
def test_stale_review_rejected_and_post_release_tampering_reblocks(blocked, name):
    client, service, root = blocked
    stale = plan(client, root)["reviewToken"]
    path = root / name
    path.write_bytes(path.read_bytes() + b"\n")
    assert recover(client, root, reviewToken=stale).status_code == 409
    assert recover(client, root).json()["status"] == "SUCCEEDED"
    path.write_bytes(path.read_bytes() + b"\n")
    assert service._has_active_job()


@pytest.mark.parametrize("live", ["job", "runner", "maintenance"])
def test_live_operations_cannot_be_overridden(blocked, live):
    client, service, root = blocked
    if live == "job":
        service._live_jobs.add(root.name)
    elif live == "runner":
        service._runner_recoveries.add("mock-runner")
    else:
        service.maintenance.pending = "existing-operation"
    assert not plan(client, root)["releaseEligible"]
    assert recover(client, root).status_code == 409
    assert service._has_active_job()


class Restore:
    def __init__(self, failed=False):
        self.calls = []
        self.failed = failed

    def prepare(self, profile):
        self.calls.append(profile.id)
        return EnvironmentOutcome(status="FAILED" if self.failed else "PASSED", attempts=1,
            contaminated=self.failed, runner_state_after="QUARANTINED" if self.failed else "READY")


@pytest.mark.parametrize("damage", ["cleanup", "state-unreadable", "state-missing", "closure-missing"])
def test_unknown_cleanup_requires_actual_restore_and_preserves_originals(blocked, damage):
    client, service, root = blocked
    if damage == "cleanup":
        state = service.get_state(root.name)
        state["cleanup_unknown"] = True
        service._save_state(root, state)
    elif damage == "state-unreadable":
        (root / "state.json").write_bytes(b"{")
    else:
        (root / ("state.json" if damage == "state-missing" else "closure.json")).unlink()
    before = originals(root)
    restore = Restore()
    service.vm_lifecycle = restore
    assert not plan(client, root)["releaseEligible"]
    assert recover(client, root).status_code == 409
    result = recover(client, root, "restore-and-release")
    assert result.json()["status"] == "SUCCEEDED", result.text
    assert restore.calls == [p.id for p in sorted(service.runner_profiles, key=lambda p: p.id)]
    assert originals(root) == before
    assert not service._has_active_job()
    replay = _submit(client, (root / "input.zip").read_bytes(), submissionId="original-attempt")
    assert replay.json()["jobId"] == root.name


def test_failed_restore_remains_blocked_and_can_retry(blocked):
    client, service, root = blocked
    before = originals(root)
    service.vm_lifecycle = Restore(failed=True)
    assert recover(client, root, "restore-and-release").json()["status"] == "FAILED"
    assert service._has_active_job()
    assert not (root / "maintenance-release.json").exists()
    service.vm_lifecycle = Restore()
    assert recover(client, root, "restore-and-release").json()["status"] == "SUCCEEDED"
    assert [r["status"] for r in plan(client, root)["operations"]].count("FAILED") == 1
    assert originals(root) == before


def test_unknown_or_changed_vm_scope_never_guessed(blocked):
    client, service, root = blocked
    service.vm_lifecycle = Restore()
    request = json.loads((root / "request.json").read_bytes())
    request["recoveryScope"][0]["snapshot"] = "different-snapshot"
    (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
    assert not plan(client, root)["recoveryEligible"]
    assert recover(client, root, "restore-and-release").status_code == 409
    assert not service.vm_lifecycle.calls


def test_legacy_assignment_scope_and_unknown_history(blocked):
    client, service, root = blocked
    service.vm_lifecycle = Restore()
    request = json.loads((root / "request.json").read_bytes())
    del request["recoveryScope"]
    (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
    assert plan(client, root)["recoveryEligible"]
    (root / "state.json").write_bytes(b"{")
    assert not plan(client, root)["recoveryEligible"]
    assert recover(client, root, "restore-and-release").status_code == 409


@pytest.mark.parametrize("field,value", [
    ("snapshot", "different-unreviewed-snapshot"),
    ("vmx_path", Path("different-unreviewed-vm.vmx")),
    ("agent_url", "http://different-unreviewed-agent.invalid:9000"),
])
def test_legacy_review_binds_current_vm_configuration(blocked, field, value):
    client, service, root = blocked
    request = json.loads((root / "request.json").read_bytes())
    del request["recoveryScope"]
    (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
    service.vm_lifecycle = Restore()
    reviewed = plan(client, root)
    runner_id = reviewed["recoveryScope"][0]["runnerId"]
    service.runner_profiles = [replace(profile, **{field: value}) if profile.id == runner_id else profile
                               for profile in service.runner_profiles]
    current = plan(client, root)
    assert current["evidenceFingerprint"] == reviewed["evidenceFingerprint"]
    assert current["reviewToken"] != reviewed["reviewToken"]
    assert recover(client, root, "restore-and-release", reviewToken=reviewed["reviewToken"]).status_code == 409
    assert not service.vm_lifecycle.calls
    # A fresh review of the explicitly displayed legacy configuration may proceed.
    result = recover(client, root, "restore-and-release").json()
    assert result["status"] == "SUCCEEDED"
    assert result["recoveryScope"] == current["recoveryScope"]


def test_queued_recovery_rechecks_scope_before_any_vm_action(blocked):
    client, service, root = blocked
    request = json.loads((root / "request.json").read_bytes())
    del request["recoveryScope"]
    (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
    service.vm_lifecycle = Restore()
    class Queued:
        def submit(self, function, *args):
            self.function, self.args = function, args
    queued = Queued()
    client.app.state.maintenance_executor = queued
    assert recover(client, root, "restore-and-release").status_code == 202
    service.runner_profiles = [replace(profile, snapshot="changed-after-acceptance")
                               for profile in service.runner_profiles]
    queued.function(*queued.args)
    assert not service.vm_lifecycle.calls
    assert plan(client, root)["operations"][-1]["status"] == "FAILED"
    assert service._has_active_job()


def test_completed_release_binds_recorded_scope_not_future_configuration(blocked):
    client, service, root = blocked
    result = recover(client, root).json()
    assert result["status"] == "SUCCEEDED"
    service.runner_profiles = [replace(profile, snapshot="future-configuration")
                               for profile in service.runner_profiles]
    assert service.maintenance.release_record(root)["operationId"] == result["operationId"]
    assert not service._has_active_job()


def test_legacy_successful_receipt_is_revalidated_without_rewriting(blocked):
    client, service, root = blocked
    result = recover(client, root).json()
    path = root / "maintenance" / (result["operationId"] + ".json")
    record = json.loads(path.read_bytes())
    record["reviewToken"] = record.pop("evidenceFingerprint")
    del record["reviewContextVersion"], record["recoveryScopeIssue"]
    path.write_text(json.dumps(record), encoding="utf-8")
    marker = root / "maintenance-release.json"
    marker.write_text(json.dumps({"operationId": record["operationId"],
        "operationHash": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()}), encoding="utf-8")
    before = path.read_bytes(), marker.read_bytes()
    assert service.maintenance.release_record(root) == record
    assert not service._has_active_job()
    assert (path.read_bytes(), marker.read_bytes()) == before


def test_scope_change_during_restore_prevents_following_vm_actions_and_release(blocked):
    client, service, root = blocked
    class ChangingRestore(Restore):
        def prepare(self, profile):
            outcome = super().prepare(profile)
            service.runner_profiles = [replace(value, snapshot="changed-during-restore")
                                       for value in service.runner_profiles]
            return outcome
    service.vm_lifecycle = ChangingRestore()
    operation = recover(client, root, "restore-and-release").json()
    assert operation["status"] == "FAILED"
    assert len(service.vm_lifecycle.calls) == 1
    assert service._has_active_job() and not (root / "maintenance-release.json").exists()


@pytest.mark.parametrize("damage", ["marker", "receipt"])
def test_invalid_release_receipt_fails_closed(blocked, damage):
    client, service, root = blocked
    result = recover(client, root).json()
    path = root / ("maintenance-release.json" if damage == "marker" else f"maintenance/{result['operationId']}.json")
    path.write_bytes(b"{}")
    assert service._has_active_job()


def test_receipt_write_failure_does_not_release(blocked, monkeypatch):
    client, service, root = blocked
    from remote_host_controller.app.services import job_maintenance
    original = job_maintenance.atomic_write_text
    def disk_failure(path, content):
        if path.name == "maintenance-release.json":
            raise OSError("injected disk error")
        original(path, content)
    monkeypatch.setattr(job_maintenance, "atomic_write_text", disk_failure)
    result = recover(client, root)
    assert result.json()["status"] == "FAILED"
    assert service._has_active_job() and service.maintenance.pending is None


def test_pending_operation_survives_restart_without_false_release(blocked):
    client, service, root = blocked
    class Queued:
        def submit(self, function, *args):
            self.function, self.args = function, args
    queued = Queued()
    client.app.state.maintenance_executor = queued
    result = recover(client, root)
    assert result.status_code == 202
    assert _submit(client, _capsule()).status_code == 409
    service.maintenance = JobMaintenance(service)
    client.app.state.maintenance_executor = None
    assert service._has_active_job()
    assert recover(client, root).json()["status"] == "SUCCEEDED"


def test_busy_response_identifies_retained_blocker(blocked):
    client, _, root = blocked
    response = _submit(client, _capsule())
    assert response.status_code == 409
    assert response.json()["detail"]["blockingJobs"] == [{"jobId": root.name, "reason": "closure-blocked"}]


@pytest.mark.parametrize("failed", [False, True])
def test_restore_uses_vm_lifecycle_and_requires_real_revert_outcome(blocked, failed):
    from remote_host_controller.tests.fakes import FakeVmProvider, FakeAgentHealthClient
    from remote_host_controller.app.services.runner_registry import RunnerRegistry
    from remote_host_controller.app.services.vm_lifecycle import VmLifecycleCoordinator
    from remote_host_controller.app.models.lifecycle import RunnerLifecycleState
    client, service, root = blocked
    # Legacy scope limits this source-only job to the recorded Windows VM.
    request = json.loads((root / "request.json").read_bytes())
    del request["recoveryScope"]
    (root / "request.json").write_text(json.dumps(request), encoding="utf-8")
    provider = FakeVmProvider(fail_operation="revert" if failed else None, failure_count=1)
    registry = RunnerRegistry(service.runner_profiles)
    for profile in service.runner_profiles:
        registry.set_state(profile.id, RunnerLifecycleState.QUARANTINED, contaminated=True)
    service.runner_registry = registry
    service.vm_lifecycle = VmLifecycleCoordinator(provider=provider, agent_client=FakeAgentHealthClient(),
        registry=registry, cleanup_attempts=1, cleanup_retry_seconds=0, agent_ready_seconds=0,
        agent_poll_seconds=0)
    client.app.state.vm_lifecycle = service.vm_lifecycle
    client.app.state.runner_registry = registry
    class UnexpectedExecutor:
        def submit(self, *args):
            pytest.fail("runner recovery must not run concurrently")
    client.app.state.background_executor = UnexpectedExecutor()
    # The dedicated maintenance guard must block both submissions and the
    # existing runner-recover API while the VM provider is being called.
    original_stop = provider.stop
    def stop(profile):
        assert service.maintenance.pending
        assert _submit(client, _capsule()).status_code == 409
        assert client.post("/api/runners/linux-vm-agent-x64/recover").status_code == 409
        original_stop(profile)
    provider.stop = stop
    result = recover(client, root, "restore-and-release").json()
    assert result["status"] == ("FAILED" if failed else "SUCCEEDED"), result
    assert provider.operations == (["validate", "stop", "revert"] if failed else
                                    ["validate", "stop", "revert", "start"])
    assert service._has_active_job() is failed


@pytest.mark.parametrize("damage", ["missing", "unreadable", "missing-identity"])
def test_lost_acceptance_identity_requires_operator_repair_not_release(blocked, damage):
    client, service, root = blocked
    service.vm_lifecycle = Restore()
    path = root / "request.json"
    if damage == "missing":
        path.unlink()
    elif damage == "unreadable":
        path.write_bytes(b"{")
    else:
        value = json.loads(path.read_bytes())
        del value["submissionIdentity"]
        path.write_text(json.dumps(value), encoding="utf-8")
    review = plan(client, root)
    assert not review["acceptanceReadable"]
    assert not review["releaseEligible"] and not review["recoveryEligible"]
    assert recover(client, root).status_code == 409
    assert recover(client, root, "restore-and-release").status_code == 409
    assert service._has_active_job() and not service.vm_lifecycle.calls
