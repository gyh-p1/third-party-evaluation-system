from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from evaluation_core.contract_manifest import compute_contract_set_hash


class FakeAgentClient:
    def __init__(
        self,
        *,
        capabilities: dict[str, Any] | None = None,
        capabilities_by_url: dict[str, dict[str, Any]] | None = None,
        source_response: dict[str, Any] | None = None,
        target_response: dict[str, Any] | None = None,
        on_run: Callable[[str], None] | None = None,
    ):
        self.capabilities = capabilities or {
            "status": "ok",
            "version": "1.0.0",
            "contractSetHash": compute_contract_set_hash(),
            "os": "windows",
            "arch": "x64",
            "languages": ["python", "cpp", "c", "go", "powershell", "dotnet"],
            "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
        }
        self.capabilities_by_url = capabilities_by_url or {}
        self._source_response = source_response or _make_default_run_response("source")
        self._target_response = target_response or _make_default_run_response("target")
        self.on_run = on_run
        self.run_calls: list[dict[str, Any]] = []
        self.health_urls: list[str] = []

    def get_capabilities(self, agent_url: str) -> dict[str, Any]:
        self.health_urls.append(agent_url)
        return self.capabilities_by_url.get(agent_url, self.capabilities)

    def health(self, agent_url: str) -> dict[str, Any]:
        return self.get_capabilities(agent_url)

    def run(
        self,
        *,
        job_id: str,
        job_dir: str,
        manifest: dict,
        run_role: str,
        runner_profile: Any,
        case_id: str | None = None,
        artifact_language: str = "unknown",
    ) -> dict:
        self.run_calls.append({
            "job_id": job_id,
            "run_role": run_role,
            "manifest": manifest,
        })
        if self.on_run:
            self.on_run(run_role)
        if run_role == "source":
            response = dict(self._source_response)
        else:
            response = dict(self._target_response)
        if response.get("kind") == "codeconvert-evidence-bundle":
            return response
        return _make_bundle(
            response,
            job_id=job_id,
            case_id=case_id or job_id,
            run_role=run_role,
            job_dir=Path(job_dir),
            artifact_language=artifact_language,
            runner_profile=runner_profile,
        )


def _make_default_run_response(run_role: str) -> dict[str, Any]:
    return {
        "jobId": "eval-test",
        "runRole": run_role,
        "agentVersion": "0.3.0",
        "workspaceRef": f"workspace/{run_role}",
        "build": {
            "status": "completed",
            "exitCode": 0,
            "durationMs": 12,
            "stdout": "",
            "stderr": "",
        },
        "execution": {
            "status": "completed",
            "exitCode": 0,
            "durationMs": 21,
            "timedOut": False,
            "stdout": "ok\n",
            "stderr": "",
        },
        "phaseEvents": [
            {"phase": f"BUILDING_{run_role.upper()}", "startedAt": "2026-07-10T00:00:00Z", "endedAt": "2026-07-10T00:00:01Z"},
            {"phase": f"RUNNING_{run_role.upper()}", "startedAt": "2026-07-10T00:00:01Z", "endedAt": "2026-07-10T00:00:02Z"},
        ],
        "collectorDiagnostics": [],
    }


def _make_bundle(
    response: dict[str, Any],
    *,
    job_id: str,
    case_id: str,
    run_role: str,
    job_dir: Path,
    artifact_language: str,
    runner_profile: Any,
) -> dict[str, Any]:
    from evaluation_core.baseline_reference_builder import build_baseline_reference
    from evaluation_core.evidence_builder import build_evidence_bundle, build_stream_evidence
    from evaluation_core.input_profile_builder import compute_input_profile_hash
    from remote_host_controller.app.services.agent_client import _artifact_tree_digest

    profile_path = job_dir / "input_profile.json"
    if profile_path.exists():
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        profile_hash = compute_input_profile_hash(profile)
    else:
        profile_hash = "sha256:" + "0" * 64
    snapshot = runner_profile.snapshot or "unmanaged"
    baseline = build_baseline_reference(
        artifact_hash=_artifact_tree_digest(job_dir / "workdir" / run_role),
        input_profile_hash=profile_hash,
        artifact_language=artifact_language,
        os=runner_profile.os,
        arch=runner_profile.arch,
        snapshot=snapshot,
        toolchain_fingerprint={},
        collector_version="1.0.0",
        agent_version=response.get("agentVersion", "0.3.0"),
    )

    def stream_step(raw: dict[str, Any], *, execution: bool = False) -> dict[str, Any]:
        value = {
            "status": raw.get("status", "unavailable"),
            "exitCode": raw.get("exitCode"),
            "durationMs": raw.get("durationMs", 0),
            "stdout": build_stream_evidence(raw.get("stdout", "")),
            "stderr": build_stream_evidence(raw.get("stderr", "")),
        }
        if execution:
            value["timedOut"] = raw.get("timedOut", False)
        return value

    observations = response.get("observations") or {
        "output": {"status": "observed", "events": [], "limitations": []},
        "filesystem": {"status": "not-observed", "events": [], "limitations": ["collector not configured"]},
        "processes": {"status": "not-observed", "events": [], "limitations": ["collector not configured"]},
        "registry": {"status": "not-applicable", "events": [], "limitations": []},
        "network": {"status": "not-applicable", "events": [], "limitations": []},
    }
    coverage = response.get("coverage") or {
        "dimensions": {name: value["status"] for name, value in observations.items()}
    }
    return build_evidence_bundle(
        job_id=job_id,
        case_id=case_id,
        run_role=run_role,
        input_profile_hash=profile_hash,
        baseline_reference=baseline,
        runtime={
            "os": runner_profile.os,
            "arch": runner_profile.arch,
            "snapshot": snapshot,
            "selectedRunner": runner_profile.id,
            "agentVersion": response.get("agentVersion", "0.3.0"),
            "workspaceRef": response.get("workspaceRef", f"workspace/{run_role}"),
        },
        build=stream_step(response.get("build", {})),
        execution=stream_step(response.get("execution", {}), execution=True),
        observations=observations,
        coverage=coverage,
        collector_diagnostics=response.get("collectorDiagnostics", []),
        created_at="2026-07-13T00:00:00Z",
    )
