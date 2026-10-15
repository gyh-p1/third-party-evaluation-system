"""Integration tests for the POST /api/jobs safety-admission gate (Spec05 / T01-d).

These drive the gate through the real HTTP endpoint: an admitted submission
queues/completes, every blocking reason returns 403 with the machine-readable
reason, and malformed/missing admission inputs are rejected before any job runs.
"""
import json
import pytest

from remote_host_controller.tests.admission_helpers import (
    admission_data,
    classification_for,
    valid_batch_authorization,
)
from remote_host_controller.tests.test_comparison_jobs import (
    _comparison_capsule_bytes,
    _create_comparison_app,
    _make_fake_source_response,
    _make_fake_target_response,
)
from remote_host_controller.tests.fake_agent_client import FakeAgentClient


def _app(tmp_path):
    runner = FakeAgentClient(
        source_response=_make_fake_source_response(exit_code=7, stdout="expected failure\n"),
        target_response=_make_fake_target_response(exit_code=7, stdout="expected failure\n"),
    )
    return _create_comparison_app(tmp_path, agent_client=runner)


def _post(client, capsule, data_extra):
    return client.post(
        "/api/jobs",
        data={"caseId": "case-001", "targetOs": "windows", "targetLang": "python", **data_extra},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )


def test_admitted_submission_is_accepted(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule, admission_data(
        capsule, case_id="case-001",
        classifier_sha="299f339b57dfb83ce2b9bf1fe640c2b32ccdb6badf8c898a7116f7613d26f57f"))
    assert resp.status_code == 200
    assert resp.json()["jobStatus"] == "COMPLETED"


def _blocked_fields(capsule, **cls_over):
    return {
        "classification": json.dumps(classification_for(capsule, case_id="case-001", **cls_over)),
        "batchAuthorization": json.dumps(valid_batch_authorization()),
    }


def test_input_error_classification_is_refused(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule,
                 _blocked_fields(capsule, admission_status="BLOCKED", blocking_reason="input_error"))
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "input_error"


def test_public_network_unverified_classification_is_refused(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule,
                 _blocked_fields(capsule, admission_status="BLOCKED",
                                 blocking_reason="public_network_unverified"))
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "public_network_unverified"


def test_credential_findings_despite_allowed_is_refused(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule, _blocked_fields(capsule, credential=1))
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "real_credential_suspected"


@pytest.mark.parametrize("classifier_sha", [
    "deadbeef",
    "009a6f31177b08334663340321494ace1e430de13f8a5687e6843ab26839f3a4",
    "e81ceab16f237ffe5316e7fe0d5b6f3856ca53339ab35e46873d5f47522a6313",
])
def test_untrusted_classifier_build_is_refused(tmp_path, classifier_sha):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule, _blocked_fields(capsule, classifier_sha=classifier_sha))
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "untrusted_classifier"


def test_public_network_target_without_isolation_is_refused(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule, _blocked_fields(capsule, network_scope="public"))
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "public_network_unverified"


def test_identity_mismatch_is_refused(tmp_path):
    # Classification binds to a different capsule's source than the one submitted.
    submitted = _comparison_capsule_bytes()
    other = _comparison_capsule_bytes(source_stdout="different\n")  # same source file, so forge hashes
    classification = classification_for(submitted, case_id="case-001")
    classification["details"]["files"] = [{"name": "main.cpp", "sha256": "ff" * 32, "credentialFindings": []}]
    resp = _post(_app(tmp_path), submitted, {
        "classification": json.dumps(classification),
        "batchAuthorization": json.dumps(valid_batch_authorization()),
    })
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "identity_mismatch"


def test_expired_batch_authorization_is_refused(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule, {
        "classification": json.dumps(classification_for(capsule, case_id="case-001")),
        "batchAuthorization": json.dumps(valid_batch_authorization(validUntil="2020-01-01T00:00:00Z")),
    })
    assert resp.status_code == 403
    assert resp.json()["detail"]["blockingReason"] == "batch_authorization_invalid"


def test_malformed_admission_json_is_rejected(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule,
                 {"classification": "{not json", "batchAuthorization": "{}"})
    assert resp.status_code == 400


def test_missing_admission_fields_are_rejected(tmp_path):
    capsule = _comparison_capsule_bytes()
    resp = _post(_app(tmp_path), capsule, {})  # no classification / batchAuthorization
    assert resp.status_code == 422


def test_blocked_submission_leaves_no_job_behind(tmp_path):
    capsule = _comparison_capsule_bytes()
    client = _app(tmp_path)
    resp = _post(client, capsule,
                 _blocked_fields(capsule, admission_status="BLOCKED", blocking_reason="input_error"))
    assert resp.status_code == 403
    assert list((tmp_path / "jobs").glob("*")) == []
