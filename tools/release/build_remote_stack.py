from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from jsonschema import Draft202012Validator

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.state_paths import resolve_state_path


class ReleaseBuildError(RuntimeError):
    """Raised when an offline release cannot be built or verified safely."""


class ReleaseConflictError(ReleaseBuildError):
    """Raised when an existing version has different immutable contents."""


_FORBIDDEN_PARTS = {
    ".git",
    ".codeconvert-state",
    ".pytest_cache",
    "__pycache__",
    "configs",
    "tests",
    "jobs",
    "logs",
    "local-conversion-artifacts",
    "remote-host-controller-jobs",
    "vm-agent-workspaces",
    "credentials",
    "secrets",
}
_FORBIDDEN_NAMES = {
    "registry_collector.py",
    "network_collector.py",
    ".env",
}
_FORBIDDEN_SUFFIXES = (".env", ".key", ".pem", ".pfx", ".p12")
_HASH_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class ArchiveFile:
    source: Path
    destination: str
    normalize_text: bool = False


def _normalized_text_bytes(path: Path) -> bytes:
    content = path.read_bytes()
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return content
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _archive_file_bytes(item: ArchiveFile) -> bytes:
    if item.normalize_text:
        return _normalized_text_bytes(item.source)
    return item.source.read_bytes()


def _sha256_bytes(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseBuildError(f"invalid JSON file: {path}") from exc
    if not isinstance(value, dict):
        raise ReleaseBuildError(f"JSON root must be an object: {path}")
    return value


def _validate_manifest_schema(manifest: Mapping[str, Any]) -> None:
    schema_path = Path(__file__).resolve().parents[2] / "infra" / "remote-stack" / "release-manifest.schema.json"
    schema = _load_json(schema_path)
    errors = sorted(Draft202012Validator(schema).iter_errors(dict(manifest)), key=lambda item: list(item.path))
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.path) or "<root>"
        raise ReleaseBuildError(f"release manifest violates schema at {location}: {first.message}")


def _safe_relative(value: str, *, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value.strip():
        raise ReleaseBuildError(f"{label} must be a non-empty relative path")
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ReleaseBuildError(f"{label} must stay inside its allowed root: {value}")
    return path


def _reject_forbidden(path: PurePosixPath, *, label: str) -> None:
    lowered = tuple(part.lower() for part in path.parts)
    file_name = path.name.lower()
    if (
        any(part in _FORBIDDEN_PARTS for part in lowered)
        or file_name in _FORBIDDEN_NAMES
        or file_name.endswith(_FORBIDDEN_SUFFIXES)
        or "credential" in file_name
        or "secret" in file_name
    ):
        raise ReleaseBuildError(f"forbidden {label} path in release allowlist: {path.as_posix()}")


def _resolve_file(root: Path, relative: PurePosixPath, *, label: str) -> Path:
    resolved_root = root.resolve(strict=True)
    unresolved = resolved_root / Path(*relative.parts)
    cursor = resolved_root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ReleaseBuildError(f"{label} cannot traverse a symlink: {relative.as_posix()}")
    candidate = unresolved.resolve(strict=True)
    try:
        candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise ReleaseBuildError(f"{label} escapes its allowed root: {relative.as_posix()}") from exc
    if not candidate.is_file() or candidate.is_symlink():
        raise ReleaseBuildError(f"{label} must be a regular non-symlink file: {relative.as_posix()}")
    return candidate


def _contract_set_hash(repo_root: Path) -> str:
    contracts_root = repo_root / "packages" / "evaluation-contracts"
    schema_paths = sorted(
        (path for path in contracts_root.rglob("*.schema.json") if path.is_file()),
        key=lambda item: item.relative_to(contracts_root).as_posix(),
    )
    if not schema_paths:
        raise ReleaseBuildError(f"no evaluation contract schemas found in {contracts_root}")
    digest = hashlib.sha256()
    for schema_path in schema_paths:
        relative = schema_path.relative_to(contracts_root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_normalized_text_bytes(schema_path))
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def _source_date_epoch() -> tuple[int, str]:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "0")
    try:
        epoch = int(raw)
        created = datetime.fromtimestamp(epoch, timezone.utc)
    except (ValueError, OverflowError, OSError) as exc:
        raise ReleaseBuildError("SOURCE_DATE_EPOCH must be a valid Unix timestamp") from exc
    return epoch, created.strftime("%Y-%m-%dT%H:%M:%SZ")


def _zip_datetime(epoch: int) -> tuple[int, int, int, int, int, int]:
    created = datetime.fromtimestamp(epoch, timezone.utc)
    if created.year < 1980:
        return (1980, 1, 1, 0, 0, 0)
    if created.year > 2107:
        raise ReleaseBuildError("SOURCE_DATE_EPOCH exceeds the ZIP timestamp range")
    return (created.year, created.month, created.day, created.hour, created.minute, created.second)


def _normalized_distribution(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _locked_requirements(lock_path: Path) -> dict[str, str]:
    requirements: dict[str, str] = {}
    for line_number, raw_line in enumerate(lock_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-") or "==" not in line:
            raise ReleaseBuildError(
                f"offline lock must use exact name==version entries: {lock_path}:{line_number}"
            )
        requirement = line.split(";", 1)[0].strip()
        name, version = (part.strip() for part in requirement.split("==", 1))
        if not name or not version or " " in version:
            raise ReleaseBuildError(f"invalid locked requirement: {lock_path}:{line_number}")
        normalized = _normalized_distribution(name)
        if normalized in requirements and requirements[normalized] != version:
            raise ReleaseBuildError(f"conflicting locked requirement for {name}")
        requirements[normalized] = version
    if not requirements:
        raise ReleaseBuildError(f"offline lock contains no requirements: {lock_path}")
    return requirements


def _wheel_identity(path: Path) -> tuple[str, str]:
    parts = path.name.split("-")
    if len(parts) < 5 or not path.name.endswith(".whl"):
        raise ReleaseBuildError(f"invalid wheel filename in offline dependency root: {path.name}")
    return _normalized_distribution(parts[0]), parts[1]


def _tree_hash(files: Iterable[ArchiveFile], destination_prefix: str) -> str:
    digest = hashlib.sha256()
    prefix = destination_prefix.rstrip("/") + "/"
    for item in sorted(files, key=lambda value: value.destination):
        relative = item.destination.removeprefix(prefix)
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_archive_file_bytes(item))
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def _collect_release_files(repo_root: Path, config: Mapping[str, Any]) -> list[ArchiveFile]:
    raw_files = config.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ReleaseBuildError("release-files.json must contain a non-empty files array")
    collected: list[ArchiveFile] = []
    destinations: set[str] = set()
    for index, raw_entry in enumerate(raw_files):
        if not isinstance(raw_entry, dict) or set(raw_entry) != {"source", "destination"}:
            raise ReleaseBuildError(f"release allowlist entry {index} has an invalid shape")
        source_relative = _safe_relative(raw_entry["source"], label="release source")
        destination_relative = _safe_relative(raw_entry["destination"], label="release destination")
        _reject_forbidden(source_relative, label="source")
        _reject_forbidden(destination_relative, label="destination")
        destination = destination_relative.as_posix()
        if destination in destinations:
            raise ReleaseBuildError(f"duplicate release destination: {destination}")
        destinations.add(destination)
        collected.append(ArchiveFile(
            source=_resolve_file(repo_root, source_relative, label="release source"),
            destination=destination,
            normalize_text=True,
        ))
    return collected


def _collect_dependencies(
    repo_root: Path,
    dependency_root: Path,
    config: Mapping[str, Any],
) -> tuple[list[ArchiveFile], dict[str, Any], dict[str, Any]]:
    dependencies = config.get("dependencies")
    if not isinstance(dependencies, dict):
        raise ReleaseBuildError("release-files.json dependencies must be an object")
    runtime_relative = _safe_relative(dependencies.get("windowsRuntime"), label="Windows runtime")
    runtime_source = _resolve_file(dependency_root, runtime_relative, label="Windows runtime")
    runtime_destination = "dependencies/windows-x64/python-runtime.zip"
    runtime_file = ArchiveFile(runtime_source, runtime_destination)

    raw_wheelhouses = dependencies.get("wheelhouses")
    if not isinstance(raw_wheelhouses, dict) or not raw_wheelhouses:
        raise ReleaseBuildError("release-files.json must define offline wheelhouses")
    archive_files = [runtime_file]
    wheelhouse_manifest: dict[str, Any] = {}
    lock_destinations: set[str] = set()
    for name in sorted(raw_wheelhouses):
        raw_layout = raw_wheelhouses[name]
        if not isinstance(raw_layout, dict) or set(raw_layout) != {"path", "lockFile"}:
            raise ReleaseBuildError(f"wheelhouse {name} has an invalid shape")
        wheelhouse_relative = _safe_relative(raw_layout["path"], label=f"wheelhouse {name}")
        lock_relative = _safe_relative(raw_layout["lockFile"], label=f"wheelhouse {name} lock")
        _reject_forbidden(wheelhouse_relative, label="wheelhouse")
        _reject_forbidden(lock_relative, label="lock")
        lock_source = _resolve_file(repo_root, lock_relative, label=f"wheelhouse {name} lock")
        locked = _locked_requirements(lock_source)
        dependency_root_resolved = dependency_root.resolve(strict=True)
        wheelhouse_unresolved = dependency_root_resolved / Path(*wheelhouse_relative.parts)
        cursor = dependency_root_resolved
        for part in wheelhouse_relative.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ReleaseBuildError(f"wheelhouse {name} cannot traverse a symlink")
        wheelhouse_root = wheelhouse_unresolved.resolve(strict=True)
        try:
            wheelhouse_root.relative_to(dependency_root_resolved)
        except ValueError as exc:
            raise ReleaseBuildError(f"wheelhouse {name} escapes dependency root") from exc
        if not wheelhouse_root.is_dir():
            raise ReleaseBuildError(f"wheelhouse directory is missing or unsafe: {wheelhouse_relative}")
        wheel_paths = sorted(wheelhouse_root.glob("*.whl"), key=lambda item: item.name.lower())
        if not wheel_paths:
            missing = ", ".join(
                f"{distribution}=={version}" for distribution, version in sorted(locked.items())
            )
            raise ReleaseBuildError(f"wheelhouse {name} is missing locked wheels: {missing}")
        available: dict[str, set[str]] = {}
        wheel_files: list[ArchiveFile] = []
        prefix = f"dependencies/wheelhouses/{name}"
        for wheel_path in wheel_paths:
            if wheel_path.is_symlink() or not wheel_path.is_file():
                raise ReleaseBuildError(f"wheelhouse {name} contains an unsafe wheel")
            distribution, version = _wheel_identity(wheel_path)
            available.setdefault(distribution, set()).add(version)
            wheel_file = ArchiveFile(wheel_path, f"{prefix}/{wheel_path.name}")
            wheel_files.append(wheel_file)
            archive_files.append(wheel_file)
        missing = [
            f"{distribution}=={version}"
            for distribution, version in sorted(locked.items())
            if version not in available.get(distribution, set())
        ]
        if missing:
            raise ReleaseBuildError(
                f"wheelhouse {name} is missing locked wheels: {', '.join(missing)}"
            )
        unexpected = [
            f"{distribution}=={version}"
            for distribution, versions in sorted(available.items())
            for version in sorted(versions)
            if locked.get(distribution) != version
        ]
        if unexpected:
            raise ReleaseBuildError(
                f"wheelhouse {name} contains wheels outside its lock: {', '.join(unexpected)}"
            )
        lock_destination = f"dependencies/locks/{lock_relative.name}"
        if lock_destination not in lock_destinations:
            archive_files.append(ArchiveFile(lock_source, lock_destination, normalize_text=True))
            lock_destinations.add(lock_destination)
        wheelhouse_manifest[name] = {
            "path": prefix,
            "lockPath": lock_destination,
            "sha256": _tree_hash(wheel_files, prefix),
            "fileCount": len(wheel_files),
        }

    runtime_manifest = {
        "path": runtime_destination,
        "sha256": _sha256_file(runtime_source),
        "size": runtime_source.stat().st_size,
    }
    return archive_files, runtime_manifest, wheelhouse_manifest


def _validate_role_entrypoints(config: Mapping[str, Any], files: list[ArchiveFile]) -> dict[str, str]:
    raw = config.get("roleEntrypoints")
    required = {"controller", "agentWindows", "agentLinux", "agentMacos"}
    if not isinstance(raw, dict) or set(raw) != required:
        raise ReleaseBuildError("roleEntrypoints must define controller and all three Agent roles")
    destinations = {item.destination for item in files}
    entrypoints: dict[str, str] = {}
    for role in sorted(required):
        entrypoint = _safe_relative(raw[role], label=f"{role} entrypoint").as_posix()
        if entrypoint not in destinations:
            raise ReleaseBuildError(f"role entrypoint is not in the release allowlist: {entrypoint}")
        entrypoints[role] = entrypoint
    return entrypoints


def _manifest(
    *,
    repo_root: Path,
    release_version: str,
    created_at: str,
    files: list[ArchiveFile],
    runtime_manifest: Mapping[str, Any],
    wheelhouses: Mapping[str, Any],
    role_entrypoints: Mapping[str, str],
) -> dict[str, Any]:
    file_entries = [
        {
            "path": item.destination,
            "sha256": _sha256_bytes(_archive_file_bytes(item)),
            "size": len(_archive_file_bytes(item)),
        }
        for item in sorted(files, key=lambda value: value.destination)
    ]
    base: dict[str, Any] = {
        "schemaVersion": "1.0",
        "releaseVersion": release_version,
        "createdAt": created_at,
        "contractSetHash": _contract_set_hash(repo_root),
        "pythonCompatibility": ">=3.11,<3.13",
        "targetPlatforms": ["windows-x64", "linux-x64", "macos-x64"],
        "roleEntrypoints": dict(sorted(role_entrypoints.items())),
        "files": file_entries,
        "wheelhouses": dict(sorted(wheelhouses.items())),
        "windowsRuntime": dict(runtime_manifest),
    }
    base["manifestHash"] = _sha256_bytes(_canonical_json(base))
    _validate_manifest_schema(base)
    return base


def _write_archive(
    archive_path: Path,
    archive_root: str,
    files: list[ArchiveFile],
    manifest: Mapping[str, Any],
    epoch: int,
) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = archive_path.with_name(f".{archive_path.name}.{os.getpid()}.tmp")
    if temporary.exists():
        temporary.unlink()
    timestamp = _zip_datetime(epoch)
    entries = [
        (f"{archive_root}/{item.destination}", _archive_file_bytes(item))
        for item in files
    ]
    entries.append((
        f"{archive_root}/release-manifest.json",
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n",
    ))
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, content in sorted(entries):
                info = zipfile.ZipInfo(name, date_time=timestamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                mode = 0o755 if name.endswith(".sh") else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                info.create_system = 3
                archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        os.replace(temporary, archive_path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _manifest_from_archive(archive: zipfile.ZipFile) -> tuple[str, dict[str, Any]]:
    manifest_names = [name for name in archive.namelist() if name.endswith("/release-manifest.json")]
    if len(manifest_names) != 1:
        raise ReleaseBuildError("archive hash verification failed: release manifest is missing or duplicated")
    manifest_name = manifest_names[0]
    try:
        manifest = json.loads(archive.read(manifest_name).decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseBuildError("archive hash verification failed: invalid release manifest") from exc
    if not isinstance(manifest, dict):
        raise ReleaseBuildError("archive hash verification failed: release manifest must be an object")
    _validate_manifest_schema(manifest)
    return manifest_name.rsplit("/", 1)[0], manifest


def verify_remote_stack(archive_path: Path) -> dict[str, Any]:
    archive_path = Path(archive_path).resolve(strict=True)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ReleaseBuildError("archive hash verification failed: duplicate paths")
            for name in names:
                member = PurePosixPath(name.replace("\\", "/"))
                if member.is_absolute() or any(part in {"", ".", ".."} for part in member.parts):
                    raise ReleaseBuildError("archive hash verification failed: unsafe member path")
            archive_root, manifest = _manifest_from_archive(archive)
            expected_root = f"codeconvert-remote-stack-{manifest.get('releaseVersion', '')}"
            if archive_root != expected_root:
                raise ReleaseBuildError("archive hash verification failed: release root mismatch")
            manifest_hash = manifest.get("manifestHash")
            unsigned = {key: value for key, value in manifest.items() if key != "manifestHash"}
            if not isinstance(manifest_hash, str) or manifest_hash != _sha256_bytes(_canonical_json(unsigned)):
                raise ReleaseBuildError("release manifest hash mismatch")
            raw_files = manifest.get("files")
            if not isinstance(raw_files, list):
                raise ReleaseBuildError("release manifest files must be an array")
            expected_names = {f"{archive_root}/release-manifest.json"}
            for entry in raw_files:
                if not isinstance(entry, dict):
                    raise ReleaseBuildError("release manifest file entry is invalid")
                relative = _safe_relative(entry.get("path"), label="manifest file").as_posix()
                expected_hash = entry.get("sha256")
                expected_size = entry.get("size")
                if not isinstance(expected_hash, str) or not _HASH_PATTERN.fullmatch(expected_hash):
                    raise ReleaseBuildError(f"release file hash is invalid: {relative}")
                name = f"{archive_root}/{relative}"
                try:
                    content = archive.read(name)
                except KeyError as exc:
                    raise ReleaseBuildError(f"release file hash verification failed; missing: {relative}") from exc
                if _sha256_bytes(content) != expected_hash or len(content) != expected_size:
                    raise ReleaseBuildError(f"release file hash mismatch: {relative}")
                expected_names.add(name)
            if set(names) != expected_names:
                raise ReleaseBuildError("archive hash verification failed: unmanifested file present")
            return manifest
    except zipfile.BadZipFile as exc:
        raise ReleaseBuildError(f"invalid remote stack ZIP: {archive_path}") from exc


def build_remote_stack(
    *,
    repo_root: Path,
    output_dir: Path,
    release_version: str,
    dependency_root: Path,
) -> Path:
    repo_root = Path(repo_root).resolve(strict=True)
    dependency_root = Path(dependency_root).resolve(strict=True)
    output_dir = Path(output_dir).resolve()
    if not _VERSION_PATTERN.fullmatch(release_version):
        raise ReleaseBuildError("release version must be a semantic version")
    config_path = repo_root / "infra" / "remote-stack" / "release-files.json"
    config = _load_json(config_path)
    if config.get("schemaVersion") != "1.0":
        raise ReleaseBuildError("unsupported release-files schemaVersion")
    source_files = _collect_release_files(repo_root, config)
    dependency_files, runtime_manifest, wheelhouses = _collect_dependencies(
        repo_root, dependency_root, config
    )
    files = source_files + dependency_files
    destinations = [item.destination for item in files]
    if len(destinations) != len(set(destinations)):
        raise ReleaseBuildError("release inputs contain duplicate destinations")
    role_entrypoints = _validate_role_entrypoints(config, files)
    epoch, created_at = _source_date_epoch()
    manifest = _manifest(
        repo_root=repo_root,
        release_version=release_version,
        created_at=created_at,
        files=files,
        runtime_manifest=runtime_manifest,
        wheelhouses=wheelhouses,
        role_entrypoints=role_entrypoints,
    )
    archive_root = f"codeconvert-remote-stack-{release_version}"
    archive_path = output_dir / f"{archive_root}-windows-linux-macos-x64.zip"
    if archive_path.exists():
        existing = verify_remote_stack(archive_path)
        if existing.get("manifestHash") != manifest["manifestHash"]:
            raise ReleaseConflictError(
                f"same release version has a different manifest: {release_version}"
            )
        _write_checksum(archive_path)
        return archive_path
    _write_archive(archive_path, archive_root, files, manifest, epoch)
    verified = verify_remote_stack(archive_path)
    if verified.get("manifestHash") != manifest["manifestHash"]:
        raise ReleaseBuildError("newly written release manifest hash mismatch")
    _write_checksum(archive_path)
    return archive_path


def _write_checksum(archive_path: Path) -> None:
    checksum_path = archive_path.with_suffix(archive_path.suffix + ".sha256")
    checksum_path.write_text(
        f"{_sha256_file(archive_path).removeprefix('sha256:')}  {archive_path.name}\n",
        encoding="ascii",
    )


def _parser() -> argparse.ArgumentParser:
    repo_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Build or verify the offline CodeConvert remote stack")
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--repo-root", type=Path, default=repo_root)
    parser.add_argument(
        "--output-dir", type=Path, default=resolve_state_path(repo_root, "releases")
    )
    parser.add_argument("--release-version")
    parser.add_argument(
        "--dependency-root",
        type=Path,
        default=resolve_state_path(repo_root, "cache", "release-deps"),
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.verify:
        manifest = verify_remote_stack(args.verify)
        print(json.dumps({
            "archive": str(args.verify.resolve()),
            "releaseVersion": manifest["releaseVersion"],
            "manifestHash": manifest["manifestHash"],
            "contractSetHash": manifest["contractSetHash"],
        }, ensure_ascii=False, sort_keys=True))
        return 0
    if not args.release_version:
        raise SystemExit("--release-version is required for build")
    archive = build_remote_stack(
        repo_root=args.repo_root,
        output_dir=args.output_dir,
        release_version=args.release_version,
        dependency_root=args.dependency_root,
    )
    print(archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
