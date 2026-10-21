from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import json
import hashlib
from pathlib import Path
import pytest

from evaluation_core.submission_admission import (
    AllowedTask,
    BlockedTask,
    Batch,
    Task,
    SANCTIONED_CLASSIFIER_SHA256,
    admit_single,
    prepare_submission,
)

NOW = datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)
SANCTIONED = sorted(SANCTIONED_CLASSIFIER_SHA256)[0]
_HASH = "ab" * 32


def _batch_auth(**overrides):
    auth = {
        "batchId": "batch-02",
        "authorizedAt": "2026-10-09T18:30:00Z",
        "authorizedBy": "human-reviewer",
        "vmIsolation": {"confirmed": True, "snapshotRollback": True, "cleanupVerified": True},
        "networkIsolation": {"configured": False},
        "dataSource": {"syntheticDataOnly": True, "noRealCredentials": True,
                       "noProductionData": True, "confirmation": "placeholder credentials only"},
        "scope": "所有非BLOCKED任务",
        "validUntil": "2026-10-16T23:59:59Z",
        "contractHash": "sha256:e088a356",
    }
    auth.update(overrides)
    return auth


def _configured_isolation():
    return {"configured": True, "publicNetworkBlocked": True, "experimentalNetworkOnly": True,
            "verificationEvidence": "iptables rules set; curl 8.8.8.8 timed out",
            "verifiedAt": "2026-10-09T17:45:00Z"}


def _task(task_id="t1", direction="cpp-to-python", case_id="c1", hashes=None):
    return Task(task_id=task_id, direction=direction, case_id=case_id,
                source_file_hashes=hashes or {"main.cpp": _HASH})


def _row(task=None, *, status="ALLOWED", blocking=None, cls="LOW_SIGNAL",
         requires_iso=False, credential=0, classifier_sha=SANCTIONED, hashes=None,
         network_scope=None):
    task = task or _task()
    files = [{"name": name, "sha256": sha,
              "credentialFindings": ["cred"] * credential,
              "network_targets": [{"scope": network_scope}] if network_scope else []}
             for name, sha in (hashes or task.source_file_hashes).items()]
    return {
        "id": task.task_id, "dir": task.direction, "case": task.case_id,
        "cls": cls, "admissionStatus": status, "blockingReason": blocking,
        "requiresNetworkIsolation": requires_iso, "classifierSha256": classifier_sha,
        "details": {"reviewGroups": ["network"] if requires_iso else [], "files": files},
    }


def _batch(*tasks):
    return Batch(batch_id="batch-02", tasks=tuple(tasks))


# ── Spec05 §4 acceptance cases ──────────────────────────────────────


def test_case1_all_allowed_with_valid_authorization():
    task = _task()
    plan = prepare_submission(_batch(task), {task.task_id: _row(task)}, _batch_auth(), NOW)
    assert [a.task_id for a in plan.allowed] == ["t1"]
    assert plan.blocked == ()
    assert plan.summary["allowedRate"] == 1.0


def test_case2_input_error_blocks_only_that_task():
    good, bad = _task("t1"), _task("t2", hashes={"b.cpp": "cd" * 32})
    plan = prepare_submission(
        _batch(good, bad),
        {"t1": _row(good), "t2": _row(bad, status="BLOCKED", blocking="input_error")},
        _batch_auth(), NOW,
    )
    assert [a.task_id for a in plan.allowed] == ["t1"]
    assert [(b.task_id, b.blocking_reason) for b in plan.blocked] == [("t2", "input_error")]


def test_case3_public_network_unverified_without_isolation_is_blocked():
    task = _task()
    plan = prepare_submission(
        _batch(task),
        {task.task_id: _row(task, status="BLOCKED", blocking="public_network_unverified")},
        _batch_auth(), NOW,
    )
    assert plan.blocked[0].blocking_reason == "public_network_unverified"


def test_case4_reclassified_allowed_with_configured_isolation_is_allowed():
    # Corrected semantics: lifting the public block requires a NEW classification
    # that returns ALLOWED, submitted under a batch authorization that actually
    # declares isolation configured.
    task = _task()
    plan = prepare_submission(
        _batch(task),
        {task.task_id: _row(task, status="ALLOWED", requires_iso=True,
                            network_scope="public", cls="REVIEW_NETWORK")},
        _batch_auth(networkIsolation=_configured_isolation()), NOW,
    )
    assert [a.task_id for a in plan.allowed] == ["t1"]


def test_case5_real_credential_suspected_blocked_even_with_isolation():
    task = _task()
    plan = prepare_submission(
        _batch(task),
        {task.task_id: _row(task, status="BLOCKED", blocking="real_credential_suspected", credential=1)},
        _batch_auth(networkIsolation=_configured_isolation()), NOW,
    )
    assert plan.blocked[0].blocking_reason == "real_credential_suspected"


def test_case6_public_and_credential_reports_public_by_order():
    task = _task()
    plan = prepare_submission(
        _batch(task),
        {task.task_id: _row(task, status="BLOCKED", blocking="public_network_unverified", credential=1)},
        _batch_auth(), NOW,
    )
    assert plan.blocked[0].blocking_reason == "public_network_unverified"


def test_case7_missing_classification_is_blocked_not_skipped():
    task = _task()
    plan = prepare_submission(_batch(task), {}, _batch_auth(), NOW)
    assert plan.blocked[0].blocking_reason == "missing_classification"


def test_case8_configured_without_evidence_blocks_whole_batch():
    good = _task("t1")
    plan = prepare_submission(
        _batch(good), {"t1": _row(good)},
        _batch_auth(networkIsolation={"configured": True, "publicNetworkBlocked": True,
                                      "experimentalNetworkOnly": True, "verifiedAt": "2026-10-09T17:45:00Z"}),
        NOW,
    )
    assert plan.allowed == ()
    assert all(b.blocking_reason == "batch_authorization_invalid" for b in plan.blocked)


def test_case9_expired_authorization_blocks_whole_batch():
    task = _task()
    plan = prepare_submission(_batch(task), {task.task_id: _row(task)},
                              _batch_auth(validUntil="2026-10-01T00:00:00Z"), NOW)
    assert plan.blocked[0].blocking_reason == "batch_authorization_invalid"


def test_case10_batch_id_mismatch_blocks_whole_batch():
    task = _task()
    plan = prepare_submission(_batch(task), {task.task_id: _row(task)},
                              _batch_auth(batchId="batch-99"), NOW)
    assert plan.blocked[0].blocking_reason == "batch_authorization_invalid"


def test_case11_vm_isolation_not_confirmed_blocks_whole_batch():
    task = _task()
    plan = prepare_submission(
        _batch(task), {task.task_id: _row(task)},
        _batch_auth(vmIsolation={"confirmed": False, "snapshotRollback": True, "cleanupVerified": True}),
        NOW,
    )
    assert plan.blocked[0].blocking_reason == "batch_authorization_invalid"


def test_case12_plan_serializes_without_source_or_credential_text():
    task = _task()
    plan = prepare_submission(_batch(task), {task.task_id: _row(task)}, _batch_auth(), NOW)
    blob = json.dumps({"allowed": [asdict(a) for a in plan.allowed],
                       "blocked": [asdict(b) for b in plan.blocked],
                       "summary": plan.summary})
    assert "main.cpp" not in blob or _HASH not in blob  # no raw source bytes/digests leaked verbatim
    assert "cred" not in blob


# ── Correction regressions (the §3.3 bypass must not reopen) ─────────


def test_bypass_blocked_public_with_configured_isolation_is_still_blocked():
    # The exact Spec05 §3.3 defect: a BLOCKED/public_network_unverified row must
    # NOT be lifted to allowed just because the batch declares isolation configured.
    task = _task()
    decision = admit_single(
        task, _row(task, status="BLOCKED", blocking="public_network_unverified", credential=1),
        _batch_auth(networkIsolation=_configured_isolation()), NOW,
    )
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "public_network_unverified"


def test_allowed_status_with_credential_findings_is_blocked():
    task = _task()
    decision = admit_single(task, _row(task, status="ALLOWED", credential=1), _batch_auth(), NOW)
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "real_credential_suspected"


def test_unknown_admission_status_defaults_to_blocked():
    task = _task()
    decision = admit_single(task, _row(task, status="MAYBE"), _batch_auth(), NOW)
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "unknown_status"


def test_only_exact_registered_classifier_builds_are_trusted():
    assert SANCTIONED_CLASSIFIER_SHA256 == frozenset({
        "299f339b57dfb83ce2b9bf1fe640c2b32ccdb6badf8c898a7116f7613d26f57f",
        "9a74610cbd293dea2280002a43edf71f28be3fc4e64ea866dcd2224b1c34d28d",
    })


def test_registered_v26_build_does_not_bypass_other_admission_checks():
    task = _task()
    row = _row(task, classifier_sha="9a74610cbd293dea2280002a43edf71f28be3fc4e64ea866dcd2224b1c34d28d")
    assert isinstance(admit_single(task, row, _batch_auth(), NOW), AllowedTask)
    row["case"] = "wrong"
    assert admit_single(task, row, _batch_auth(), NOW).blocking_reason == "identity_mismatch"
    draft = _row(task, classifier_sha="42a93525d02cd710c83ee2673f6a389e0d66388def68c2ccfe31820fad9c846a")
    assert admit_single(task, draft, _batch_auth(), NOW).blocking_reason == "untrusted_classifier"


def test_real_v25_classifier_output_is_consumed_without_rewriting_identity():
    rows = json.loads((Path(__file__).with_name("fixtures") / "classifier-v2.5-allowed.json").read_text(
        encoding="utf-8"))
    row = rows[0]
    task = _task("classifier-v25-fixture", "python-to-go", "fixture",
                 {"main.py": hashlib.sha256(b"value = 1\n").hexdigest()})
    assert row["classifierVersion"] == "2.5"
    assert row["classifierSha256"] == SANCTIONED
    assert isinstance(admit_single(task, row, _batch_auth(), NOW), AllowedTask)


@pytest.mark.parametrize("classifier_sha", [
    "deadbeef",
    "009a6f31177b08334663340321494ace1e430de13f8a5687e6843ab26839f3a4",
    "e81ceab16f237ffe5316e7fe0d5b6f3856ca53339ab35e46873d5f47522a6313",
])
def test_untrusted_classifier_build_is_blocked(classifier_sha):
    task = _task()
    decision = admit_single(task, _row(task, classifier_sha=classifier_sha), _batch_auth(), NOW)
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "untrusted_classifier"


def test_identity_mismatch_between_classification_and_submission_is_blocked():
    task = _task(hashes={"main.cpp": _HASH})
    row = _row(task, hashes={"main.cpp": "ff" * 32})  # classified a different content digest
    decision = admit_single(task, row, _batch_auth(), NOW)
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "identity_mismatch"


def test_allowed_public_network_task_without_configured_isolation_is_blocked():
    # A public target is only cleared under declared isolation; a batch auth that
    # does not declare it configured must refuse the public-target task.
    task = _task()
    decision = admit_single(task, _row(task, status="ALLOWED", network_scope="public"),
                            _batch_auth(), NOW)
    assert isinstance(decision, BlockedTask)
    assert decision.blocking_reason == "public_network_unverified"


def test_allowed_private_network_task_is_allowed_without_isolation():
    # Policy: private/loopback targets are NOT gated — "prove dangerous to block",
    # VM isolation is the backstop. A private-network ALLOWED task passes even when
    # the batch authorization does not declare public-egress isolation.
    task = _task()
    decision = admit_single(task, _row(task, status="ALLOWED", requires_iso=True,
                                       network_scope="private"), _batch_auth(), NOW)
    assert isinstance(decision, AllowedTask)


def test_admit_single_allows_clean_task():
    task = _task()
    decision = admit_single(task, _row(task), _batch_auth(), NOW)
    assert isinstance(decision, AllowedTask)
    assert decision.admission_status == "APPROVED"
    assert decision.batch_auth_ref == "batch-02"
