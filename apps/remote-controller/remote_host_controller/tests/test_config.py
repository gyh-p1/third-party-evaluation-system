from remote_host_controller.app.core.config import load_runner_profiles, load_settings
from remote_host_controller.app.main import create_app
from fastapi.testclient import TestClient


def test_comparison_preset_is_loaded_and_advertised(tmp_path):
    config = tmp_path / "controller.yaml"
    config.write_text("comparison:\n  preset: noise-tolerant-v1\n  text_tokens: [timestamps]\n  system_noise_patterns: []\n  tolerate_minor: false\n", encoding="utf-8")
    settings = load_settings(config)
    assert settings.comparison.text_tokens == ("timestamps",)
    assert settings.comparison.system_noise_patterns == ()
    assert settings.comparison.tolerate_minor is False
    app = create_app(jobs_dir=tmp_path / "jobs", config_path=config, start_background=False)
    with TestClient(app) as client:
        comparison = client.get("/api/health").json()["comparison"]
    assert comparison["preset"] == "noise-tolerant-v1"
    assert comparison["tolerate_minor"] is False
    orchestrator = app.state.job_service.dual_run_orchestrator
    result = orchestrator._comparator(
        {"bundleId": "s", "execution": {"status": "completed"}, "observations": {}},
        {"bundleId": "t", "execution": {"status": "completed"}, "observations": {}}, None,
    )
    assert '"preset":"noise-tolerant-v1"' in result["verdictReason"]


def test_controller_default_jobs_use_repository_local_state_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CODECONVERT_STATE_ROOT", raising=False)

    settings = load_settings()

    assert settings.jobs_dir == tmp_path / ".codeconvert-state/jobs"


def test_controller_config_exposes_host_port_jobs_and_profiles(tmp_path):
    profiles_path = tmp_path / "profiles.yaml"
    config_path = tmp_path / "controller.yaml"
    jobs_dir = tmp_path / "jobs"
    config_path.write_text(
        f"""
server:
  host: "0.0.0.0"
  port: 18443
storage:
  jobs_dir: "{jobs_dir.as_posix()}"
runner:
  mode: "agent"
vm:
  profiles_path: "{profiles_path.as_posix()}"
timeouts:
  total_job_seconds: 180
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(config_path)

    assert settings.host == "0.0.0.0"
    assert settings.port == 18443
    assert settings.jobs_dir == jobs_dir
    assert settings.runner_mode == "agent"
    assert settings.vm_profiles_path == profiles_path
    assert settings.agent_request_timeout_seconds == 180


def test_controller_uses_shared_state_root_when_jobs_dir_is_not_configured(
    tmp_path, monkeypatch
):
    config_path = tmp_path / "controller.yaml"
    config_path.write_text("server:\n  port: 18443\n", encoding="utf-8")
    state_root = tmp_path / "shared-state"
    monkeypatch.setenv("CODECONVERT_STATE_ROOT", str(state_root))

    settings = load_settings(config_path)

    assert settings.jobs_dir == state_root / "jobs"


def test_controller_explicit_jobs_dir_overrides_shared_state_root(tmp_path, monkeypatch):
    config_path = tmp_path / "controller.yaml"
    configured = tmp_path / "configured-jobs"
    config_path.write_text(
        f"storage:\n  jobs_dir: '{configured.as_posix()}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CODECONVERT_STATE_ROOT", str(tmp_path / "shared-state"))

    settings = load_settings(config_path)

    assert settings.jobs_dir == configured


def test_create_app_passes_configured_agent_timeout_to_job_service(tmp_path):
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        f"""
storage:
  jobs_dir: "{(tmp_path / "jobs").as_posix()}"
runner:
  mode: "agent"
timeouts:
  total_job_seconds: 240
""".strip(),
        encoding="utf-8",
    )

    app = create_app(config_path=config_path)

    assert app.state.agent_client._timeout == 240


def test_create_app_passes_agent_ready_poll_settings_to_lifecycle(tmp_path):
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        f"""
storage:
  jobs_dir: "{(tmp_path / "jobs").as_posix()}"
runner:
  mode: "agent"
timeouts:
  agent_ready_seconds: 240
  agent_poll_seconds: 5
""".strip(),
        encoding="utf-8",
    )

    app = create_app(
        config_path=config_path,
        vm_provider=object(),
        agent_client=object(),
    )

    assert app.state.vm_lifecycle.agent_ready_seconds == 240
    assert app.state.vm_lifecycle.agent_poll_seconds == 5


def test_controller_config_exposes_vmware_lifecycle_settings(tmp_path):
    config_path = tmp_path / "controller.yaml"
    vmrun_path = tmp_path / "VMware" / "vmrun.exe"
    config_path.write_text(
        f"""
vm:
  provider: "vmware-workstation"
  vmrun_path: "{vmrun_path.as_posix()}"
  vmrun_password_env: "CODECONVERT_VMWARE_PASSWORD"
  startup_prepare: true
  cleanup_attempts: 3
  cleanup_retry_seconds: 5
timeouts:
  vm_command_seconds: 60
  vm_stop_seconds: 30
  vm_start_seconds: 180
  agent_ready_seconds: 120
  agent_poll_seconds: 2
  agent_request_seconds: 300
  total_job_seconds: 300
  controller_poll_seconds: 2
  controller_job_timeout_seconds: 900
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(config_path)

    assert settings.vm.provider == "vmware-workstation"
    assert settings.vm.vmrun_path == vmrun_path
    assert settings.vm.vmrun_password_env == "CODECONVERT_VMWARE_PASSWORD"
    assert settings.vm.startup_prepare is True
    assert settings.vm.cleanup_attempts == 3
    assert settings.vm.cleanup_retry_seconds == 5
    assert settings.timeouts.vm_command_seconds == 60
    assert settings.timeouts.vm_stop_seconds == 30
    assert settings.timeouts.vm_start_seconds == 180
    assert settings.timeouts.agent_ready_seconds == 120
    assert settings.timeouts.agent_poll_seconds == 2
    assert settings.timeouts.agent_request_seconds == 300
    assert settings.timeouts.total_job_seconds == 300
    assert settings.timeouts.controller_poll_seconds == 2
    assert settings.timeouts.controller_job_timeout_seconds == 900


def test_controller_config_preserves_zero_cleanup_retry_for_deterministic_tests(tmp_path):
    config_path = tmp_path / "controller.yaml"
    config_path.write_text(
        """
vm:
  cleanup_retry_seconds: 0
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(config_path)

    assert settings.vm.cleanup_retry_seconds == 0


def test_runner_profile_loads_stable_id_and_selection_priority(tmp_path):
    profiles_path = tmp_path / "profiles.yaml"
    profiles_path.write_text(
        """
linux:
  id: linux-primary
  target_os: linux
  target_arch: amd64
  supported_languages: [python]
  selection_priority: 25
""".strip(),
        encoding="utf-8",
    )

    profile = load_runner_profiles(profiles_path)[0]

    assert profile.id == "linux-primary"
    assert profile.arch == "x64"
    assert profile.selection_priority == 25
    assert profile.to_public_dict()["selectionPriority"] == 25
