from __future__ import annotations

import pytest

from vm_agent.app.filesystem_collector import (
    EvidenceLimitExceeded,
    diff_snapshots,
    snapshot_workspace,
)


def test_workspace_diff_reports_create_modify_delete_and_rename(tmp_path):
    (tmp_path / "modified.txt").write_text("before", encoding="utf-8")
    (tmp_path / "deleted.txt").write_text("deleted", encoding="utf-8")
    (tmp_path / "old-name.txt").write_text("same-content", encoding="utf-8")
    before = snapshot_workspace(tmp_path, include=["**/*"], exclude=[])

    (tmp_path / "modified.txt").write_text("after", encoding="utf-8")
    (tmp_path / "deleted.txt").unlink()
    (tmp_path / "old-name.txt").rename(tmp_path / "new-name.txt")
    (tmp_path / "created.json").write_text('{"ok": true}', encoding="utf-8")
    after = snapshot_workspace(tmp_path, include=["**/*"], exclude=[])

    events = diff_snapshots(before, after)
    by_type = {event["eventType"]: event for event in events}

    assert by_type["filesystem.created"]["data"]["relativePath"] == "created.json"
    assert by_type["filesystem.modified"]["data"]["relativePath"] == "modified.txt"
    assert by_type["filesystem.deleted"]["data"]["relativePath"] == "deleted.txt"
    assert by_type["filesystem.renamed"]["data"]["previousRelativePath"] == "old-name.txt"
    assert by_type["filesystem.renamed"]["data"]["relativePath"] == "new-name.txt"


def test_workspace_snapshot_applies_include_exclude_and_never_exposes_root(tmp_path):
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "result.txt").write_text("result", encoding="utf-8")
    (tmp_path / "output" / "debug.log").write_text("debug", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("ignored", encoding="utf-8")

    snapshot = snapshot_workspace(
        tmp_path,
        include=["output/**"],
        exclude=["output/**/*.log", "output/*.log"],
    )

    assert list(snapshot) == ["output/result.txt"]
    assert str(tmp_path) not in repr(snapshot)


def test_unchanged_workspace_has_observed_empty_event_list(tmp_path):
    (tmp_path / "input.txt").write_text("stable", encoding="utf-8")
    before = snapshot_workspace(tmp_path, include=["**/*"], exclude=[])
    after = snapshot_workspace(tmp_path, include=["**/*"], exclude=[])

    assert diff_snapshots(before, after) == []


def test_workspace_snapshot_rejects_file_over_configured_limit(tmp_path):
    (tmp_path / "large.bin").write_bytes(b"x" * 17)

    with pytest.raises(EvidenceLimitExceeded, match="max_file_bytes"):
        snapshot_workspace(
            tmp_path,
            max_observed_files=10,
            max_file_bytes=16,
            max_snapshot_bytes=100,
        )


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        ({"max_observed_files": 1, "max_file_bytes": 10, "max_snapshot_bytes": 20},
         "max_observed_files"),
        ({"max_observed_files": 3, "max_file_bytes": 10, "max_snapshot_bytes": 7},
         "max_snapshot_bytes"),
    ],
)
def test_workspace_snapshot_rejects_incomplete_count_or_total(tmp_path, limits, expected):
    (tmp_path / "a.txt").write_bytes(b"a" * 4)
    (tmp_path / "b.txt").write_bytes(b"b" * 4)

    with pytest.raises(EvidenceLimitExceeded, match=expected):
        snapshot_workspace(tmp_path, **limits)
