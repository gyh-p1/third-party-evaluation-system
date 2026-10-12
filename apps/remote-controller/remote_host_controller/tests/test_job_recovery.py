import json

import pytest

from remote_host_controller.app.models.lifecycle import EnvironmentOutcome
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.job_service import JobService


class RecoveryLifecycle:
    def __init__(self, outcome: EnvironmentOutcome):
        self.outcome = outcome
        self.prepare_calls = []

    def prepare(self, profile):
        self.prepare_calls.append(profile.id)
        return self.outcome


def _profile() -> RunnerProfile:
    return RunnerProfile(
        id="windows-vm-agent-x64",
        backend="vmware-workstation",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        vm_name="windows-eval",
        snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        agent_url="http://agent:9000",
    )


def test_interrupted_comparison_job_is_not_replayed_and_gets_canonical_report(tmp_path):
    jobs_dir = tmp_path / "jobs"
    job_dir = jobs_dir / "eval-interrupted"
    job_dir.mkdir(parents=True)
    state = {
        "job_id": "eval-interrupted",
        "case_id": "safe-interrupted",
        "target_os": "windows",
        "target_lang": "python",
        "selected_runner": "windows-vm-agent-x64",
        "status": "RUNNING",
        "jobPhase": "RUNNING_TARGET",
        "created_at": "2026-07-13T00:00:00+00:00",
        "updated_at": "2026-07-13T00:00:01+00:00",
        "message": "controller interrupted",
    }
    (job_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    lifecycle = RecoveryLifecycle(EnvironmentOutcome(
        status="PASSED",
        attempts=1,
        contaminated=False,
        runner_state_after="READY",
    ))
    service = JobService(
        jobs_dir=jobs_dir,
        runner_profiles=[_profile()],
        vm_lifecycle=lifecycle,
    )

    service.reconcile_interrupted_jobs()

    report = json.loads((job_dir / "evaluation_report.json").read_text(encoding="utf-8"))
    final_state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert lifecycle.prepare_calls == ["windows-vm-agent-x64"]
    assert report["kind"] == "codeconvert-evaluation-report"
    assert report["jobStatus"] == "INFRA_ERROR"
    assert report["jobPhase"] == "CLEANING"
    assert report["schemaVersion"] == "3.0"
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert report["outcome"]["behaviorVerdict"] == "inconclusive"
    assert report["outcome"]["failure"]["type"] == "CONTROLLER_UNAVAILABLE"
    assert (job_dir / "evaluation_report.md").is_file()
    assert final_state["status"] == "INFRA_ERROR"
    assert final_state["jobPhase"] == "CLEANING"
    assert final_state["closure_blocked"]
    assert service._has_active_job()
    closure = json.loads((job_dir / "closure.json").read_text(encoding="utf-8"))
    assert not closure["cleanupConfirmed"]
    transitions = [
        json.loads(line)["toPhase"]
        for line in (job_dir / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert transitions == ["CLEANING"]
    assert service.ready is True


def test_startup_recovery_prepares_each_configured_runner_once(tmp_path):
    windows = _profile()
    linux = RunnerProfile(
        id="linux-vm-agent-x64",
        backend="vmware-workstation",
        os="linux",
        arch="x64",
        supported_languages=["python"],
        vm_name="linux-eval",
        snapshot="CC-LinuxEval-R1",
        agent_url="http://linux-agent:9000",
    )
    lifecycle = RecoveryLifecycle(EnvironmentOutcome(
        status="PASSED", attempts=1, contaminated=False, runner_state_after="READY"
    ))
    service = JobService(
        jobs_dir=tmp_path / "jobs",
        runner_profiles=[windows, linux],
        vm_lifecycle=lifecycle,
    )

    service.reconcile_interrupted_jobs()

    assert lifecycle.prepare_calls == [windows.id, linux.id]
    assert service.ready is True


def test_job_artifact_reads_reject_paths_outside_jobs_dir(tmp_path):
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    (tmp_path / "evaluation_report.json").write_text(
        json.dumps({"secret": "outside jobs root"}),
        encoding="utf-8",
    )
    service = JobService(jobs_dir=jobs_dir, runner_profiles=[_profile()])

    with pytest.raises(FileNotFoundError):
        service.get_report("..")


@pytest.mark.parametrize("bad_runner", [{"id": "windows-vm-agent-x64"}, ["windows-vm-agent-x64"], 7])
def test_recovery_blocks_malformed_runner_identity_without_replay(tmp_path, bad_runner):
    job_dir = tmp_path / "jobs" / "eval-malformed-runner"
    job_dir.mkdir(parents=True)
    original_request = {"caseId": "retained-case", "submissionId": "retained-submission"}
    (job_dir / "request.json").write_text(json.dumps(original_request), encoding="utf-8")
    (job_dir / "state.json").write_text(json.dumps({
        "job_id": job_dir.name, "case_id": "retained-case",
        "status": "RUNNING", "jobPhase": "RUNNING_SOURCE",
        "runner_assignments": {"source": bad_runner, "target": None},
    }), encoding="utf-8")
    lifecycle = RecoveryLifecycle(EnvironmentOutcome(
        status="PASSED", attempts=1, contaminated=False, runner_state_after="READY",
    ))
    service = JobService(jobs_dir=job_dir.parent, runner_profiles=[], vm_lifecycle=lifecycle)

    service.reconcile_interrupted_jobs()

    final_state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    assert final_state["status"] == "INFRA_ERROR"
    assert final_state["closure_blocked"] and final_state["cleanup_unknown"]
    assert service._has_active_job()
    assert lifecycle.prepare_calls == []
    assert not (job_dir / "evaluation_report.json").exists()
    assert json.loads((job_dir / "request.json").read_text(encoding="utf-8")) == original_request
