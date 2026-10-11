from __future__ import annotations

from typing import Any

from evaluation_core.contract_manifest import compute_contract_set_hash
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.vm_provider import VmOperationError
from remote_host_controller.app.models.lifecycle import EnvironmentOutcome


class FakeManagedLifecycle:
    """Mock VM acquisition/cleanup for API tests; never starts a VM or sample."""
    def __init__(self):
        self.acquired = []
        self.cleaned = []
        self.fail_cleanup = set()

    def acquire(self, profile, *, job_id, run_role):
        self.acquired.append((job_id, run_role))

    def cleanup(self, profile, *, job_id, run_role):
        self.cleaned.append((job_id, run_role))
        failed = run_role in self.fail_cleanup
        return EnvironmentOutcome(status="FAILED" if failed else "READY", attempts=1, contaminated=failed,
            runner_state_after="QUARANTINED" if failed else "READY", reason="mock cleanup failure" if failed else None)


class FakeVmProvider:
    def __init__(
        self,
        *,
        fail_operation: str | None = None,
        failure_count: int = 0,
        failure_type: str = "SNAPSHOT_RESTORE_FAILED",
    ):
        self.operations: list[str] = []
        self.fail_operation = fail_operation
        self.failure_count = failure_count
        self.failure_type = failure_type

    def _operation(self, name: str) -> None:
        self.operations.append(name)
        if self.fail_operation == name and self.failure_count > 0:
            self.failure_count -= 1
            raise VmOperationError(self.failure_type, f"{name} failed")

    def validate(self, profile: RunnerProfile) -> None:
        self._operation("validate")

    def is_running(self, profile: RunnerProfile) -> bool:
        return True

    def stop(self, profile: RunnerProfile) -> None:
        self._operation("stop")

    def revert(self, profile: RunnerProfile) -> None:
        self._operation("revert")

    def start(self, profile: RunnerProfile) -> None:
        self._operation("start")


class FakeAgentHealthClient:
    def __init__(
        self,
        identity: dict[str, Any] | None = None,
    ):
        self.identity = identity or {
            "status": "ok",
            "version": "1.0.0",
            "contractSetHash": compute_contract_set_hash(),
            "os": "windows",
            "arch": "x64",
            "languages": ["python"],
            "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
        }
        self.health_urls: list[str] = []

    def health(self, agent_url: str) -> dict[str, Any]:
        self.health_urls.append(agent_url)
        return self.identity
