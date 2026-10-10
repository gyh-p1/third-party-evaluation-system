from __future__ import annotations

import subprocess
import time
import os
from pathlib import Path
from typing import Callable

from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.vm_provider import VmCommandResult, VmOperationError


CommandRunner = Callable[[list[str], float], VmCommandResult]


class VmwareWorkstationProvider:
    def __init__(
        self,
        *,
        vmrun_path: str | Path,
        command_timeout_seconds: float,
        stop_timeout_seconds: float,
        vmrun_password: str | None = None,
        command_runner: CommandRunner | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.vmrun_path = Path(vmrun_path)
        self.command_timeout_seconds = command_timeout_seconds
        self.stop_timeout_seconds = stop_timeout_seconds
        self.vmrun_password = vmrun_password or None
        self.command_runner = command_runner or self._run_subprocess
        self.sleep = sleep
        self.monotonic = monotonic

    def validate(self, profile: RunnerProfile) -> None:
        if not self.vmrun_path.is_file():
            raise VmOperationError(
                "VMRUN_NOT_FOUND",
                "VMware vmrun executable is not available",
            )
        if profile.vmx_path is None or not profile.vmx_path.is_file():
            vm_name = profile.vm_name or profile.id
            raise VmOperationError(
                "VMX_NOT_FOUND",
                f"VM configuration for {vm_name} is not available",
            )
        snapshot = profile.snapshot
        if not snapshot:
            raise VmOperationError(
                "SNAPSHOT_NOT_FOUND",
                f"Baseline snapshot is not configured for {profile.vm_name or profile.id}",
            )
        result = self._execute(
            "VM_SNAPSHOT_QUERY_FAILED",
            "Unable to verify the configured baseline snapshot",
            "listSnapshots",
            str(profile.vmx_path),
        )
        snapshots = {line.strip() for line in result.stdout.splitlines()[1:] if line.strip()}
        if snapshot not in snapshots:
            raise VmOperationError(
                "SNAPSHOT_NOT_FOUND",
                f"Snapshot {snapshot} is not available for {profile.vm_name or profile.id}",
            )

    def start(self, profile: RunnerProfile) -> None:
        vmx_path = self._configured_vmx_path(profile)
        self._execute(
            "VM_START_FAILED",
            f"Unable to start {profile.vm_name or profile.id}",
            "start",
            str(vmx_path),
            "nogui",
        )

    def revert(self, profile: RunnerProfile) -> None:
        vmx_path = self._configured_vmx_path(profile)
        if not profile.snapshot:
            raise VmOperationError(
                "SNAPSHOT_NOT_FOUND",
                f"Baseline snapshot is not configured for {profile.vm_name or profile.id}",
            )
        self._execute(
            "SNAPSHOT_RESTORE_FAILED",
            f"Unable to restore the configured baseline for {profile.vm_name or profile.id}",
            "revertToSnapshot",
            str(vmx_path),
            profile.snapshot,
        )

    def is_running(self, profile: RunnerProfile) -> bool:
        vmx_path = self._configured_vmx_path(profile)
        result = self._execute(
            "VM_STATUS_FAILED",
            f"Unable to query {profile.vm_name or profile.id}",
            "list",
        )
        expected = self._normalized_path(vmx_path)
        running = {
            self._normalized_path(Path(line.strip()))
            for line in result.stdout.splitlines()[1:]
            if line.strip()
        }
        return expected in running

    def stop(self, profile: RunnerProfile) -> None:
        vmx_path = self._configured_vmx_path(profile)
        try:
            self._execute(
                "VM_STOP_FAILED",
                f"Unable to stop {profile.vm_name or profile.id}",
                "stop",
                str(vmx_path),
                "soft",
                timeout_seconds=self.stop_timeout_seconds,
                allow_not_powered_on=True,
            )
        except VmOperationError:
            self._execute(
                "VM_STOP_FAILED",
                f"Unable to force stop {profile.vm_name or profile.id}",
                "stop",
                str(vmx_path),
                "hard",
                timeout_seconds=self.stop_timeout_seconds,
                allow_not_powered_on=True,
            )
        # vmrun can acknowledge a soft stop before vmware-vmx releases its VMX
        # lock. Reverting during that interval leaves a stale lock and
        # quarantines the runner even though the guest shut down cleanly.
        self._wait_for_vmx_lock_release(vmx_path)

    def _wait_for_vmx_lock_release(self, vmx_path: Path) -> None:
        lock_path = Path(f"{vmx_path}.lck")
        deadline = self.monotonic() + self.stop_timeout_seconds
        while lock_path.exists():
            remaining = deadline - self.monotonic()
            if remaining <= 0:
                raise VmOperationError(
                    "VM_STOP_FAILED",
                    "VMX lock remained after the VM stop timeout",
                )
            self.sleep(min(0.5, remaining))

    @staticmethod
    def _configured_vmx_path(profile: RunnerProfile) -> Path:
        if profile.vmx_path is None:
            raise VmOperationError(
                "VMX_NOT_FOUND",
                f"VM configuration for {profile.vm_name or profile.id} is not available",
            )
        return profile.vmx_path

    @staticmethod
    def _normalized_path(path: Path) -> str:
        return os.path.normcase(str(path.resolve(strict=False)))

    def _execute(
        self,
        failure_type: str,
        failure_reason: str,
        *arguments: str,
        timeout_seconds: float | None = None,
        allow_not_powered_on: bool = False,
    ) -> VmCommandResult:
        args = [str(self.vmrun_path), "-T", "ws"]
        if self.vmrun_password:
            args.extend(["-vp", self.vmrun_password])
        args.extend(arguments)
        timeout = timeout_seconds or self.command_timeout_seconds
        try:
            result = self.command_runner(args, timeout)
        except subprocess.TimeoutExpired as exc:
            raise VmOperationError(failure_type, f"{failure_reason}: command timed out") from exc
        if result.exit_code != 0 and not (
            allow_not_powered_on and self._is_not_powered_on(result)
        ):
            raise VmOperationError(failure_type, failure_reason)
        return result

    @staticmethod
    def _is_not_powered_on(result: VmCommandResult) -> bool:
        text = f"{result.stdout}\n{result.stderr}".lower()
        return (
            "not powered on" in text
            or "virtual machine is not powered on" in text
            or "虚拟机未启动" in text
            or "虚拟机没有开机" in text
        )

    @staticmethod
    def _run_subprocess(args: list[str], timeout_seconds: float) -> VmCommandResult:
        started = time.perf_counter()
        completed = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        return VmCommandResult(
            args=tuple(args),
            exit_code=completed.returncode,
            stdout=completed.stdout.decode("utf-8", errors="replace"),
            stderr=completed.stderr.decode("utf-8", errors="replace"),
            duration_ms=duration_ms,
        )
