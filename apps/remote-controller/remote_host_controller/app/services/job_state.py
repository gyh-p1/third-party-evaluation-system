from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from remote_host_controller.app.core.atomic_io import atomic_write_text
from remote_host_controller.app.models.lifecycle import JobPhase


class InvalidJobTransition(RuntimeError):
    def __init__(self, current: JobPhase, next_phase: JobPhase):
        super().__init__(f"invalid job phase transition: {current.value} -> {next_phase.value}")
        self.current = current
        self.next_phase = next_phase


ALLOWED_TRANSITIONS: dict[JobPhase, frozenset[JobPhase]] = {
    JobPhase.QUEUED: frozenset({JobPhase.PREPARING_SOURCE, JobPhase.CLEANING}),
    JobPhase.PREPARING_SOURCE: frozenset(
        {JobPhase.BUILDING_SOURCE, JobPhase.CLEANING}
    ),
    JobPhase.BUILDING_SOURCE: frozenset(
        {JobPhase.RUNNING_SOURCE, JobPhase.CLEANING}
    ),
    JobPhase.RUNNING_SOURCE: frozenset(
        {JobPhase.COLLECTING_SOURCE, JobPhase.CLEANING}
    ),
    JobPhase.COLLECTING_SOURCE: frozenset(
        {JobPhase.RESTORING_TARGET, JobPhase.CLEANING}
    ),
    JobPhase.RESTORING_TARGET: frozenset(
        {JobPhase.PREPARING_TARGET, JobPhase.CLEANING}
    ),
    JobPhase.PREPARING_TARGET: frozenset(
        {JobPhase.BUILDING_TARGET, JobPhase.CLEANING}
    ),
    JobPhase.BUILDING_TARGET: frozenset(
        {JobPhase.RUNNING_TARGET, JobPhase.CLEANING}
    ),
    JobPhase.RUNNING_TARGET: frozenset(
        {JobPhase.COLLECTING_TARGET, JobPhase.CLEANING}
    ),
    JobPhase.COLLECTING_TARGET: frozenset(
        {JobPhase.COMPARING, JobPhase.CLEANING}
    ),
    JobPhase.COMPARING: frozenset({JobPhase.CLEANING}),
    JobPhase.CLEANING: frozenset({JobPhase.FINISHED}),
    JobPhase.FINISHED: frozenset(),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def assert_transition(current: JobPhase, next_phase: JobPhase) -> None:
    if next_phase not in ALLOWED_TRANSITIONS[current]:
        raise InvalidJobTransition(current, next_phase)


def persist_job_phase(
    job_dir: Path,
    state: dict[str, Any],
    next_phase: JobPhase,
    *,
    now: Callable[[], str] = utc_now,
) -> dict[str, Any]:
    current_value = state.get("jobPhase") or state.get("phase") or JobPhase.QUEUED.value
    try:
        current = JobPhase(str(current_value))
    except ValueError as exc:
        raise InvalidJobTransition(JobPhase.QUEUED, next_phase) from exc
    build_only_transition = state.get("evaluation_mode") == "build-only" and (
        current, next_phase
    ) in {
        (JobPhase.BUILDING_SOURCE, JobPhase.COLLECTING_SOURCE),
        (JobPhase.BUILDING_TARGET, JobPhase.COLLECTING_TARGET),
    }
    if not build_only_transition:
        assert_transition(current, next_phase)

    timestamp = now()
    state["jobPhase"] = next_phase.value
    state["updated_at"] = timestamp
    root = Path(job_dir)
    atomic_write_text(
        root / "state.json",
        json.dumps(state, ensure_ascii=False, indent=2),
    )
    event = {
        "fromPhase": current.value,
        "toPhase": next_phase.value,
        "at": timestamp,
    }
    lifecycle_path = root / "lifecycle.jsonl"
    lifecycle_path.parent.mkdir(parents=True, exist_ok=True)
    with lifecycle_path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
    return state
