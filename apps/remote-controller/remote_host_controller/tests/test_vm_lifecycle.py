from pathlib import Path

import pytest

from evaluation_core.contract_manifest import compute_contract_set_hash
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.runner_registry import RunnerRegistry
from remote_host_controller.app.services.vm_lifecycle import (
    RunnerUnavailableError,
    VmLifecycleCoordinator,
)
from remote_host_controller.app.services.agent_client import AgentUnavailableError
from remote_host_controller.app.services.vm_provider import VmOperationError
from remote_host_controller.tests.fakes import FakeAgentHealthClient, FakeVmProvider


def _profile(tmp_path: Path) -> RunnerProfile:
    return RunnerProfile(
        id="windows-vm-agent-x64",
        backend="agent",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        agent_url="http://192.168.195.128:9000",
        supports_snapshot_rollback=True,
        vm_name="windows-eval",
        vmx_path=tmp_path / "windows-eval.vmx",
        snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
    )


def test_prepare_restores_baseline_and_marks_runner_ready(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider()
    agent = FakeAgentHealthClient()
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=agent,
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )

    outcome = coordinator.prepare(profile)

    assert provider.operations == ["validate", "stop", "revert", "start"]
    assert agent.health_urls == [
        "http://192.168.195.128:9000",
        "http://192.168.195.128:9000",
    ]
    assert outcome.status == "PASSED"
    assert outcome.attempts == 1
    assert outcome.contaminated is False
    assert outcome.runner_state_after == "READY"
    assert registry.snapshot(profile.id) == {
        "state": "READY",
        "ready": True,
        "contaminated": False,
        "current_job_id": None,
        "current_run_role": None,
        "baseline_snapshot": "CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        "last_failure_type": None,
        "last_failure_reason": None,
        "last_failure_diagnostics": {},
        "updated_at": registry.snapshot(profile.id)["updated_at"],
    }


def test_prepare_stops_hung_vm_then_revalidates_snapshot_query(tmp_path):
    profile = _profile(tmp_path)

    class HungVmProvider(FakeVmProvider):
        def validate(self, profile: RunnerProfile) -> None:
            self.operations.append("validate")
            if self.operations == ["validate"]:
                raise VmOperationError(
                    "VM_SNAPSHOT_QUERY_FAILED",
                    "Unable to verify the configured baseline snapshot: command timed out",
                )

    provider = HungVmProvider()
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=FakeAgentHealthClient(),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )

    outcome = coordinator.prepare(profile)

    assert provider.operations == ["validate", "stop", "validate", "revert", "start"]
    assert outcome.status == "PASSED"
    assert outcome.attempts == 1
    assert registry.snapshot(profile.id)["state"] == "READY"


def test_prepare_waits_for_agent_without_restarting_vm(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider()
    registry = RunnerRegistry([profile])
    now = 0.0
    sleeps: list[float] = []

    class DelayedAgent:
        def __init__(self):
            self.health_urls: list[str] = []

        def health(self, agent_url: str) -> dict:
            self.health_urls.append(agent_url)
            if len(self.health_urls) < 3:
                raise AgentUnavailableError(
                    "connection refused", code="AGENT_UNAVAILABLE", retryable=True
                )
            return {
                "status": "ok",
                "version": "1.0.0",
                "contractSetHash": compute_contract_set_hash(),
                "os": "windows",
                "arch": "x64",
                "languages": ["python"],
                "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
            }

    def sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    agent = DelayedAgent()
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=agent,
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        agent_ready_seconds=10,
        agent_poll_seconds=2,
        sleep=sleep,
        monotonic=lambda: now,
    )

    outcome = coordinator.prepare(profile)

    assert provider.operations == ["validate", "stop", "revert", "start"]
    assert agent.health_urls == [
        "http://192.168.195.128:9000",
        "http://192.168.195.128:9000",
        "http://192.168.195.128:9000",
    ]
    assert sleeps == [2]
    assert outcome.status == "PASSED"
    assert registry.snapshot(profile.id)["state"] == "READY"


def test_prepare_quarantines_after_agent_ready_timeout(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider()
    registry = RunnerRegistry([profile])
    now = 0.0

    class OfflineAgent:
        def __init__(self):
            self.health_urls: list[str] = []

        def health(self, agent_url: str) -> dict:
            self.health_urls.append(agent_url)
            raise AgentUnavailableError(
                "connection refused", code="AGENT_UNAVAILABLE", retryable=True
            )

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    agent = OfflineAgent()
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=agent,
        registry=registry,
        cleanup_attempts=1,
        cleanup_retry_seconds=0,
        agent_ready_seconds=5,
        agent_poll_seconds=2,
        sleep=sleep,
        monotonic=lambda: now,
    )

    outcome = coordinator.prepare(profile)

    assert provider.operations == ["validate", "stop", "revert", "start"]
    assert len(agent.health_urls) == 5
    assert outcome.status == "FAILED"
    assert outcome.failure_type == "AGENT_NOT_READY"
    assert registry.snapshot(profile.id)["state"] == "QUARANTINED"


def test_prepare_retries_full_recovery_then_quarantines_runner(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider(
        fail_operation="revert",
        failure_count=3,
        failure_type="SNAPSHOT_RESTORE_FAILED",
    )
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=FakeAgentHealthClient(),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )

    outcome = coordinator.prepare(profile)

    assert provider.operations == [
        "validate",
        "stop",
        "revert",
        "stop",
        "revert",
        "stop",
        "revert",
    ]
    assert outcome.status == "FAILED"
    assert outcome.attempts == 3
    assert outcome.failure_type == "SNAPSHOT_RESTORE_FAILED"
    assert outcome.reason == "revert failed"
    assert outcome.contaminated is True
    assert outcome.runner_state_after == "QUARANTINED"
    assert registry.snapshot(profile.id)["state"] == "QUARANTINED"
    assert registry.snapshot(profile.id)["ready"] is False
    assert registry.snapshot(profile.id)["contaminated"] is True


def test_acquire_atomically_reserves_only_a_ready_runner(tmp_path):
    profile = _profile(tmp_path)
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=FakeVmProvider(),
        agent_client=FakeAgentHealthClient(),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )
    coordinator.prepare(profile)

    coordinator.acquire(profile, "eval-001")

    assert registry.snapshot(profile.id)["state"] == "BUSY"
    assert registry.snapshot(profile.id)["ready"] is False
    assert registry.snapshot(profile.id)["current_job_id"] == "eval-001"
    with pytest.raises(RunnerUnavailableError) as captured:
        coordinator.acquire(profile, "eval-002")
    assert captured.value.state == "BUSY"


def test_cleanup_rejects_wrong_run_role(tmp_path):
    profile = _profile(tmp_path)
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=FakeVmProvider(),
        agent_client=FakeAgentHealthClient(),
        registry=registry,
        cleanup_attempts=1,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )
    coordinator.prepare(profile)
    coordinator.acquire(profile, "eval-1", "source")

    with pytest.raises(RunnerUnavailableError):
        coordinator.cleanup(profile, "eval-1", "target")

    snapshot = registry.snapshot(profile.id)
    assert snapshot["current_job_id"] == "eval-1"
    assert snapshot["current_run_role"] == "source"


def test_cleanup_restores_baseline_and_returns_runner_to_ready(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider()
    agent = FakeAgentHealthClient()
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=agent,
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )
    coordinator.prepare(profile)
    provider.operations.clear()
    coordinator.acquire(profile, "eval-001")

    outcome = coordinator.cleanup(profile, "eval-001")

    assert provider.operations == ["stop", "revert", "start"]
    assert len(agent.health_urls) == 3
    assert outcome.status == "PASSED"
    assert outcome.contaminated is False
    assert outcome.runner_state_after == "READY"
    assert registry.snapshot(profile.id)["state"] == "READY"
    assert registry.snapshot(profile.id)["current_job_id"] is None


def test_cleanup_failure_quarantines_and_releases_the_job(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider()
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=FakeAgentHealthClient(),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )
    coordinator.prepare(profile)
    coordinator.acquire(profile, "eval-001")
    provider.operations.clear()
    provider.fail_operation = "revert"
    provider.failure_count = 3

    outcome = coordinator.cleanup(profile, "eval-001")

    assert outcome.status == "FAILED"
    assert outcome.failure_type == "SNAPSHOT_RESTORE_FAILED"
    assert outcome.contaminated is True
    assert registry.snapshot(profile.id)["state"] == "QUARANTINED"
    assert registry.snapshot(profile.id)["current_job_id"] is None


def test_agent_identity_mismatch_never_marks_runner_ready(tmp_path):
    profile = _profile(tmp_path)
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=FakeVmProvider(),
        agent_client=FakeAgentHealthClient(
            identity={
                "status": "ok",
                "version": "1.0.0",
                "contractSetHash": compute_contract_set_hash(),
                "os": "linux",
                "arch": "x64",
                "languages": ["python"],
                "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
            }
        ),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )

    outcome = coordinator.prepare(profile)

    assert outcome.status == "FAILED"
    assert outcome.failure_type == "RUNTIME_UNAVAILABLE"
    assert registry.snapshot(profile.id)["state"] == "QUARANTINED"


def test_contract_mismatch_quarantines_without_restoring_snapshot(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider()
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=FakeAgentHealthClient(
            identity={
                "status": "ok",
                "version": "1.0.0",
                "contractSetHash": "sha256:" + "0" * 64,
                "os": "windows",
                "arch": "x64",
                "languages": ["python"],
                "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
            }
        ),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
        expected_contract_set_hash=compute_contract_set_hash(),
    )

    outcome = coordinator.prepare(profile)

    assert provider.operations == ["validate"]
    assert outcome.status == "FAILED"
    assert outcome.failure_type == "CONTRACT_MISMATCH"
    assert registry.snapshot(profile.id)["state"] == "QUARANTINED"


def test_recover_can_return_a_quarantined_runner_to_ready(tmp_path):
    profile = _profile(tmp_path)
    provider = FakeVmProvider(fail_operation="revert", failure_count=3)
    registry = RunnerRegistry([profile])
    coordinator = VmLifecycleCoordinator(
        provider=provider,
        agent_client=FakeAgentHealthClient(),
        registry=registry,
        cleanup_attempts=3,
        cleanup_retry_seconds=0,
        sleep=lambda _: None,
    )
    coordinator.prepare(profile)
    provider.fail_operation = None
    provider.operations.clear()

    outcome = coordinator.recover(profile)

    assert outcome.status == "PASSED"
    assert provider.operations == ["validate", "stop", "revert", "start"]
    assert registry.snapshot(profile.id)["state"] == "READY"
