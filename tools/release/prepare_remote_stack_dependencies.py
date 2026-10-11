from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import urllib.error
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.state_paths import resolve_state_path


class DependencyPreparationError(RuntimeError):
    """Raised when pinned offline dependencies cannot be prepared safely."""


class _DependencyArgumentParser(argparse.ArgumentParser):
    def parse_args(self, args=None, namespace=None):
        parsed = super().parse_args(args, namespace)
        if parsed.source_cache is None:
            parsed.source_cache = parsed.dependency_root / "sources"
        return parsed


_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_.-]+$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def _safe_relative(value: str, *, label: str) -> Path:
    posix = PurePosixPath(value.replace("\\", "/"))
    if (
        not value
        or posix.is_absolute()
        or any(part in {"", ".", ".."} for part in posix.parts)
        or (posix.parts and ":" in posix.parts[0])
    ):
        raise DependencyPreparationError(f"{label} must be a safe relative path: {value!r}")
    return Path(*posix.parts)


def _source(value: Any, *, label: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise DependencyPreparationError(f"{label} must be an object")
    required = {"version", "filename", "url", "sha256"}
    if not required.issubset(value):
        raise DependencyPreparationError(f"{label} is missing required source fields")
    result = {key: str(value[key]) for key in required}
    if not result["url"].startswith("https://"):
        raise DependencyPreparationError(f"{label} source must use HTTPS")
    if not _HASH.fullmatch(result["sha256"]):
        raise DependencyPreparationError(f"{label} must pin a lowercase SHA-256")
    if Path(result["filename"]).name != result["filename"]:
        raise DependencyPreparationError(f"{label} filename must not contain a path")
    return result


def load_source_manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DependencyPreparationError(f"invalid dependency source manifest: {path}") from exc
    if not isinstance(value, dict) or value.get("schemaVersion") != "1.0":
        raise DependencyPreparationError("dependency source manifest must use schemaVersion 1.0")
    value["pythonRuntime"] = _source(value.get("pythonRuntime"), label="pythonRuntime")
    value["pip"] = _source(value.get("pip"), label="pip")
    targets = value.get("wheelTargets")
    if not isinstance(targets, list):
        raise DependencyPreparationError("wheelTargets must be an array")
    names: set[str] = set()
    for target in targets:
        if not isinstance(target, dict):
            raise DependencyPreparationError("each wheel target must be an object")
        for field in ("name", "path", "lockFile", "platform"):
            if not isinstance(target.get(field), str) or not target[field]:
                raise DependencyPreparationError(f"wheel target requires {field}")
        if target["name"] in names:
            raise DependencyPreparationError(f"duplicate wheel target: {target['name']}")
        names.add(target["name"])
        _safe_relative(target["path"], label=f"{target['name']} path")
        _safe_relative(target["lockFile"], label=f"{target['name']} lockFile")
        versions = target.get("pythonVersions")
        abis = target.get("abis")
        if (
            not isinstance(versions, list)
            or not versions
            or not isinstance(abis, list)
            or len(versions) != len(abis)
            or any(not isinstance(item, str) or not _SAFE_TOKEN.fullmatch(item) for item in versions + abis)
            or not _SAFE_TOKEN.fullmatch(target["platform"])
        ):
            raise DependencyPreparationError(f"invalid Python/platform matrix for {target['name']}")
    return value


def _archive_entries(path: Path) -> dict[str, bytes]:
    entries: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                relative = _safe_relative(name.rstrip("/"), label="unsafe archive member")
                if info.is_dir():
                    continue
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise DependencyPreparationError(f"archive member cannot be a symlink: {name}")
                normalized = PurePosixPath(*relative.parts).as_posix()
                if normalized in entries:
                    raise DependencyPreparationError(f"duplicate archive member: {normalized}")
                entries[normalized] = archive.read(info)
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        if isinstance(exc, DependencyPreparationError):
            raise
        raise DependencyPreparationError(f"invalid ZIP archive: {path}") from exc
    return entries


def _patch_pth(content: bytes) -> bytes:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DependencyPreparationError("Python _pth file must be UTF-8/ASCII") from exc
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = [line for line in text.replace("\r\n", "\n").split("\n") if line]
    lines = [line for line in lines if line not in {"Lib\\site-packages", "Lib/site-packages"}]
    lines = [line for line in lines if line != ".."]
    lines = ["import site" if line.strip() == "#import site" else line for line in lines]
    if "import site" not in lines:
        lines.append("import site")
    insert_at = lines.index("import site")
    lines.insert(insert_at, "Lib\\site-packages")
    lines.insert(insert_at, "..")
    return (newline.join(lines) + newline).encode("utf-8")


def build_windows_runtime(
    python_embed: Path,
    pip_wheel: Path,
    output: Path,
    *,
    source_date_epoch: int = 0,
) -> Path:
    runtime = _archive_entries(Path(python_embed))
    wheel = _archive_entries(Path(pip_wheel))
    pth_names = [name for name in runtime if re.fullmatch(r"python\d+\._pth", name)]
    if len(pth_names) != 1:
        raise DependencyPreparationError("Python embeddable archive must contain exactly one root _pth file")
    runtime[pth_names[0]] = _patch_pth(runtime[pth_names[0]])
    for name, content in wheel.items():
        destination = f"Lib/site-packages/{name}"
        if destination in runtime:
            raise DependencyPreparationError(f"pip wheel collides with runtime entry: {destination}")
        runtime[destination] = content

    created = datetime.fromtimestamp(source_date_epoch, timezone.utc)
    zip_time = (1980, 1, 1, 0, 0, 0) if created.year < 1980 else (
        created.year, created.month, created.day, created.hour, created.minute, created.second
    )
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(runtime):
            info = zipfile.ZipInfo(name, date_time=zip_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            info.create_system = 3
            archive.writestr(info, runtime[name], compresslevel=9)
    os.replace(temporary, output)
    return output


def _obtain_source(source: Mapping[str, str], cache_root: Path, *, offline: bool) -> Path:
    destination = cache_root / source["filename"]
    if not destination.is_file():
        if offline:
            raise DependencyPreparationError(f"offline source cache is missing {source['filename']}")
        cache_root.mkdir(parents=True, exist_ok=True)
        partial = destination.with_suffix(destination.suffix + ".partial")
        try:
            with urllib.request.urlopen(source["url"], timeout=60) as response, partial.open("wb") as target:
                shutil.copyfileobj(response, target)
            os.replace(partial, destination)
        except (OSError, urllib.error.URLError) as exc:
            partial.unlink(missing_ok=True)
            raise DependencyPreparationError(f"failed to download {source['filename']}") from exc
    actual = _sha256(destination)
    if actual != source["sha256"]:
        raise DependencyPreparationError(
            f"source hash mismatch for {source['filename']}: expected {source['sha256']}, got {actual}"
        )
    return destination


def prepare_dependencies(
    *,
    repo_root: Path,
    dependency_root: Path,
    source_cache: Path,
    python_executable: Path,
    offline: bool = False,
) -> dict[str, Any]:
    repo_root = Path(repo_root).resolve(strict=True)
    dependency_root = Path(dependency_root).resolve()
    source_cache = Path(source_cache).resolve()
    manifest = load_source_manifest(repo_root / "infra/remote-stack/dependency-sources.json")
    python_archive = _obtain_source(manifest["pythonRuntime"], source_cache, offline=offline)
    pip_wheel = _obtain_source(manifest["pip"], source_cache, offline=offline)
    dependency_root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="remote-stack-deps-", dir=dependency_root) as raw_staging:
        staging = Path(raw_staging)
        runtime = staging / "windows-x64/python-runtime.zip"
        epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
        build_windows_runtime(python_archive, pip_wheel, runtime, source_date_epoch=epoch)
        for target in manifest["wheelTargets"]:
            destination = staging / _safe_relative(target["path"], label="wheel target path")
            lock_file = repo_root / _safe_relative(target["lockFile"], label="lock file")
            if not lock_file.is_file():
                raise DependencyPreparationError(f"missing lock file: {lock_file}")
            if offline:
                cached_wheelhouse = dependency_root / _safe_relative(
                    target["path"], label="wheel target path"
                )
                if not cached_wheelhouse.is_dir():
                    raise DependencyPreparationError(
                        f"offline wheel cache is missing {target['name']}"
                    )
                shutil.copytree(cached_wheelhouse, destination)
                continue
            destination.mkdir(parents=True, exist_ok=True)
            for version, abi in zip(target["pythonVersions"], target["abis"], strict=True):
                command = [
                    str(python_executable), "-m", "pip", "download",
                    "--disable-pip-version-check", "--only-binary=:all:", "--no-deps",
                    "--requirement", str(lock_file), "--dest", str(destination),
                    "--platform", target["platform"], "--python-version", version,
                    "--implementation", "cp", "--abi", abi,
                ]
                try:
                    subprocess.run(command, cwd=repo_root, check=True)
                except (OSError, subprocess.CalledProcessError) as exc:
                    raise DependencyPreparationError(
                        f"pip download failed for {target['name']} Python {version}/{abi}"
                    ) from exc

        for relative in (Path("windows-x64/python-runtime.zip"),) + tuple(
            _safe_relative(item["path"], label="wheel target path") for item in manifest["wheelTargets"]
        ):
            source = staging / relative
            destination = dependency_root / relative
            try:
                destination.relative_to(dependency_root)
            except ValueError as exc:
                raise DependencyPreparationError("dependency output escapes its root") from exc
            if destination.is_dir():
                shutil.rmtree(destination)
            elif destination.exists():
                destination.unlink()
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, destination)
            else:
                shutil.copy2(source, destination)

    files = []
    for path in sorted(dependency_root.rglob("*")):
        if path.is_file() and source_cache not in path.parents and path.name != "dependency-provenance.json":
            files.append({
                "path": path.relative_to(dependency_root).as_posix(),
                "sha256": _sha256(path),
                "size": path.stat().st_size,
            })
    provenance = {
        "schemaVersion": "1.0",
        "pythonRuntime": manifest["pythonRuntime"],
        "pip": manifest["pip"],
        "files": files,
    }
    (dependency_root / "dependency-provenance.json").write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return provenance


def _parser() -> argparse.ArgumentParser:
    repo_root = Path(__file__).resolve().parents[2]
    dependency_root = resolve_state_path(repo_root, "cache", "release-deps")
    parser = _DependencyArgumentParser(
        description="Prepare pinned offline dependencies for remote stack release"
    )
    parser.add_argument("--repo-root", type=Path, default=repo_root)
    parser.add_argument("--dependency-root", type=Path, default=dependency_root)
    parser.add_argument("--source-cache", type=Path)
    parser.add_argument("--python-executable", type=Path, default=Path(sys.executable))
    parser.add_argument("--offline", action="store_true")
    return parser


def main() -> int:
    args = _parser().parse_args()
    result = prepare_dependencies(
        repo_root=args.repo_root,
        dependency_root=args.dependency_root,
        source_cache=args.source_cache,
        python_executable=args.python_executable,
        offline=args.offline,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
