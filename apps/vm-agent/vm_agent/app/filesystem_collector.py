from __future__ import annotations

import fnmatch
import hashlib
import json
from pathlib import Path
from typing import Any


class EvidenceLimitExceeded(ValueError):
    pass


def snapshot_workspace(
    workspace: Path,
    *,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    max_observed_files: int = 4096,
    max_file_bytes: int = 16 * 1024 * 1024,
    max_snapshot_bytes: int = 64 * 1024 * 1024,
) -> dict[str, dict[str, Any]]:
    root = workspace.resolve()
    includes = include or ["**/*"]
    excludes = exclude or []
    snapshot: dict[str, dict[str, Any]] = {}
    total_bytes = 0

    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        relative = path.relative_to(root).as_posix()
        if not _matches_any(relative, includes) or _matches_any(relative, excludes):
            continue
        if path.is_symlink():
            raise ValueError(f"filesystem evidence does not follow symbolic links: {relative}")
        if len(snapshot) >= max_observed_files:
            raise EvidenceLimitExceeded(
                f"filesystem evidence exceeded max_observed_files={max_observed_files}"
            )
        size = path.stat().st_size
        if size > max_file_bytes:
            raise EvidenceLimitExceeded(
                f"filesystem evidence file {relative} exceeded max_file_bytes={max_file_bytes}"
            )
        if total_bytes + size > max_snapshot_bytes:
            raise EvidenceLimitExceeded(
                f"filesystem evidence exceeded max_snapshot_bytes={max_snapshot_bytes}"
            )
        content = path.read_bytes()
        if len(content) > max_file_bytes:
            raise EvidenceLimitExceeded(
                f"filesystem evidence file {relative} exceeded max_file_bytes={max_file_bytes}"
            )
        total_bytes += len(content)
        if total_bytes > max_snapshot_bytes:
            raise EvidenceLimitExceeded(
                f"filesystem evidence exceeded max_snapshot_bytes={max_snapshot_bytes}"
            )
        snapshot[relative] = {
            "objectType": "file",
            "size": len(content),
            "digest": f"sha256:{hashlib.sha256(content).hexdigest()}",
            "contentKind": _content_kind(path),
            "structuredSummary": _structured_summary(path, content),
        }
    return snapshot


def diff_snapshots(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    deleted = set(before) - set(after)
    created = set(after) - set(before)
    modified = {
        path for path in set(before) & set(after)
        if before[path]["digest"] != after[path]["digest"]
    }

    rename_pairs: list[tuple[str, str]] = []
    for old_path in sorted(deleted):
        matches = [
            new_path for new_path in sorted(created)
            if before[old_path]["digest"] == after[new_path]["digest"]
            and before[old_path]["size"] == after[new_path]["size"]
        ]
        if len(matches) == 1:
            new_path = matches[0]
            rename_pairs.append((old_path, new_path))
            created.remove(new_path)
            deleted.remove(old_path)

    raw_events: list[tuple[str, dict[str, Any]]] = []
    for old_path, new_path in rename_pairs:
        raw_events.append(("filesystem.renamed", _event_data(
            new_path,
            before=before[old_path],
            after=after[new_path],
            previous_path=old_path,
        )))
    for path in sorted(created):
        raw_events.append(("filesystem.created", _event_data(path, before=None, after=after[path])))
    for path in sorted(modified):
        raw_events.append(("filesystem.modified", _event_data(path, before=before[path], after=after[path])))
    for path in sorted(deleted):
        raw_events.append(("filesystem.deleted", _event_data(path, before=before[path], after=None)))

    return [
        {
            "eventType": event_type,
            "sequence": sequence,
            "timestampOffsetMs": 0,
            "data": data,
        }
        for sequence, (event_type, data) in enumerate(raw_events)
    ]


def _event_data(
    relative_path: str,
    *,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    previous_path: str | None = None,
) -> dict[str, Any]:
    current = after or before or {}
    data = {
        "relativePath": relative_path,
        "objectType": current.get("objectType", "file"),
        "sizeBefore": before.get("size") if before else None,
        "sizeAfter": after.get("size") if after else None,
        "digestBefore": before.get("digest") if before else None,
        "digestAfter": after.get("digest") if after else None,
        "contentKind": current.get("contentKind", "binary"),
        "structuredSummary": current.get("structuredSummary"),
    }
    if previous_path is not None:
        data["previousRelativePath"] = previous_path
    return data


def _matches_any(path: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        normalized = pattern.replace("\\", "/")
        if fnmatch.fnmatchcase(path, normalized):
            return True
        if normalized.startswith("**/") and fnmatch.fnmatchcase(path, normalized[3:]):
            return True
    return False


def _content_kind(path: Path) -> str:
    if path.suffix.lower() == ".json":
        return "json"
    if path.suffix.lower() in {".txt", ".log", ".csv", ".xml", ".yaml", ".yml"}:
        return "text"
    return "binary"


def _structured_summary(path: Path, content: bytes) -> dict[str, Any] | None:
    if path.suffix.lower() != ".json" or len(content) > 1024 * 1024:
        return None
    try:
        value = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(value, dict):
        return {"type": "object", "keys": sorted(str(key) for key in value)[:128]}
    if isinstance(value, list):
        return {"type": "array", "length": len(value)}
    return {"type": type(value).__name__}
