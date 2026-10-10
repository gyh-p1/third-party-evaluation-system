from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class RunnerLifecycleState(StrEnum):
    PREPARING = "PREPARING"
    READY = "READY"
    BUSY = "BUSY"
    CLEANING = "CLEANING"
    QUARANTINED = "QUARANTINED"


class JobPhase(StrEnum):
    QUEUED = "QUEUED"
    PREPARING_SOURCE = "PREPARING_SOURCE"
    BUILDING_SOURCE = "BUILDING_SOURCE"
    RUNNING_SOURCE = "RUNNING_SOURCE"
    COLLECTING_SOURCE = "COLLECTING_SOURCE"
    RESTORING_TARGET = "RESTORING_TARGET"
    PREPARING_TARGET = "PREPARING_TARGET"
    BUILDING_TARGET = "BUILDING_TARGET"
    RUNNING_TARGET = "RUNNING_TARGET"
    COLLECTING_TARGET = "COLLECTING_TARGET"
    COMPARING = "COMPARING"
    CLEANING = "CLEANING"
    FINISHED = "FINISHED"


@dataclass(frozen=True)
class EnvironmentOutcome:
    status: str
    attempts: int
    contaminated: bool
    runner_state_after: str
    failure_type: str | None = None
    reason: str | None = None
