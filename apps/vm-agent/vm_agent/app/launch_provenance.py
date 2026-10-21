"""Best-effort OS process/executable snapshot; never an application-level oracle."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import psutil


_OBSERVATION_SLOTS = threading.BoundedSemaphore(2)
OBSERVATION_BUDGET_SECONDS = 0.25
_SCOPE = "OS launch snapshot; offered stdin is not proof the application read it; output writers may include descendants"


class LaunchObservation:
    """Never wait for metadata on the process timeout/capture path.

    Cancellation is cooperative between bounded reads. A blocked OS read can
    outlive the phase, so limit outstanding daemon observers and never join it.
    """

    def __init__(self, process, args: list[str], cwd: Path, stdin_text: str | None):
        self._done = threading.Event()
        self._cancel = threading.Event()
        self._record = {"version": "1.0", "status": "UNVERIFIED", "pid": None,
            "argvDigest": None, "stdinPresent": stdin_text is not None,
            "stdinSizeBytes": None, "stdinDigest": None,
            "osExecutableName": None, "osExecutableSha256": None, "scope": _SCOPE}
        slots = _OBSERVATION_SLOTS
        if not slots.acquire(blocking=False):
            self._done.set()
            return

        def inspect():
            deadline = time.monotonic() + OBSERVATION_BUDGET_SECONDS
            stopped = lambda: self._cancel.is_set() or time.monotonic() >= deadline
            try:
                record = observe_launch(process, args, cwd, stdin_text, cancelled=stopped)
                if not stopped():
                    self._record = record
            except Exception:
                # Optional metadata must never fail the submitted command.
                pass
            finally:
                slots.release()
                self._done.set()

        try:
            threading.Thread(target=inspect, daemon=True, name="launch-provenance").start()
        except RuntimeError:
            slots.release()
            self._done.set()

    def finish(self) -> dict:
        if not self._done.is_set():
            self._cancel.set()
            return {**self._record, "status": "UNVERIFIED", "osExecutableSha256": None}
        return dict(self._record)


def observe_launch(process, args: list[str], cwd: Path, stdin_text: str | None, *, cancelled=None) -> dict:
    stopped = cancelled or (lambda: False)
    stdin = stdin_text.encode("utf-8") if stdin_text is not None else None
    record = {"version": "1.0", "status": "UNVERIFIED", "pid": None,
        "argvDigest": "sha256:" + hashlib.sha256(json.dumps(args, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest(),
        "stdinPresent": stdin is not None, "stdinSizeBytes": len(stdin) if stdin is not None else None,
        "stdinDigest": "sha256:" + hashlib.sha256(stdin).hexdigest() if stdin is not None else None,
        "osExecutableName": None, "osExecutableSha256": None,
        "scope": _SCOPE}
    try:
        if stopped():
            return record
        pid = process.pid
        if type(pid) is not int or pid < 1:
            return record
        observed = psutil.Process(pid)
        executable_text = observed.exe()
        if not executable_text or executable_text.startswith(("\\\\", "//")):
            return record  # Metadata collection never opens a network/device path.
        executable = Path(executable_text)
        if not executable.is_absolute():
            return record
        record.update(pid=pid, osExecutableName=executable.name)
        if executable.is_file() and executable.stat().st_size <= 64 * 1024 * 1024:
            digest = hashlib.sha256()
            size = 0
            with executable.open("rb") as stream:
                while not stopped():
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > 64 * 1024 * 1024:
                        return record  # A growing file cannot bypass the bound.
                    digest.update(chunk)
                else:
                    return record
            # A PID may exit or exec during inspection. Never certify an
            # executable if the second OS observation no longer agrees.
            if not stopped() and Path(observed.exe()) == executable and observed.is_running() and not stopped():
                record.update(status="OBSERVED", osExecutableSha256="sha256:" + digest.hexdigest())
    except (AttributeError, OSError, psutil.Error):
        pass
    return record


def launch_diagnostic(raw: dict, phase: str) -> dict | None:
    record = raw.get("launch_provenance")
    if not isinstance(record, dict):
        return None
    return {"code": "PROCESS_LAUNCH_PROVENANCE", "severity": "info", "dimension": None,
        "message": "OS executable snapshot and offered input identity; no business-input or individual output-writer attestation.",
        "detail": {"phase": phase, **record}}
