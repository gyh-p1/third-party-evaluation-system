"""Persist verified byte records before a VM can be restored; no Agent fetches."""
from pathlib import Path

from evaluation_core.raw_streams import verify_raw_capture_request


def persist_raw_artifacts(job_dir: Path, bundle: dict, manifest: dict) -> None:
    records = verify_raw_capture_request(bundle, manifest)
    root = job_dir.resolve()
    for relative, content in records.items():
        path = job_dir / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("unsafe raw artifact location")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as stream:
                stream.write(content)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError("raw artifact is immutable and differs from the received bytes")
        if path.read_bytes() != content:
            raise ValueError("raw artifact read-back failed")
