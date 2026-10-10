from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


class ReleaseVerificationError(RuntimeError):
    pass


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def verify_release(root: Path) -> dict[str, Any]:
    root = Path(root).resolve(strict=True)
    manifest_path = root / "release-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleaseVerificationError("release-manifest.json is missing or invalid") from exc
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") != "1.0":
        raise ReleaseVerificationError("unsupported release manifest schema")
    expected_manifest_hash = manifest.get("manifestHash")
    unsigned = {key: value for key, value in manifest.items() if key != "manifestHash"}
    if expected_manifest_hash != _digest(_canonical(unsigned)):
        raise ReleaseVerificationError("release manifest hash mismatch")
    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise ReleaseVerificationError("release manifest files must be an array")
    expected = {"release-manifest.json"}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "size"}:
            raise ReleaseVerificationError("invalid release file entry")
        relative = entry["path"]
        if (
            not isinstance(relative, str)
            or not relative
            or "\\" in relative
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
            or relative in expected
        ):
            raise ReleaseVerificationError(f"unsafe or duplicate release path: {relative!r}")
        expected.add(relative)
        path = root.joinpath(*relative.split("/"))
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise ReleaseVerificationError(f"release path escapes the root: {relative}") from exc
        if path.is_symlink() or not resolved.is_file():
            raise ReleaseVerificationError(f"release file is missing or unsafe: {relative}")
        content = resolved.read_bytes()
        if _digest(content) != entry["sha256"] or len(content) != entry["size"]:
            raise ReleaseVerificationError(f"release file integrity mismatch: {relative}")
    actual = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
    }
    extras = sorted(actual - expected)
    missing = sorted(expected - actual)
    if extras or missing:
        raise ReleaseVerificationError(
            f"release file set mismatch; extra={extras}, missing={missing}"
        )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify an extracted CodeConvert release")
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    manifest = verify_release(args.root)
    print(json.dumps({
        "releaseVersion": manifest["releaseVersion"],
        "manifestHash": manifest["manifestHash"],
        "verified": True,
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
