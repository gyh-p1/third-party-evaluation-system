from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vm_agent.app.filesystem_collector import diff_snapshots, snapshot_workspace


OUT_OF_SCOPE_LIMITATION = "evidence dimension is outside the current release scope"
_AUTHORIZATION_ASSIGNMENT = re.compile(
    r"(?i)\bauthorization(\s*[:=]\s*)[^\r\n,;]+"
)
_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)\b((?:[a-z0-9]+_)*(?:password|passwd|token|secret|api[_-]?key))"
    r"(\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|[^\s,;]+)"
)


@dataclass(frozen=True)
class CollectorResult:
    status: str
    events: tuple[dict[str, Any], ...] = ()
    limitations: tuple[str, ...] = ()
    diagnostics: tuple[dict[str, Any], ...] = ()

    def public_dimension(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "events": [copy.deepcopy(event) for event in self.events],
            "limitations": list(self.limitations),
        }


def build_observations(
    *,
    workspace: Path,
    dimensions: set[str],
    filesystem_before: dict[str, dict[str, Any]] | None,
    observation_policy: dict[str, Any],
    initial_diagnostics: Iterable[dict[str, Any]],
    process_result: dict[str, Any] | None,
    execution_result: dict[str, Any] | None = None,
    filesystem_initial_error: bool = False,
    max_observed_files: int = 4096,
    max_file_bytes: int = 16 * 1024 * 1024,
    max_snapshot_bytes: int = 64 * 1024 * 1024,
    snapshotter: Callable[..., dict[str, dict[str, Any]]] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    collect_snapshot = snapshotter or snapshot_workspace
    results = {
        "output": _output_result(execution_result),
        "filesystem": _not_requested_result(),
        "processes": _not_requested_result(),
        "registry": _out_of_scope_result(),
        "network": _out_of_scope_result(),
    }

    if "filesystem" in dimensions:
        results["filesystem"] = _filesystem_result(
            workspace=workspace,
            filesystem_before=filesystem_before,
            observation_policy=observation_policy,
            filesystem_initial_error=filesystem_initial_error,
            max_observed_files=max_observed_files,
            max_file_bytes=max_file_bytes,
            max_snapshot_bytes=max_snapshot_bytes,
            snapshotter=collect_snapshot,
        )
    if "processes" in dimensions:
        results["processes"] = _process_result(process_result)

    diagnostics = [
        _sanitize_diagnostic(copy.deepcopy(item), workspace)
        for item in initial_diagnostics
    ]
    for result in results.values():
        diagnostics.extend(
            _sanitize_diagnostic(copy.deepcopy(item), workspace)
            for item in result.diagnostics
        )
    observations = {
        name: result.public_dimension()
        for name, result in results.items()
    }
    return observations, diagnostics


def _output_result(execution_result: dict[str, Any] | None) -> CollectorResult:
    if execution_result is None:
        return CollectorResult(
            status="blocked",
            limitations=("execution did not start",),
        )
    if not (
        execution_result.get("stdout_capture_complete", True)
        and execution_result.get("stderr_capture_complete", True)
    ):
        return CollectorResult(
            status="not-observed",
            limitations=("process output pipes did not reach EOF",),
            diagnostics=({
                "code": "OUTPUT_CAPTURE_INCOMPLETE",
                "severity": "error",
                "dimension": "output",
                "message": "stdout/stderr capture did not reach EOF",
            },),
        )
    return CollectorResult(status="observed")


def _filesystem_result(
    *,
    workspace: Path,
    filesystem_before: dict[str, dict[str, Any]] | None,
    observation_policy: dict[str, Any],
    filesystem_initial_error: bool,
    max_observed_files: int,
    max_file_bytes: int,
    max_snapshot_bytes: int,
    snapshotter: Callable[..., dict[str, dict[str, Any]]],
) -> CollectorResult:
    if filesystem_initial_error:
        return CollectorResult(
            status="not-observed",
            limitations=("initial workspace filesystem snapshot failed",),
        )
    try:
        filesystem_after = snapshotter(
            workspace,
            include=observation_policy.get("filesystemInclude") or ["**/*"],
            exclude=observation_policy.get("filesystemExclude") or [],
            max_observed_files=max_observed_files,
            max_file_bytes=max_file_bytes,
            max_snapshot_bytes=max_snapshot_bytes,
        )
    except (OSError, ValueError) as exc:
        return CollectorResult(
            status="not-observed",
            limitations=("workspace filesystem collector failed",),
            diagnostics=({
                "code": "FILESYSTEM_COLLECTOR_FAILED",
                "severity": "error",
                "dimension": "filesystem",
                "message": str(exc),
            },),
        )
    return CollectorResult(
        status="observed",
        events=tuple(diff_snapshots(filesystem_before or {}, filesystem_after)),
    )


def _process_result(process_result: dict[str, Any] | None) -> CollectorResult:
    if process_result is None:
        return CollectorResult(
            status="blocked",
            limitations=("execution did not start",),
        )
    return CollectorResult(
        status="observed",
        events=tuple(process_result.get("process_events", [])),
        limitations=tuple(process_result.get("process_limitations", [])),
    )


def _not_requested_result() -> CollectorResult:
    return CollectorResult(status="not-applicable")


def _out_of_scope_result() -> CollectorResult:
    return CollectorResult(
        status="not-applicable",
        limitations=(OUT_OF_SCOPE_LIMITATION,),
    )


def _sanitize_diagnostic(
    diagnostic: dict[str, Any],
    workspace: Path,
) -> dict[str, Any]:
    message = str(diagnostic.get("message") or "collector failed")
    resolved = str(workspace.resolve())
    for candidate in {
        resolved,
        resolved.replace("\\", "/"),
        str(workspace),
        str(workspace).replace("\\", "/"),
    }:
        if candidate:
            message = message.replace(candidate, "<workspace>")
    message = _AUTHORIZATION_ASSIGNMENT.sub(
        lambda match: f"Authorization{match.group(1)}<redacted>",
        message,
    )
    message = _CREDENTIAL_ASSIGNMENT.sub(
        lambda match: f"{match.group(1)}{match.group(2)}<redacted>",
        message,
    )
    diagnostic["message"] = message
    return diagnostic
