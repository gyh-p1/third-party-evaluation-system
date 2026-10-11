"""Helpers for building the admission form fields the /api/jobs gate now requires.

The submission endpoint takes a classification (classifier output row) and a
batch authorization alongside the capsule. These builders derive a *matching*
classification from a capsule (same caseId, direction, and source digests) plus
a valid batch authorization, so existing success-path tests still queue jobs and
exercise the downstream flow.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any

from evaluation_core.submission_admission import SANCTIONED_CLASSIFIER_SHA256
from evaluation_core.contract_manifest import compute_contract_set_hash

SANCTIONED = next(iter(SANCTIONED_CLASSIFIER_SHA256))


def valid_batch_authorization(**overrides: Any) -> dict[str, Any]:
    auth = {
        "batchId": "batch-test",
        "authorizedAt": "2026-01-01T00:00:00Z",
        "authorizedBy": "human-reviewer",
        "vmIsolation": {"confirmed": True, "snapshotRollback": True, "cleanupVerified": True},
        "networkIsolation": {"configured": False},
        "dataSource": {"syntheticDataOnly": True, "noRealCredentials": True,
                       "noProductionData": True, "confirmation": "placeholder credentials only"},
        "scope": "所有非BLOCKED任务",
        "validUntil": "2030-12-31T23:59:59Z",
        "contractHash": compute_contract_set_hash(),
    }
    auth.update(overrides)
    return auth


def classification_for(capsule_bytes: bytes, *, case_id: str | None = None,
                       classifier_sha: str = SANCTIONED, admission_status: str = "ALLOWED",
                       blocking_reason: str | None = None, requires_iso: bool = False,
                       credential: int = 0, review_groups: list[str] | None = None,
                       network_scope: str | None = None) -> dict[str, Any]:
    direction, manifest_case, files = "", "", []
    try:
        with zipfile.ZipFile(io.BytesIO(capsule_bytes)) as archive:
            names = archive.namelist()
            if "comparison_manifest.json" in names:
                manifest = json.loads(archive.read("comparison_manifest.json"))
                src = manifest.get("source", {}).get("artifactLanguage", "")
                tgt = manifest.get("target", {}).get("artifactLanguage", "")
                direction = f"{src}-to-{tgt}"
                manifest_case = str(manifest.get("caseId", ""))
            elif "source_preflight_manifest.json" in names:
                manifest = json.loads(archive.read("source_preflight_manifest.json"))
                direction = manifest["conversionDirection"]
                manifest_case = manifest["caseId"]
            for name in names:
                normalized = name.replace("\\", "/")
                if normalized.startswith("source/") and not normalized.endswith("/"):
                    files.append({"name": normalized.split("/")[-1],
                                  "sha256": hashlib.sha256(archive.read(name)).hexdigest(),
                                  "credentialFindings": ["cred"] * credential,
                                  "network_targets": [{"scope": network_scope}] if network_scope else []})
    except zipfile.BadZipFile:
        pass
    cid = case_id or manifest_case
    return {
        "id": cid, "dir": direction, "case": cid, "cls": "LOW_SIGNAL",
        "admissionStatus": admission_status, "blockingReason": blocking_reason,
        "requiresNetworkIsolation": requires_iso, "classifierSha256": classifier_sha,
        "details": {"reviewGroups": review_groups or [], "files": files},
    }


def admission_data(capsule_bytes: bytes, *, case_id: str | None = None,
                   batch_auth: dict[str, Any] | None = None, **cls_overrides: Any) -> dict[str, str]:
    return {
        "classification": json.dumps(classification_for(capsule_bytes, case_id=case_id, **cls_overrides)),
        "batchAuthorization": json.dumps(batch_auth or valid_batch_authorization()),
    }
