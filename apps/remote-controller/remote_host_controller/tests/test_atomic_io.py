from __future__ import annotations

import os

import pytest

from remote_host_controller.app.core.atomic_io import atomic_write_text


def test_atomic_write_retries_a_transient_windows_file_lock(tmp_path, monkeypatch):
    destination = tmp_path / "state.json"
    real_replace = os.replace
    attempts = 0

    def replace_with_transient_lock(source, target):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("temporarily locked")
        real_replace(source, target)

    monkeypatch.setattr("remote_host_controller.app.core.atomic_io.os.replace", replace_with_transient_lock)

    atomic_write_text(destination, '{"status":"READY"}', retry_seconds=0)

    assert attempts == 2
    assert destination.read_text(encoding="utf-8") == '{"status":"READY"}'
    assert list(tmp_path.glob("*.tmp")) == []


def test_atomic_write_cleans_unique_temporary_file_after_permanent_lock(tmp_path, monkeypatch):
    destination = tmp_path / "state.json"
    monkeypatch.setattr(
        "remote_host_controller.app.core.atomic_io.os.replace",
        lambda *_: (_ for _ in ()).throw(PermissionError("locked")),
    )

    with pytest.raises(PermissionError, match="locked"):
        atomic_write_text(destination, "content", max_attempts=2, retry_seconds=0)

    assert not destination.exists()
    assert list(tmp_path.glob("*.tmp")) == []
