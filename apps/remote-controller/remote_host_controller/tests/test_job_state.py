import json

import pytest

from remote_host_controller.app.models.lifecycle import JobPhase


def test_job_phase_contains_only_the_formal_remote_execution_phases():
    assert {phase.value for phase in JobPhase} == {
        "QUEUED",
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
    }


def test_persist_job_phase_atomically_updates_state_and_appends_lifecycle(tmp_path):
    from remote_host_controller.app.services.job_state import persist_job_phase

    state = {"job_id": "eval-state", "jobPhase": "QUEUED", "status": "QUEUED"}

    result = persist_job_phase(
        tmp_path,
        state,
        JobPhase.PREPARING_SOURCE,
        now=lambda: "2026-07-21T00:00:00+00:00",
    )

    assert result is state
    assert state["jobPhase"] == "PREPARING_SOURCE"
    assert state["updated_at"] == "2026-07-21T00:00:00+00:00"
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8")) == state
    events = [
        json.loads(line)
        for line in (tmp_path / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert events == [{
        "fromPhase": "QUEUED",
        "toPhase": "PREPARING_SOURCE",
        "at": "2026-07-21T00:00:00+00:00",
    }]


def test_illegal_job_phase_transition_does_not_write_state_or_event(tmp_path):
    from remote_host_controller.app.services.job_state import (
        InvalidJobTransition,
        persist_job_phase,
    )

    state = {"jobPhase": "QUEUED", "status": "QUEUED"}

    with pytest.raises(InvalidJobTransition):
        persist_job_phase(tmp_path, state, JobPhase.RUNNING_TARGET)

    assert state["jobPhase"] == "QUEUED"
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "lifecycle.jsonl").exists()


def test_active_execution_phase_can_transition_to_cleanup_after_failure(tmp_path):
    from remote_host_controller.app.services.job_state import persist_job_phase

    state = {"jobPhase": "RUNNING_SOURCE", "status": "RUNNING"}

    persist_job_phase(tmp_path, state, JobPhase.CLEANING)
    persist_job_phase(tmp_path, state, JobPhase.FINISHED)

    assert state["jobPhase"] == "FINISHED"


@pytest.mark.parametrize("role", ["SOURCE", "TARGET"])
@pytest.mark.parametrize("mode", ["build-only", "build-and-run", None])
def test_only_build_only_can_collect_directly_after_build(tmp_path, role, mode):
    from remote_host_controller.app.services.job_state import InvalidJobTransition, persist_job_phase

    state = {"jobPhase": "BUILDING_" + role, "evaluation_mode": mode}
    next_phase = JobPhase("COLLECTING_" + role)
    if mode == "build-only":
        persist_job_phase(tmp_path, state, next_phase)
        assert state["jobPhase"] == next_phase.value
    else:
        with pytest.raises(InvalidJobTransition):
            persist_job_phase(tmp_path, state, next_phase)
        assert not (tmp_path / "lifecycle.jsonl").exists()


def test_finished_phase_is_terminal(tmp_path):
    from remote_host_controller.app.services.job_state import (
        InvalidJobTransition,
        persist_job_phase,
    )

    with pytest.raises(InvalidJobTransition):
        persist_job_phase(
            tmp_path,
            {"jobPhase": "FINISHED", "status": "COMPLETED"},
            JobPhase.CLEANING,
        )
