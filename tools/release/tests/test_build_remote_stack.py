from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from tools.release.build_remote_stack import (
    ReleaseBuildError,
    ReleaseConflictError,
    _parser as build_parser,
    build_remote_stack,
    verify_remote_stack,
)


@pytest.mark.parametrize("installer", ["install-agent-linux.sh", "install-agent-macos.sh"])
def test_installer_contract_pin_matches_current_release_contracts(installer):
    from evaluation_core.contract_manifest import compute_contract_set_hash

    repo_root = Path(__file__).resolve().parents[3]
    content = (repo_root / "infra/remote-stack" / installer).read_text(encoding="utf-8")
    pin = re.search(r'^expected_contract_hash="(sha256:[0-9a-f]{64})"$', content, re.MULTILINE)
    assert pin is not None
    assert pin.group(1) == compute_contract_set_hash(repo_root / "packages/evaluation-contracts")


def _sha256(path: Path) -> str:
    return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"


def test_build_cli_defaults_to_shared_release_and_dependency_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    state_root = tmp_path / "state"
    monkeypatch.setenv("CODECONVERT_STATE_ROOT", str(state_root))

    args = build_parser().parse_args([])

    assert args.output_dir == state_root / "releases"
    assert args.dependency_root == state_root / "cache/release-deps"


def _fixture(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    deps = tmp_path / "deps"
    (repo / "infra/remote-stack").mkdir(parents=True)
    (repo / "packages/evaluation-contracts").mkdir(parents=True)
    (repo / "packages/evaluation-contracts/safe.schema.json").write_text(
        '{"$schema":"https://json-schema.org/draft/2020-12/schema","type":"object"}\n',
        encoding="utf-8",
    )
    (repo / "payload").mkdir()
    (repo / "payload/controller.py").write_text("ROLE = 'controller'\n", encoding="utf-8")
    (repo / "payload/agent.py").write_text("ROLE = 'agent'\n", encoding="utf-8")
    (repo / "payload/secret.env").write_text("TOKEN=must-not-ship\n", encoding="utf-8")
    (repo / "payload/registry_collector.py").write_text("FORBIDDEN = True\n", encoding="utf-8")
    for script_name in ["install-controller.ps1", "install-agent-windows.ps1", "install-agent-linux.sh", "install-agent-macos.sh"]:
        (repo / "infra/remote-stack" / script_name).write_text(
            f"safe installer fixture: {script_name}\n", encoding="utf-8"
        )
    release_files = {
        "schemaVersion": "1.0",
        "files": [
            {"source": "payload/controller.py", "destination": "payload/controller/controller.py"},
            {"source": "payload/agent.py", "destination": "payload/agent/agent.py"},
            {"source": "infra/remote-stack/install-controller.ps1", "destination": "install-controller.ps1"},
            {"source": "infra/remote-stack/install-agent-windows.ps1", "destination": "install-agent-windows.ps1"},
            {"source": "infra/remote-stack/install-agent-linux.sh", "destination": "install-agent-linux.sh"},
            {"source": "infra/remote-stack/install-agent-macos.sh", "destination": "install-agent-macos.sh"},
        ],
        "dependencies": {
            "windowsRuntime": "windows-x64/python-runtime.zip",
            "wheelhouses": {
                "controller-windows-x64": {
                    "path": "windows-x64/controller",
                    "lockFile": "infra/remote-stack/requirements-controller.lock",
                },
                "agent-windows-x64": {
                    "path": "windows-x64/agent",
                    "lockFile": "infra/remote-stack/requirements-agent.lock",
                },
                "agent-linux-x64": {
                    "path": "linux-x64/agent",
                    "lockFile": "infra/remote-stack/requirements-agent.lock",
                },
                "agent-macos-x64": {
                    "path": "macos-x64/agent",
                    "lockFile": "infra/remote-stack/requirements-agent.lock",
                },
            },
        },
        "roleEntrypoints": {
            "controller": "install-controller.ps1",
            "agentWindows": "install-agent-windows.ps1",
            "agentLinux": "install-agent-linux.sh",
            "agentMacos": "install-agent-macos.sh",
        },
    }
    (repo / "infra/remote-stack/release-files.json").write_text(
        json.dumps(release_files), encoding="utf-8"
    )
    for lock_name in ["requirements-controller.lock", "requirements-agent.lock"]:
        (repo / "infra/remote-stack" / lock_name).write_text(
            "safe-dependency==1.0.0\n", encoding="utf-8"
        )
    for relative in [
        "windows-x64/controller/safe_dependency-1.0.0-py3-none-any.whl",
        "windows-x64/agent/safe_dependency-1.0.0-py3-none-any.whl",
        "linux-x64/agent/safe_dependency-1.0.0-py3-none-any.whl",
        "macos-x64/agent/safe_dependency-1.0.0-py3-none-any.whl",
    ]:
        target = deps / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"safe wheel {relative}\n".encode())
    runtime = deps / "windows-x64/python-runtime.zip"
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_bytes(b"safe fixed python runtime fixture\n")
    return repo, deps


def test_build_is_allowlisted_hashed_and_reproducible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo, deps = _fixture(tmp_path)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1784563200")

    first = build_remote_stack(
        repo_root=repo,
        output_dir=tmp_path / "out-a",
        release_version="1.0.0",
        dependency_root=deps,
    )
    second = build_remote_stack(
        repo_root=repo,
        output_dir=tmp_path / "out-b",
        release_version="1.0.0",
        dependency_root=deps,
    )

    assert first.read_bytes() == second.read_bytes()
    assert _sha256(first) == _sha256(second)
    verified = verify_remote_stack(first)
    assert verified["releaseVersion"] == "1.0.0"
    assert verified["createdAt"] == "2026-07-20T16:00:00Z"
    assert verified["contractSetHash"].startswith("sha256:")
    assert verified["manifestHash"].startswith("sha256:")
    assert verified["windowsRuntime"]["sha256"].startswith("sha256:")
    assert set(verified["wheelhouses"]) == {
        "controller-windows-x64", "agent-windows-x64", "agent-linux-x64", "agent-macos-x64"
    }
    assert all(item["sha256"].startswith("sha256:") for item in verified["files"])
    schema_path = Path(__file__).resolve().parents[3] / "infra/remote-stack/release-manifest.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(verified)

    with zipfile.ZipFile(first) as archive:
        names = set(archive.namelist())
        assert not any("secret.env" in name for name in names)
        assert not any("registry_collector.py" in name for name in names)
        assert not any("__pycache__" in name or "/tests/" in name for name in names)
        assert any(name.endswith("/release-manifest.json") for name in names)


def test_build_is_reproducible_across_checkout_line_endings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    lf_repo, lf_deps = _fixture(tmp_path / "lf")
    crlf_repo, crlf_deps = _fixture(tmp_path / "crlf")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1784563200")

    for repo, newline in ((lf_repo, b"\n"), (crlf_repo, b"\r\n")):
        for path in repo.rglob("*"):
            if not path.is_file():
                continue
            content = path.read_bytes()
            try:
                content.decode("utf-8")
            except UnicodeDecodeError:
                continue
            normalized = content.replace(b"\r\n", b"\n")
            path.write_bytes(normalized.replace(b"\n", newline))

    lf_archive = build_remote_stack(
        repo_root=lf_repo,
        output_dir=tmp_path / "out-lf",
        release_version="1.0.0",
        dependency_root=lf_deps,
    )
    crlf_archive = build_remote_stack(
        repo_root=crlf_repo,
        output_dir=tmp_path / "out-crlf",
        release_version="1.0.0",
        dependency_root=crlf_deps,
    )

    assert lf_archive.read_bytes() == crlf_archive.read_bytes()


def test_building_new_version_preserves_existing_release_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo, deps = _fixture(tmp_path)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1784563200")
    output = tmp_path / "out"
    output.mkdir()
    old_archive = output / "codeconvert-remote-stack-1.0.0-windows-linux-x64.zip"
    old_checksum = old_archive.with_suffix(".zip.sha256")
    old_archive.write_bytes(b"immutable 1.0.0 archive sentinel\n")
    old_checksum.write_bytes(b"immutable 1.0.0 checksum sentinel\n")
    expected = {
        old_archive: (old_archive.read_bytes(), old_archive.stat().st_mtime_ns),
        old_checksum: (old_checksum.read_bytes(), old_checksum.stat().st_mtime_ns),
    }

    new_archive = build_remote_stack(
        repo_root=repo,
        output_dir=output,
        release_version="1.0.1",
        dependency_root=deps,
    )

    assert new_archive.name == "codeconvert-remote-stack-1.0.1-windows-linux-macos-x64.zip"
    assert new_archive.is_file()
    assert new_archive.with_suffix(".zip.sha256").is_file()
    for path, (content, modified_ns) in expected.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == modified_ns


def test_rejects_forbidden_allowlist_entries_and_missing_locked_wheels(tmp_path: Path):
    repo, deps = _fixture(tmp_path)
    config_path = repo / "infra/remote-stack/release-files.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["files"].append({
        "source": "payload/registry_collector.py",
        "destination": "payload/agent/registry_collector.py",
    })
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ReleaseBuildError, match="forbidden"):
        build_remote_stack(
            repo_root=repo, output_dir=tmp_path / "out", release_version="1.0.0", dependency_root=deps
        )

    repo, deps = _fixture(tmp_path / "missing")
    (deps / "linux-x64/agent/safe_dependency-1.0.0-py3-none-any.whl").unlink()
    with pytest.raises(ReleaseBuildError, match="safe-dependency"):
        build_remote_stack(
            repo_root=repo, output_dir=tmp_path / "missing-out", release_version="1.0.0", dependency_root=deps
        )


def test_rejects_shared_local_state_from_release_allowlist(tmp_path: Path):
    repo, deps = _fixture(tmp_path)
    state_file = repo / ".codeconvert-state/artifacts/report.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("{}\n", encoding="utf-8")
    config_path = repo / "infra/remote-stack/release-files.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["files"].append(
        {
            "source": ".codeconvert-state/artifacts/report.json",
            "destination": "payload/controller/report.json",
        }
    )
    config_path.write_text(json.dumps(config), encoding="utf-8")

    with pytest.raises(ReleaseBuildError, match="forbidden"):
        build_remote_stack(
            repo_root=repo,
            output_dir=tmp_path / "out",
            release_version="1.0.0",
            dependency_root=deps,
        )


def test_same_version_with_different_manifest_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo, deps = _fixture(tmp_path)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1784563200")
    output = tmp_path / "out"
    archive = build_remote_stack(
        repo_root=repo, output_dir=output, release_version="1.0.0", dependency_root=deps
    )
    assert archive.is_file()
    checksum = archive.with_suffix(".zip.sha256")
    checksum.unlink()
    assert build_remote_stack(
        repo_root=repo, output_dir=output, release_version="1.0.0", dependency_root=deps
    ) == archive
    assert checksum.is_file()

    (repo / "payload/controller.py").write_text("ROLE = 'changed'\n", encoding="utf-8")
    with pytest.raises(ReleaseConflictError, match="same release version"):
        build_remote_stack(
            repo_root=repo, output_dir=output, release_version="1.0.0", dependency_root=deps
        )


def test_verify_rejects_tampered_archive(tmp_path: Path):
    repo, deps = _fixture(tmp_path)
    archive = build_remote_stack(
        repo_root=repo, output_dir=tmp_path / "out", release_version="1.0.0", dependency_root=deps
    )
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(archive, "a") as target:
            root = archive.stem.replace("-windows-linux-macos-x64", "")
            target.writestr(f"{root}/payload/controller/controller.py", "tampered\n")
    with pytest.raises(ReleaseBuildError, match="hash"):
        verify_remote_stack(archive)


def test_repository_allowlist_and_locks_have_the_required_boundaries():
    repo_root = Path(__file__).resolve().parents[3]
    config = json.loads(
        (repo_root / "infra/remote-stack/release-files.json").read_text(encoding="utf-8")
    )
    sources = [entry["source"].replace("\\", "/").lower() for entry in config["files"]]
    destinations = [entry["destination"].replace("\\", "/").lower() for entry in config["files"]]
    assert len(sources) == len(set(sources))
    assert len(destinations) == len(set(destinations))
    # The coordinated protocol upgrade must ship every schema referenced by
    # the loader and both newly imported product modules, without shipping tests.
    schema_sources = {
        path.relative_to(repo_root).as_posix().lower()
        for path in (repo_root / "packages/evaluation-contracts").rglob("*.schema.json")
    }
    assert schema_sources <= set(sources)
    assert {
        "packages/evaluation-core/evaluation_core/phase_timeouts.py",
        "apps/remote-controller/remote_host_controller/app/services/artifact_readiness.py",
    } <= set(sources)
    forbidden = [
        "/tests/", "__pycache__", ".pytest_cache", "/configs/", "/jobs/", "/logs/",
        "local-conversion-artifacts", "vm-agent-workspaces", "registry_collector.py",
        "network_collector.py", ".env",
    ]
    assert not [path for path in sources + destinations if any(token in f"/{path}" for token in forbidden)]

    controller_lock = (
        repo_root / "infra/remote-stack/requirements-controller.lock"
    ).read_text(encoding="utf-8").lower()
    agent_lock = (
        repo_root / "infra/remote-stack/requirements-agent.lock"
    ).read_text(encoding="utf-8").lower()
    for required in [
        "fastapi==", "uvicorn==", "python-multipart==", "httpx==", "pyyaml==",
        "jsonschema==", "pydantic==", "starlette==", "anyio==", "httpcore==",
        'colorama==0.4.6; platform_system == "windows"',
    ]:
        assert required in controller_lock
        assert required in agent_lock
    assert "psutil==" not in controller_lock
    assert "psutil==" in agent_lock
