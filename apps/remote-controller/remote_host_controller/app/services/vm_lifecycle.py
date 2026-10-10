from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

from remote_host_controller.app.models.lifecycle import (
    EnvironmentOutcome,
    RunnerLifecycleState,
)
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.agent_client import (
    AgentUnavailableError,
    validate_live_identity,
)
from remote_host_controller.app.services.runner_registry import RunnerRegistry
from remote_host_controller.app.services.vm_provider import (
    VmOperationError,
    VmProvider,
)


class AgentHealthClient(Protocol):
    def health(self, agent_url: str) -> dict[str, Any]: ...


class RunnerUnavailableError(RuntimeError):
    def __init__(self, runner_id: str, state: str):
        super().__init__(f"runner {runner_id} is {state}")
        self.runner_id = runner_id
        self.state = state


class VmLifecycleCoordinator:
    def __init__(
        self,
        *,
        provider: VmProvider,
        agent_client: AgentHealthClient,
        registry: RunnerRegistry,
        cleanup_attempts: int,
        cleanup_retry_seconds: float,
        agent_ready_seconds: float = 120.0,
        agent_poll_seconds: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        expected_contract_set_hash: str | None = None,
    ):
        if expected_contract_set_hash is None:
            from evaluation_core.contract_manifest import compute_contract_set_hash

            expected_contract_set_hash = compute_contract_set_hash()
        self.provider = provider
        self.agent_client = agent_client
        self.registry = registry
        self.cleanup_attempts = cleanup_attempts
        self.cleanup_retry_seconds = cleanup_retry_seconds
        self.agent_ready_seconds = agent_ready_seconds
        self.agent_poll_seconds = agent_poll_seconds
        self.sleep = sleep
        self.monotonic = monotonic
        self.expected_contract_set_hash = expected_contract_set_hash

    def acquire(self, profile: RunnerProfile, job_id: str, run_role: str = "") -> None:
        unavailable_state = self.registry.acquire_ready(profile.id, job_id, run_role)
        if unavailable_state is not None:
            raise RunnerUnavailableError(profile.id, unavailable_state)

    def cleanup(
        self, profile: RunnerProfile, job_id: str, run_role: str = ""
    ) -> EnvironmentOutcome:
        unavailable_state = self.registry.begin_cleanup(profile.id, job_id, run_role)
        if unavailable_state is not None:
            raise RunnerUnavailableError(profile.id, unavailable_state)
        return self._recover(profile)

    def recover(self, profile: RunnerProfile) -> EnvironmentOutcome:
        state = str(self.registry.snapshot(profile.id)["state"])
        if state != RunnerLifecycleState.QUARANTINED.value:
            raise RunnerUnavailableError(profile.id, state)
        return self.prepare(profile)

    def prepare(self, profile: RunnerProfile) -> EnvironmentOutcome:
        self.registry.set_state(
            profile.id,
            RunnerLifecycleState.PREPARING,
            contaminated=False,
        )
        try:
            self.provider.validate(profile)
        except VmOperationError as exc:
            if exc.failure_type == "VM_SNAPSHOT_QUERY_FAILED":
                return self._recover(profile, validate_after_stop=True)
            return self._quarantine(profile, attempts=1, error=exc)
        try:
            identity = self.agent_client.health(self._agent_url(profile))
            self._validate_identity(identity, profile)
        except AgentUnavailableError as exc:
            if not exc.retryable:
                return self._quarantine(
                    profile,
                    attempts=1,
                    error=VmOperationError(
                        exc.code, str(exc), diagnostics=exc.diagnostics
                    ),
                )
        return self._recover(profile)

    def _recover(
        self,
        profile: RunnerProfile,
        *,
        validate_after_stop: bool = False,
    ) -> EnvironmentOutcome:
        last_error: VmOperationError | None = None
        for attempt in range(1, self.cleanup_attempts + 1):
            try:
                self.provider.stop(profile)
                if validate_after_stop:
                    self.provider.validate(profile)
                self.provider.revert(profile)
                self.provider.start(profile)
                self._wait_for_agent(profile)
            except VmOperationError as exc:
                last_error = exc
                if exc.failure_type in {
                    "CONTRACT_MISMATCH",
                    "RUNTIME_UNAVAILABLE",
                    "INVALID_EVIDENCE",
                }:
                    return self._quarantine(profile, attempts=attempt, error=exc)
            else:
                self.registry.set_state(
                    profile.id,
                    RunnerLifecycleState.READY,
                    contaminated=False,
                )
                return EnvironmentOutcome(
                    status="PASSED",
                    attempts=attempt,
                    contaminated=False,
                    runner_state_after=RunnerLifecycleState.READY.value,
                )
            if attempt < self.cleanup_attempts:
                self.sleep(self.cleanup_retry_seconds)

        assert last_error is not None
        return self._quarantine(
            profile,
            attempts=self.cleanup_attempts,
            error=last_error,
        )

    def _quarantine(
        self,
        profile: RunnerProfile,
        *,
        attempts: int,
        error: VmOperationError,
    ) -> EnvironmentOutcome:
        self.registry.set_state(
            profile.id,
            RunnerLifecycleState.QUARANTINED,
            contaminated=True,
            failure_type=error.failure_type,
            failure_reason=error.reason,
            failure_diagnostics=getattr(error, "diagnostics", None),
        )
        return EnvironmentOutcome(
            status="FAILED",
            attempts=attempts,
            contaminated=True,
            runner_state_after=RunnerLifecycleState.QUARANTINED.value,
            failure_type=error.failure_type,
            reason=error.reason,
        )

    @staticmethod
    def _agent_url(profile: RunnerProfile) -> str:
        if not profile.agent_url:
            raise ValueError(f"runner {profile.id} has no agent_url")
        return profile.agent_url

    def _wait_for_agent(self, profile: RunnerProfile) -> None:
        deadline = self.monotonic() + max(0.0, self.agent_ready_seconds)
        last_error = VmOperationError("AGENT_NOT_READY", "agent was not ready before timeout")
        while True:
            try:
                identity = self.agent_client.health(self._agent_url(profile))
                self._validate_identity(identity, profile)
                return
            except AgentUnavailableError as exc:
                if not exc.retryable:
                    raise VmOperationError(exc.code, str(exc)) from exc
                last_error = VmOperationError("AGENT_NOT_READY", str(exc))
            except VmOperationError as exc:
                if exc.failure_type != "AGENT_NOT_READY":
                    raise
                last_error = exc

            now = self.monotonic()
            if now >= deadline:
                raise last_error
            self.sleep(min(self.agent_poll_seconds, deadline - now))

    def _validate_identity(
        self, identity: dict[str, Any], profile: RunnerProfile
    ) -> None:
        validate_live_identity(
            profile,
            identity,
            expected_contract_set_hash=self.expected_contract_set_hash,
        )
