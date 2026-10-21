from __future__ import annotations

import locale
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from vm_agent.app.bounded_capture import communicate_bounded
from vm_agent.app.command_resolution import resolve_workspace_executable


def run_with_process_evidence(
    args: list[str],
    *,
    cwd: Path,
    timeout_seconds: int,
    environment: dict[str, str] | None = None,
    stdin_text: str | None = None,
    poll_seconds: float = 0.02,
    max_output_bytes: int = 1024 * 1024,
) -> dict[str, Any]:
    started = time.perf_counter()
    args = resolve_workspace_executable(args, cwd=cwd)
    env = os.environ.copy()
    if environment:
        env.update(environment)
    try:
        process = subprocess.Popen(
            args,
            cwd=str(cwd),
            stdin=subprocess.PIPE if stdin_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=env,
        )
    except OSError as exc:
        return {
            "success": False,
            "exit_code": None,
            "stdout": "",
            "stderr": str(exc),
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "launch_failed": True,
            "launch_error_errno": exc.errno,
            "launch_error_winerror": getattr(exc, "winerror", None),
            "launch_error_cwd_exists": cwd.is_dir(),
            "process_events": [],
            "process_limitations": [],
        }

    records: dict[int, dict[str, Any]] = {}
    from vm_agent.app.launch_provenance import LaunchObservation
    launch = LaunchObservation(process, args, cwd, stdin_text)
    lock = threading.Lock()
    stop = threading.Event()
    root_pid = process.pid
    _record_process(records, lock, root_pid, None, args, cwd, started)

    observer = threading.Thread(
        target=_observe_descendants,
        args=(root_pid, records, lock, stop, cwd, started, poll_seconds),
        daemon=True,
    )
    observer.start()
    try:
        remaining_seconds = timeout_seconds - (time.perf_counter() - started)
        stdout, stderr, timed_out = communicate_bounded(
            process,
            input_bytes=stdin_text.encode("utf-8") if stdin_text is not None else None,
            timeout_seconds=max(0.001, remaining_seconds),
            max_output_bytes=max_output_bytes,
            terminate=lambda: _terminate_tree(root_pid),
        )
        timed_out = timed_out or remaining_seconds <= 0
    finally:
        stop.set()
        observer.join(timeout=max(0.1, poll_seconds * 4))

    duration_ms = int((time.perf_counter() - started) * 1000)
    with lock:
        if root_pid in records:
            records[root_pid]["endOffsetMs"] = duration_ms
            records[root_pid]["exitCode"] = process.returncode
            records[root_pid]["terminationReason"] = "timed-out" if timed_out else "exited"
        ordered = _finalize_process_records(records, root_pid)

    return {
        "success": process.returncode == 0 and not timed_out,
        "exit_code": None if timed_out else process.returncode,
        "stdout": _decode(stdout.content),
        "stderr": _decode(stderr.content) or ("command timed out" if timed_out else ""),
        "duration_ms": duration_ms,
        "timed_out": timed_out,
        "stdout_digest": stdout.digest,
        "stdout_size_bytes": stdout.size_bytes,
        "stdout_truncated": stdout.truncated,
        "stdout_capture_complete": stdout.complete,
        "stdout_raw": stdout.content,
        "stderr_digest": stderr.digest,
        "stderr_size_bytes": stderr.size_bytes,
        "stderr_truncated": stderr.truncated,
        "stderr_capture_complete": stderr.complete,
        "stderr_raw": stderr.content,
        "launch_provenance": launch.finish(),
        "process_events": [
            {
                "eventType": "process.lifecycle",
                "sequence": index,
                "timestampOffsetMs": item["startOffsetMs"],
                "data": item,
            }
            for index, item in enumerate(ordered)
        ],
        "process_limitations": [
            "Process descendants are sampled every 20ms; shorter-lived descendants may be missed."
        ],
    }


def _observe_descendants(
    root_pid: int,
    records: dict[int, dict[str, Any]],
    lock: threading.Lock,
    stop: threading.Event,
    cwd: Path,
    started: float,
    poll_seconds: float,
) -> None:
    while not stop.is_set():
        try:
            root = psutil.Process(root_pid)
            children = root.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            children = []
        for child in children:
            try:
                parent_pid = child.ppid()
                cmdline = child.cmdline()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            _record_process(records, lock, child.pid, parent_pid, cmdline, cwd, started)
        stop.wait(poll_seconds)


def _record_process(
    records: dict[int, dict[str, Any]],
    lock: threading.Lock,
    pid: int,
    parent_pid: int | None,
    command: list[str],
    cwd: Path,
    started: float,
) -> None:
    with lock:
        if pid in records:
            return
        image_name = Path(command[0]).name if command else "unknown"
        normalized_command = " ".join(_normalize_arg(arg, cwd) for arg in command)
        records[pid] = {
            "_pid": pid,
            "_parentPid": parent_pid,
            "imageName": image_name,
            "normalizedImagePath": image_name,
            "commandLine": normalized_command,
            "normalizedCommandLine": normalized_command,
            "startOffsetMs": int((time.perf_counter() - started) * 1000),
            "endOffsetMs": None,
            "exitCode": None,
            "terminationReason": "unknown",
        }


def _finalize_process_records(
    records: dict[int, dict[str, Any]],
    root_pid: int,
) -> list[dict[str, Any]]:
    remaining = dict(records)
    ordered_pids: list[int] = []
    emitted: set[int] = set()
    while remaining:
        candidates = sorted(
            remaining,
            key=lambda pid: (0 if pid == root_pid else 1, records[pid]["startOffsetMs"], pid),
        )
        progressed = False
        for pid in candidates:
            parent_pid = records[pid].get("_parentPid")
            if pid != root_pid and parent_pid in remaining and parent_pid not in emitted:
                continue
            ordered_pids.append(pid)
            emitted.add(pid)
            remaining.pop(pid)
            progressed = True
        if not progressed:
            ordered_pids.extend(candidates)
            break

    refs = {pid: f"p{index}" for index, pid in enumerate(ordered_pids)}
    finalized: list[dict[str, Any]] = []
    for pid in ordered_pids:
        item = dict(records[pid])
        parent_pid = item.pop("_parentPid", None)
        item.pop("_pid", None)
        item["processIdRef"] = refs[pid]
        item["parentProcessIdRef"] = refs.get(parent_pid)
        finalized.append(item)
    return finalized


def _normalize_arg(value: str, cwd: Path) -> str:
    normalized = value.replace(str(cwd), "<workspace>")
    normalized = normalized.replace(str(cwd).replace("\\", "/"), "<workspace>")
    return normalized


def _terminate_tree(root_pid: int) -> None:
    try:
        root = psutil.Process(root_pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return

    # Freeze the root before discovering descendants so it cannot create a
    # child between the one-time process-tree snapshot and root termination.
    # Descendants are frozen as they are discovered; a second stable pass
    # closes the equivalent race at each lower level of the tree.
    suspended: dict[int, psutil.Process] = {}
    try:
        root.suspend()
        suspended[root.pid] = root
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass

    children: dict[int, psutil.Process] = {}
    for _ in range(8):
        try:
            discovered = root.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            discovered = []
        new_child_found = False
        for child in discovered:
            if child.pid not in children:
                children[child.pid] = child
                new_child_found = True
            try:
                child.suspend()
                suspended[child.pid] = child
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if not new_child_found:
            break
        time.sleep(0.01)

    processes = list(children.values())
    for process in reversed(processes):
        try:
            process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    try:
        root.kill()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    _, alive = psutil.wait_procs(processes + [root], timeout=3)
    for process in alive:
        try:
            process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            try:
                if process.pid in suspended:
                    process.resume()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
    if alive:
        psutil.wait_procs(alive, timeout=1)


def _decode(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n")
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            return value.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            continue
    return value.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
