from __future__ import annotations

import os
import time
import uuid
from pathlib import Path


def atomic_write_text(
    path: Path,
    content: str,
    *,
    encoding: str = "utf-8",
    max_attempts: int = 40,
    retry_seconds: float = 0.05,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(content, encoding=encoding)
    try:
        for attempt in range(max_attempts):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == max_attempts - 1:
                    raise
                time.sleep(retry_seconds)
    finally:
        temporary.unlink(missing_ok=True)
