from __future__ import annotations

import json
import os
import stat
import uuid
import argparse
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any


class InstallPlanError(RuntimeError):
    """Base error for conservative legacy-deployment planning."""


class UnsafeInstallPathError(InstallPlanError):
    """Raised when a candidate or delete target crosses a safety boundary."""


class Ownership(StrEnum):
    OWNED_PROGRAM = "owned-program"
    OWNED_RUNTIME = "owned-runtime"
    OWNED_WORKSPACE = "owned-workspace"
    PRESERVE_EVIDENCE = "preserve-evidence"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CandidateEntry:
    path: str
    ownership: Ownership
    reason: str


@dataclass(frozen=True)
class LegacyEntryOverride:
    path: str
    kind: str
    ownership: Ownership


@dataclass(frozen=True)
class Candidate:
    path: str
    role: str
    ownership: Ownership
    verified: bool
    verification_source: str | None
    release_version: str | None
    entries: tuple[CandidateEntry, ...]
    issues: tuple[str, ...]


@dataclass(frozen=True)
class InstallPlan:
    schemaVersion: str
    role: str
    createdAt: str
    purgeAgentWorkspaces: bool
    candidateRoots: list[str]
    delete: list[str]
    backup: list[str]
    preserve: list[str]
    unknown: list[str]
    candidates: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_ROLES = {"controller", "agent-windows", "agent-linux"}
_FINGERPRINT_FILES = (".codeconvert-deployment.json", "install-receipt.json")
_PROGRAM_DIRECTORIES = {
    "app",
    "remote_host_controller",
    "vm_agent",
    "evaluation_core",
    "codeconvert_inspect_ext",
    "contracts",
    "installer",
    "lib",
    "scripts",
    "releases",
}
_RUNTIME_DIRECTORIES = {
    "runtime",
    "python",
    "venv",
    ".venv",
    "wheelhouse",
    "wheelhouses",
    "wheels",
    "site-packages",
}
_CACHE_DIRECTORIES = {
    "cache",
    "caches",
    "__pycache__",
    ".pytest_cache",
    "staging",
    "tmp",
    "temp",
    "locks",
    ".locks",
}
_WORKSPACE_DIRECTORIES = {"workspace", "workspaces", "vm-agent-workspaces"}
_PRESERVE_DIRECTORIES = {
    "jobs",
    "remote-host-controller-jobs",
    "evidence",
    "reports",
    "logs",
    "controller-logs",
    "backups",
    "backup",
    "config",
}
_PROGRAM_FILES = {
    "serve.py",
    "pyproject.toml",
    "requirements.txt",
    "requirements.lock",
    "start-controller.ps1",
    "start-agent.ps1",
    "start-agent.sh",
    "scheduled-task.xml",
    "codeconvert-agent.service",
    "codeconvert-vm-agent.service",
}
_SENSITIVE_KEY_PARTS = ("token", "password", "secret", "credential", "api_key", "apikey", "authorization")


def _workspace_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise UnsafeInstallPathError(f"cannot inspect candidate path: {path}") from exc
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return path.is_symlink() or bool(attributes & reparse_flag)


def _resolved_roots(roots: Sequence[Path]) -> list[Path]:
    if not roots:
        raise UnsafeInstallPathError("at least one allowed root is required")
    resolved: list[Path] = []
    for root in roots:
        value = Path(root)
        if not value.exists() or not value.is_dir() or _is_reparse_or_symlink(value):
            raise UnsafeInstallPathError(f"allowed root is missing or unsafe: {value}")
        resolved.append(value.resolve(strict=True))
    return resolved


def _assert_safe_candidate(
    candidate: Path,
    *,
    allowed_roots: Sequence[Path],
    home_directory: Path,
    workspace_root: Path,
) -> Path:
    raw = Path(candidate)
    if not raw.exists():
        raise FileNotFoundError(raw)
    if not raw.is_dir() or _is_reparse_or_symlink(raw):
        raise UnsafeInstallPathError(f"candidate is not a regular directory or is a link/reparse point: {raw}")
    resolved = raw.resolve(strict=True)
    filesystem_root = Path(resolved.anchor).resolve()
    protected = {
        filesystem_root,
        Path(home_directory).resolve(),
        Path(workspace_root).resolve(),
    }
    if resolved in protected:
        raise UnsafeInstallPathError(f"candidate is a protected broad path: {resolved}")
    inside_allowed_root = False
    for allowed in allowed_roots:
        try:
            relative = resolved.relative_to(allowed)
        except ValueError:
            continue
        if relative.parts:
            cursor = allowed
            for part in relative.parts:
                cursor = cursor / part
                if _is_reparse_or_symlink(cursor):
                    raise UnsafeInstallPathError(
                        f"candidate path traverses a link/reparse point: {cursor}"
                    )
            inside_allowed_root = True
            break
    if not inside_allowed_root:
        raise UnsafeInstallPathError(f"candidate is outside all role allowed roots: {resolved}")
    return resolved


def _valid_fingerprint(path: Path, role: str) -> tuple[str | None, str | None, list[str]]:
    issues: list[str] = []
    for name in _FINGERPRINT_FILES:
        fingerprint_path = path / name
        if not fingerprint_path.exists():
            continue
        if not fingerprint_path.is_file() or _is_reparse_or_symlink(fingerprint_path):
            issues.append(f"unsafe fingerprint: {name}")
            continue
        try:
            value = json.loads(fingerprint_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            issues.append(f"invalid fingerprint JSON: {name}")
            continue
        if not isinstance(value, dict):
            issues.append(f"invalid fingerprint object: {name}")
            continue
        install_root = value.get("installRoot")
        release_version = value.get("releaseVersion")
        valid = (
            value.get("schemaVersion") == "1.0"
            and value.get("product") == "codeconvert-remote-stack"
            and value.get("role") == role
            and isinstance(install_root, str)
            and Path(install_root).resolve() == path
            and isinstance(release_version, str)
            and bool(release_version.strip())
        )
        if valid:
            return name, release_version, issues
        issues.append(f"fingerprint identity mismatch: {name}")
    return None, None, issues


def _signature_relative(value: Any, *, label: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise InstallPlanError(f"{label} must be a non-empty relative path")
    normalized = value.replace("\\", "/")
    parts = normalized.split("/")
    if normalized.startswith("/") or any(part in {"", ".", ".."} for part in parts) or ":" in parts[0]:
        raise InstallPlanError(f"{label} must stay inside the legacy candidate")
    return Path(*parts)


def _valid_legacy_structure(
    path: Path,
    signature: Mapping[str, Any],
) -> tuple[bool, str | None, list[str]]:
    release_version = signature.get("releaseVersion")
    required_directories = signature.get("requiredDirectories")
    required_files = signature.get("requiredFiles")
    if (
        not isinstance(release_version, str)
        or not release_version.strip()
        or not isinstance(required_directories, list)
        or len(required_directories) < 2
        or not isinstance(required_files, list)
        or not required_files
    ):
        return False, None, ["legacy structural signature has an invalid shape"]

    issues: list[str] = []
    for raw, expected_directory in [
        *((item, True) for item in required_directories),
        *((item, False) for item in required_files),
    ]:
        try:
            relative = _signature_relative(raw, label="legacy structural marker")
        except InstallPlanError as exc:
            issues.append(str(exc))
            continue
        marker = path / relative
        cursor = path
        unsafe = False
        for part in relative.parts:
            cursor = cursor / part
            if cursor.exists() and _is_reparse_or_symlink(cursor):
                issues.append(f"unsafe legacy structural marker: {relative}")
                unsafe = True
                break
        if unsafe:
            continue
        if expected_directory and not marker.is_dir():
            issues.append(f"missing required legacy directory: {relative}")
        elif not expected_directory and not marker.is_file():
            issues.append(f"missing required legacy file: {relative}")
    return not issues, release_version if not issues else None, issues


def _matching_legacy_signature(
    path: Path,
    signatures: Mapping[Path | str, Mapping[str, Any]] | None,
) -> Mapping[str, Any] | None:
    if not signatures:
        return None
    identity = os.path.normcase(str(path.resolve(strict=True)))
    for raw_path, signature in signatures.items():
        candidate = Path(raw_path)
        if not candidate.exists():
            continue
        if os.path.normcase(str(candidate.resolve(strict=True))) == identity:
            return signature
    return None


def _parse_legacy_entry_overrides(
    signature: Mapping[str, Any],
) -> dict[str, LegacyEntryOverride]:
    raw_overrides = signature.get("entryOverrides", [])
    if not isinstance(raw_overrides, list):
        raise InstallPlanError("legacy entry overrides must be a list")
    overrides: dict[str, LegacyEntryOverride] = {}
    identities: set[str] = set()
    for raw in raw_overrides:
        if not isinstance(raw, Mapping) or set(raw) != {"path", "kind", "ownership"}:
            raise InstallPlanError(
                "legacy entry override must define only path, kind, and ownership"
            )
        raw_path = raw["path"]
        relative = _signature_relative(raw_path, label="legacy entry override")
        if not isinstance(raw_path, str) or len(relative.parts) != 1 or any(
            separator in raw_path for separator in ("/", "\\")
        ):
            raise InstallPlanError(
                f"legacy entry override must be a direct child: {raw_path!r}"
            )
        kind = raw["kind"]
        if not isinstance(kind, str) or kind not in {"file", "directory"}:
            raise InstallPlanError(
                f"legacy entry override has an invalid kind: {raw_path!r}"
            )
        try:
            ownership = Ownership(raw["ownership"])
        except (TypeError, ValueError) as exc:
            raise InstallPlanError(
                f"legacy entry override has an invalid ownership: {raw_path!r}"
            ) from exc
        if ownership is Ownership.UNKNOWN:
            raise InstallPlanError(
                f"legacy entry override cannot authorize unknown ownership: {raw_path!r}"
            )
        identity = os.path.normcase(str(relative))
        if identity in identities:
            raise InstallPlanError(f"duplicate legacy entry override: {raw_path!r}")
        identities.add(identity)
        override = LegacyEntryOverride(
            path=str(relative),
            kind=kind,
            ownership=ownership,
        )
        overrides[override.path] = override
    return overrides


def _entry_ownership(
    path: Path,
    *,
    legacy_overrides: Mapping[str, LegacyEntryOverride] | None = None,
) -> CandidateEntry:
    if legacy_overrides is not None and path.name in legacy_overrides:
        override = legacy_overrides[path.name]
        type_matches = (
            override.kind == "file" and path.is_file()
        ) or (
            override.kind == "directory" and path.is_dir()
        )
        if not type_matches:
            return CandidateEntry(
                str(path), Ownership.UNKNOWN, "legacy structural profile type mismatch"
            )
        return CandidateEntry(
            str(path), override.ownership, "exact legacy structural profile override"
        )
    name = path.name.lower()
    if path.is_dir():
        if name in _PROGRAM_DIRECTORIES:
            return CandidateEntry(str(path), Ownership.OWNED_PROGRAM, "known role program directory")
        if name in _RUNTIME_DIRECTORIES or name in _CACHE_DIRECTORIES:
            return CandidateEntry(str(path), Ownership.OWNED_RUNTIME, "known runtime/cache directory")
        if name in _WORKSPACE_DIRECTORIES:
            return CandidateEntry(str(path), Ownership.OWNED_WORKSPACE, "known Agent workspace directory")
        if name in _PRESERVE_DIRECTORIES:
            return CandidateEntry(str(path), Ownership.PRESERVE_EVIDENCE, "evidence/log/backup directory")
        return CandidateEntry(str(path), Ownership.UNKNOWN, "unrecognized directory")
    if name in _FINGERPRINT_FILES:
        return CandidateEntry(str(path), Ownership.PRESERVE_EVIDENCE, "deployment receipt/fingerprint")
    if name in _PROGRAM_FILES or name.endswith((".pid", ".lock")):
        return CandidateEntry(str(path), Ownership.OWNED_PROGRAM, "known role program/startup file")
    if name.endswith((".yaml", ".yml")) or "config" in name or name.endswith(".log"):
        return CandidateEntry(str(path), Ownership.PRESERVE_EVIDENCE, "configuration or log file")
    return CandidateEntry(str(path), Ownership.UNKNOWN, "unrecognized file")


def discover_legacy_deployments(
    role: str,
    roots: Sequence[Path],
    *,
    allowed_roots: Sequence[Path],
    home_directory: Path | None = None,
    workspace_root: Path | None = None,
    legacy_signatures: Mapping[Path | str, Mapping[str, Any]] | None = None,
) -> list[Candidate]:
    if role not in _ROLES:
        raise InstallPlanError(f"unsupported install role: {role}")
    boundaries = _resolved_roots(allowed_roots)
    home = Path.home() if home_directory is None else Path(home_directory)
    workspace = _workspace_root() if workspace_root is None else Path(workspace_root)
    candidates: list[Candidate] = []
    for root in roots:
        raw = Path(root)
        if not raw.exists():
            continue
        resolved = _assert_safe_candidate(
            raw,
            allowed_roots=boundaries,
            home_directory=home,
            workspace_root=workspace,
        )
        verification_source, release_version, issues = _valid_fingerprint(resolved, role)
        legacy_overrides: dict[str, LegacyEntryOverride] = {}
        if verification_source is None:
            signature = _matching_legacy_signature(resolved, legacy_signatures)
            if signature is not None:
                verified, legacy_version, structural_issues = _valid_legacy_structure(
                    resolved, signature
                )
                issues.extend(structural_issues)
                if verified:
                    verification_source = "legacy-structure"
                    release_version = legacy_version
                    legacy_overrides = _parse_legacy_entry_overrides(signature)
        if verification_source is None:
            candidates.append(Candidate(
                path=str(resolved),
                role=role,
                ownership=Ownership.UNKNOWN,
                verified=False,
                verification_source=None,
                release_version=None,
                entries=(),
                issues=tuple(issues or ["no valid deployment fingerprint or install receipt"]),
            ))
            continue
        entries: list[CandidateEntry] = []
        for child in sorted(resolved.iterdir(), key=lambda item: item.name.lower()):
            if _is_reparse_or_symlink(child):
                entries.append(CandidateEntry(
                    str(child.absolute()), Ownership.UNKNOWN, "link/reparse entry is never cleanup-authorized"
                ))
                continue
            entries.append(_entry_ownership(
                child.resolve(strict=True), legacy_overrides=legacy_overrides
            ))
        candidates.append(Candidate(
            path=str(resolved),
            role=role,
            ownership=Ownership.OWNED_PROGRAM,
            verified=True,
            verification_source=verification_source,
            release_version=release_version,
            entries=tuple(entries),
            issues=tuple(issues),
        ))
    return candidates


def _unique_sorted(values: Sequence[str]) -> list[str]:
    return sorted(set(values), key=lambda value: value.lower())


def _candidate_dict(candidate: Candidate) -> dict[str, Any]:
    value = asdict(candidate)
    value["ownership"] = candidate.ownership.value
    value["verificationSource"] = value.pop("verification_source")
    value["releaseVersion"] = value.pop("release_version")
    value["issues"] = list(candidate.issues)
    value["entries"] = [
        {"path": entry.path, "ownership": entry.ownership.value, "reason": entry.reason}
        for entry in candidate.entries
    ]
    return value


def build_install_plan(
    role: str,
    candidates: Sequence[Candidate],
    *,
    purge_agent_workspaces: bool,
) -> InstallPlan:
    if role not in _ROLES:
        raise InstallPlanError(f"unsupported install role: {role}")
    delete: list[str] = []
    preserve: list[str] = []
    unknown: list[str] = []
    roots: list[str] = []
    for candidate in candidates:
        if candidate.role != role:
            raise InstallPlanError("candidate role does not match install plan role")
        roots.append(candidate.path)
        if not candidate.verified or candidate.ownership is Ownership.UNKNOWN:
            unknown.append(candidate.path)
            continue
        for entry in candidate.entries:
            if entry.ownership in {Ownership.OWNED_PROGRAM, Ownership.OWNED_RUNTIME}:
                delete.append(entry.path)
            elif entry.ownership is Ownership.OWNED_WORKSPACE:
                if role.startswith("agent-") and purge_agent_workspaces:
                    delete.append(entry.path)
                else:
                    preserve.append(entry.path)
            elif entry.ownership is Ownership.PRESERVE_EVIDENCE:
                preserve.append(entry.path)
            else:
                unknown.append(entry.path)
    created = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    preserved = _unique_sorted(preserve)
    return InstallPlan(
        schemaVersion="1.0",
        role=role,
        createdAt=created,
        purgeAgentWorkspaces=bool(purge_agent_workspaces),
        candidateRoots=_unique_sorted(roots),
        delete=_unique_sorted(delete),
        backup=preserved,
        preserve=preserved,
        unknown=_unique_sorted(unknown),
        candidates=[_candidate_dict(candidate) for candidate in candidates],
    )


def redact_config(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, child in value.items():
            text_key = str(key)
            normalized = text_key.lower()
            result[text_key] = (
                "<redacted>"
                if any(part in normalized for part in _SENSITIVE_KEY_PARTS)
                else redact_config(child)
            )
        return result
    if isinstance(value, list):
        return [redact_config(child) for child in value]
    if isinstance(value, tuple):
        return [redact_config(child) for child in value]
    return value


def write_install_plan_atomic(path: Path, plan: InstallPlan) -> None:
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4()}.tmp")
    content = json.dumps(plan.to_dict(), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    handle: int | None = None
    try:
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            handle = None
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        json.loads(temporary.read_text(encoding="utf-8"))
        os.replace(temporary, target)
    finally:
        if handle is not None:
            os.close(handle)
        if temporary.exists():
            temporary.unlink()


def validate_install_plan_for_execution(
    value: Mapping[str, Any],
    *,
    allowed_roots: Sequence[Path],
    home_directory: Path | None = None,
    workspace_root: Path | None = None,
    legacy_signatures: Mapping[Path | str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    expected_keys = {
        "schemaVersion", "role", "createdAt", "purgeAgentWorkspaces", "candidateRoots",
        "delete", "backup", "preserve", "unknown", "candidates",
    }
    if (
        not isinstance(value, Mapping)
        or set(value) != expected_keys
        or value.get("schemaVersion") != "1.0"
    ):
        raise InstallPlanError("cleanup plan must use schemaVersion 1.0")
    role = value.get("role")
    roots = value.get("candidateRoots")
    delete = value.get("delete")
    purge = value.get("purgeAgentWorkspaces")
    if role not in _ROLES or not isinstance(roots, list) or not isinstance(delete, list) or not isinstance(purge, bool):
        raise InstallPlanError("cleanup plan has an invalid shape")
    if not all(isinstance(item, str) for item in roots + delete):
        raise InstallPlanError("cleanup plan paths must be strings")
    candidates = discover_legacy_deployments(
        role,
        [Path(item) for item in roots],
        allowed_roots=allowed_roots,
        home_directory=home_directory,
        workspace_root=workspace_root,
        legacy_signatures=legacy_signatures,
    )
    rebuilt = build_install_plan(role, candidates, purge_agent_workspaces=purge)
    rebuilt_value = rebuilt.to_dict()
    for field in ["candidateRoots", "delete", "backup", "preserve", "unknown", "candidates"]:
        if value.get(field) != rebuilt_value[field]:
            raise UnsafeInstallPathError(
                f"cleanup plan {field} changed after inventory revalidation"
            )
    result = dict(value)
    result["delete"] = rebuilt.delete
    return result


def _load_policy(
    path: Path, role: str
) -> tuple[list[Path], list[Path], dict[Path, Mapping[str, Any]]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        role_policy = value["roles"][role]
        allowed = [Path(item) for item in role_policy["allowedRoots"]]
        candidates = [Path(item) for item in role_policy["knownCandidates"]]
        raw_signatures = role_policy.get("legacySignatures", [])
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise InstallPlanError(f"invalid legacy deployment policy: {path}") from exc
    if not allowed or not isinstance(raw_signatures, list):
        raise InstallPlanError("legacy deployment policy has an invalid shape")
    signatures: dict[Path, Mapping[str, Any]] = {}
    candidate_identities = {os.path.normcase(str(item.absolute())) for item in candidates}
    for entry in raw_signatures:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str):
            raise InstallPlanError("legacy structural signature must define a path")
        signature_path = Path(entry["path"])
        identity = os.path.normcase(str(signature_path.absolute()))
        if identity not in candidate_identities or signature_path in signatures:
            raise InstallPlanError("legacy structural signature path must be a unique known candidate")
        # Validate marker shapes before any cleanup inventory is generated.
        _valid_legacy_structure_shape = {
            "releaseVersion": entry.get("releaseVersion"),
            "requiredDirectories": entry.get("requiredDirectories"),
            "requiredFiles": entry.get("requiredFiles"),
            "entryOverrides": entry.get("entryOverrides", []),
        }
        if (
            not isinstance(_valid_legacy_structure_shape["releaseVersion"], str)
            or not isinstance(_valid_legacy_structure_shape["requiredDirectories"], list)
            or len(_valid_legacy_structure_shape["requiredDirectories"]) < 2
            or not isinstance(_valid_legacy_structure_shape["requiredFiles"], list)
            or not _valid_legacy_structure_shape["requiredFiles"]
        ):
            raise InstallPlanError("legacy structural signature has an invalid shape")
        for marker in (
            _valid_legacy_structure_shape["requiredDirectories"]
            + _valid_legacy_structure_shape["requiredFiles"]
        ):
            _signature_relative(marker, label="legacy structural marker")
        _parse_legacy_entry_overrides(_valid_legacy_structure_shape)
        signatures[signature_path] = _valid_legacy_structure_shape
    return allowed, candidates, signatures


def _generate_from_policy(
    role: str,
    policy_path: Path,
    *,
    purge_agent_workspaces: bool,
) -> InstallPlan:
    allowed, known, signatures = _load_policy(policy_path, role)
    existing_candidates = [path for path in known if path.exists()]
    if not existing_candidates:
        return build_install_plan(role, [], purge_agent_workspaces=purge_agent_workspaces)
    existing_allowed = [path for path in allowed if path.exists()]
    candidates = discover_legacy_deployments(
        role,
        existing_candidates,
        allowed_roots=existing_allowed,
        legacy_signatures=signatures,
    )
    return build_install_plan(
        role,
        candidates,
        purge_agent_workspaces=purge_agent_workspaces,
    )


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan and revalidate conservative legacy cleanup")
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--role", choices=sorted(_ROLES), required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--validate-plan", type=Path)
    parser.add_argument("--purge-agent-workspaces", action="store_true")
    args = parser.parse_args(argv)
    allowed, _, signatures = _load_policy(args.policy, args.role)
    if args.validate_plan:
        value = json.loads(args.validate_plan.read_text(encoding="utf-8"))
        existing_allowed = [path for path in allowed if path.exists()]
        if value.get("candidateRoots") and not existing_allowed:
            raise UnsafeInstallPathError("no configured allowed root exists for plan revalidation")
        result = validate_install_plan_for_execution(
            value,
            allowed_roots=existing_allowed,
            legacy_signatures=signatures,
        )
    else:
        plan = _generate_from_policy(
            args.role,
            args.policy,
            purge_agent_workspaces=args.purge_agent_workspaces,
        )
        result = plan.to_dict()
        if args.output:
            write_install_plan_atomic(args.output, plan)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
