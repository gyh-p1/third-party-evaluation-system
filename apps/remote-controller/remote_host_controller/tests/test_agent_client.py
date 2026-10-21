import base64
from copy import deepcopy

import httpx
import pytest

from evaluation_core.contract_manifest import compute_contract_set_hash
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.agent_client import (
    AgentUnavailableError,
    AgentClient,
    validate_live_capabilities,
)
from remote_host_controller.app.services.runner_resolver import RoleRuntimeRequirement
from remote_host_controller.tests.fake_agent_client import FakeAgentClient


def _bundle_from_request(payload: dict) -> dict:
    from evaluation_core.evidence_builder import build_evidence_bundle, build_stream_evidence

    observations = {
        name: {"status": "observed" if name == "output" else "not-applicable", "events": [], "limitations": []}
        for name in ("output", "filesystem", "processes", "registry", "network")
    }
    runtime = {
        **payload["runtime"],
        "agentVersion": "0.3.0",
        "workspaceRef": f"workspace/{payload['runRole']}",
    }
    step = {
        "status": "completed",
        "exitCode": 0,
        "durationMs": 1,
        "stdout": build_stream_evidence("ok\n"),
        "stderr": build_stream_evidence(""),
    }
    return build_evidence_bundle(
        job_id=payload["jobId"],
        case_id=payload["caseId"],
        run_role=payload["runRole"],
        input_profile_hash=payload["baselineReference"]["inputProfileHash"],
        baseline_reference=deepcopy(payload["baselineReference"]),
        runtime=runtime,
        build=deepcopy(step),
        execution={**deepcopy(step), "timedOut": False},
        observations=observations,
        coverage={"dimensions": {name: value["status"] for name, value in observations.items()}},
        collector_diagnostics=[],
        created_at="2026-07-13T00:00:00Z",
    )


def _write_input_profile(path, **overrides) -> None:
    import json
    from remote_host_controller.app.services.job_staging import create_staging_manifest

    profile = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-input-profile",
        "profileId": "safe-runner-test",
        "argv": [],
        "stdin": None,
        "environment": {},
        "workingDirectory": "workspace",
        "timeoutSeconds": 30,
        "fixtures": [],
        "observationPolicy": {"dimensions": ["output"]},
        "comparisonPolicy": {},
    }
    profile.update(overrides)
    path.write_text(json.dumps(profile), encoding="utf-8")
    job_dir = path.parent
    (job_dir / "workdir" / "source").mkdir(parents=True, exist_ok=True)
    (job_dir / "workdir" / "target").mkdir(parents=True, exist_ok=True)
    for name, value in {
        "request.json": {"caseId": "safe-agent-client-test"},
        "comparison_manifest.json": {"caseId": "safe-agent-client-test"},
        "metadata.json": {"kind": "safe-agent-client-test"},
    }.items():
        (job_dir / name).write_text(json.dumps(value), encoding="utf-8")
    create_staging_manifest(job_dir)


def _make_profile(agent_url: str | None = "http://localhost:9000") -> RunnerProfile:
    return RunnerProfile(
        id="test-runner",
        backend="mock",
        os="windows",
        arch="x64",
        supported_languages=["python"],
        agent_url=agent_url,
    )


def test_fake_agent_client_returns_capabilities():
    fake = FakeAgentClient(capabilities={
        "status": "ok",
        "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "os": "windows",
        "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output"],
    })
    caps = fake.get_capabilities("http://test:9000")
    assert caps["version"] == "1.0.0"
    assert caps["supportedEvidenceDimensions"] == ["output"]


def test_fake_agent_client_returns_different_responses_per_role():
    source_resp = {
        "jobId": "eval-1", "runRole": "source", "agentVersion": "0.3.0",
        "workspaceRef": "workspace/source",
        "build": {"status": "completed", "exitCode": 0, "durationMs": 10, "stdout": "", "stderr": ""},
        "execution": {"status": "completed", "exitCode": 3, "durationMs": 20, "timedOut": False,
                      "stdout": "src-ok\n", "stderr": ""},
        "phaseEvents": [], "collectorDiagnostics": [],
    }
    target_resp = {
        "jobId": "eval-1", "runRole": "target", "agentVersion": "0.3.0",
        "workspaceRef": "workspace/target",
        "build": {"status": "completed", "exitCode": 0, "durationMs": 8, "stdout": "", "stderr": ""},
        "execution": {"status": "completed", "exitCode": 3, "durationMs": 15, "timedOut": False,
                      "stdout": "tgt-ok\n", "stderr": ""},
        "phaseEvents": [], "collectorDiagnostics": [],
    }

    fake = FakeAgentClient(source_response=source_resp, target_response=target_resp)

    src = fake.run(job_id="eval-1", job_dir="/tmp", manifest={}, run_role="source", runner_profile=_make_profile())
    tgt = fake.run(job_id="eval-1", job_dir="/tmp", manifest={}, run_role="target", runner_profile=_make_profile())

    assert src["runRole"] == "source"
    assert src["execution"]["stdout"]["normalizedText"] == "src-ok\n"
    assert tgt["runRole"] == "target"
    assert tgt["execution"]["stdout"]["normalizedText"] == "tgt-ok\n"


def test_fake_agent_client_records_run_calls():
    fake = FakeAgentClient()
    fake.run(job_id="j1", job_dir="/tmp", manifest={}, run_role="source", runner_profile=_make_profile())
    fake.run(job_id="j1", job_dir="/tmp", manifest={}, run_role="target", runner_profile=_make_profile())

    assert len(fake.run_calls) == 2
    assert fake.run_calls[0]["run_role"] == "source"
    assert fake.run_calls[1]["run_role"] == "target"


def test_agent_client_missing_url_raises():
    runner = AgentClient(timeout_seconds=1)
    profile = _make_profile(agent_url=None)
    with pytest.raises(AgentUnavailableError, match="not configured"):
        runner.run(job_id="test", job_dir="/tmp", manifest={}, run_role="source", runner_profile=profile)


@pytest.mark.parametrize("build_only", [False, True])
def test_agent_client_uploads_only_selected_role_files(tmp_path, monkeypatch, build_only):
    workdir = tmp_path / "workdir"
    (workdir / "source").mkdir(parents=True)
    (workdir / "target").mkdir(parents=True)
    (workdir / "source" / "main.cpp").write_text("source-code", encoding="utf-8")
    (workdir / "target" / "main.py").write_text("target-code", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json", observationPolicy={"dimensions": [] if build_only else ["output"]})
    captured = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return _bundle_from_request(captured["payload"])

    def fake_post(url, *, json, timeout):
        captured.update({"url": url, "payload": json, "timeout": timeout})
        return Response()

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", fake_post)

    AgentClient(timeout_seconds=90).run(
        job_id="j1",
        case_id="case-1",
        job_dir=str(tmp_path),
        manifest={"evaluationMode": "build-only", "buildCommand": ["safe-compiler", "main.cpp"]} if build_only else {"runCommand": ["main.exe"]},
        run_role="source",
        artifact_language="cpp",
        runner_profile=_make_profile(),
    )

    assert captured["url"] == "http://localhost:9000/run"
    assert captured["timeout"] == 90
    assert set(captured["payload"]) == {
        "schemaVersion", "kind", "jobId", "caseId", "runRole", "manifest",
        "runId", "files", "inputProfile", "baselineReference", "runtime",
    }
    assert captured["payload"]["files"] == [{
        "path": "main.cpp",
        "contentBase64": base64.b64encode(b"source-code").decode("ascii"),
    }]
    assert captured["payload"]["inputProfile"]["observationPolicy"]["dimensions"] == ([] if build_only else ["output"])
    assert captured["payload"]["schemaVersion"] == ("1.2" if build_only else "1.0")
    if build_only:
        assert captured["payload"]["manifest"]["evaluationMode"] == "build-only"
        assert "runCommand" not in captured["payload"]["manifest"]
    assert captured["payload"]["caseId"] == "case-1"
    assert captured["payload"]["baselineReference"]["artifactLanguage"] == "cpp"
    assert captured["payload"]["runtime"]["os"] == "windows"
    assert captured["payload"]["runtime"]["arch"] == "x64"
    assert captured["payload"]["runId"] == (
        "j1:source:" + captured["payload"]["baselineReference"]["artifactHash"]
    )


def test_agent_client_uses_request_11_for_functional_profile(tmp_path, monkeypatch):
    from evaluation_core.evaluation_contracts import validate_evaluation_contract

    source = tmp_path / "workdir" / "source"
    source.mkdir(parents=True)
    (source / "main.py").write_text("print('safe')", encoding="utf-8")
    functional_profile = {
        "schemaVersion": "1.0", "kind": "codeconvert-functional-profile",
        "profileId": "safe-v1", "caseId": "safe-agent-client-test",
        "obligations": [{
            "obligationId": "output", "critical": True,
            "requiredDimensions": ["output"],
            "assertions": [{"channel": "exitCode", "pointer": "", "expected": 0}],
        }],
    }
    _write_input_profile(
        tmp_path / "input_profile.json",
        schemaVersion="1.1",
        functionalProfile=functional_profile,
    )
    captured = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return _bundle_from_request(captured["payload"])

    def fake_post(url, *, json, timeout):
        captured["payload"] = json
        return Response()

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", fake_post)
    AgentClient(timeout_seconds=30).run(
        job_id="safe-job", case_id="safe-agent-client-test", job_dir=str(tmp_path),
        manifest={"runCommand": ["python", "main.py"]}, run_role="source",
        artifact_language="python", runner_profile=_make_profile(),
    )
    assert captured["payload"]["schemaVersion"] == "1.1"
    validate_evaluation_contract(captured["payload"])


def test_agent_client_transport_timeout_covers_build_run_and_response_grace(
    tmp_path, monkeypatch
):
    source = tmp_path / "workdir" / "source"
    source.mkdir(parents=True)
    (source / "main.cs").write_text("safe fixture", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json", timeoutSeconds=300)
    captured = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return _bundle_from_request(captured["payload"])

    def fake_post(url, *, json, timeout):
        captured.update({"url": url, "payload": json, "timeout": timeout})
        return Response()

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", fake_post)

    AgentClient(timeout_seconds=300).run(
        job_id="j-budget",
        case_id="case-budget",
        job_dir=str(tmp_path),
        manifest={
            "buildCommand": ["dotnet", "build"],
            "runCommand": ["dotnet", "safe.dll"],
        },
        run_role="source",
        artifact_language="dotnet",
        runner_profile=_make_profile(),
    )

    assert captured["timeout"] == 660


def test_agent_client_sends_13_for_explicit_build_budget(tmp_path, monkeypatch):
    source = tmp_path / "workdir" / "source"
    source.mkdir(parents=True)
    (source / "main.txt").write_text("mock input; never executed", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json", timeoutSeconds=30)
    captured = {}

    class Response:
        status_code = 200
        def raise_for_status(self):
            return None
        def json(self):
            return _bundle_from_request(captured["payload"])

    def fake_post(url, *, json, timeout):
        captured.update(payload=json, timeout=timeout)
        return Response()

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", fake_post)
    AgentClient(timeout_seconds=10).run(job_id="mock-phase-budgets", case_id="safe-agent-client-test",
        job_dir=str(tmp_path), manifest={"buildCommand": ["mock-build"], "runCommand": ["mock-run"],
            "buildTimeoutSeconds": 120, "runTimeoutSeconds": 30},
        run_role="source", artifact_language="python", runner_profile=_make_profile())
    assert captured["payload"]["schemaVersion"] == "1.3"
    assert captured["payload"]["manifest"]["buildTimeoutSeconds"] == 120
    assert captured["timeout"] == 210
    from evaluation_core.evaluation_contracts import validate_evaluation_contract
    validate_evaluation_contract(captured["payload"])


def test_agent_client_rejects_mismatched_evidence_identity(tmp_path, monkeypatch):
    workdir = tmp_path / "workdir" / "source"
    workdir.mkdir(parents=True)
    (workdir / "main.py").write_text("print('ok')", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json")

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            bundle = _bundle_from_request(self.payload)
            bundle["caseId"] = "different-case"
            return bundle

    response = Response()

    def fake_post(url, *, json, timeout):
        response.payload = json
        return response

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", fake_post)

    with pytest.raises(AgentUnavailableError, match="identity mismatch"):
        AgentClient().run(
            job_id="j-mismatch",
            case_id="case-expected",
            job_dir=str(tmp_path),
            manifest={"runCommand": ["python", "main.py"]},
            run_role="source",
            artifact_language="python",
            runner_profile=_make_profile(),
        )


def test_agent_client_classifies_invalid_json_as_agent_unavailable(tmp_path, monkeypatch):
    workdir = tmp_path / "workdir" / "source"
    workdir.mkdir(parents=True)
    (workdir / "main.py").write_text("print('ok')", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json")

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            raise ValueError("invalid json")

    monkeypatch.setattr(
        "remote_host_controller.app.services.agent_client.httpx.post",
        lambda *args, **kwargs: Response(),
    )

    with pytest.raises(AgentUnavailableError, match="invalid JSON"):
        AgentClient().run(
            job_id="j-invalid-json",
            case_id="case-invalid-json",
            job_dir=str(tmp_path),
            manifest={"runCommand": ["python", "main.py"]},
            run_role="source",
            artifact_language="python",
            runner_profile=_make_profile(),
        )


def test_agent_client_preserves_typed_agent_error_reason(tmp_path, monkeypatch):
    workdir = tmp_path / "workdir" / "source"
    workdir.mkdir(parents=True)
    (workdir / "main.py").write_text("print('ok')", encoding="utf-8")
    _write_input_profile(tmp_path / "input_profile.json")

    def fake_post(url, **kwargs):
        return httpx.Response(
            500,
            request=httpx.Request("POST", url),
            json={
                "detail": {
                    "error": "AGENT_EXECUTION_ERROR",
                    "reason": "RuntimeError: remote collector failed",
                }
            },
        )

    monkeypatch.setattr(
        "remote_host_controller.app.services.agent_client.httpx.post",
        fake_post,
    )

    with pytest.raises(
        AgentUnavailableError,
        match="AGENT_EXECUTION_ERROR: RuntimeError: remote collector failed",
    ):
        AgentClient().run(
            job_id="j-agent-error",
            case_id="case-agent-error",
            job_dir=str(tmp_path),
            manifest={"runCommand": ["python", "main.py"]},
            run_role="source",
            artifact_language="python",
            runner_profile=_make_profile(),
        )


def test_agent_client_uploads_verified_shared_fixture(tmp_path, monkeypatch):
    import hashlib
    import json

    workdir = tmp_path / "workdir"
    (workdir / "source").mkdir(parents=True)
    (workdir / "source" / "main.py").write_text("print('ok')", encoding="utf-8")
    (workdir / "fixtures").mkdir()
    content = b"fixture-data"
    (workdir / "fixtures" / "input.txt").write_bytes(content)
    fixtures = [{
            "relativePath": "data/input.txt",
            "sourceArtifactRef": "fixtures/input.txt",
            "contentDigest": f"sha256:{hashlib.sha256(content).hexdigest()}",
            "sizeBytes": len(content),
            "mediaType": "text/plain",
        }]
    _write_input_profile(tmp_path / "input_profile.json", fixtures=fixtures)
    captured = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return _bundle_from_request(captured)

    def fake_post(url, *, json, timeout):
        captured.update(json)
        return Response()

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.post", fake_post)
    AgentClient().run(
        job_id="j-fixture", case_id="case-fixture", job_dir=str(tmp_path),
        manifest={"runCommand": ["python", "main.py"]},
        run_role="source", artifact_language="python",
        runner_profile=_make_profile(),
    )

    assert {item["path"] for item in captured["files"]} == {"main.py", "data/input.txt"}


def test_fake_agent_client_capability_check_rejects_unsupported():
    fake = FakeAgentClient(capabilities={
        "status": "ok",
        "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "os": "windows",
        "arch": "x64",
        "languages": [],
        "supportedEvidenceDimensions": [],
    })
    caps = fake.get_capabilities("http://test:9000")
    assert caps["languages"] == []
    assert caps["supportedEvidenceDimensions"] == []


def test_validate_live_capabilities_accepts_matching_role_requirement():
    requirement = RoleRuntimeRequirement(
        run_role="target",
        os="windows",
        arch="x64",
        artifact_language="python",
        evidence_dimensions=frozenset({"output", "filesystem", "processes"}),
    )
    health = {
        "status": "ok",
        "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "os": "windows",
        "arch": "amd64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
    }

    validate_live_capabilities(
        _make_profile(),
        requirement,
        health,
        expected_contract_set_hash=compute_contract_set_hash(),
    )


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda health: health.update(status="starting"), "AGENT_UNAVAILABLE"),
        (lambda health: health.update(contractSetHash="sha256:" + "0" * 64),
         "CONTRACT_MISMATCH"),
        (lambda health: health.update(os="linux"), "RUNTIME_UNAVAILABLE"),
        (lambda health: health.update(languages=["go"]), "RUNTIME_UNAVAILABLE"),
        (lambda health: health.update(supportedEvidenceDimensions=["output"]),
         "RUNTIME_UNAVAILABLE"),
        (lambda health: health.update(languages="python"), "INVALID_EVIDENCE"),
    ],
)
def test_validate_live_capabilities_fails_closed(mutation, expected):
    requirement = RoleRuntimeRequirement(
        run_role="source", os="windows", arch="x64",
        artifact_language="python",
        evidence_dimensions=frozenset({"output", "processes"}),
    )
    health = {
        "status": "ok", "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "os": "windows", "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output", "processes"],
    }
    mutation(health)

    with pytest.raises(AgentUnavailableError) as captured:
        validate_live_capabilities(
            _make_profile(),
            requirement,
            health,
            expected_contract_set_hash=compute_contract_set_hash(),
        )

    assert captured.value.code == expected
    assert captured.value.retryable is (expected == "AGENT_UNAVAILABLE")


def test_validate_live_capabilities_rejects_out_of_scope_requested_dimension():
    requirement = RoleRuntimeRequirement(
        run_role="source",
        os="windows",
        arch="x64",
        artifact_language="python",
        evidence_dimensions=frozenset({"output", "registry"}),
    )
    health = {
        "status": "ok",
        "version": "1.0.0",
        "contractSetHash": compute_contract_set_hash(),
        "os": "windows",
        "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
    }

    with pytest.raises(AgentUnavailableError) as captured:
        validate_live_capabilities(
            _make_profile(),
            requirement,
            health,
            expected_contract_set_hash=compute_contract_set_hash(),
        )

    assert captured.value.code == "INVALID_EVIDENCE"
    assert captured.value.retryable is False


def test_get_capabilities_retries_connection_failures_with_injected_zero_delay(monkeypatch):
    attempts = 0
    sleeps: list[float] = []

    def fake_get(url, *, timeout):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx.ConnectError("connection refused", request=httpx.Request("GET", url))
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"status": "ok"},
        )

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.get", fake_get)

    result = AgentClient(
        timeout_seconds=1,
        health_attempts=3,
        health_retry_seconds=0,
        sleep=sleeps.append,
    ).get_capabilities("http://test:9000")

    assert result == {"status": "ok"}
    assert attempts == 3
    assert sleeps == [0, 0]


def test_get_capabilities_does_not_retry_http_4xx(monkeypatch):
    attempts = 0

    def fake_get(url, *, timeout):
        nonlocal attempts
        attempts += 1
        return httpx.Response(404, request=httpx.Request("GET", url))

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.get", fake_get)

    with pytest.raises(AgentUnavailableError) as captured:
        AgentClient(health_attempts=3, sleep=lambda _: None).get_capabilities(
            "http://test:9000"
        )

    assert captured.value.code == "AGENT_UNAVAILABLE"
    assert captured.value.retryable is False
    assert attempts == 1


def test_get_capabilities_retries_http_5xx_then_succeeds(monkeypatch):
    attempts = 0

    def fake_get(url, *, timeout):
        nonlocal attempts
        attempts += 1
        request = httpx.Request("GET", url)
        if attempts == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request, json={"status": "ok"})

    monkeypatch.setattr("remote_host_controller.app.services.agent_client.httpx.get", fake_get)

    result = AgentClient(
        health_attempts=2,
        health_retry_seconds=0,
        sleep=lambda _: None,
    ).get_capabilities("http://test:9000")

    assert result == {"status": "ok"}
    assert attempts == 2
