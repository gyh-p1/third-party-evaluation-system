from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


STATE_ROOT_ENV = "CODECONVERT_STATE_ROOT"
DEFAULT_STATE_DIRECTORY = ".codeconvert-state"
STATE_CATEGORIES = frozenset(
    {"artifacts", "jobs", "workspaces", "releases", "cache", "datasets"}
)
_PROTECTED_REPOSITORY_PARTS = frozenset(
    {"apps", "packages", "infra", "tools", "docs", "stages", "tests"}
)


class StatePathError(ValueError):
    """Raised when local mutable state overlaps tracked repository surfaces."""


def resolve_state_root(
    repo_root: str | Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    repository = Path(repo_root).resolve()
    environment = os.environ if environ is None else environ
    configured = str(environment.get(STATE_ROOT_ENV, "")).strip()
    candidate = Path(configured).expanduser() if configured else Path(DEFAULT_STATE_DIRECTORY)
    if not candidate.is_absolute():
        candidate = repository / candidate
    resolved = candidate.resolve()
    _reject_protected_repository_path(repository, resolved)
    return resolved


def resolve_state_path(
    repo_root: str | Path,
    category: str,
    *parts: str,
    environ: Mapping[str, str] | None = None,
) -> Path:
    if category not in STATE_CATEGORIES:
        raise StatePathError(f"unknown CodeConvert state category: {category}")
    if any(not part or Path(part).is_absolute() or ".." in Path(part).parts for part in parts):
        raise StatePathError("state path parts must be non-empty relative paths without '..'")
    return resolve_state_root(repo_root, environ=environ) / category / Path(*parts)


def _reject_protected_repository_path(repository: Path, candidate: Path) -> None:
    try:
        relative = candidate.relative_to(repository)
    except ValueError:
        return
    if not relative.parts or relative.parts[0] in _PROTECTED_REPOSITORY_PARTS:
        raise StatePathError(
            f"{STATE_ROOT_ENV} must not overlap the repository root or tracked source surfaces"
        )
