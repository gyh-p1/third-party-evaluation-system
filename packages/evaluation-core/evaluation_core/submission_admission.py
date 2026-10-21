"""Submission-end admission consumer and batch-authorization validator (Spec05 / T01-d).

The safety classifier (tools/safety_classifier_v2.py) only produces blocking
findings; it never grants execution permission. This module is the PLATFORM-side
consumer that turns a classification plus a human-signed batch authorization into
an allow/block decision, so a job cannot be queued unless it was actually
admitted. It is the server-side counterpart to the Agent-side gate in
references/workflow/classifier-agent-gate.md.

Deliberate correction of Spec05 §3.3: that pseudocode "lifted" a stale
``public_network_unverified`` block when the batch declared isolation configured,
which let a classification that ALSO carried credential findings fall through to
``allowed``. This implementation never lifts a BLOCKED classification at
submission time — lifting requires RE-CLASSIFICATION under the new isolation
condition (Spec05 §3.4) — additionally blocks any row carrying credential
findings as defense in depth, and defaults unknown / non-ALLOWED statuses to
blocked.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from collections import Counter
from typing import Any

# The only classifier build whose verdicts the platform trusts. Unknown builds
# are refused (default-deny); override via JobService config when the sanctioned
# classifier SHA changes.
SANCTIONED_CLASSIFIER_SHA256 = frozenset({
    "299f339b57dfb83ce2b9bf1fe640c2b32ccdb6badf8c898a7116f7613d26f57f",  # v2.5
    "9a74610cbd293dea2280002a43edf71f28be3fc4e64ea866dcd2224b1c34d28d",  # v2.6, exact reviewed metadata/field-context build
})

_SUPPORTED_SCOPE = "所有非BLOCKED任务"


@dataclass(frozen=True)
class Task:
    task_id: str
    direction: str
    case_id: str
    source_file_hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Batch:
    batch_id: str
    tasks: tuple[Task, ...] = ()


@dataclass(frozen=True)
class Classification:
    task_id: str
    direction: str
    case_id: str
    admission_status: str
    blocking_reason: str | None
    requires_network_isolation: bool
    has_public_network_target: bool
    classification_label: str
    review_groups: tuple[str, ...]
    classifier_sha256: str
    source_file_hashes: dict[str, str]
    credential_finding_count: int
    valid: bool = True
    parse_error: str | None = None
    source_file_records: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class AllowedTask:
    task_id: str
    batch_auth_ref: str
    classification: str
    review_groups: tuple[str, ...]
    admission_status: str = "APPROVED"


@dataclass(frozen=True)
class BlockedTask:
    task_id: str
    blocking_reason: str
    reason: str
    action: str
    details: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class SubmissionPlan:
    allowed: tuple[AllowedTask, ...]
    blocked: tuple[BlockedTask, ...]
    summary: dict[str, Any]


def parse_classification(row: Any) -> Classification:
    """Parse one classifier output row; default-deny on any malformed input."""
    if not isinstance(row, dict):
        return _invalid_classification("", "classification is not an object")
    task_id = str(row.get("id") or row.get("taskId") or "")
    direction = str(row.get("dir") or row.get("direction") or "")
    case_id = str(row.get("case") or row.get("caseId") or "")
    status = row.get("admissionStatus")
    blocking = row.get("blockingReason")
    details = row.get("details") if isinstance(row.get("details"), dict) else {}
    files = details.get("files") if isinstance(details.get("files"), list) else []
    source_hashes: dict[str, str] = {}
    source_records: list[tuple[str, str]] = []
    seen_locations: set[str] = set()
    names_with_locations: dict[str, bool] = {}
    credential_count = 0
    has_public_target = False
    for entry in files:
        if not isinstance(entry, dict):
            return _invalid_classification(task_id, "malformed file entry")
        name, sha = entry.get("name"), entry.get("sha256")
        if not isinstance(name, str) or not name or not isinstance(sha, str) or not sha:
            return _invalid_classification(task_id, "file name/digest is missing or malformed")
        location = entry.get("path")
        located = isinstance(location, str) and bool(location)
        if located and location in seen_locations:
            return _invalid_classification(task_id, "duplicate classified file location")
        if name in names_with_locations and not (located and names_with_locations[name]):
            return _invalid_classification(task_id, "ambiguous duplicate classified file name")
        if located:
            seen_locations.add(location)
        names_with_locations[name] = located
        digest = sha.lower().removeprefix("sha256:")
        source_hashes[name] = digest  # Display view only; basename collisions cannot erase identity records.
        source_records.append((name, digest))
        findings = entry.get("credentialFindings")
        if isinstance(findings, list):
            credential_count += len(findings)
        for target in entry.get("network_targets", []) or []:
            if isinstance(target, dict) and target.get("scope") in ("public", "hostname"):
                has_public_target = True
    review_groups = details.get("reviewGroups")
    review_groups = tuple(review_groups) if isinstance(review_groups, list) else ()
    if not task_id or not direction or not isinstance(status, str):
        return _invalid_classification(task_id, "missing identity or admissionStatus")
    if blocking is not None and not isinstance(blocking, str):
        return _invalid_classification(task_id, "blockingReason must be string or null")
    return Classification(
        task_id=task_id, direction=direction, case_id=case_id,
        admission_status=status, blocking_reason=blocking,
        requires_network_isolation=bool(row.get("requiresNetworkIsolation")),
        has_public_network_target=has_public_target,
        classification_label=str(row.get("cls") or ""),
        review_groups=review_groups, classifier_sha256=str(row.get("classifierSha256") or ""),
        source_file_hashes=source_hashes, credential_finding_count=credential_count,
        source_file_records=tuple(source_records),
    )


def _invalid_classification(task_id: str, error: str) -> Classification:
    return Classification(
        task_id=task_id, direction="", case_id="", admission_status="INVALID",
        blocking_reason=None, requires_network_isolation=False, has_public_network_target=False,
        classification_label="", review_groups=(), classifier_sha256="", source_file_hashes={},
        credential_finding_count=0, valid=False, parse_error=error,
    )


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def validate_batch_authorization(
    batch_auth: Any,
    batch: Batch,
    now: datetime,
    *,
    expected_contract_hash: str | None = None,
) -> tuple[bool, list[str]]:
    """Validate a signed batch authorization per Spec05 §2.2. Any failure blocks
    the whole batch (not a per-task downgrade)."""
    reasons: list[str] = []
    if not isinstance(batch_auth, dict):
        return False, ["batch authorization is not an object"]

    def _require_true(path: str, value: Any) -> None:
        if value is not True:
            reasons.append(f"{path} must be true")

    if str(batch_auth.get("batchId") or "") != batch.batch_id:
        reasons.append("batchId does not match the batch")
    if not str(batch_auth.get("authorizedBy") or "").strip():
        reasons.append("authorizedBy is empty")

    vm = batch_auth.get("vmIsolation") if isinstance(batch_auth.get("vmIsolation"), dict) else {}
    for key in ("confirmed", "snapshotRollback", "cleanupVerified"):
        _require_true(f"vmIsolation.{key}", vm.get(key))

    ds = batch_auth.get("dataSource") if isinstance(batch_auth.get("dataSource"), dict) else {}
    for key in ("syntheticDataOnly", "noRealCredentials", "noProductionData"):
        _require_true(f"dataSource.{key}", ds.get(key))
    if not str(ds.get("confirmation") or "").strip():
        reasons.append("dataSource.confirmation is empty")

    net_value = batch_auth.get("networkIsolation", {})
    if not isinstance(net_value, dict):
        reasons.append("networkIsolation must be an object")
    net = net_value if isinstance(net_value, dict) else {}
    if "configured" in net and type(net["configured"]) is not bool:
        reasons.append("networkIsolation.configured must be boolean")
    if net.get("configured") is True:
        _require_true("networkIsolation.publicNetworkBlocked", net.get("publicNetworkBlocked"))
        _require_true("networkIsolation.experimentalNetworkOnly", net.get("experimentalNetworkOnly"))
        if not str(net.get("verificationEvidence") or "").strip():
            reasons.append("networkIsolation.verificationEvidence is empty")
        verified_at = _parse_iso(net.get("verifiedAt"))
        if verified_at is None:
            reasons.append("networkIsolation.verifiedAt is missing or unparseable")
        elif verified_at > now:
            reasons.append("networkIsolation.verifiedAt is in the future")

    if str(batch_auth.get("scope") or "") != _SUPPORTED_SCOPE:
        reasons.append("scope is not the supported value")

    authorized_at = _parse_iso(batch_auth.get("authorizedAt"))
    valid_until = _parse_iso(batch_auth.get("validUntil"))
    if authorized_at is None:
        reasons.append("authorizedAt is missing or unparseable")
    elif authorized_at > now:
        reasons.append("authorizedAt is in the future")
    if valid_until is None:
        reasons.append("validUntil is missing or unparseable")
    else:
        if authorized_at is not None and valid_until <= authorized_at:
            reasons.append("validUntil is not after authorizedAt")
        if valid_until <= now:
            reasons.append("authorization has expired")

    contract_hash = str(batch_auth.get("contractHash") or "")
    if not contract_hash:
        reasons.append("contractHash is empty")
    elif expected_contract_hash is not None and contract_hash != expected_contract_hash:
        reasons.append("contractHash does not match the live platform contract set")

    return (not reasons), reasons


_ACTIONS = {
    "input_error": "fix or re-freeze the input, then re-run classification",
    "public_network_unverified": "obtain real isolation evidence, then RE-CLASSIFY under the new condition",
    "real_credential_suspected": "manually confirm the sample uses placeholder data, then re-classify",
    "missing_classification": "classify this exact task and resubmit",
    "identity_mismatch": "re-classify the exact submitted sources (content/direction/case must match)",
    "untrusted_classifier": "re-run the sanctioned classifier build",
    "batch_authorization_invalid": "obtain a valid signed batch-authorization.json for this batch",
    "unknown_status": "re-run the sanctioned classifier; the admission status was not recognised",
}


def _action_for(reason_code: str) -> str:
    return _ACTIONS.get(reason_code, "re-run the sanctioned classifier")


def _blocked(task_id: str, reason_code: str, reason: str,
             details: tuple[dict[str, Any], ...] = ()) -> BlockedTask:
    return BlockedTask(task_id=task_id, blocking_reason=reason_code,
                       reason=reason, action=_action_for(reason_code), details=details)


def normalize_conversion_direction(value: str) -> str:
    """Only normalize documented language aliases, never case/file identity."""
    aliases = {"c#": "dotnet", "csharp": "dotnet", "cs": "dotnet", ".net": "dotnet",
               "c++": "cpp", "py": "python", "ps": "powershell", "ps1": "powershell", "golang": "go"}
    parts = value.strip().lower().split("-to-")
    return "-to-".join(aliases.get(part, part) for part in parts) if len(parts) == 2 else value


def _identity_differences(task: Task, classification: Classification) -> tuple[dict[str, Any], ...]:
    differences = []
    for field_name, actual, expected in (
        ("taskId", classification.task_id, task.task_id),
        ("direction", normalize_conversion_direction(classification.direction), normalize_conversion_direction(task.direction)),
        ("caseId", classification.case_id, task.case_id),
    ):
        if actual != expected:
            differences.append({"field": field_name, "code": "identity-value-mismatch"})
    classified_content = {str(index): digest for index, (_, digest) in enumerate(classification.source_file_records)} if classification.source_file_records else classification.source_file_hashes
    if not _hashes_match(classified_content, task.source_file_hashes):
        # Retain the existing content-multiset policy for input/capsule path
        # layouts, but preserve duplicate-content counts and expose bounded
        # file diagnostics. No source text or authorization values are echoed.
        norm = lambda hashes: {name: digest.lower().removeprefix("sha256:") for name, digest in hashes.items()}
        classified, submitted = norm(classification.source_file_hashes), norm(task.source_file_hashes)
        removed, added = Counter(norm(classified_content).values()), Counter(submitted.values())
        detail = {"field": "sourceFileHashes", "code": "content-multiset-mismatch",
                  "classifiedFileCount": len(classified_content), "submittedFileCount": len(submitted),
                  "missingContentCount": sum((removed - added).values()),
                  "extraContentCount": sum((added - removed).values())}
        for key, names in (
            ("missingFiles", sorted(classified.keys() - submitted.keys())),
            ("extraFiles", sorted(submitted.keys() - classified.keys())),
            ("changedFiles", sorted(name for name in classified.keys() & submitted.keys() if classified[name] != submitted[name])),
        ):
            detail[key] = [name[:160] for name in names[:100]]
            detail[key + "Truncated"] = len(names) > 100 or any(len(name) > 160 for name in names[:100])
        differences.append(detail)
    return tuple(differences)


def _hashes_match(left: dict[str, str], right: dict[str, str]) -> bool:
    # Compare the multiset of content digests, tolerant of path/name layout
    # differences between the classifier input and the submitted capsule.
    norm = lambda d: sorted(v.lower().removeprefix("sha256:") for v in d.values())
    return bool(left) and bool(right) and norm(left) == norm(right)


def _admit_one(
    task: Task,
    classification: Classification | None,
    batch: Batch,
    network_isolation_configured: bool,
    accepted_classifier_sha256: frozenset[str],
) -> AllowedTask | BlockedTask:
    if classification is None or not classification.valid:
        return _blocked(task.task_id, "missing_classification",
                        "classification is missing or malformed for this task")
    differences = _identity_differences(task, classification)
    if differences:
        return _blocked(task.task_id, "identity_mismatch",
                        "submitted identity differs at: " + ", ".join(item["field"] for item in differences),
                        differences)
    if classification.classifier_sha256 not in accepted_classifier_sha256:
        return _blocked(task.task_id, "untrusted_classifier",
                        f"classification produced by an untrusted classifier build "
                        f"({classification.classifier_sha256[:12] or 'none'})")
    # Default-deny: the platform never lifts a BLOCKED/unknown classification.
    # A public_network_unverified block is cleared only by RE-CLASSIFICATION under
    # the new isolation condition (Spec05 §3.4), never by the submission end.
    if classification.admission_status != "ALLOWED" or classification.blocking_reason is not None:
        reason_code = classification.blocking_reason or "unknown_status"
        return _blocked(task.task_id, reason_code,
                        f"classifier did not admit this task (status={classification.admission_status})")
    # An ALLOWED task carrying a PUBLIC/hostname network target was only cleared
    # because isolation was declared at classification time (classifier rule 2);
    # the batch authorization must actually provide it. Private/loopback targets
    # are NOT gated — the policy is "prove dangerous to block", and VM isolation is
    # the backstop, so sensitive/side-effect/private-network code defaults ALLOWED.
    if classification.has_public_network_target and not network_isolation_configured:
        return _blocked(task.task_id, "public_network_unverified",
                        "task reaches a public network target but the batch authorization does not declare isolation configured")
    # Defense in depth: a row carrying credential findings is never allowed, even
    # if its status was (mis)set to ALLOWED.
    if classification.credential_finding_count > 0:
        return _blocked(task.task_id, "real_credential_suspected",
                        "credential findings are present despite an ALLOWED status")
    return AllowedTask(task_id=task.task_id, batch_auth_ref=batch.batch_id,
                       classification=classification.classification_label or classification.admission_status,
                       review_groups=classification.review_groups)


def _summary(allowed: list[AllowedTask], blocked: list[BlockedTask]) -> dict[str, Any]:
    total = len(allowed) + len(blocked)
    by_reason: dict[str, int] = {}
    for item in blocked:
        by_reason[item.blocking_reason] = by_reason.get(item.blocking_reason, 0) + 1
    return {
        "total": total,
        "allowed": len(allowed),
        "blocked": len(blocked),
        "allowedRate": (len(allowed) / total) if total else 0.0,
        "byBlockingReason": by_reason,
    }


def prepare_submission(
    batch: Batch,
    classifications: dict[str, Any],
    batch_auth: Any,
    now: datetime,
    *,
    accepted_classifier_sha256: frozenset[str] = SANCTIONED_CLASSIFIER_SHA256,
    expected_contract_hash: str | None = None,
) -> SubmissionPlan:
    """Produce an allow/block plan for a batch. Batch authorization is validated
    once; its failure blocks the whole batch."""
    ok, reasons = validate_batch_authorization(
        batch_auth, batch, now, expected_contract_hash=expected_contract_hash)
    if not ok:
        blocked = [_blocked(task.task_id, "batch_authorization_invalid", "; ".join(reasons))
                   for task in batch.tasks]
        return SubmissionPlan((), tuple(blocked), _summary([], blocked))

    net_value = batch_auth.get("networkIsolation") if isinstance(batch_auth, dict) else None
    net_configured = isinstance(net_value, dict) and net_value.get("configured") is True
    allowed_list: list[AllowedTask] = []
    blocked_list: list[BlockedTask] = []
    for task in batch.tasks:
        parsed = classifications.get(task.task_id)
        if parsed is not None and not isinstance(parsed, Classification):
            parsed = parse_classification(parsed)
        decision = _admit_one(task, parsed, batch, net_configured, accepted_classifier_sha256)
        if isinstance(decision, AllowedTask):
            allowed_list.append(decision)
        else:
            blocked_list.append(decision)
    return SubmissionPlan(tuple(allowed_list), tuple(blocked_list),
                          _summary(allowed_list, blocked_list))


def admit_single(
    task: Task,
    classification_row: Any,
    batch_auth: Any,
    now: datetime,
    *,
    accepted_classifier_sha256: frozenset[str] = SANCTIONED_CLASSIFIER_SHA256,
    expected_contract_hash: str | None = None,
) -> AllowedTask | BlockedTask:
    """Single-task convenience for the submission endpoint: build a one-task
    batch (batchId taken from the authorization) and return its decision."""
    batch_id = str(batch_auth.get("batchId", "")) if isinstance(batch_auth, dict) else ""
    batch = Batch(batch_id=batch_id, tasks=(task,))
    plan = prepare_submission(
        batch, {task.task_id: classification_row}, batch_auth, now,
        accepted_classifier_sha256=accepted_classifier_sha256,
        expected_contract_hash=expected_contract_hash,
    )
    return plan.allowed[0] if plan.allowed else plan.blocked[0]



