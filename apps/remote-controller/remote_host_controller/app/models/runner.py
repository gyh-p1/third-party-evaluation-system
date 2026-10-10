from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RunnerProfile:
    id: str
    backend: str
    os: str
    arch: str
    supported_languages: list[str]
    agent_url: str | None = None
    supports_snapshot_rollback: bool = False
    selection_priority: int = 100
    enabled: bool = True
    vm_name: str | None = None
    vmx_path: Path | None = None
    snapshot: str | None = None

    def to_public_dict(self) -> dict:
        return {
            "id": self.id,
            "backend": self.backend,
            "os": self.os,
            "arch": self.arch,
            "supportedLanguages": self.supported_languages,
            "supportsSnapshotRollback": self.supports_snapshot_rollback,
            "selectionPriority": self.selection_priority,
        }
