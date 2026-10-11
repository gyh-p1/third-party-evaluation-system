from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from remote_host_controller.app.models.runner import RunnerProfile


_ARCH_ALIASES = {
    "amd64": "x64",
    "x86_64": "x64",
    "x86-64": "x64",
    "aarch64": "arm64",
}
_SUPPORTED_ARCHES = {"x64", "x86", "arm64", "arm", "mips"}
_LANGUAGE_ALIASES = {
    "c++": "cpp",
    "c#": "dotnet",
    "csharp": "dotnet",
    "cs": "dotnet",
    ".net": "dotnet",
    "py": "python",
    "ps": "powershell",
    "ps1": "powershell",
    "golang": "go",
}


class RunnerResolutionError(RuntimeError):
    """Raised when both role assignments cannot be resolved atomically."""

    def __init__(self, role: str, requirement: "RoleRuntimeRequirement"):
        self.role = role
        self.requirement = requirement
        super().__init__(
            f"{role} runner unavailable: {requirement.os}/{requirement.arch} "
            f"language={requirement.artifact_language}"
        )


@dataclass(frozen=True)
class RoleRuntimeRequirement:
    run_role: str
    os: str
    arch: str
    artifact_language: str
    evidence_dimensions: frozenset[str]


@dataclass(frozen=True)
class RunnerAssignments:
    source: RunnerProfile
    target: RunnerProfile | None

    @property
    def strategy(self) -> str:
        if self.target is None:
            return "source-only"
        return "same-runner" if self.source.id == self.target.id else "dual-runner"


def normalize_arch(value: str) -> str:
    normalized = value.strip().lower().replace(" ", "")
    canonical = _ARCH_ALIASES.get(normalized, normalized)
    if canonical not in _SUPPORTED_ARCHES:
        raise ValueError(f"unsupported architecture: {value}")
    return canonical


def normalize_language(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized:
        raise ValueError("artifact language is required")
    return _LANGUAGE_ALIASES.get(normalized, normalized)


def normalize_os(value: str) -> str:
    normalized = value.strip().lower()
    aliases = {"win32": "windows", "darwin": "macos", "osx": "macos"}
    canonical = aliases.get(normalized, normalized)
    if canonical not in {"windows", "linux", "macos"}:
        raise ValueError(f"unsupported operating system: {value}")
    return canonical


def build_role_requirements(
    comparison_manifest: Mapping[str, Any],
    input_profile: Mapping[str, Any],
) -> dict[str, RoleRuntimeRequirement]:
    policy = input_profile.get("observationPolicy")
    dimensions_value = policy.get("dimensions") if isinstance(policy, Mapping) else []
    if not isinstance(dimensions_value, list):
        raise ValueError("observationPolicy.dimensions must be an array")
    dimensions = frozenset(str(value) for value in dimensions_value)

    requirements: dict[str, RoleRuntimeRequirement] = {}
    roles = ("source",) if comparison_manifest.get("kind") == "codeconvert-source-preflight-manifest" else ("source", "target")
    for role_name in roles:
        role = comparison_manifest.get(role_name)
        if not isinstance(role, Mapping):
            raise ValueError(f"comparison manifest {role_name} must be an object")
        requirements[role_name] = RoleRuntimeRequirement(
            run_role=role_name,
            os=normalize_os(_required_text(role, "os", role_name)),
            arch=normalize_arch(_required_text(role, "arch", role_name)),
            artifact_language=normalize_language(
                _required_text(role, "artifactLanguage", role_name)
            ),
            evidence_dimensions=dimensions,
        )
    return requirements


def resolve_runner_assignments(
    requirements: Mapping[str, RoleRuntimeRequirement],
    profiles: Iterable[RunnerProfile],
    snapshot: Callable[[str], Mapping[str, Any]],
) -> RunnerAssignments:
    source_requirement = requirements["source"]
    usable = [
        profile
        for profile in profiles
        if profile.enabled and _is_ready(profile, snapshot)
    ]
    source_candidates = _matching(usable, source_requirement)

    if not source_candidates:
        raise RunnerResolutionError("source", source_requirement)
    if "target" not in requirements:
        return RunnerAssignments(source=_ordered(source_candidates)[0], target=None)
    target_requirement = requirements["target"]
    target_candidates = _matching(usable, target_requirement)
    if not target_candidates:
        raise RunnerResolutionError("target", target_requirement)

    target_ids = {profile.id for profile in target_candidates}
    shared = [profile for profile in source_candidates if profile.id in target_ids]
    if shared:
        selected = _ordered(shared)[0]
        return RunnerAssignments(source=selected, target=selected)

    return RunnerAssignments(
        source=_ordered(source_candidates)[0],
        target=_ordered(target_candidates)[0],
    )


def _matching(
    profiles: Iterable[RunnerProfile],
    requirement: RoleRuntimeRequirement,
) -> list[RunnerProfile]:
    result = []
    for profile in profiles:
        languages = {normalize_language(value) for value in profile.supported_languages}
        if (
            normalize_os(profile.os) == requirement.os
            and normalize_arch(profile.arch) == requirement.arch
            and requirement.artifact_language in languages
        ):
            result.append(profile)
    return result


def _ordered(profiles: Iterable[RunnerProfile]) -> list[RunnerProfile]:
    return sorted(profiles, key=lambda profile: (profile.selection_priority, profile.id))


def _is_ready(
    profile: RunnerProfile,
    snapshot: Callable[[str], Mapping[str, Any]],
) -> bool:
    state = snapshot(profile.id)
    return state.get("state") == "READY" and state.get("contaminated") is not True


def _required_text(value: Mapping[str, Any], key: str, owner: str) -> str:
    result = value.get(key)
    if not isinstance(result, str) or not result.strip():
        raise ValueError(f"{owner}.{key} is required")
    return result.strip()
