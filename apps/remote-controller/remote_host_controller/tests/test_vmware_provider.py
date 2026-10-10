from pathlib import Path
import subprocess

import pytest

from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.vm_provider import VmCommandResult, VmOperationError
from remote_host_controller.app.services.vmware_workstation_provider import VmwareWorkstationProvider


def _profile(tmp_path: Path) -> RunnerProfile:
    return RunnerProfile(
        id="windows-vm-agent-x64",
        backend="agent",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        agent_url="http://192.168.195.128:9000",
        supports_snapshot_rollback=True,
        vm_name="windows-eval",
        vmx_path=tmp_path / "windows-eval.vmx",
        snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
    )


def test_validate_rejects_missing_vmrun_executable(tmp_path):
    provider = VmwareWorkstationProvider(
        vmrun_path=tmp_path / "missing-vmrun.exe",
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
    )

    with pytest.raises(VmOperationError) as captured:
        provider.validate(_profile(tmp_path))

    assert captured.value.failure_type == "VMRUN_NOT_FOUND"
    assert captured.value.reason == "VMware vmrun executable is not available"


def test_validate_rejects_missing_vmx_without_exposing_its_path(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    vmrun_path.write_bytes(b"test executable boundary")
    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
    )
    profile = _profile(tmp_path)

    with pytest.raises(VmOperationError) as captured:
        provider.validate(profile)

    assert captured.value.failure_type == "VMX_NOT_FOUND"
    assert captured.value.reason == "VM configuration for windows-eval is not available"
    assert str(profile.vmx_path) not in captured.value.reason


def test_validate_requires_the_exact_configured_snapshot(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    vmrun_path.write_bytes(b"test executable boundary")
    profile = _profile(tmp_path)
    assert profile.vmx_path is not None
    profile.vmx_path.write_text("config.version = 8", encoding="utf-8")
    calls: list[tuple[list[str], float]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append((args, timeout_seconds))
        return VmCommandResult(
            args=tuple(args),
            exit_code=0,
            stdout="Total snapshots: 1\nCodeConvert-WindowsAgent-ToolchainBase-old\n",
            stderr="",
            duration_ms=4,
        )

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    with pytest.raises(VmOperationError) as captured:
        provider.validate(profile)

    assert captured.value.failure_type == "SNAPSHOT_NOT_FOUND"
    assert captured.value.reason == (
        "Snapshot CodeConvert-WindowsAgent-ToolchainBase-20260708-final "
        "is not available for windows-eval"
    )
    assert calls == [
        (
            [
                str(vmrun_path),
                "-T",
                "ws",
                "listSnapshots",
                str(profile.vmx_path),
            ],
            10,
        )
    ]


def test_validate_reports_snapshot_query_timeout_without_claiming_snapshot_missing(
    tmp_path,
):
    vmrun_path = tmp_path / "vmrun.exe"
    vmrun_path.write_bytes(b"test executable boundary")
    profile = _profile(tmp_path)
    assert profile.vmx_path is not None
    profile.vmx_path.write_text("config.version = 8", encoding="utf-8")

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        raise subprocess.TimeoutExpired(args, timeout_seconds)

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    with pytest.raises(VmOperationError) as captured:
        provider.validate(profile)

    assert captured.value.failure_type == "VM_SNAPSHOT_QUERY_FAILED"
    assert captured.value.reason == (
        "Unable to verify the configured baseline snapshot: command timed out"
    )


def test_start_uses_headless_vmrun_arguments(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    calls: list[tuple[list[str], float]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append((args, timeout_seconds))
        return VmCommandResult(tuple(args), 0, "", "", 3)

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )
    profile = _profile(tmp_path)

    provider.start(profile)

    assert calls == [
        (
            [
                str(vmrun_path),
                "-T",
                "ws",
                "start",
                str(profile.vmx_path),
                "nogui",
            ],
            10,
        )
    ]


def test_encrypted_vm_password_is_passed_before_vmrun_command(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    vmrun_path.write_bytes(b"test executable boundary")
    calls: list[list[str]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append(args)
        return VmCommandResult(tuple(args), 0, "Total snapshots: 1\nbaseline\n", "", 3)

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        vmrun_password="secret",
        command_runner=run_command,
    )
    profile = RunnerProfile(
        id="windows-vm-agent-x64",
        backend="agent",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        agent_url="http://192.168.195.128:9000",
        supports_snapshot_rollback=True,
        vm_name="windows-eval",
        vmx_path=tmp_path / "windows-eval.vmx",
        snapshot="baseline",
    )
    assert profile.vmx_path is not None
    profile.vmx_path.write_text("config.version = 8", encoding="utf-8")

    provider.validate(profile)
    provider.start(profile)

    assert calls == [
        [
            str(vmrun_path),
            "-T",
            "ws",
            "-vp",
            "secret",
            "listSnapshots",
            str(profile.vmx_path),
        ],
        [
            str(vmrun_path),
            "-T",
            "ws",
            "-vp",
            "secret",
            "start",
            str(profile.vmx_path),
            "nogui",
        ],
    ]


def test_revert_uses_the_exact_baseline_snapshot(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    calls: list[list[str]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append(args)
        return VmCommandResult(tuple(args), 0, "", "", 3)

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )
    profile = _profile(tmp_path)

    provider.revert(profile)

    assert calls == [
        [
            str(vmrun_path),
            "-T",
            "ws",
            "revertToSnapshot",
            str(profile.vmx_path),
            "CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        ]
    ]


def test_is_running_matches_the_exact_normalized_vmx_path(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    profile = _profile(tmp_path)

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        return VmCommandResult(
            tuple(args),
            0,
            f"Total running VMs: 1\n{profile.vmx_path}\n",
            "",
            2,
        )

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    assert provider.is_running(profile) is True


def test_stop_falls_back_to_hard_when_soft_stop_times_out(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    profile = _profile(tmp_path)
    calls: list[tuple[list[str], float]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append((args, timeout_seconds))
        if args[-1] == "soft":
            raise subprocess.TimeoutExpired(args, timeout_seconds)
        return VmCommandResult(tuple(args), 0, "", "", 2)

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    provider.stop(profile)

    assert calls == [
        (
            [str(vmrun_path), "-T", "ws", "stop", str(profile.vmx_path), "soft"],
            5,
        ),
        (
            [str(vmrun_path), "-T", "ws", "stop", str(profile.vmx_path), "hard"],
            5,
        ),
    ]


def test_stop_does_not_depend_on_vmrun_list_for_encrypted_vms(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    profile = _profile(tmp_path)
    calls: list[tuple[list[str], float]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append((args, timeout_seconds))
        return VmCommandResult(tuple(args), 0, "", "", 2)

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    provider.stop(profile)

    assert calls == [
        (
            [str(vmrun_path), "-T", "ws", "stop", str(profile.vmx_path), "soft"],
            5,
        )
    ]


def test_stop_treats_not_powered_on_as_success(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    profile = _profile(tmp_path)
    calls: list[list[str]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append(args)
        return VmCommandResult(
            tuple(args),
            1,
            "",
            f"Error: The virtual machine is not powered on: {profile.vmx_path}",
            2,
        )

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    provider.stop(profile)

    assert calls == [
        [str(vmrun_path), "-T", "ws", "stop", str(profile.vmx_path), "soft"]
    ]


def test_stop_waits_for_vmx_lock_before_snapshot_revert(tmp_path):
    profile = _profile(tmp_path)
    lock = Path(f"{profile.vmx_path}.lck")
    lock.mkdir()
    now = 0.0
    calls: list[list[str]] = []

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        calls.append(args)
        return VmCommandResult(tuple(args), 0, "", "", 2)

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        if now >= 1.0:
            lock.rmdir()

    provider = VmwareWorkstationProvider(
        vmrun_path=tmp_path / "vmrun.exe",
        command_timeout_seconds=10,
        stop_timeout_seconds=3,
        command_runner=run_command,
        sleep=sleep,
        monotonic=lambda: now,
    )

    provider.stop(profile)

    assert now == 1.0
    assert len(calls) == 1
    assert calls[0][-1] == "soft"


def test_stop_quarantines_when_vmx_lock_does_not_release(tmp_path):
    profile = _profile(tmp_path)
    Path(f"{profile.vmx_path}.lck").mkdir()
    now = 0.0

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    provider = VmwareWorkstationProvider(
        vmrun_path=tmp_path / "vmrun.exe",
        command_timeout_seconds=10,
        stop_timeout_seconds=2,
        command_runner=lambda args, _: VmCommandResult(tuple(args), 0, "", "", 2),
        sleep=sleep,
        monotonic=lambda: now,
    )

    with pytest.raises(VmOperationError) as captured:
        provider.stop(profile)

    assert captured.value.failure_type == "VM_STOP_FAILED"
    assert "VMX lock remained" in captured.value.reason
    assert str(profile.vmx_path) not in captured.value.reason


def test_public_operation_errors_do_not_expose_vmx_paths(tmp_path):
    vmrun_path = tmp_path / "vmrun.exe"
    profile = _profile(tmp_path)

    def run_command(args: list[str], timeout_seconds: float) -> VmCommandResult:
        return VmCommandResult(
            tuple(args),
            1,
            "",
            f"Cannot open {profile.vmx_path}",
            2,
        )

    provider = VmwareWorkstationProvider(
        vmrun_path=vmrun_path,
        command_timeout_seconds=10,
        stop_timeout_seconds=5,
        command_runner=run_command,
    )

    with pytest.raises(VmOperationError) as captured:
        provider.start(profile)

    assert captured.value.failure_type == "VM_START_FAILED"
    assert captured.value.reason == "Unable to start windows-eval"
    assert str(profile.vmx_path) not in captured.value.reason
