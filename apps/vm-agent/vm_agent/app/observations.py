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


def reported_execution_diagnostics(
    execution_result: dict[str, Any],
    *,
    artifact_language: str,
    run_args: list[str],
    cwd: Path,
) -> list[dict[str, Any]]:
    """Describe known stderr signatures without deciding their provenance or cause."""
    load_diagnostics = reported_stage_diagnostics(execution_result, phase="execution", artifact_language=artifact_language)
    exit_code = execution_result.get("exit_code")
    stderr = execution_result.get("stderr", "")
    if (
        type(exit_code) is not int or exit_code == 0
        or execution_result.get("timed_out")
        or execution_result.get("stdout")
        or not isinstance(stderr, str)
        or not execution_result.get("stderr_capture_complete", True)
        or execution_result.get("stderr_truncated", False)
    ):
        return load_diagnostics
    language = artifact_language.strip().lower()
    if language in {"csharp", "dotnet", "c#"} and exit_code == 131 and all(
        marker in stderr for marker in (
            "App host version:", ".NET location: Not found",
            "Failed to resolve libhostfxr.dylib [not found]. Error code: 0x80008083",
        )
    ):
        return load_diagnostics + [{
            "code": "DOTNET_HOST_LOOKUP_FAILURE_REPORTED",
            "severity": "warning", "dimension": None,
            "message": "stderr reports a .NET apphost lookup failure (exit 131, 0x80008083). "
                       "Installation, architecture and environment require verification; root cause is not established.",
        }]
    if len(run_args) < 2 or not re.fullmatch(
        r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", run_args[0].replace("\\", "/").rsplit("/", 1)[-1], re.IGNORECASE,
    ) or run_args[1].replace("\\", "/").rsplit("/", 1)[-1] != "run_case.py":
        return load_diagnostics
    driver_path = (cwd / run_args[1]).absolute().as_posix()
    has_driver_location = any(
        match.group(1).replace("\\", "/") == driver_path
        for match in re.finditer(r'^\s*File "([^"\r\n]+)", line \d+\s*$', stderr, re.MULTILINE)
    )
    if exit_code == 1 and has_driver_location and re.search(r"^SyntaxError:", stderr, re.MULTILINE):
        return load_diagnostics + [{
            "code": "DRIVER_SYNTAX_ERROR_REPORTED",
            "severity": "warning", "dimension": None,
            "message": "stderr reports a SyntaxError at the invoked run_case.py. "
                       "Verify the approved driver bytes and output provenance before attributing a conversion difference.",
        }]
    return load_diagnostics


def reported_stage_diagnostics(raw: dict, *, phase: str, artifact_language: str) -> list[dict[str, Any]]:
    stderr = raw.get("stderr")
    if (type(raw.get("exit_code")) is not int or raw["exit_code"] == 0 or raw.get("timed_out")
            or raw.get("stderr_capture_complete", True) is not True or raw.get("stderr_truncated") or not isinstance(stderr, str)):
        return []
    language = artifact_language.strip().lower()
    signature = None
    if phase == "build" and re.search(r"\b(?:NETSDK\d{4}|NU\d{4})\b", stderr):
        signature = "DOTNET_SDK_OR_RESTORE_FAILURE_REPORTED"
    elif phase == "build" and re.search(r"(?m)(?:cannot find module providing package|no required module provides package|missing go\.sum entry)", stderr):
        signature = "GO_DEPENDENCY_FAILURE_REPORTED"
    elif phase == "execution" and language == "python" and re.search(r"(?m)^(?:ModuleNotFoundError|ImportError):", stderr):
        signature = "PYTHON_DEPENDENCY_LOAD_FAILURE_REPORTED"
    elif phase == "execution" and language == "ruby" and re.search(r"(?:cannot load such file|uninitialized constant).*(?:LoadError|NameError)|\(LoadError\)", stderr):
        signature = "RUBY_DEPENDENCY_LOAD_FAILURE_REPORTED"
    elif phase == "execution" and language in {"powershell", "ps", "ps1"} and re.search(r"\b(?:CommandNotFoundException|Modules_ModuleNotFound|CouldNotAutoloadMatchingModule)\b", stderr):
        signature = "POWERSHELL_DEPENDENCY_LOAD_FAILURE_REPORTED"
    elif phase == "execution" and language in {"dotnet", "csharp", "c#"} and re.search(r"\bSystem\.(?:IO\.(?:FileNotFoundException|FileLoadException)|TypeLoadException)\b", stderr):
        signature = "DOTNET_DEPENDENCY_LOAD_FAILURE_REPORTED"
    if signature is None:
        return []
    return [{"code": signature, "severity": "warning", "dimension": None,
        "message": "Complete stderr reports a dependency/loader signature at this stage; verify original evidence before assigning source, conversion, or environment responsibility.",
        "detail": {"phase": phase, "artifactLanguage": language, "attribution": "UNVERIFIED"}}]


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
