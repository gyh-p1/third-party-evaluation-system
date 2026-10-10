from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from remote_host_controller.app.models.runner import RunnerProfile


@dataclass(frozen=True)
class VmCommandResult:
    args: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int


class VmOperationError(RuntimeError):
    def __init__(
        self,
        failure_type: str,
        reason: str,
        *,
        diagnostics: Mapping[str, Any] | None = None,
    ):
        super().__init__(reason)
        self.failure_type = failure_type
        self.reason = reason
        # Optional structured, non-secret facts (e.g. expected vs actual
        # contract hashes). Must never carry URLs, tokens or raw responses.
        self.diagnostics: dict[str, Any] = dict(diagnostics or {})


class VmProvider(Protocol):
    def validate(self, profile: RunnerProfile) -> None: ...

    def is_running(self, profile: RunnerProfile) -> bool: ...

    def stop(self, profile: RunnerProfile) -> None: ...

    def revert(self, profile: RunnerProfile) -> None: ...

    def start(self, profile: RunnerProfile) -> None: ...
