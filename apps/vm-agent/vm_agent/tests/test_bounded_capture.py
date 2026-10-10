from __future__ import annotations

import subprocess
import sys
import time

from vm_agent.app.bounded_capture import communicate_bounded


def test_timeout_covers_blocked_stdin_write() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    started = time.perf_counter()

    _stdout, _stderr, timed_out = communicate_bounded(
        process,
        input_bytes=b"x" * (8 * 1024 * 1024),
        timeout_seconds=1,
        max_output_bytes=1024,
        terminate=process.kill,
    )

    assert timed_out is True
    assert time.perf_counter() - started < 3
