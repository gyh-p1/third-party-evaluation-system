from __future__ import annotations

import platform
from pathlib import Path, PureWindowsPath


def resolve_workspace_executable(
    args: list[str],
    *,
    cwd: Path,
    platform_name: str | None = None,
) -> list[str]:
    resolved_args = list(args)
    if not resolved_args:
        return resolved_args

    current_platform = platform_name or platform.system()
    if current_platform != "Windows":
        return resolved_args

    executable_text = resolved_args[0]
    windows_path = PureWindowsPath(executable_text)
    if windows_path.is_absolute() or not _is_explicit_path(executable_text):
        return resolved_args

    workspace = cwd.resolve()
    candidate = workspace.joinpath(*windows_path.parts).resolve()
    try:
        candidate.relative_to(workspace)
    except ValueError:
        return resolved_args

    if candidate.is_file():
        resolved_args[0] = str(candidate)
    return resolved_args


def _is_explicit_path(value: str) -> bool:
    return value.startswith(".") or "/" in value or "\\" in value
