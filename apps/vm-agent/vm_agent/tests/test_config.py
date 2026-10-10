from vm_agent.app.config import load_settings


def test_agent_default_workspaces_use_repository_local_state_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CODECONVERT_STATE_ROOT", raising=False)

    settings = load_settings()

    assert settings.workspaces_dir == tmp_path / ".codeconvert-state/workspaces"


def test_agent_config_exposes_host_port_and_workspace(tmp_path):
    config_path = tmp_path / "agent.yaml"
    workspaces_dir = tmp_path / "configured-workspaces"
    config_path.write_text(
        f"""
server:
  host: "0.0.0.0"
  port: 19000
storage:
  workspaces_dir: "{workspaces_dir.as_posix()}"
evidence:
  max_output_bytes: 32
  max_observed_files: 64
  max_file_bytes: 4096
  max_snapshot_bytes: 16384
""".strip(),
        encoding="utf-8",
    )

    settings = load_settings(config_path)
    assert settings.host == "0.0.0.0"
    assert settings.port == 19000
    assert settings.workspaces_dir == workspaces_dir
    assert settings.max_output_bytes == 32
    assert settings.max_observed_files == 64
    assert settings.max_file_bytes == 4096
    assert settings.max_snapshot_bytes == 16384


def test_agent_uses_shared_state_root_when_workspace_is_not_configured(
    tmp_path, monkeypatch
):
    config_path = tmp_path / "agent.yaml"
    config_path.write_text("server:\n  port: 19000\n", encoding="utf-8")
    state_root = tmp_path / "shared-state"
    monkeypatch.setenv("CODECONVERT_STATE_ROOT", str(state_root))

    settings = load_settings(config_path)

    assert settings.workspaces_dir == state_root / "workspaces"


def test_agent_explicit_workspace_overrides_shared_state_root(tmp_path, monkeypatch):
    config_path = tmp_path / "agent.yaml"
    configured = tmp_path / "configured-workspaces"
    config_path.write_text(
        f"storage:\n  workspaces_dir: '{configured.as_posix()}'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CODECONVERT_STATE_ROOT", str(tmp_path / "shared-state"))

    settings = load_settings(config_path)

    assert settings.workspaces_dir == configured


def test_agent_config_normalizes_and_deduplicates_language_aliases(tmp_path):
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        "capabilities:\n  languages: [python, csharp, 'c#', dotnet, python]\n",
        encoding="utf-8",
    )

    settings = load_settings(config_path)

    assert settings.languages == ("python", "dotnet")
