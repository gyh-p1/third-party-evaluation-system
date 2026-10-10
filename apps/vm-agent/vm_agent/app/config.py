from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from vm_agent.app.capabilities import normalize_language_name


@dataclass(frozen=True)
class AgentSettings:
    host: str = "127.0.0.1"
    port: int = 9000
    workspaces_dir: Path = field(
        default_factory=lambda: Path.cwd() / ".codeconvert-state" / "workspaces"
    )
    max_output_bytes: int = 1024 * 1024
    max_observed_files: int = 4096
    max_file_bytes: int = 16 * 1024 * 1024
    max_snapshot_bytes: int = 64 * 1024 * 1024
    languages: tuple[str, ...] = ("python",)


def load_settings(config_path: str | Path | None = None) -> AgentSettings:
    if config_path is None:
        return AgentSettings()

    path = Path(config_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("agent config must be a mapping")

    server = _mapping(raw.get("server"))
    storage = _mapping(raw.get("storage"))
    evidence = _mapping(raw.get("evidence"))
    capabilities = _mapping(raw.get("capabilities"))
    languages_value = capabilities.get("languages", AgentSettings.languages)
    if not isinstance(languages_value, (list, tuple)):
        raise ValueError("capabilities.languages must be an array")
    languages = tuple(
        dict.fromkeys(
            normalize_language_name(str(value))
            for value in languages_value
            if str(value).strip()
        )
    )
    if not languages:
        raise ValueError("capabilities.languages must not be empty")
    configured_workspaces_dir = storage.get("workspaces_dir")
    if configured_workspaces_dir:
        workspaces_dir = Path(str(configured_workspaces_dir))
    else:
        workspaces_dir = _shared_state_path("workspaces")
    if not workspaces_dir.is_absolute():
        workspaces_dir = path.parent / workspaces_dir
    workspaces_dir = workspaces_dir.resolve()
    return AgentSettings(
        host=str(server.get("host") or AgentSettings.host),
        port=int(server.get("port") or AgentSettings.port),
        workspaces_dir=workspaces_dir,
        max_output_bytes=_positive_int(
            evidence.get("max_output_bytes"), AgentSettings.max_output_bytes, "max_output_bytes"
        ),
        max_observed_files=_positive_int(
            evidence.get("max_observed_files"), AgentSettings.max_observed_files, "max_observed_files"
        ),
        max_file_bytes=_positive_int(
            evidence.get("max_file_bytes"), AgentSettings.max_file_bytes, "max_file_bytes"
        ),
        max_snapshot_bytes=_positive_int(
            evidence.get("max_snapshot_bytes"), AgentSettings.max_snapshot_bytes, "max_snapshot_bytes"
        ),
        languages=languages,
    )


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _shared_state_path(category: str) -> Path:
    configured = os.environ.get("CODECONVERT_STATE_ROOT", "").strip()
    state_root = Path(configured).expanduser() if configured else Path(".codeconvert-state")
    if not state_root.is_absolute():
        state_root = Path.cwd() / state_root
    return state_root.resolve() / category


def _positive_int(value: Any, default: int, name: str) -> int:
    resolved = int(value if value is not None else default)
    if resolved <= 0:
        raise ValueError(f"{name} must be positive")
    return resolved
