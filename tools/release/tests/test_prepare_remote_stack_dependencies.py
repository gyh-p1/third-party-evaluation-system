from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from tools.release.prepare_remote_stack_dependencies import (
    DependencyPreparationError,
    _parser as dependency_parser,
    build_windows_runtime,
    load_source_manifest,
)


def _write_zip(path: Path, entries: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)


def _sha256(path: Path) -> str:
    return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"


def test_dependency_cli_defaults_to_shared_cache_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    state_root = tmp_path / "state"
    monkeypatch.setenv("CODECONVERT_STATE_ROOT", str(state_root))

    args = dependency_parser().parse_args([])

    assert args.dependency_root == state_root / "cache/release-deps"
    assert args.source_cache == state_root / "cache/release-deps/sources"


def test_dependency_cli_source_cache_follows_explicit_dependency_root(
    tmp_path: Path,
):
    dependency_root = tmp_path / "custom-dependencies"

    args = dependency_parser().parse_args(
        ["--dependency-root", str(dependency_root)]
    )

    assert args.source_cache == dependency_root / "sources"


def test_build_windows_runtime_is_deterministic_and_bootstraps_pip(tmp_path: Path):
    embed = tmp_path / "python-embed.zip"
    pip_wheel = tmp_path / "pip.whl"
    _write_zip(
        embed,
        {
            "python.exe": b"fixture executable",
            "python312.zip": b"fixture stdlib",
            "python312._pth": b"python312.zip\r\n.\r\n#import site\r\n",
        },
    )
    _write_zip(
        pip_wheel,
        {
            "pip/__init__.py": b"__version__ = '26.1.2'\n",
            "pip/__main__.py": b"raise SystemExit(0)\n",
            "pip-26.1.2.dist-info/METADATA": b"Name: pip\nVersion: 26.1.2\n",
        },
    )

    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"
    build_windows_runtime(embed, pip_wheel, first, source_date_epoch=1784563200)
    build_windows_runtime(embed, pip_wheel, second, source_date_epoch=1784563200)

    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        assert archive.read("python312._pth") == (
            b"python312.zip\r\n.\r\n..\r\nLib\\site-packages\r\nimport site\r\n"
        )
        assert archive.read("Lib/site-packages/pip/__init__.py").startswith(b"__version__")
        assert "Lib/site-packages/pip-26.1.2.dist-info/METADATA" in archive.namelist()


@pytest.mark.parametrize(
    "bad_name",
    ["../escape.py", "/absolute.py", "safe/../../escape.py", "C:/escape.py"],
)
def test_build_windows_runtime_rejects_unsafe_archive_members(tmp_path: Path, bad_name: str):
    embed = tmp_path / "python-embed.zip"
    pip_wheel = tmp_path / "pip.whl"
    _write_zip(
        embed,
        {"python.exe": b"fixture", "python312._pth": b"python312.zip\n#import site\n"},
    )
    _write_zip(pip_wheel, {bad_name: b"unsafe"})

    with pytest.raises(DependencyPreparationError, match="unsafe archive member"):
        build_windows_runtime(embed, pip_wheel, tmp_path / "runtime.zip")


def test_source_manifest_requires_pinned_https_sources_and_sha256(tmp_path: Path):
    python_archive = tmp_path / "python.zip"
    pip_wheel = tmp_path / "pip.whl"
    python_archive.write_bytes(b"python")
    pip_wheel.write_bytes(b"pip")
    manifest = {
        "schemaVersion": "1.0",
        "pythonRuntime": {
            "version": "3.12.10",
            "url": "https://www.python.org/ftp/python/3.12.10/python.zip",
            "sha256": _sha256(python_archive),
            "filename": "python.zip",
        },
        "pip": {
            "version": "26.1.2",
            "url": "https://files.pythonhosted.org/packages/pip.whl",
            "sha256": _sha256(pip_wheel),
            "filename": "pip.whl",
        },
        "wheelTargets": [],
    }
    manifest_path = tmp_path / "sources.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = load_source_manifest(manifest_path)
    assert loaded["pythonRuntime"]["version"] == "3.12.10"

    manifest["pip"]["url"] = "http://example.test/pip.whl"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(DependencyPreparationError, match="HTTPS"):
        load_source_manifest(manifest_path)


def test_repository_source_manifest_covers_all_release_wheelhouses():
    repo_root = Path(__file__).resolve().parents[3]
    source_manifest = load_source_manifest(
        repo_root / "infra/remote-stack/dependency-sources.json"
    )
    release_files = json.loads(
        (repo_root / "infra/remote-stack/release-files.json").read_text(encoding="utf-8")
    )
    expected = set(release_files["dependencies"]["wheelhouses"])
    actual = {target["name"] for target in source_manifest["wheelTargets"]}
    assert actual == expected
    assert source_manifest["pythonRuntime"]["version"] == "3.12.10"
    assert source_manifest["pip"]["version"] == "26.1.2"


def test_runtime_path_explicitly_includes_release_parent(tmp_path: Path):
    embed = tmp_path / "python-embed.zip"
    pip_wheel = tmp_path / "pip.whl"
    _write_zip(
        embed,
        {"python.exe": b"fixture", "python312._pth": b"python312.zip\n.\n#import site\n"},
    )
    _write_zip(pip_wheel, {"pip/__init__.py": b""})
    output = tmp_path / "runtime.zip"

    build_windows_runtime(embed, pip_wheel, output)

    with zipfile.ZipFile(output) as archive:
        lines = archive.read("python312._pth").decode("utf-8").splitlines()
    assert lines.index("..") < lines.index("import site")
