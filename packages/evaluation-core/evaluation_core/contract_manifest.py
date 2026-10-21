from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from evaluation_core.evaluation_contracts import CONTRACTS_DIR


class ContractManifestError(ValueError):
    """Raised when a contract-set manifest cannot be built or verified."""


OFFICIAL_CONTRACTS = {
    "SourcePreflightReport": "source-preflight-report.schema.json",
    "SourcePreflightManifest": "source-preflight-manifest-1.1.schema.json",
    "JobClosure": "job-closure.schema.json",
    "AgentRunRequest": "agent-run-request-1.3.schema.json",
    "EvidenceBundle": "evidence-bundle.schema.json",
    "EvaluationReport": "evaluation-report-3.2.schema.json",
    "BatchProgress": "batch-progress-2.0.schema.json",
}


def _canonical_schema_bytes(path: Path) -> bytes:
    raw_bytes = path.read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractManifestError(f"contract schema is not valid UTF-8: {path.name}") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def build_contract_set_manifest(
    contracts_dir: Path = CONTRACTS_DIR,
) -> dict[str, Any]:
    root = Path(contracts_dir)
    schemas: dict[str, dict[str, str]] = {}
    for contract_name, schema_name in OFFICIAL_CONTRACTS.items():
        schema_path = root / schema_name
        if not schema_path.is_file():
            raise ContractManifestError(
                f"official contract {contract_name} is missing: {schema_name}"
            )
        raw_bytes = _canonical_schema_bytes(schema_path)
        try:
            schema = json.loads(raw_bytes.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ContractManifestError(
                f"official contract {contract_name} is not valid UTF-8 JSON"
            ) from exc
        version = (
            schema.get("properties", {})
            .get("schemaVersion", {})
            .get("const")
        )
        if not isinstance(version, str) or not version:
            raise ContractManifestError(
                f"official contract {contract_name} has no constant schemaVersion"
            )
        schemas[contract_name] = {
            "schemaVersion": version,
            "sha256": _sha256(raw_bytes),
        }

    return {
        "contractSetVersion": "1.0",
        "contractSetHash": compute_contract_set_hash(root),
        "schemas": schemas,
    }


def compute_contract_set_hash(contracts_dir: Path = CONTRACTS_DIR) -> str:
    root = Path(contracts_dir)
    schema_paths = sorted(
        (path for path in root.rglob("*.schema.json") if path.is_file()),
        key=lambda path: path.relative_to(root).as_posix(),
    )
    if not schema_paths:
        raise ContractManifestError(f"no evaluation schemas found in {root}")

    digest = hashlib.sha256()
    for schema_path in schema_paths:
        relative_path = schema_path.relative_to(root).as_posix()
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_canonical_schema_bytes(schema_path))
        digest.update(b"\0")
    return f"sha256:{digest.hexdigest()}"


def verify_contract_set_manifest(
    manifest: Mapping[str, Any],
    contracts_dir: Path = CONTRACTS_DIR,
) -> dict[str, Any]:
    if not isinstance(manifest, Mapping):
        raise ContractManifestError("contract set manifest must be an object")
    expected = build_contract_set_manifest(contracts_dir)
    if dict(manifest) != expected:
        raise ContractManifestError("contract set manifest mismatch")
    return copy.deepcopy(expected)


def _sha256(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"
