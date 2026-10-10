from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Iterable, Mapping

from remote_host_controller.app.models.lifecycle import RunnerLifecycleState
from remote_host_controller.app.models.runner import RunnerProfile


class RunnerRegistry:
    def __init__(self, profiles: Iterable[RunnerProfile]):
        self._lock = RLock()
        self._states: dict[str, dict[str, Any]] = {
            profile.id: self._initial_state(profile) for profile in profiles
        }

    def snapshot(self, runner_id: str) -> dict[str, Any]:
        with self._lock:
            if runner_id not in self._states:
                raise KeyError(runner_id)
            return deepcopy(self._states[runner_id])

    def readiness_summary(self) -> dict[str, Any]:
        """Read-only aggregate of runner dispatchability.

        Pure snapshot read: never polls a VM, reverts a snapshot or takes an
        execution lock, so /api/health can report it on every request.
        BUSY and CLEANING are counted as "occupied" rather than "blocked":
        they are normal transient states, not failures.
        """
        with self._lock:
            states = [deepcopy(state) for state in self._states.values()]
            checked_at = self._now()

        ready = [s for s in states if s["state"] == RunnerLifecycleState.READY.value]
        quarantined = [
            s for s in states if s["state"] == RunnerLifecycleState.QUARANTINED.value
        ]
        occupied = [
            s
            for s in states
            if s["state"]
            in (RunnerLifecycleState.BUSY.value, RunnerLifecycleState.CLEANING.value)
        ]
        # QUARANTINED is reported through its own reason, so it must be excluded
        # here; otherwise it would be counted twice in blockedRunnerCount.
        blocked = [
            s
            for s in states
            if s["state"]
            not in (
                RunnerLifecycleState.READY.value,
                RunnerLifecycleState.BUSY.value,
                RunnerLifecycleState.CLEANING.value,
                RunnerLifecycleState.QUARANTINED.value,
            )
        ]
        reasons: list[str] = []
        for state in quarantined:
            reasons.append(
                "quarantined:"
                + str(state.get("last_failure_type") or "unknown")
                + ":"
                + str(state.get("last_failure_reason") or "")
            )
        for state in blocked:
            reasons.append("not_ready:" + str(state["state"]))
        for state in occupied:
            reasons.append("busy:" + str(state["state"]))

        return {
            "executionReady": len(ready) > 0,
            "readyRunnerCount": len(ready),
            "blockedRunnerCount": len(blocked) + len(quarantined),
            "runnerCount": len(states),
            "checkedAt": checked_at,
            "blockingReasons": sorted(set(reasons)),
        }

    def set_state(
        self,
        runner_id: str,
        state: RunnerLifecycleState,
        *,
        contaminated: bool,
        current_job_id: str | None = None,
        current_run_role: str | None = None,
        failure_type: str | None = None,
        failure_reason: str | None = None,
        failure_diagnostics: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            current = self._states[runner_id]
            current.update(
                {
                    "state": state.value,
                    "ready": state == RunnerLifecycleState.READY,
                    "contaminated": contaminated,
                    "current_job_id": current_job_id,
                    "current_run_role": current_run_role,
                    "last_failure_type": failure_type,
                    "last_failure_reason": failure_reason,
                    "last_failure_diagnostics": dict(failure_diagnostics or {}),
                    "updated_at": self._now(),
                }
            )

    def acquire_ready(self, runner_id: str, job_id: str, run_role: str = "") -> str | None:
        with self._lock:
            current = self._states[runner_id]
            if current["state"] != RunnerLifecycleState.READY.value:
                return str(current["state"])
            current.update(
                {
                    "state": RunnerLifecycleState.BUSY.value,
                    "ready": False,
                    "current_job_id": job_id,
                    "current_run_role": run_role,
                    "updated_at": self._now(),
                }
            )
            return None

    def begin_cleanup(self, runner_id: str, job_id: str, run_role: str = "") -> str | None:
        with self._lock:
            current = self._states[runner_id]
            if (
                current["state"] != RunnerLifecycleState.BUSY.value
                or current["current_job_id"] != job_id
                or current["current_run_role"] != run_role
            ):
                return str(current["state"])
            current.update(
                {
                    "state": RunnerLifecycleState.CLEANING.value,
                    "ready": False,
                    "updated_at": self._now(),
                }
            )
            return None

    @staticmethod
    def _initial_state(profile: RunnerProfile) -> dict[str, Any]:
        return {
            "state": RunnerLifecycleState.PREPARING.value,
            "ready": False,
            "contaminated": False,
            "current_job_id": None,
            "current_run_role": None,
            "baseline_snapshot": profile.snapshot,
            "last_failure_type": None,
            "last_failure_reason": None,
            "last_failure_diagnostics": {},
            "updated_at": RunnerRegistry._now(),
        }

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()
