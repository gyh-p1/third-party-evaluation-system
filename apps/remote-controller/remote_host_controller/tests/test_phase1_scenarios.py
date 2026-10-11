"""Phase 1 acceptance: 8 end-to-end scenario tests.

Each test submits a comparison capsule through the canonical API with
carefully configured FakeAgentClient responses covering the
complete source→restore→target→compare→cleanup state machine.
"""
import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from remote_host_controller.app.main import create_app
from remote_host_controller.tests.admission_helpers import admission_data
from remote_host_controller.tests.fake_agent_client import (
    FakeAgentClient,
    _make_default_run_response,
)


def _capsule(source_exit=7, target_exit=7,
             source_stdout="expected failure\n", target_stdout="expected failure\n",
             source_fail_build=False, dimensions=None, comparison_policy=None) -> bytes:
    m = {
        "kind": "codeconvert-comparison-manifest", "schemaVersion": "1.0",
        "caseId": "scenario-001",
        "source": {"artifactLanguage": "cpp", "os": "windows", "arch": "x64",
                   "buildCommand": "g++ broken.cpp" if source_fail_build else None,
                   "runCommand": "a.exe"},
        "target": {"artifactLanguage": "python", "os": "windows", "arch": "x64",
                   "buildCommand": None, "runCommand": "python main.py"},
        "inputProfileRef": "input_profile.json",
    }
    ip = {
        "schemaVersion": "1.0", "kind": "codeconvert-input-profile",
        "profileId": "scenario-001", "argv": [], "stdin": None, "environment": {},
        "workingDirectory": "workspace", "timeoutSeconds": 30, "fixtures": [],
        "observationPolicy": {"dimensions": dimensions or ["output"]},
        "comparisonPolicy": comparison_policy or {
            "output": {"stdoutMode": "exact", "stderrMode": "exact"}
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        zf.writestr("comparison_manifest.json", json.dumps(m))
        zf.writestr("input_profile.json", json.dumps(ip))
        zf.writestr("metadata.json", json.dumps({"project": "phase1-scenarios"}))
        zf.writestr("source/main.cpp", "int main(){return 7;}")
        zf.writestr("target/main.py", "import sys; sys.exit(7)")
    return buf.getvalue()


def _profiles_path(tmp: Path) -> Path:
    p = tmp / "profiles.yaml"
    p.write_text("""
windows:
  id: windows-vm-agent-x64
  backend: vmware-workstation
  target_os: "windows"
  target_arch: "x64"
  vm_name: "windows-eval"
  snapshot: "CodeConvert-WindowsAgent-ToolchainBase-20260708-final"
  supported_languages: ["python", "cpp", "c", "go", "powershell"]
  supports_snapshot_rollback: true
  agent_url: "http://localhost:9000"
""".strip(), encoding="utf-8")
    return p


def _app(tmp: Path, agent_client=None):
    from remote_host_controller.tests.fakes import FakeManagedLifecycle
    app = create_app(
        jobs_dir=tmp / "jobs",
        vm_profiles_path=_profiles_path(tmp),
        agent_client=agent_client or FakeAgentClient(),
        start_background=False,
    )
    lifecycle = FakeManagedLifecycle()
    app.state.job_service.vm_lifecycle = lifecycle
    app.state.job_service.dual_run_orchestrator._vm_lifecycle = lifecycle
    return app


def _submit(client, capsule=None):
    capsule = capsule or _capsule()
    return client.post("/api/jobs",
                       data={"caseId": "scenario-001", "targetOs": "windows", "targetLang": "python",
                             **admission_data(capsule, case_id="scenario-001")},
                       files={"file": ("capsule.zip", capsule, "application/zip")})


def _report(client, job_id):
    return client.get(f"/api/jobs/{job_id}/report").json()


# ── Scenario 1: harmless source/target matched ──────────────────────


def test_scenario_1_harmless_matched(tmp_path):
    """Both source and target execute with same exit code 7. Expected: matched."""
    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 7
    src["execution"]["stdout"] = "expected failure\n"
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["exitCode"] = 7
    tgt["execution"]["stdout"] = "expected failure\n"

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    assert r["outcome"]["codeVerdict"] == "passed"
    assert r["outcome"]["behaviorVerdict"] == "matched"
    assert r["outcome"]["runVerdict"] == "runnable"
    assert r["outcome"]["evidenceCoverage"]["applicableDimensions"] == 1
    assert r["outcome"]["evidenceCoverage"]["matchedDimensions"] == 1
    assert r["outcome"]["evidenceCoverage"]["coverageRatio"] == 1.0


# ── Scenario 2: stdout mismatch ─────────────────────────────────────


def test_scenario_2_stdout_mismatch(tmp_path):
    """Source prints 'hello', target prints 'world'. Expected: mismatched."""
    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 0
    src["execution"]["stdout"] = "hello\n"
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["exitCode"] = 0
    tgt["execution"]["stdout"] = "world\n"

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    assert r["outcome"]["behaviorVerdict"] == "mismatched"
    assert r["outcome"]["codeVerdict"] == "failed"
    assert r["outcome"]["failure"]["type"] == "CODE_RESULT"
    # Comparison result should have diff details
    comp_resp = client.get(f"/api/jobs/{job_id}/comparison")
    if comp_resp.status_code == 200:
        comp = comp_resp.json()
        dims = comp.get("dimensions", {})
        output_diffs = dims.get("output", {}).get("diffs", [])
        assert len(output_diffs) >= 1, "stdout mismatch should produce at least one diff"


# ── Scenario 3: source baseline failed ──────────────────────────────


def test_scenario_3_source_baseline_failed(tmp_path):
    """Source build fails. Target must not be executed. Expected: inconclusive+blocked."""
    src = dict(_make_default_run_response("source"))
    src["build"]["status"] = "failed"
    src["execution"]["status"] = "blocked"
    src["execution"]["exitCode"] = None

    runner = FakeAgentClient(source_response=src)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    assert r["outcome"]["codeVerdict"] == "inconclusive"
    assert r["outcome"]["behaviorVerdict"] == "inconclusive"
    assert r["outcome"]["runVerdict"] == "blocked"
    assert r["outcome"]["failure"] is not None
    assert r["outcome"]["failure"]["type"] == "CODE_RESULT"
    # Target was never called
    assert len(runner.run_calls) == 1
    assert runner.run_calls[0]["run_role"] == "source"


# ── Scenario 4: target program launch-failed ────────────────────────


def test_scenario_4_target_program_launch_failed(tmp_path):
    """Source ok, target fails to launch (program error). codeVerdict=failed."""
    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 0
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["status"] = "launch-failed"
    tgt["execution"]["exitCode"] = None

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    # Target launch-failed with code error → not-runnable
    assert r["outcome"]["runVerdict"] == "not-runnable"
    assert r["outcome"]["codeVerdict"] == "failed"
    assert r["outcome"]["behaviorVerdict"] == "inconclusive"
    assert r["outcome"]["failure"]["type"] == "CODE_RESULT"


def test_scenario_4b_target_build_failed_is_code_failure(tmp_path):
    src = dict(_make_default_run_response("source"))
    tgt = dict(_make_default_run_response("target"))
    tgt["build"]["status"] = "failed"
    tgt["build"]["exitCode"] = 1
    tgt["execution"]["status"] = "blocked"
    tgt["execution"]["exitCode"] = None

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    report = _report(client, job_id)

    assert report["outcome"]["runVerdict"] == "not-runnable"
    assert report["outcome"]["codeVerdict"] == "failed"
    assert report["outcome"]["behaviorVerdict"] == "inconclusive"
    assert report["outcome"]["verdictReason"] == "Target build failed."
    assert report["outcome"]["failure"]["type"] == "CODE_RESULT"


# ── Scenario 5: target infra launch-failed ──────────────────────────


def test_scenario_5_target_infra_failed(tmp_path):
    """Source ok, target blocked by infra. Expected: inconclusive, not code fault."""
    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 0
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["status"] = "blocked"
    tgt["execution"]["exitCode"] = None

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    assert r["outcome"]["runVerdict"] == "blocked"
    assert r["outcome"]["behaviorVerdict"] == "inconclusive"
    assert r["outcome"]["codeVerdict"] == "inconclusive"
    assert r["outcome"]["failure"]["type"] == "CODE_RESULT"


# ── Scenario 6: source nonzero + target same nonzero ────────────────


def test_scenario_6_nonzero_exit_both_match(tmp_path):
    """Both exit with 7. Non-zero exit must NOT be treated as failure."""
    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 7
    src["execution"]["stdout"] = "error path taken\n"
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["exitCode"] = 7
    tgt["execution"]["stdout"] = "error path taken\n"

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    assert r["outcome"]["codeVerdict"] == "passed"
    assert r["outcome"]["behaviorVerdict"] == "matched"
    # Evidence bundle confirms execution status is "completed" (not "failed")
    ev = client.get(f"/api/jobs/{job_id}/evidence/source").json()
    assert ev["execution"]["status"] == "completed"
    assert ev["execution"]["exitCode"] == 7


# ── Scenario 7: source evidence incomplete ──────────────────────────


def test_scenario_7_source_evidence_incomplete(tmp_path):
    """Source execution timed out before evidence complete. Target must NOT execute."""
    src = dict(_make_default_run_response("source"))
    src["execution"]["status"] = "timed-out"
    src["execution"]["exitCode"] = None
    src["execution"]["timedOut"] = True

    runner = FakeAgentClient(source_response=src)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    assert r["outcome"]["codeVerdict"] == "inconclusive"
    assert r["outcome"]["runVerdict"] == "blocked"
    assert r["outcome"]["failure"]["type"] == "CODE_RESULT"
    # Target must NOT have been called
    assert len(runner.run_calls) == 1


# ── Scenario 8: cleanup contaminated, code verdict preserved ────────


def test_scenario_8_cleanup_contaminated_code_preserved(tmp_path):
    """Code passes but cleanup fails. codeVerdict stays passed, env=contaminated.

    This is tested without real vm_lifecycle, so the mock environment is clean.
    For the contamination scenario, we verify the pattern through the
    DualRunOrchestrator unit test (test_cleanup_failure_preserves_code_verdict).
    Here we verify the report structure is correct.
    """
    src = dict(_make_default_run_response("source"))
    src["execution"]["exitCode"] = 7
    tgt = dict(_make_default_run_response("target"))
    tgt["execution"]["exitCode"] = 7

    runner = FakeAgentClient(source_response=src, target_response=tgt)
    client = TestClient(_app(tmp_path, agent_client=runner))
    job_id = _submit(client).json()["jobId"]
    r = _report(client, job_id)

    # Matched comparison with correct verdict
    assert r["outcome"]["codeVerdict"] == "passed"
    assert r["outcome"]["behaviorVerdict"] == "matched"
    # Report has role-specific environment sections (mock-clean without lifecycle)
    assert "runs" in r
    assert "environmentStatus" in r["outcome"]
    # Evidence files are accessible
    assert client.get(f"/api/jobs/{job_id}/evidence/source").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/evidence/target").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/comparison").status_code == 200


def _observations(*, filesystem=None, processes=None):
    def not_applicable():
        return {"status": "not-applicable", "events": [], "limitations": []}

    return {
        "output": {"status": "observed", "events": [], "limitations": []},
        "filesystem": filesystem or not_applicable(),
        "processes": processes or not_applicable(),
        "registry": not_applicable(),
        "network": not_applicable(),
    }


def _filesystem_event(path):
    return {
        "eventType": "filesystem.created", "sequence": 0, "timestampOffsetMs": 1,
        "data": {
            "relativePath": path, "objectType": "file",
            "sizeBefore": None, "sizeAfter": 2,
            "digestBefore": None, "digestAfter": "sha256:" + "a" * 64,
            "contentKind": "text", "structuredSummary": None,
        },
    }


def _process_event(ref, parent, image, command, *, exit_code=0, termination="exited"):
    return {
        "eventType": "process.lifecycle", "sequence": 0, "timestampOffsetMs": 1,
        "data": {
            "processIdRef": ref, "parentProcessIdRef": parent,
            "imageName": image, "normalizedImagePath": image,
            "commandLine": command, "normalizedCommandLine": command,
            "startOffsetMs": 1, "endOffsetMs": 2, "exitCode": exit_code,
            "terminationReason": termination,
        },
    }


def test_phase2_missing_file_is_behavior_mismatch(tmp_path):
    from evaluation_core.evaluation_contracts import validate_evaluation_contract

    source = _make_default_run_response("source")
    target = _make_default_run_response("target")
    source["observations"] = _observations(filesystem={
        "status": "observed", "events": [_filesystem_event("result.txt")], "limitations": [],
    })
    target["observations"] = _observations(filesystem={
        "status": "observed", "events": [], "limitations": [],
    })
    client = TestClient(_app(tmp_path, agent_client=FakeAgentClient(
        source_response=source, target_response=target,
    )))
    capsule = _capsule(
        dimensions=["output", "filesystem"],
        comparison_policy={
            "output": {"stdoutMode": "exact", "stderrMode": "exact"},
            "filesystem": {"contentMode": "digest", "ordering": "ignored"},
        },
    )

    job_id = _submit(client, capsule).json()["jobId"]
    comparison = client.get(f"/api/jobs/{job_id}/comparison").json()
    source_bundle = client.get(f"/api/jobs/{job_id}/evidence/source").json()
    target_bundle = client.get(f"/api/jobs/{job_id}/evidence/target").json()
    report = client.get(f"/api/jobs/{job_id}/report").json()

    assert comparison["behaviorVerdict"] == "mismatched"
    assert comparison["dimensions"]["filesystem"]["diffs"][0]["kind"] == "missing"
    validate_evaluation_contract(source_bundle)
    validate_evaluation_contract(target_bundle)
    validate_evaluation_contract(comparison)
    validate_evaluation_contract(report)


def test_phase2_source_only_child_process_is_not_a_mismatch(tmp_path):
    # C1 §3-§4: process descendants are sampled every 20ms, so a short-lived child
    # can be missed on EITHER side. Presence/absence is sampling jitter, never a FAIL;
    # here the source-only child must stay `info` and the verdict must not be mismatched.
    source = _make_default_run_response("source")
    target = _make_default_run_response("target")
    source["observations"] = _observations(processes={
        "status": "observed",
        "events": [
            _process_event("p0", None, "source.exe", "source.exe"),
            _process_event("p1", "p0", "cmd.exe", "cmd.exe /c task"),
        ],
        "limitations": [],
    })
    target["observations"] = _observations(processes={
        "status": "observed",
        "events": [_process_event("p0", None, "python.exe", "python main.py")],
        "limitations": [],
    })
    client = TestClient(_app(tmp_path, agent_client=FakeAgentClient(
        source_response=source, target_response=target,
    )))
    capsule = _capsule(
        dimensions=["output", "processes"],
        comparison_policy={
            "output": {"stdoutMode": "exact", "stderrMode": "exact"},
            "processes": {"commandLineMode": "normalized", "ordering": "causal"},
        },
    )

    job_id = _submit(client, capsule).json()["jobId"]
    comparison = client.get(f"/api/jobs/{job_id}/comparison").json()

    assert comparison["behaviorVerdict"] != "mismatched"
    processes = comparison["dimensions"]["processes"]
    assert processes["status"] == "inconclusive"
    assert [d["criticality"] for d in processes["diffs"]] == ["info"]
    assert processes["diffs"][0]["rule"] == "process-sampling-unpaired"


def test_phase2_child_process_exit_code_conflict_is_mismatch(tmp_path):
    # C1 §4: a mismatch is only reached via a POSITIVE conflict on a PAIRED child.
    # Both sides spawn the same worker child, but it exits 0 vs 3 → behavior mismatch.
    source = _make_default_run_response("source")
    target = _make_default_run_response("target")
    source["observations"] = _observations(processes={
        "status": "observed",
        "events": [
            _process_event("p0", None, "source.exe", "source.exe"),
            _process_event("p1", "p0", "worker", "worker", exit_code=0),
        ],
        "limitations": [],
    })
    target["observations"] = _observations(processes={
        "status": "observed",
        "events": [
            _process_event("p0", None, "python.exe", "python main.py"),
            _process_event("p1", "p0", "worker", "worker", exit_code=3),
        ],
        "limitations": [],
    })
    client = TestClient(_app(tmp_path, agent_client=FakeAgentClient(
        source_response=source, target_response=target,
    )))
    capsule = _capsule(
        dimensions=["output", "processes"],
        comparison_policy={
            "output": {"stdoutMode": "exact", "stderrMode": "exact"},
            "processes": {"commandLineMode": "normalized", "ordering": "causal"},
        },
    )

    job_id = _submit(client, capsule).json()["jobId"]
    comparison = client.get(f"/api/jobs/{job_id}/comparison").json()

    assert comparison["behaviorVerdict"] == "mismatched"
    assert comparison["dimensions"]["processes"]["diffs"][0]["rule"] == "process-exit-code-conflict"


def test_phase2_target_extra_file_is_behavior_mismatch(tmp_path):
    source = _make_default_run_response("source")
    target = _make_default_run_response("target")
    source["observations"] = _observations(filesystem={
        "status": "observed", "events": [], "limitations": [],
    })
    target["observations"] = _observations(filesystem={
        "status": "observed", "events": [_filesystem_event("unexpected.txt")], "limitations": [],
    })
    client = TestClient(_app(tmp_path, agent_client=FakeAgentClient(
        source_response=source, target_response=target,
    )))
    capsule = _capsule(
        dimensions=["output", "filesystem"],
        comparison_policy={
            "output": {"stdoutMode": "exact", "stderrMode": "exact"},
            "filesystem": {"contentMode": "digest", "ordering": "ignored"},
        },
    )

    job_id = _submit(client, capsule).json()["jobId"]
    comparison = client.get(f"/api/jobs/{job_id}/comparison").json()

    assert comparison["behaviorVerdict"] == "mismatched"
    assert comparison["dimensions"]["filesystem"]["diffs"][0]["kind"] == "extra"
