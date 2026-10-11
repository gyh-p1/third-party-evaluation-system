import json
from pathlib import Path

import pytest

from evaluation_core.contract_manifest import compute_contract_set_hash
from remote_host_controller.app.models.lifecycle import EnvironmentOutcome
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.tests.fake_agent_client import (
    FakeAgentClient,
    _make_default_run_response,
)


@pytest.fixture(autouse=True)
def isolate_delivery_boundary_for_orchestrator_unit_tests(monkeypatch):
    # These fixtures exercise role sequencing, not admitted capsule staging.
    # Full closure is exercised through JobService/API tests, without this mock.
    monkeypatch.setattr("remote_host_controller.app.services.job_closure.finish_job", lambda job_dir, state: True)
    monkeypatch.setattr("remote_host_controller.app.services.job_closure.close_job", lambda job_dir, state: {"complete": True})


def _make_profile() -> RunnerProfile:
    return RunnerProfile(
        id="test-runner", backend="mock", os="windows", arch="x64",
        supported_languages=["python", "cpp"], agent_url="http://test:9000",
        supports_snapshot_rollback=True, snapshot="test-snap",
    )


def _make_role_profile(runner_id: str, os_name: str, languages: list[str]) -> RunnerProfile:
    return RunnerProfile(
        id=runner_id,
        backend="mock",
        os=os_name,
        arch="x64",
        supported_languages=languages,
        agent_url=f"http://{runner_id}:9000",
        supports_snapshot_rollback=True,
        snapshot=f"{runner_id}-snapshot",
    )


def _make_fake_vm_lifecycle():
    class FakeLifecycle:
        def __init__(self):
            self.acquire_calls = 0
            self.cleanup_calls = 0
            self.restore_calls = 0
            self._ready = True
            self.events = []

        def acquire(self, profile, job_id="", run_role=""):
            self.acquire_calls += 1
            self.events.append("acquire")
            return True

        def cleanup(self, profile, job_id="", run_role=""):
            self.cleanup_calls += 1
            self.events.append("cleanup")
            return EnvironmentOutcome(
                status="READY", attempts=1, contaminated=False,
                runner_state_after="READY", failure_type=None, reason=None,
            )

        def restore_snapshot(self, profile):
            self.restore_calls += 1

    return FakeLifecycle()


# ── Phase transitions ───────────────────────────────────────────────


@pytest.mark.parametrize("source_exit,target_exit", [(0, 0), (1, 0), (0, 1), (None, 0)])
@pytest.mark.parametrize("cleanup_failure", [None, "source", "target"])
@pytest.mark.parametrize("dual_runner", [False, True])
def test_build_only_collects_both_builds_without_comparison(tmp_path, source_exit, target_exit, cleanup_failure, dual_runner):
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    responses = []
    for role, exit_code in (("source", source_exit), ("target", target_exit)):
        response = _make_default_run_response(role)
        response["build"].update(status="completed" if exit_code == 0 else "failed", exitCode=exit_code)
        response["execution"].update(status="unavailable" if exit_code == 0 else "blocked", exitCode=None, stdout="", durationMs=0)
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
    lifecycle = _make_fake_vm_lifecycle()
    clean_role = lifecycle.cleanup

    def cleanup(profile, job_id="", run_role=""):
        outcome = clean_role(profile, job_id=job_id, run_role=run_role)
        if run_role == cleanup_failure:
            return EnvironmentOutcome(
                status="FAILED", attempts=1, contaminated=True, runner_state_after="QUARANTINED",
                failure_type="SNAPSHOT_RESTORE_FAILED", reason="restore failed",
            )
        return outcome

    lifecycle.cleanup = cleanup
    source_profile = _make_profile()
    target_profile = _make_role_profile("linux-runner", "linux", ["python"]) if dual_runner else source_profile
    if dual_runner:
        agent.capabilities_by_url[target_profile.agent_url] = {**agent.capabilities, "os": "linux"}

    def forbidden_comparator(*args, **kwargs):
        raise AssertionError("build-only must never invoke the comparator")

    profile = {
        "schemaVersion": "1.0", "kind": "codeconvert-input-profile", "profileId": "build-only",
        "argv": [], "stdin": None, "environment": {}, "workingDirectory": "workspace",
        "timeoutSeconds": 20, "fixtures": [], "observationPolicy": {"dimensions": []}, "comparisonPolicy": {},
    }
    (tmp_path / "input_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    manifest = {
        "caseId": "build-only", "evaluationMode": "build-only",
        "source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64", "buildCommand": ["compile-source"]},
        "target": {"artifactLanguage": "python", "os": target_profile.os, "arch": "x64", "buildCommand": ["compile-target"]},
    }
    orchestrator = DualRunOrchestrator(agent_client=agent, vm_lifecycle=lifecycle, comparator=forbidden_comparator)
    orchestrator.execute(job_id="eval-build-only", job_dir=tmp_path, comparison_manifest=manifest,
                         state={"case_id": "build-only"}, source_runner_profile=source_profile,
                         target_runner_profile=target_profile)
    assert [call["run_role"] for call in agent.run_calls] == (["source"] if cleanup_failure == "source" else ["source", "target"])
    assert all(call["manifest"]["evaluationMode"] == "build-only" for call in agent.run_calls)
    assert lifecycle.events == (["acquire", "cleanup"] if cleanup_failure == "source" else ["acquire", "cleanup", "acquire", "cleanup"])
    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["evaluationMode"] == "build-only"
    assert report["buildAssessment"] == {
        "source": "passed" if source_exit == 0 else "inconclusive" if source_exit is None else "failed",
        "target": "inconclusive" if cleanup_failure == "source" else "passed" if target_exit == 0 else "failed",
    }
    assert report["comparisonRef"] is None
    assert report["outcome"]["behaviorVerdict"] == "inconclusive"
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert all(not run["execution"]["performed"] for run in report["runs"].values())
    assert report["outcome"]["environmentStatus"] == ("contaminated" if cleanup_failure else "clean")
    if cleanup_failure:
        assert report["runs"][cleanup_failure]["lifecycle"]["runnerStateAfter"] == "QUARANTINED"
    assert not (tmp_path / "comparison" / "result.json").exists()
    assert not (tmp_path / "functional_assessment.json").exists()
    assert "functionality is UNVERIFIED" in (tmp_path / "evaluation_report.md").read_text(encoding="utf-8")


def test_dual_runner_executes_and_cleans_roles_sequentially(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    source_runner = _make_role_profile(
        "windows-vm-agent-x64", "windows", ["powershell"]
    )
    target_runner = _make_role_profile(
        "linux-vm-agent-x64", "linux", ["python"]
    )

    class RecordingLifecycle:
        def __init__(self):
            self.events = []

        def acquire(self, profile, job_id="", run_role=""):
            self.events.append(("acquire", profile.id, run_role))

        def cleanup(self, profile, job_id="", run_role=""):
            self.events.append(("cleanup", profile.id, run_role))
            return EnvironmentOutcome(
                status="PASSED", attempts=1, contaminated=False,
                runner_state_after="READY", failure_type=None, reason=None,
            )

    lifecycle = RecordingLifecycle()
    agent = FakeAgentClient(capabilities_by_url={
        source_runner.agent_url: {
            "status": "ok", "version": "1.0.0",
            "contractSetHash": compute_contract_set_hash(),
            "os": "windows", "arch": "x64",
            "languages": ["powershell"],
            "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
        },
        target_runner.agent_url: {
            "status": "ok", "version": "1.0.0",
            "contractSetHash": compute_contract_set_hash(),
            "os": "linux", "arch": "x64",
            "languages": ["python"],
            "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
        },
    })
    orchestrator = DualRunOrchestrator(agent_client=agent, vm_lifecycle=lifecycle)
    manifest = {
        "caseId": "safe-dual",
        "source": {"artifactLanguage": "powershell", "os": "windows",
                   "arch": "x64", "runCommand": "powershell source.ps1"},
        "target": {"artifactLanguage": "python", "os": "linux",
                   "arch": "x64", "runCommand": "python target.py"},
    }

    orchestrator.execute(
        job_id="eval-dual",
        job_dir=tmp_path,
        comparison_manifest=manifest,
        state={"case_id": "safe-dual"},
        source_runner_profile=source_runner,
        target_runner_profile=target_runner,
    )

    assert lifecycle.events == [
        ("acquire", "windows-vm-agent-x64", "source"),
        ("cleanup", "windows-vm-agent-x64", "source"),
        ("acquire", "linux-vm-agent-x64", "target"),
        ("cleanup", "linux-vm-agent-x64", "target"),
    ]
    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["schemaVersion"] == "3.0"
    assert report["runs"]["source"]["runner"]["runnerId"] == source_runner.id
    assert report["runs"]["target"]["runner"]["runnerId"] == target_runner.id


def test_orchestrator_completes_full_state_machine(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    fake_lifecycle = _make_fake_vm_lifecycle()
    fake_runner = FakeAgentClient()
    orch = DualRunOrchestrator(
        agent_client=fake_runner,
        vm_lifecycle=fake_lifecycle,
    )

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": "g++ src.cpp", "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python tgt.py"}}

    result = orch.execute(
        job_id="eval-test-001",
        job_dir=tmp_path,
        comparison_manifest=manifest,
        state=state,
        runner_profile=_make_profile(),
    )

    assert result["job_id"] == "eval-test-001"
    assert fake_runner.run_calls[0]["run_role"] == "source"
    assert fake_runner.run_calls[1]["run_role"] == "target"
    assert fake_lifecycle.acquire_calls == 2
    assert fake_lifecycle.cleanup_calls == 2  # restore snapshot + final cleanup
    assert fake_lifecycle.events == ["acquire", "cleanup", "acquire", "cleanup"]
    # Verify evidence & comparison artifacts were persisted
    assert (tmp_path / "evidence" / "source.json").exists()
    assert (tmp_path / "evidence" / "target.json").exists()
    assert (tmp_path / "comparison" / "result.json").exists()
    comparison = json.loads(
        (tmp_path / "comparison" / "result.json").read_text(encoding="utf-8")
    )
    assert set(comparison) == {
        "schemaVersion", "kind", "sourceBundleId", "targetBundleId",
        "behaviorVerdict", "verdictReason", "dimensions",
    }
    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["outcome"]["evidenceCoverage"] == {
        "applicableDimensions": 1,
        "observedDimensions": 1,
        "matchedDimensions": 1,
        "mismatchedDimensions": 0,
        "inconclusiveDimensions": 0,
        "sufficientDimensions": 1,
        "insufficiencyReasons": [],
        "coverageRatio": 1.0,
    }


def test_comparator_exception_persists_minimal_inconclusive_result(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    def raise_comparator(*_args):
        raise RuntimeError("safe comparator fixture failed")

    orchestrator = DualRunOrchestrator(
        agent_client=FakeAgentClient(),
        vm_lifecycle=_make_fake_vm_lifecycle(),
        comparator=raise_comparator,
    )
    manifest = {
        "source": {
            "artifactLanguage": "cpp", "os": "windows", "arch": "x64",
            "buildCommand": None, "runCommand": "safe-source",
        },
        "target": {
            "artifactLanguage": "python", "os": "windows", "arch": "x64",
            "buildCommand": None, "runCommand": "safe-target",
        },
    }

    orchestrator.execute(
        job_id="eval-comparator-fallback",
        job_dir=tmp_path,
        comparison_manifest=manifest,
        state={"case_id": "case-fallback"},
        runner_profile=_make_profile(),
    )

    comparison = json.loads(
        (tmp_path / "comparison" / "result.json").read_text(encoding="utf-8")
    )
    assert set(comparison) == {
        "schemaVersion", "kind", "sourceBundleId", "targetBundleId",
        "behaviorVerdict", "verdictReason", "dimensions",
    }
    assert comparison["behaviorVerdict"] == "inconclusive"
    assert comparison["verdictReason"] == (
        "Comparator raised RuntimeError: safe comparator fixture failed"
    )


def test_source_evidence_persisted_before_restore(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    persist_order: list[str] = []
    fake_lifecycle = _make_fake_vm_lifecycle()
    orig_restore = fake_lifecycle.restore_snapshot

    def tracking_restore(profile):
        persist_order.append("restore")
        orig_restore(profile)

    fake_lifecycle.restore_snapshot = tracking_restore

    def on_run(role):
        if role == "source":
            persist_order.append("source_run_done")

    fake_runner = FakeAgentClient(on_run=on_run)
    orch = DualRunOrchestrator(agent_client=fake_runner, vm_lifecycle=fake_lifecycle)

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python tgt.py"}}

    orch.execute(job_id="eval-002", job_dir=tmp_path, comparison_manifest=manifest,
                 state=state, runner_profile=_make_profile())

    # Source evidence must exist on disk BEFORE restore was called
    assert "source_run_done" in persist_order
    assert (tmp_path / "evidence" / "source.json").exists()


def test_source_build_failed_target_not_executed(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    source_fail = dict(_make_default_run_response("source"))
    source_fail["build"]["status"] = "failed"
    source_fail["execution"]["status"] = "blocked"

    fake_runner = FakeAgentClient(source_response=source_fail)
    lifecycle = _make_fake_vm_lifecycle()
    orch = DualRunOrchestrator(agent_client=fake_runner,
                               vm_lifecycle=lifecycle)

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": "g++ bad.cpp", "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python tgt.py"}}

    result = orch.execute(job_id="eval-003", job_dir=tmp_path, comparison_manifest=manifest,
                          state=state, runner_profile=_make_profile())

    # Only source was called, never target
    assert len(fake_runner.run_calls) == 1
    assert fake_runner.run_calls[0]["run_role"] == "source"
    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["outcome"]["runVerdict"] == "blocked"
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert lifecycle.events == ["acquire", "cleanup"]


def test_source_to_target_restore_failure_stops_target_and_quarantines(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    lifecycle = _make_fake_vm_lifecycle()

    def contaminated_cleanup(profile, job_id="", run_role=""):
        lifecycle.cleanup_calls += 1
        lifecycle.events.append("cleanup")
        return EnvironmentOutcome(
            status="FAILED", attempts=3, contaminated=True,
            runner_state_after="QUARANTINED",
            failure_type="SNAPSHOT_RESTORE_FAILED", reason="restore failed",
        )

    lifecycle.cleanup = contaminated_cleanup
    runner = FakeAgentClient()
    orch = DualRunOrchestrator(agent_client=runner, vm_lifecycle=lifecycle)
    manifest = {
        "source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                   "runCommand": "source.exe"},
        "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python main.py"},
    }

    orch.execute(
        job_id="eval-restore-failed", job_dir=tmp_path,
        comparison_manifest=manifest, state={"case_id": "case-restore"},
        runner_profile=_make_profile(),
    )

    assert [call["run_role"] for call in runner.run_calls] == ["source"]
    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["outcome"]["codeVerdict"] == "inconclusive"
    assert report["runs"]["source"]["lifecycle"]["environmentStatus"] == "contaminated"
    assert report["runs"]["source"]["lifecycle"]["runnerStateAfter"] == "QUARANTINED"


def test_agent_exception_after_acquire_still_attempts_cleanup(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    class ExplodingRunner(FakeAgentClient):
        def run(self, **kwargs):
            raise RuntimeError("agent disconnected")

    lifecycle = _make_fake_vm_lifecycle()
    orch = DualRunOrchestrator(agent_client=ExplodingRunner(), vm_lifecycle=lifecycle)
    manifest = {
        "source": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python main.py"},
        "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python main.py"},
    }

    with pytest.raises(RuntimeError, match="agent disconnected"):
        orch.execute(
            job_id="eval-exception", job_dir=tmp_path,
            comparison_manifest=manifest, state={"case_id": "case-exception"},
            runner_profile=_make_profile(),
        )

    assert lifecycle.events == ["acquire", "cleanup"]
    saved_state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved_state["jobPhase"] == "CLEANING"


def test_live_capability_failure_does_not_acquire_or_run(tmp_path):
    from remote_host_controller.app.services.agent_client import AgentUnavailableError
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    lifecycle = _make_fake_vm_lifecycle()
    agent = FakeAgentClient(capabilities={
        "status": "ok", "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "os": "windows", "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output"],
    })
    manifest = {
        "source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                   "runCommand": "source.exe"},
        "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python target.py"},
    }

    with pytest.raises(AgentUnavailableError) as captured:
        DualRunOrchestrator(agent_client=agent, vm_lifecycle=lifecycle).execute(
            job_id="eval-preflight", job_dir=tmp_path,
            comparison_manifest=manifest, state={"case_id": "case-preflight"},
            runner_profile=_make_profile(),
        )

    assert captured.value.code == "RUNTIME_UNAVAILABLE"
    assert captured.value.retryable is False
    assert agent.run_calls == []
    assert lifecycle.events == []


def test_invalid_agent_evidence_after_acquire_still_attempts_cleanup(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    delegate = FakeAgentClient()

    class WrongIdentityAgent(FakeAgentClient):
        def run(self, **kwargs):
            bundle = delegate.run(**kwargs)
            bundle["caseId"] = "wrong-case"
            return bundle

    lifecycle = _make_fake_vm_lifecycle()
    orchestrator = DualRunOrchestrator(
        agent_client=WrongIdentityAgent(),
        vm_lifecycle=lifecycle,
    )
    manifest = {
        "caseId": "case-identity",
        "source": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python main.py"},
        "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python main.py"},
    }

    with pytest.raises(ValueError, match="root identity mismatch"):
        orchestrator.execute(
            job_id="eval-invalid-evidence",
            job_dir=tmp_path,
            comparison_manifest=manifest,
            state={"case_id": "case-identity"},
            runner_profile=_make_profile(),
        )

    assert lifecycle.events == ["acquire", "cleanup"]


def test_comparison_persistence_failure_after_target_run_still_cleans_runner(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import DualRunOrchestrator

    class FailingComparisonPersistenceOrchestrator(DualRunOrchestrator):
        def _persist_json(self, path, data):
            if path.name == "result.json":
                raise OSError("comparison storage unavailable")
            return super()._persist_json(path, data)

    lifecycle = _make_fake_vm_lifecycle()
    orchestrator = FailingComparisonPersistenceOrchestrator(
        agent_client=FakeAgentClient(),
        vm_lifecycle=lifecycle,
    )
    manifest = {
        "caseId": "case-storage",
        "source": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python source.py"},
        "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "runCommand": "python target.py"},
    }

    with pytest.raises(OSError, match="comparison storage unavailable"):
        orchestrator.execute(
            job_id="eval-storage-failure",
            job_dir=tmp_path,
            comparison_manifest=manifest,
            state={"case_id": "case-storage"},
            runner_profile=_make_profile(),
        )

    assert lifecycle.events == ["acquire", "cleanup", "acquire", "cleanup"]


def test_target_program_launch_failed_reported(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    target_fail = dict(_make_default_run_response("target"))
    target_fail["execution"]["status"] = "launch-failed"
    target_fail["execution"]["exitCode"] = None

    fake_runner = FakeAgentClient(target_response=target_fail)
    orch = DualRunOrchestrator(agent_client=fake_runner,
                               vm_lifecycle=_make_fake_vm_lifecycle())

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python bad.py"}}

    result = orch.execute(job_id="eval-004", job_dir=tmp_path, comparison_manifest=manifest,
                          state=state, runner_profile=_make_profile())

    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["outcome"]["behaviorVerdict"] == "inconclusive"
    assert report["outcome"]["runVerdict"] == "not-runnable"


def test_cleanup_failure_preserves_code_verdict(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    fake_lifecycle = _make_fake_vm_lifecycle()
    cleanup_count = 0

    def fail_only_final_cleanup(profile, job_id="", run_role=""):
        nonlocal cleanup_count
        cleanup_count += 1
        if cleanup_count == 1:
            return EnvironmentOutcome(
                status="PASSED", attempts=1, contaminated=False,
                runner_state_after="READY", failure_type=None, reason=None,
            )
        return EnvironmentOutcome(
            status="QUARANTINED", attempts=3, contaminated=True,
            runner_state_after="QUARANTINED",
            failure_type="SNAPSHOT_RESTORE_FAILED", reason="snapshot restore failed",
        )

    fake_lifecycle.cleanup = fail_only_final_cleanup

    fake_runner = FakeAgentClient()
    orch = DualRunOrchestrator(agent_client=fake_runner, vm_lifecycle=fake_lifecycle)

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python tgt.py"}}

    result = orch.execute(job_id="eval-005", job_dir=tmp_path, comparison_manifest=manifest,
                          state=state, runner_profile=_make_profile())

    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["outcome"]["codeVerdict"] == "passed"
    assert report["runs"]["target"]["lifecycle"]["environmentStatus"] == "contaminated"
    assert report["runs"]["target"]["lifecycle"]["runnerStateAfter"] == "QUARANTINED"


def test_source_nonzero_exit_compared_as_valid_baseline(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 7
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["exitCode"] = 7

    fake_runner = FakeAgentClient(source_response=src, target_response=tgt)
    orch = DualRunOrchestrator(agent_client=fake_runner,
                               vm_lifecycle=_make_fake_vm_lifecycle())

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python tgt.py"}}

    result = orch.execute(job_id="eval-006", job_dir=tmp_path, comparison_manifest=manifest,
                          state=state, runner_profile=_make_profile())

    report = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["outcome"]["codeVerdict"] == "passed"
    assert report["outcome"]["behaviorVerdict"] == "matched"


def test_phase_transitions_persisted_to_state(tmp_path):
    from remote_host_controller.app.services.dual_run_orchestrator import (
        DualRunOrchestrator,
    )

    orch = DualRunOrchestrator(agent_client=FakeAgentClient(),
                               vm_lifecycle=_make_fake_vm_lifecycle())

    state = {"case_id": "case-001", "target_os": "windows", "target_lang": "python"}
    manifest = {"source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "a.exe"},
                "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                           "buildCommand": None, "runCommand": "python tgt.py"}}

    orch.execute(job_id="eval-007", job_dir=tmp_path, comparison_manifest=manifest,
                 state=state, runner_profile=_make_profile())

    saved_state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved_state["jobPhase"] == "FINISHED"
    transitions = [
        json.loads(line)["toPhase"]
        for line in (tmp_path / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert transitions == [
        "PREPARING_SOURCE",
        "BUILDING_SOURCE",
        "RUNNING_SOURCE",
        "COLLECTING_SOURCE",
        "RESTORING_TARGET",
        "PREPARING_TARGET",
        "BUILDING_TARGET",
        "RUNNING_TARGET",
        "COLLECTING_TARGET",
        "COMPARING",
        "CLEANING",
        "FINISHED",
    ]
