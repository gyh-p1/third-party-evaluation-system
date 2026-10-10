"""Build-prerequisite preflight (T02-d/C9/C10 companion).

The remote stack executes ``manifest.buildCommand`` verbatim: the agent has no
language- or platform-aware adaptation layer. That is deliberate — silently
rewriting a contract's build command would hide exactly the kind of gap this
module exists to surface. Instead this module *detects* prerequisites that the
frozen contract did not declare and reports them as structured, actionable
diagnostics before (or alongside) the build attempt.

Scope:

* C9  a C# build with no project file: compiling a loose ``.cs`` file produces
      "type or namespace not found" errors that look like translation defects
      but are an absent build shell. Report it as a prerequisite gap and make
      the operator record what was already missing in the source.
* C10 a Go build whose ``go.mod`` demands a newer toolchain than the runner
      provides, or whose cache/home is unwritable: both are environment facts,
      not code defects.

Everything here is read-only and never mutates the workspace. Detection is
best-effort: an unreadable or absent file yields "unknown", never a false
"fine".
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# Diagnostic codes. Kept as plain strings so they survive JSON round-trips and
# stay grep-able in job evidence.
CSPROJ_MISSING = "BUILD_PREREQUISITE_CSPROJ_MISSING"
GO_TOOLCHAIN_NEWER_THAN_RUNNER = "BUILD_PREREQUISITE_GO_TOOLCHAIN_AHEAD"
GO_TOOLCHAIN_UNREADABLE = "BUILD_PREREQUISITE_GO_TOOLCHAIN_UNREADABLE"
GO_CACHE_UNWRITABLE = "BUILD_PREREQUISITE_GO_CACHE_UNWRITABLE"
WINSOCK_LINK_MISSING = "BUILD_PREREQUISITE_WINSOCK_LINK_MISSING"

# Prerequisite gaps are never fatal on their own: the build still runs so the
# real compiler diagnostics are preserved. Only the environment-level ones
# (unwritable cache, toolchain ahead of runner) can make a build meaningless.
_GO_MOD_VERSION = re.compile(r"^\s*go\s+(\d+)\.(\d+)(?:\.(\d+))?\s*$", re.M)
_GO_TOOLCHAIN_DIRECTIVE = re.compile(
    r"^\s*toolchain\s+go(\d+)\.(\d+)(?:\.(\d+))?\s*$", re.M
)
_WINSOCK_INCLUDE = re.compile(r"#\s*include\s*[<\"](?:winsock2|winsock|ws2tcpip)\.h[>\"]")


@dataclass
class PrerequisiteFinding:
    code: str
    severity: str  # "error" | "warning"
    message: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            # Build-prerequisite findings are not tied to an observation
            # dimension; the schema requires the key and permits null.
            "dimension": None,
            "message": self.message,
            "detail": dict(self.detail),
        }


def _go_version_tuple(text: str) -> tuple[int, int, int] | None:
    match = re.match(r"go(\d+)\.(\d+)(?:\.(\d+))?", text.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def _runner_go_version() -> tuple[int, int, int] | None:
    """Return the runner's Go version, or None when it cannot be determined.

    Returning None is important: "unknown" must not be reported as a pass.
    """
    go = shutil.which("go")
    if not go:
        return None
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [go, "version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"go(\d+\.\d+(?:\.\d+)?)", completed.stdout or "")
    if not match:
        return None
    return _go_version_tuple("go" + match.group(1))


def _workspace_files(workspace: Path) -> list[Path]:
    try:
        return [p for p in workspace.rglob("*") if p.is_file()]
    except OSError:
        return []


def _is_csharp_artifact(files: Iterable[Path]) -> bool:
    return any(p.suffix.lower() == ".cs" for p in files)


def _has_csharp_project(files: Iterable[Path]) -> bool:
    return any(p.suffix.lower() == ".csproj" for p in files)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeError):
        return None


def _detect_csharp_project_gap(files: list[Path]) -> list[PrerequisiteFinding]:
    if not _is_csharp_artifact(files) or _has_csharp_project(files):
        return []
    cs_files = sorted(p.name for p in files if p.suffix.lower() == ".cs")
    return [
        PrerequisiteFinding(
            code=CSPROJ_MISSING,
            severity="warning",
            message=(
                "C# artifact has no project file; compilation would fail on types "
                "that the missing build shell was hiding. Declare the project file "
                "in the frozen contract, and record which types/symbols were "
                "already absent in the source."
            ),
            detail={"csFiles": cs_files[:20], "csFileCount": len(cs_files)},
        )
    ]


def _detect_winsock_gap(
    files: list[Path], build_command: Any
) -> list[PrerequisiteFinding]:
    """Flag a Windows C/C++ build that uses Winsock without linking ws2_32."""
    sources = [
        p for p in files if p.suffix.lower() in {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"}
    ]
    if not sources:
        return []
    uses_winsock: list[str] = []
    for path in sources:
        text = _read_text(path)
        if text and _WINSOCK_INCLUDE.search(text):
            uses_winsock.append(path.name)
    if not uses_winsock:
        return []

    rendered = _render_command(build_command)
    lowered = rendered.lower()
    if "ws2_32" in lowered:
        return []
    # No build command to judge against: stay silent rather than guess.
    if not rendered.strip():
        return []
    return [
        PrerequisiteFinding(
            code=WINSOCK_LINK_MISSING,
            severity="error",
            message=(
                "source uses Winsock but the build command does not link ws2_32; "
                "the link step will fail with unresolved symbols. Add the library "
                "to the contract's build command (see references/workflow/"
                "build-prerequisites.md) and record the change."
            ),
            detail={"sourcesUsingWinsock": sorted(uses_winsock)[:20]},
        )
    ]


def _detect_go_gaps(files: list[Path]) -> list[PrerequisiteFinding]:
    gomod = next((p for p in files if p.name == "go.mod"), None)
    if gomod is None:
        return []

    text = _read_text(gomod)
    if text is None:
        return [
            PrerequisiteFinding(
                code=GO_TOOLCHAIN_UNREADABLE,
                severity="warning",
                message=(
                    "go.mod is present but could not be read as UTF-8; the required "
                    "toolchain could not be verified."
                ),
                detail={"path": gomod.name},
            )
        ]

    findings: list[PrerequisiteFinding] = []
    required: tuple[int, int, int] | None = None
    declared: str | None = None

    toolchain_match = _GO_TOOLCHAIN_DIRECTIVE.search(text)
    version_match = _GO_MOD_VERSION.search(text)
    if toolchain_match:
        declared = toolchain_match.group(0).strip()
        required = (int(toolchain_match.group(1)), int(toolchain_match.group(2)),
                    int(toolchain_match.group(3) or 0))
    elif version_match:
        declared = version_match.group(0).strip()
        required = (int(version_match.group(1)), int(version_match.group(2)),
                    int(version_match.group(3) or 0))

    if required is not None:
        runner = _runner_go_version()
        if runner is None:
            findings.append(
                PrerequisiteFinding(
                    code=GO_TOOLCHAIN_UNREADABLE,
                    severity="warning",
                    message=(
                        "could not determine the runner's Go version, so the "
                        "declared toolchain requirement was not verified."
                    ),
                    detail={"declared": declared, "runnerVersion": None},
                )
            )
        elif runner < required:
            findings.append(
                PrerequisiteFinding(
                    code=GO_TOOLCHAIN_NEWER_THAN_RUNNER,
                    severity="error",
                    message=(
                        "go.mod requires a newer Go toolchain than this runner "
                        "provides. This is an environment fact, not a code defect: "
                        "record BLOCKED_ENV or align the toolchain deliberately. Do "
                        "not silently downgrade - that changes language semantics."
                    ),
                    detail={
                        "declared": declared,
                        "required": ".".join(str(p) for p in required),
                        "runnerVersion": ".".join(str(p) for p in runner),
                    },
                )
            )

    cache = _go_cache_status()
    if cache is not None:
        findings.append(cache)
    return findings


def _go_cache_status() -> PrerequisiteFinding | None:
    """Report a Go build cache location that could not be written to.

    The real failure this catches is the batch-01 one:

        failed to initialize build cache at /home/d9lab/.cache/go-build:
        mkdir /home/d9lab: permission denied

    ``go build`` fails there *before* compiling anything, so the job looks like a
    code failure when it is not.

    The probe writes and removes a file. It deliberately reports a failure when
    the probe cannot even be attempted (mkdir denied, path is a file, parent
    missing and uncreatable). It cannot prove the cache is writable forever -
    it only proves it was writable at preflight time.
    """
    import os
    import tempfile

    go_cache_env = os.environ.get("GOCACHE")
    if go_cache_env:
        candidates: list[tuple[str, Path]] = [("GOCACHE", Path(go_cache_env))]
    else:
        candidates = [
            ("default", Path(tempfile.gettempdir()) / "go-build" / "preflight")
        ]

    for label, path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return PrerequisiteFinding(
                code=GO_CACHE_UNWRITABLE,
                severity="error",
                message=(
                    "Go build cache directory could not be created; go build fails "
                    "before compiling any source. Record BLOCKED_ENV - this is an "
                    "environment fault, not a translation defect."
                ),
                detail={"location": label, "path": str(path), "error": str(exc)},
            )
        if not path.is_dir():
            return PrerequisiteFinding(
                code=GO_CACHE_UNWRITABLE,
                severity="error",
                message=(
                    "Go build cache path exists but is not a directory; go build "
                    "fails before compiling any source. Record BLOCKED_ENV."
                ),
                detail={"location": label, "path": str(path), "error": "not_a_directory"},
            )
        probe = path / ".preflight-write-probe"
        try:
            probe.write_text("", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            return PrerequisiteFinding(
                code=GO_CACHE_UNWRITABLE,
                severity="error",
                message=(
                    "Go build cache location is not writable; go build fails before "
                    "compiling any source. Record BLOCKED_ENV - this is an "
                    "environment fault, not a translation defect."
                ),
                detail={"location": label, "path": str(path), "error": str(exc)},
            )
    return None


def _render_command(build_command: Any) -> str:
    if build_command is None:
        return ""
    if isinstance(build_command, str):
        return build_command
    if isinstance(build_command, (list, tuple)):
        return " ".join(str(part) for part in build_command)
    return str(build_command)


def _infer_language(files: list[Path]) -> str:
    """Infer the artifact language from staged files.

    The agent contract carries no explicit artifact-language field at this
    revision (only ``buildCommand``/``runCommand``/``timeoutSeconds``), and
    widening the contract needs a coordinated Controller+Agent upgrade. So infer
    from the staged tree instead: it costs nothing and avoids a schema change.

    Returns "unknown" when nothing recognisable is present - callers must treat
    that as "not checked", never as "fine".
    """
    suffixes = {p.suffix.lower() for p in files}
    if ".csproj" in suffixes or ".cs" in suffixes:
        return "csharp"
    if "go.mod" in {p.name for p in files} or ".go" in suffixes:
        return "go"
    if ".c" in suffixes or ".h" in suffixes:
        # A .c/.h-only tree could still be a C++ build; only claim "c" so the
        # Winsock check (which covers both) still applies.
        return "c" if ".cpp" not in suffixes and ".cc" not in suffixes else "cpp"
    return "unknown"


def inspect_build_prerequisites(
    workspace: Path,
    *,
    build_command: Any = None,
    target_lang: str | None = None,
    target_os: str | None = None,
) -> list[PrerequisiteFinding]:
    """Detect undeclared build prerequisites in a staged workspace.

    Read-only: never writes to the workspace, never rewrites the build command.
    Returns findings only; callers decide how to surface or gate on them.

    ``target_lang``/``target_os`` are hints. When ``target_lang`` is omitted the
    language is inferred from the staged files.
    """
    files = _workspace_files(workspace)
    if not files:
        return []

    normalized_lang = (target_lang or "").strip().lower() or _infer_language(files)
    normalized_os = (target_os or "").strip().lower()

    findings: list[PrerequisiteFinding] = []
    if normalized_lang in {"csharp", "cs", "dotnet"}:
        findings.extend(_detect_csharp_project_gap(files))
    if normalized_lang == "go":
        findings.extend(_detect_go_gaps(files))
    if normalized_os == "windows" and normalized_lang in {"c", "cpp", "c++"}:
        findings.extend(_detect_winsock_gap(files, build_command))
    return findings
