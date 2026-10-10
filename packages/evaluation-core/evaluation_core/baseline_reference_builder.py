from __future__ import annotations

import hashlib
from typing import Any


def compute_artifact_hash(content: str | bytes) -> str:
    if isinstance(content, str):
        content = content.encode("utf-8")
    digest = hashlib.sha256(content).hexdigest()
    return f"sha256:{digest}"


def compute_toolchain_fingerprint(commands: dict[str, Any] | None = None) -> dict[str, Any]:
    return {}


def build_baseline_reference(
    *,
    artifact_hash: str,
    input_profile_hash: str,
    artifact_language: str,
    os: str,
    arch: str,
    snapshot: str,
    toolchain_fingerprint: dict[str, Any],
    collector_version: str,
    agent_version: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0",
        "kind": "codeconvert-baseline-reference",
        "artifactHash": artifact_hash,
        "inputProfileHash": input_profile_hash,
        "artifactLanguage": artifact_language,
        "os": os,
        "arch": arch,
        "snapshot": snapshot,
        "toolchainFingerprint": toolchain_fingerprint,
        "collectorVersion": collector_version,
        "agentVersion": agent_version,
    }
