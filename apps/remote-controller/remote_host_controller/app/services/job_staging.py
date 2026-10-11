from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from remote_host_controller.app.core.atomic_io import atomic_write_text


STAGING_MANIFEST_NAME = "staging-manifest.json"
_STAGING_ROOT_FILES = (
    "comparison_manifest.json",
    "input_profile.json",
    "metadata.json",
    "request.json",
)


class StagingIntegrityError(RuntimeError):
    """Raised when immutable Controller job staging is missing or changed."""


def create_staging_manifest(job_dir: Path) -> dict[str, Any]:
    root = _job_root(job_dir)
    manifest = _build_manifest(root)
    atomic_write_text(
        root / STAGING_MANIFEST_NAME,
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
    )
    return manifest


def load_staging_manifest(job_dir: Path) -> dict[str, Any]:
    path = _job_root(job_dir) / STAGING_MANIFEST_NAME
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StagingIntegrityError(f"staging manifest is unreadable: {exc}") from exc
    if not isinstance(value, dict):
        raise StagingIntegrityError("staging manifest must be an object")
    return value


def verify_staging_manifest(
    job_dir: Path,
    manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    root = _job_root(job_dir)
    recorded = dict(manifest) if manifest is not None else load_staging_manifest(root)
    current = _build_manifest(root)
    if recorded != current:
        raise StagingIntegrityError("staging manifest mismatch")
    return current


def role_staging_hash(manifest: Mapping[str, Any], run_role: str) -> str:
    if run_role not in {"source", "target"}:
        raise StagingIntegrityError(f"unsupported staging role: {run_role}")
    roles = manifest.get("roles")
    role = roles.get(run_role) if isinstance(roles, Mapping) else None
    digest = role.get("artifactHash") if isinstance(role, Mapping) else None
    if (
        not isinstance(digest, str)
        or not digest.startswith("sha256:")
        or len(digest) != 71
    ):
        raise StagingIntegrityError(f"staging manifest has no valid {run_role} hash")
    return digest


def artifact_tree_hash(root: Path) -> str:
    tree_root = Path(root)
    digest = hashlib.sha256()
    if tree_root.is_dir():
        for path in _walk_regular_files(tree_root):
            relative = path.relative_to(tree_root).as_posix().encode("utf-8")
            content = path.read_bytes()
            digest.update(len(relative).to_bytes(4, "big"))
            digest.update(relative)
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
    return f"sha256:{digest.hexdigest()}"


def _build_manifest(root: Path) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    source_only = (root / "source_preflight_manifest.json").is_file()
    root_files = ("source_preflight_manifest.json", *_STAGING_ROOT_FILES[1:]) if source_only else _STAGING_ROOT_FILES
    for relative in root_files:
        path = root / relative
        _require_regular_file(path, owner=relative)
        files.append(_file_record(root, path))
    for relative in ("classification.json", "batch-authorization.json"):
        path = root / relative
        if path.exists():
            _require_regular_file(path, owner=relative)
            files.append(_file_record(root, path))

    workdir = root / "workdir"
    if not workdir.is_dir() or _is_link_or_reparse(workdir):
        raise StagingIntegrityError("staging workdir is missing or unsafe")
    workdir_files = _walk_regular_files(workdir)
    files.extend(_file_record(root, path) for path in workdir_files)
    files.sort(key=lambda item: item["path"])

    roles: dict[str, dict[str, Any]] = {}
    for role in (("source",) if source_only else ("source", "target")):
        role_root = workdir / role
        if not role_root.is_dir() or _is_link_or_reparse(role_root):
            raise StagingIntegrityError(f"staging role directory is missing: {role}")
        roles[role] = {"artifactHash": artifact_tree_hash(role_root)}

    unsigned = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-job-staging-manifest",
        "files": files,
        "roles": roles,
    }
    canonical = json.dumps(
        unsigned,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return {
        **unsigned,
        "stagingHash": f"sha256:{hashlib.sha256(canonical).hexdigest()}",
    }


def _job_root(job_dir: Path) -> Path:
    root = Path(job_dir)
    if not root.is_dir() or _is_link_or_reparse(root):
        raise StagingIntegrityError("job staging root is missing or unsafe")
    return root.resolve()


def _walk_regular_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for current, directories, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in directories:
            directory = current_path / name
            if _is_link_or_reparse(directory):
                raise StagingIntegrityError(
                    f"staging contains an unsafe link: {directory.relative_to(root).as_posix()}"
                )
        for name in names:
            path = current_path / name
            _require_regular_file(path, owner=path.relative_to(root).as_posix())
            files.append(path)
    return sorted(files, key=lambda path: path.relative_to(root).as_posix())


def _require_regular_file(path: Path, *, owner: str) -> None:
    if _is_link_or_reparse(path) or not path.is_file():
        raise StagingIntegrityError(f"staging file is missing or unsafe: {owner}")


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        attributes = path.lstat().st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _file_record(root: Path, path: Path) -> dict[str, Any]:
    content = path.read_bytes()
    return {
        "path": path.relative_to(root).as_posix(),
        "sizeBytes": len(content),
        "sha256": f"sha256:{hashlib.sha256(content).hexdigest()}",
    }
