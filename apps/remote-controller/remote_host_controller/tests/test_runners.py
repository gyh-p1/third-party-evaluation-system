from fastapi.testclient import TestClient
import time

from remote_host_controller.app.core.config import load_runner_profiles
from remote_host_controller.app.main import create_app
from remote_host_controller.app.models.lifecycle import RunnerLifecycleState
from remote_host_controller.tests.fakes import FakeAgentHealthClient, FakeVmProvider


def test_runners_lists_mock_runtime_provider(tmp_path):
    client = TestClient(create_app(jobs_dir=tmp_path))

    response = client.get("/api/runners")

    assert response.status_code == 200
    assert response.json() == {
        "runners": [
            {
                "id": "mock-vm-agent",
                "backend": "mock",
                "os": "linux",
                "arch": "x64",
                "supportedLanguages": ["python", "c", "cpp", "go", "powershell", "dotnet"],
                "supportsSnapshotRollback": False,
                "selectionPriority": 100,
            }
        ]
    }


def test_runners_can_be_loaded_from_vm_profiles(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    profiles_path.write_text(
        """
linux:
  vm_name: "linux-eval"
  target_os: "linux"
  target_arch: "x64"
  supported_languages: ["python", "go"]
  snapshot: "clean-base"
  agent_url: "http://linux-agent:9000"
  workdir: "/tmp/eval_jobs"
windows:
  vm_name: "windows-eval"
  target_os: "windows"
  target_arch: "x64"
  supported_languages: ["python", "powershell"]
  snapshot: "clean-base"
  agent_url: "http://windows-agent:9000"
  workdir: "C:\\eval_jobs"
""".strip(),
        encoding="utf-8",
    )
    client = TestClient(create_app(jobs_dir=tmp_path / "jobs", vm_profiles_path=profiles_path))

    response = client.get("/api/runners")

    assert response.status_code == 200
    assert response.json() == {
        "runners": [
            {
                "id": "linux-vm-agent-x64",
                "backend": "mock",
                "os": "linux",
                "arch": "x64",
                "supportedLanguages": ["python", "go"],
                "supportsSnapshotRollback": False,
                "selectionPriority": 100,
            },
            {
                "id": "windows-vm-agent-x64",
                "backend": "mock",
                "os": "windows",
                "arch": "x64",
                "supportedLanguages": ["python", "powershell"],
                "supportsSnapshotRollback": False,
                "selectionPriority": 100,
            },
        ]
    }


def test_runners_include_macos_profile_from_vm_profiles(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    profiles_path.write_text(
        """
macos:
  enabled: true
  vm_name: "macos-eval"
  target_os: "macos"
  target_arch: "arm64"
  supported_languages: ["c", "cpp", "ruby"]
  agent_url: "http://macos-agent:9000"
  workdir: "/tmp/eval_jobs"
""".strip(),
        encoding="utf-8",
    )

    profiles = load_runner_profiles(profiles_path, runner_mode="agent")

    assert len(profiles) == 1
    profile = profiles[0]
    assert profile.id == "macos-vm-agent-arm64"
    assert profile.os == "macos"
    assert profile.arch == "arm64"
    assert profile.supported_languages == ["c", "cpp", "ruby"]


def test_disabled_profiles_are_not_exposed_and_windows_keeps_vm_identity(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    vmx_path = tmp_path / "windows-eval" / "windows-eval.vmx"
    profiles_path.write_text(
        f"""
linux:
  enabled: false
  target_os: "linux"
  target_arch: "x64"
  supported_languages: ["python"]
windows:
  enabled: true
  vm_name: "windows-eval"
  target_os: "windows"
  target_arch: "x64"
  vmx_path: "{vmx_path.as_posix()}"
  snapshot: "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
  agent_url: "http://192.168.195.128:9000"
  supported_languages: ["python", "powershell"]
  supports_snapshot_rollback: true
""".strip(),
        encoding="utf-8",
    )

    profiles = load_runner_profiles(profiles_path, runner_mode="agent")

    assert len(profiles) == 1
    profile = profiles[0]
    assert profile.id == "windows-vm-agent-x64"
    assert profile.enabled is True
    assert profile.vm_name == "windows-eval"
    assert profile.vmx_path == vmx_path
    assert profile.snapshot == "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
    assert profile.supports_snapshot_rollback is True


def test_managed_runner_api_exposes_lifecycle_without_private_paths(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    vmx_path = tmp_path / "private" / "windows-eval.vmx"
    profiles_path.write_text(
        f"""
windows:
  enabled: true
  vm_name: "windows-eval"
  target_os: "windows"
  target_arch: "x64"
  vmx_path: "{vmx_path.as_posix()}"
  snapshot: "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
  agent_url: "http://192.168.195.128:9000"
  supported_languages: ["python"]
  supports_snapshot_rollback: true
""".strip(),
        encoding="utf-8",
    )
    client = TestClient(
        create_app(
            jobs_dir=tmp_path / "jobs",
            vm_profiles_path=profiles_path,
            vm_provider=FakeVmProvider(),
            agent_client=FakeAgentHealthClient(),
            start_background=False,
        )
    )

    response = client.get("/api/runners")

    assert response.status_code == 200
    runner = response.json()["runners"][0]
    assert runner["lifecycleState"] == "PREPARING"
    assert runner["ready"] is False
    assert runner["contaminated"] is False
    assert runner["baselineSnapshot"] == "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
    assert "vmxPath" not in runner
    assert str(vmx_path) not in response.text


def test_startup_prewarms_managed_runner_in_background(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    profiles_path.write_text(
        """
windows:
  enabled: true
  vm_name: "windows-eval"
  target_os: "windows"
  target_arch: "x64"
  vmx_path: "windows-eval.vmx"
  snapshot: "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
  agent_url: "http://192.168.195.128:9000"
  supported_languages: ["python"]
  supports_snapshot_rollback: true
""".strip(),
        encoding="utf-8",
    )
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        f"""
storage:
  jobs_dir: "{(tmp_path / "jobs").as_posix()}"
runner:
  mode: "agent"
vm:
  provider: "vmware-workstation"
  profiles_path: "{profiles_path.as_posix()}"
  startup_prepare: true
  cleanup_attempts: 3
  cleanup_retry_seconds: 0
""".strip(),
        encoding="utf-8",
    )
    provider = FakeVmProvider()
    app = create_app(
        config_path=config_path,
        vm_provider=provider,
        agent_client=FakeAgentHealthClient(),
    )

    with TestClient(app) as client:
        for _ in range(50):
            runner = client.get("/api/runners").json()["runners"][0]
            if runner["lifecycleState"] == "READY":
                break
            time.sleep(0.01)

    assert runner["lifecycleState"] == "READY"
    assert runner["ready"] is True
    assert provider.operations == ["validate", "stop", "revert", "start"]


def test_recover_endpoint_retries_a_quarantined_runner(tmp_path):
    profiles_path = tmp_path / "vm_profiles.yaml"
    profiles_path.write_text(
        """
windows:
  enabled: true
  vm_name: "windows-eval"
  target_os: "windows"
  target_arch: "x64"
  vmx_path: "windows-eval.vmx"
  snapshot: "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
  agent_url: "http://192.168.195.128:9000"
  supported_languages: ["python"]
  supports_snapshot_rollback: true
""".strip(),
        encoding="utf-8",
    )
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        f"""
storage:
  jobs_dir: "{(tmp_path / "jobs").as_posix()}"
runner:
  mode: "agent"
vm:
  profiles_path: "{profiles_path.as_posix()}"
  startup_prepare: false
  cleanup_attempts: 3
  cleanup_retry_seconds: 0
""".strip(),
        encoding="utf-8",
    )
    app = create_app(
        config_path=config_path,
        vm_provider=FakeVmProvider(),
        agent_client=FakeAgentHealthClient(),
    )
    app.state.runner_registry.set_state(
        "windows-vm-agent-x64",
        RunnerLifecycleState.QUARANTINED,
        contaminated=True,
        failure_type="SNAPSHOT_RESTORE_FAILED",
        failure_reason="revert failed",
    )

    with TestClient(app) as client:
        response = client.post("/api/runners/windows-vm-agent-x64/recover")
        assert response.status_code == 202
        for _ in range(50):
            runner = client.get("/api/runners").json()["runners"][0]
            if runner["lifecycleState"] == "READY":
                break
            time.sleep(0.01)

    assert runner["lifecycleState"] == "READY"
    assert runner["contaminated"] is False
