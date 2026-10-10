from __future__ import annotations

import hashlib
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable


@dataclass
class BoundedStream:
    max_bytes: int
    _captured: bytearray = field(default_factory=bytearray)
    _digest: Any = field(default_factory=hashlib.sha256)
    size_bytes: int = 0
    complete: bool = False

    def consume(self, chunk: bytes) -> None:
        self._digest.update(chunk)
        self.size_bytes += len(chunk)
        remaining = self.max_bytes - len(self._captured)
        if remaining > 0:
            self._captured.extend(chunk[:remaining])

    @property
    def content(self) -> bytes:
        return bytes(self._captured)

    @property
    def digest(self) -> str:
        return f"sha256:{self._digest.hexdigest()}"

    @property
    def truncated(self) -> bool:
        return self.size_bytes > len(self._captured)


def communicate_bounded(
    process: subprocess.Popen,
    *,
    input_bytes: bytes | None,
    timeout_seconds: int,
    max_output_bytes: int,
    terminate: Callable[[], None],
) -> tuple[BoundedStream, BoundedStream, bool]:
    stdout = BoundedStream(max_output_bytes)
    stderr = BoundedStream(max_output_bytes)
    readers = [
        threading.Thread(target=_drain, args=(process.stdout, stdout), daemon=True),
        threading.Thread(target=_drain, args=(process.stderr, stderr), daemon=True),
    ]
    for reader in readers:
        reader.start()

    writer = threading.Thread(
        target=_write_input,
        args=(process.stdin, input_bytes),
        daemon=True,
    )
    writer.start()

    timed_out = False
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        terminate()
        process.wait(timeout=5)
    finally:
        writer.join(timeout=5)
        for reader in readers:
            reader.join(timeout=5)

    return stdout, stderr, timed_out


def _drain(pipe: BinaryIO | None, target: BoundedStream) -> None:
    if pipe is None:
        return
    try:
        while True:
            chunk = pipe.read(64 * 1024)
            if not chunk:
                target.complete = True
                return
            target.consume(chunk)
    finally:
        pipe.close()


def _write_input(pipe: BinaryIO | None, content: bytes | None) -> None:
    if pipe is None:
        return
    try:
        if content is not None:
            pipe.write(content)
            pipe.flush()
    except (BrokenPipeError, OSError):
        pass
    finally:
        pipe.close()
