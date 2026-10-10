from __future__ import annotations

import sys
import time

import psutil

from vm_agent.app.process_collector import run_with_process_evidence


def test_process_collector_observes_root_and_child_without_absolute_workspace(tmp_path):
    child_code = "import time; time.sleep(0.3)"
    parent_code = (
        "import subprocess,sys; "
        f"p=subprocess.Popen([sys.executable,'-c',{child_code!r}]); p.wait()"
    )

    result = run_with_process_evidence(
        [sys.executable, "-c", parent_code], cwd=tmp_path, timeout_seconds=5,
    )

    assert result["exit_code"] == 0
    events = result["process_events"]
    assert len(events) >= 2
    assert events[0]["data"]["parentProcessIdRef"] is None
    assert any(event["data"]["parentProcessIdRef"] == "p0" for event in events[1:])
    assert all(event["data"]["processIdRef"].startswith("p") for event in events)
    assert str(tmp_path) not in repr(events)


def test_process_collector_timeout_terminates_descendants(tmp_path):
    child_code = "import time; time.sleep(30)"
    parent_code = (
        "import subprocess,sys,time; "
        f"p=subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
        "print(p.pid, flush=True); time.sleep(30)"
    )

    result = run_with_process_evidence(
        [sys.executable, "-c", parent_code], cwd=tmp_path, timeout_seconds=1,
    )

    assert result["timed_out"] is True
    child_pid = int(result["stdout"].strip())
    time.sleep(0.1)
    assert not psutil.pid_exists(child_pid)
    assert any(
        event["data"]["terminationReason"] == "timed-out"
        for event in result["process_events"]
    )


def test_process_references_are_causal_even_when_child_is_recorded_first():
    from vm_agent.app.process_collector import _finalize_process_records

    records = {
        30: {"_pid": 30, "_parentPid": 20, "startOffsetMs": 2},
        20: {"_pid": 20, "_parentPid": 10, "startOffsetMs": 1},
        10: {"_pid": 10, "_parentPid": None, "startOffsetMs": 0},
    }

    ordered = _finalize_process_records(records, root_pid=10)

    assert [item["processIdRef"] for item in ordered] == ["p0", "p1", "p2"]
    assert [item["parentProcessIdRef"] for item in ordered] == [None, "p0", "p1"]
