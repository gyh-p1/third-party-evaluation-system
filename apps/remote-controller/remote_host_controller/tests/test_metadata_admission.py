"""Metadata admission regressions use mock Agents and never execute a sample."""
import io
import zipfile

import pytest

from remote_host_controller.tests.admission_helpers import admission_data
from remote_host_controller.tests.fake_agent_client import FakeAgentClient
from remote_host_controller.tests.test_comparison_jobs import (
    _comparison_capsule_bytes,
    _create_comparison_app,
)
from remote_host_controller.tests.test_source_preflight import _capsule


def _with_metadata(capsule, metadata):
    rewritten = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(capsule)) as original, zipfile.ZipFile(rewritten, "w") as target:
        for member in original.infolist():
            content = metadata if member.filename == "metadata.json" else original.read(member.filename)
            target.writestr(member, content)
    return rewritten.getvalue()


def _request(source_only, build_only):
    if source_only:
        return (
            "/api/source-preflights",
            {"caseId": "source-case", "sourceOs": "windows", "sourceLang": "cpp"},
            _capsule("build-only" if build_only else "build-and-run"),
        )
    return (
        "/api/jobs",
        {"caseId": "case-001", "targetOs": "windows", "targetLang": "python"},
        _comparison_capsule_bytes(build_only=build_only),
    )


@pytest.mark.parametrize("source_only", [False, True], ids=["comparison", "source-only"])
@pytest.mark.parametrize("build_only", [False, True], ids=["build-and-run", "build-only"])
@pytest.mark.parametrize("metadata", [
    pytest.param(br'{"note": "holding \\"cmd\\""}', id="double-escaped-quote"),
    pytest.param(b'{"note":', id="truncated"),
    pytest.param(b'\xff', id="invalid-utf8"),
    pytest.param(b'[]', id="array"),
    pytest.param(b'null', id="null"),
    pytest.param(b'"text"', id="string"),
    pytest.param(b'42', id="number"),
])
def test_invalid_metadata_rejected_without_dispatch_or_retained_busy(
    tmp_path, source_only, build_only, metadata,
):
    agent = FakeAgentClient()
    client = _create_comparison_app(tmp_path, agent_client=agent)
    endpoint, fields, original = _request(source_only, build_only)
    capsule = _with_metadata(original, metadata)
    result = client.post(
        endpoint,
        data={**fields, **admission_data(capsule, case_id=fields["caseId"])},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )

    assert result.status_code == 400
    assert "metadata.json" in result.json()["detail"]
    assert agent.run_calls == []
    assert agent.health_urls == []
    service = client.app.state.job_service
    assert service.vm_lifecycle.acquired == []
    assert list((tmp_path / "jobs").iterdir()) == []
    assert not service._has_active_job()


@pytest.mark.parametrize("source_only", [False, True], ids=["comparison", "source-only"])
def test_valid_escaped_metadata_is_preserved_and_closure_completes(tmp_path, source_only):
    client = _create_comparison_app(tmp_path)
    endpoint, fields, original = _request(source_only, False)
    metadata = br'{ "note": "holding \"cmd\"", "custom": [1, true, null] }' + b'\n'
    capsule = _with_metadata(original, metadata)
    result = client.post(
        endpoint,
        data={**fields, **admission_data(capsule, case_id=fields["caseId"])},
        files={"file": ("capsule.zip", capsule, "application/zip")},
    )

    assert result.status_code == 200
    job_id = result.json()["jobId"]
    assert client.get(f"/api/jobs/{job_id}/artifacts/metadata.json").content == metadata
    closure = client.get(f"/api/jobs/{job_id}/closure").json()
    assert closure["complete"] and closure["cleanupConfirmed"]
    assert not client.app.state.job_service._has_active_job()
