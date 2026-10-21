from __future__ import annotations

import json
import shutil
import re
from pathlib import Path

import pytest

from evaluation_core.contract_manifest import (
    ContractManifestError,
    build_contract_set_manifest,
    compute_contract_set_hash,
    verify_contract_set_manifest,
)
from evaluation_core.evaluation_contracts import CONTRACTS_DIR


def _copy_contracts(destination: Path, *, reverse: bool = False) -> Path:
    destination.mkdir()
    sources = sorted(CONTRACTS_DIR.glob("*.schema.json"), reverse=reverse)
    for source in sources:
        shutil.copyfile(source, destination / source.name)
    return destination


def test_manifest_reports_official_contract_versions():
    manifest = build_contract_set_manifest()

    assert manifest["contractSetVersion"] == "1.0"
    assert manifest["contractSetHash"].startswith("sha256:")
    assert manifest["schemas"] == {
        "SourcePreflightReport": {"schemaVersion": "1.0", "sha256": manifest["schemas"]["SourcePreflightReport"]["sha256"]},
        "SourcePreflightManifest": {"schemaVersion": "1.1", "sha256": manifest["schemas"]["SourcePreflightManifest"]["sha256"]},
        "JobClosure": {"schemaVersion": "1.0", "sha256": manifest["schemas"]["JobClosure"]["sha256"]},
        "AgentRunRequest": {
            "schemaVersion": "1.3",
            "sha256": manifest["schemas"]["AgentRunRequest"]["sha256"],
        },
        "EvidenceBundle": {
            "schemaVersion": "1.0",
            "sha256": manifest["schemas"]["EvidenceBundle"]["sha256"],
        },
        "EvaluationReport": {
            "schemaVersion": "3.2",
            "sha256": manifest["schemas"]["EvaluationReport"]["sha256"],
        },
        "BatchProgress": {
            "schemaVersion": "2.0",
            "sha256": manifest["schemas"]["BatchProgress"]["sha256"],
        },
    }
    assert all(
        item["sha256"].startswith("sha256:")
        for item in manifest["schemas"].values()
    )


@pytest.mark.parametrize("installer", ["install-agent-linux.sh", "install-agent-macos.sh"])
def test_native_installer_contract_pin_matches_current_schemas(installer):
    repository = Path(__file__).resolve().parents[4]
    content = (repository / "infra" / "remote-stack" / installer).read_text(encoding="utf-8")
    declared = re.search(r'expected_contract_hash="(sha256:[a-f0-9]{64})"', content)
    assert declared is not None
    assert declared.group(1) == compute_contract_set_hash()


def test_implementation_identity_changes_when_only_product_bytes_change(tmp_path):
    from evaluation_core.implementation_identity import implementation_identity
    module = tmp_path / "comparison.py"
    module.write_text("# first implementation\n", encoding="utf-8")
    before = implementation_identity("testComponent", tmp_path)
    module.write_text("# second implementation\n", encoding="utf-8")
    after = implementation_identity("testComponent", tmp_path)
    assert before["available"] and after["available"]
    assert before["components"]["testComponent"] != after["components"]["testComponent"]
    assert before["components"]["evaluationCore"] == after["components"]["evaluationCore"]


def test_contract_set_hash_is_independent_of_file_creation_order(tmp_path):
    forward = _copy_contracts(tmp_path / "forward")
    reverse = _copy_contracts(tmp_path / "reverse", reverse=True)

    assert compute_contract_set_hash(forward) == compute_contract_set_hash(reverse)


def test_contract_set_hash_is_independent_of_checkout_line_endings(tmp_path):
    lf_contracts = _copy_contracts(tmp_path / "lf")
    crlf_contracts = _copy_contracts(tmp_path / "crlf")

    for contracts, newline in ((lf_contracts, b"\n"), (crlf_contracts, b"\r\n")):
        for path in contracts.glob("*.schema.json"):
            normalized = path.read_bytes().replace(b"\r\n", b"\n")
            path.write_bytes(normalized.replace(b"\n", newline))

    assert compute_contract_set_hash(lf_contracts) == compute_contract_set_hash(crlf_contracts)


def test_contract_set_hash_includes_relative_schema_path(tmp_path):
    original = _copy_contracts(tmp_path / "original")
    renamed = _copy_contracts(tmp_path / "renamed")
    (renamed / "enums.schema.json").rename(renamed / "shared-enums.schema.json")

    assert compute_contract_set_hash(original) != compute_contract_set_hash(renamed)


def test_contract_set_hash_changes_when_raw_schema_bytes_change(tmp_path):
    original = _copy_contracts(tmp_path / "original")
    changed = _copy_contracts(tmp_path / "changed")
    target = changed / "enums.schema.json"
    target.write_bytes(target.read_bytes() + b"\n")

    assert compute_contract_set_hash(original) != compute_contract_set_hash(changed)


def test_manifest_rejects_a_missing_official_schema(tmp_path):
    contracts = _copy_contracts(tmp_path / "contracts")
    (contracts / "evidence-bundle.schema.json").unlink()

    with pytest.raises(ContractManifestError, match="EvidenceBundle"):
        build_contract_set_manifest(contracts)


def test_manifest_rejects_an_official_schema_without_a_constant_version(tmp_path):
    contracts = _copy_contracts(tmp_path / "contracts")
    path = contracts / "agent-run-request-1.3.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    del schema["properties"]["schemaVersion"]["const"]
    path.write_text(json.dumps(schema), encoding="utf-8")

    with pytest.raises(ContractManifestError, match="schemaVersion"):
        build_contract_set_manifest(contracts)


def test_manifest_verification_rejects_contract_drift(tmp_path):
    contracts = _copy_contracts(tmp_path / "contracts")
    manifest = build_contract_set_manifest(contracts)
    target = contracts / "enums.schema.json"
    target.write_bytes(target.read_bytes() + b"\n")

    with pytest.raises(ContractManifestError, match="contract set manifest mismatch"):
        verify_contract_set_manifest(manifest, contracts)


def test_manifest_verification_returns_a_defensive_copy():
    manifest = build_contract_set_manifest()

    verified = verify_contract_set_manifest(manifest)
    verified["schemas"]["AgentRunRequest"]["schemaVersion"] = "changed"

    assert manifest["schemas"]["AgentRunRequest"]["schemaVersion"] == "1.3"
