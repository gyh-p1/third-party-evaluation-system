from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from evaluation_core.evidence_comparator import ComparisonOptions

from remote_host_controller.app.models.runner import RunnerProfile


@dataclass(frozen=True)
class VmSettings:
    provider: str = "mock"
    vmrun_path: Path | None = None
    vmrun_password_env: str | None = None
    startup_prepare: bool = False
    cleanup_attempts: int = 3
    cleanup_retry_seconds: float = 5.0


@dataclass(frozen=True)
class LifecycleTimeouts:
    vm_command_seconds: float = 60.0
    vm_stop_seconds: float = 30.0
    vm_start_seconds: float = 180.0
    agent_ready_seconds: float = 120.0
    agent_poll_seconds: float = 2.0
    agent_request_seconds: float = 300.0
    total_job_seconds: float = 300.0
    controller_poll_seconds: float = 2.0
    controller_job_timeout_seconds: float = 900.0


@dataclass(frozen=True)
class ControllerSettings:
    host: str = "127.0.0.1"
    port: int = 8443
    jobs_dir: Path = field(
        default_factory=lambda: Path.cwd() / ".codeconvert-state" / "jobs"
    )
    runner_mode: str = "mock"
    vm_profiles_path: Path | None = None
    agent_request_timeout_seconds: float = 300.0
    vm: VmSettings = field(default_factory=VmSettings)
    timeouts: LifecycleTimeouts = field(default_factory=LifecycleTimeouts)
    comparison: ComparisonOptions = field(default_factory=ComparisonOptions)


def load_settings(config_path: str | Path | None = None) -> ControllerSettings:
    if config_path is None:
        return ControllerSettings()

    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(path)

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("controller config must be a mapping")

    storage = _mapping(raw.get("storage"))
    runner = _mapping(raw.get("runner"))
    vm = _mapping(raw.get("vm"))
    server = _mapping(raw.get("server"))
    timeouts = _mapping(raw.get("timeouts"))
    configured_jobs_dir = storage.get("jobs_dir")
    if configured_jobs_dir:
        jobs_dir = Path(str(configured_jobs_dir))
    else:
        jobs_dir = _shared_state_path("jobs")
    if not jobs_dir.is_absolute():
        jobs_dir = path.parent / jobs_dir
    jobs_dir = jobs_dir.resolve()
    runner_mode = str(runner.get("mode") or ControllerSettings.runner_mode)
    vm_profiles_raw = vm.get("profiles_path")
    vm_profiles_path = None
    if vm_profiles_raw:
        vm_profiles_path = Path(str(vm_profiles_raw))
        if not vm_profiles_path.is_absolute():
            vm_profiles_path = path.parent / vm_profiles_path
        vm_profiles_path = vm_profiles_path.resolve()
    vmrun_path = None
    if vm.get("vmrun_path"):
        vmrun_path = Path(str(vm["vmrun_path"]))
        if not vmrun_path.is_absolute():
            vmrun_path = path.parent / vmrun_path
        vmrun_path = vmrun_path.resolve()
    cleanup_attempts = int(vm.get("cleanup_attempts") or VmSettings.cleanup_attempts)
    if cleanup_attempts < 1:
        raise ValueError("vm.cleanup_attempts must be at least 1")
    lifecycle_timeouts = LifecycleTimeouts(
        vm_command_seconds=float(
            timeouts.get("vm_command_seconds") or LifecycleTimeouts.vm_command_seconds
        ),
        vm_stop_seconds=float(
            timeouts.get("vm_stop_seconds") or LifecycleTimeouts.vm_stop_seconds
        ),
        vm_start_seconds=float(
            timeouts.get("vm_start_seconds") or LifecycleTimeouts.vm_start_seconds
        ),
        agent_ready_seconds=float(
            timeouts.get("agent_ready_seconds") or LifecycleTimeouts.agent_ready_seconds
        ),
        agent_poll_seconds=float(
            timeouts.get("agent_poll_seconds") or LifecycleTimeouts.agent_poll_seconds
        ),
        agent_request_seconds=float(
            timeouts.get("agent_request_seconds")
            or timeouts.get("total_job_seconds")
            or LifecycleTimeouts.agent_request_seconds
        ),
        total_job_seconds=float(
            timeouts.get("total_job_seconds") or LifecycleTimeouts.total_job_seconds
        ),
        controller_poll_seconds=float(
            timeouts.get("controller_poll_seconds") or LifecycleTimeouts.controller_poll_seconds
        ),
        controller_job_timeout_seconds=float(
            timeouts.get("controller_job_timeout_seconds")
            or LifecycleTimeouts.controller_job_timeout_seconds
        ),
    )
    return ControllerSettings(
        host=str(server.get("host") or ControllerSettings.host),
        port=int(server.get("port") or ControllerSettings.port),
        jobs_dir=jobs_dir,
        runner_mode=runner_mode,
        vm_profiles_path=vm_profiles_path,
        agent_request_timeout_seconds=float(
            lifecycle_timeouts.agent_request_seconds
        ),
        vm=VmSettings(
            provider=str(vm.get("provider") or VmSettings.provider),
            vmrun_path=vmrun_path,
            vmrun_password_env=(
                str(vm["vmrun_password_env"])
                if vm.get("vmrun_password_env")
                else VmSettings.vmrun_password_env
            ),
            startup_prepare=bool(vm.get("startup_prepare", VmSettings.startup_prepare)),
            cleanup_attempts=cleanup_attempts,
            cleanup_retry_seconds=float(
                vm["cleanup_retry_seconds"]
                if vm.get("cleanup_retry_seconds") is not None
                else VmSettings.cleanup_retry_seconds
            ),
        ),
        timeouts=lifecycle_timeouts,
        comparison=ComparisonOptions.from_mapping(raw.get("comparison")),
    )


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _shared_state_path(category: str) -> Path:
    configured = os.environ.get("CODECONVERT_STATE_ROOT", "").strip()
    state_root = Path(configured).expanduser() if configured else Path(".codeconvert-state")
    if not state_root.is_absolute():
        state_root = Path.cwd() / state_root
    return state_root.resolve() / category


def load_runner_profiles(
    vm_profiles_path: str | Path | None = None,
    *,
    runner_mode: str = "mock",
) -> list[RunnerProfile]:
    if vm_profiles_path is None:
        return [
            RunnerProfile(
                id="mock-vm-agent",
                backend=runner_mode,
                os="linux",
                arch="x64",
                supported_languages=["python", "c", "cpp", "go", "powershell", "dotnet"],
                supports_snapshot_rollback=False,
            )
        ]

    path = Path(vm_profiles_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("vm profiles config must be a mapping")

    profiles: list[RunnerProfile] = []
    for profile_id, value in raw.items():
        profile = _mapping(value)
        if not bool(profile.get("enabled", True)):
            continue
        os_name = str(profile.get("target_os") or profile_id).lower()
        arch = _normalize_arch(str(profile.get("target_arch") or profile.get("arch") or "x64"))
        languages = profile.get("supported_languages") or profile.get("supportedLanguages") or []
        if not isinstance(languages, list):
            languages = []
        vmx_path = None
        if profile.get("vmx_path"):
            vmx_path = Path(str(profile["vmx_path"]))
            if not vmx_path.is_absolute():
                vmx_path = path.parent / vmx_path
            vmx_path = vmx_path.resolve()
        profiles.append(
            RunnerProfile(
                id=str(profile.get("id") or f"{os_name}-vm-agent-{arch}"),
                backend=runner_mode,
                os=os_name,
                arch=arch,
                supported_languages=[str(item).lower() for item in languages],
                agent_url=str(profile["agent_url"]) if profile.get("agent_url") else None,
                supports_snapshot_rollback=bool(profile.get("supports_snapshot_rollback", False)),
                selection_priority=int(profile.get("selection_priority", 100)),
                enabled=True,
                vm_name=str(profile["vm_name"]) if profile.get("vm_name") else None,
                vmx_path=vmx_path,
                snapshot=str(profile["snapshot"]) if profile.get("snapshot") else None,
            )
        )
    return profiles


def _normalize_arch(value: str) -> str:
    normalized = value.lower()
    return "x64" if normalized in {"x86_64", "amd64"} else normalized
