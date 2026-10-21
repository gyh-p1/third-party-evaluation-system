"""Read a pinned offline supply manifest without importing/installing packages."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def inspect_dependency_catalog(path: Path | None, expected_digest: str | None) -> dict:
    if path is None:
        return {"status": "not-configured", "catalogDigest": None, "entries": []}
    try:
        if path.is_symlink() or path.stat().st_size > 256 * 1024:
            raise ValueError("unsafe or oversized catalog")
        content = path.read_bytes()
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        if digest != expected_digest:
            raise ValueError("catalog pin mismatch")
        from evaluation_core.evaluation_contracts import validate_evaluation_contract
        catalog = validate_evaluation_contract(json.loads(content))
        if catalog["kind"] != "codeconvert-offline-dependency-catalog":
            raise ValueError("wrong catalog kind")
        root, identities, entries = path.parent.resolve(), set(), []
        for item in catalog["entries"]:
            identity = (item["manager"], item["name"], item["version"])
            if identity in identities:
                raise ValueError("duplicate package identity")
            identities.add(identity)
            result = {"manager": item["manager"], "name": item["name"], "version": item["version"],
                "declaredAvailability": item["availability"], "artifactStatus": "unverified",
                "artifactDigest": None, "installationStatus": "UNVERIFIED"}
            if "artifactPath" in item:
                relative = item["artifactPath"]
                if relative.startswith("/") or "\\" in relative or ":" in relative or any(part in ("", ".", "..") for part in relative.split("/")):
                    raise ValueError("unsafe dependency artifact path")
                artifact = path.parent / relative
                if artifact.is_symlink() or not artifact.resolve().is_relative_to(root):
                    raise ValueError("dependency artifact escapes catalog root")
                if not artifact.is_file():
                    result["artifactStatus"] = "missing"
                elif artifact.stat().st_size > 512 * 1024 * 1024:
                    result["artifactStatus"] = "verification-bound-exceeded"
                else:
                    with artifact.open("rb") as stream:
                        actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
                    result.update(artifactDigest=actual, artifactStatus="verified" if actual == item["sha256"] else "hash-mismatch")
            entries.append(result)
        return {"status": "verified-catalog", "catalogDigest": digest, "entries": entries}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "unverified", "catalogDigest": None, "entries": [],
            "reason": "catalog missing, malformed, unpinned, or outside its allowed artifact scope"}
