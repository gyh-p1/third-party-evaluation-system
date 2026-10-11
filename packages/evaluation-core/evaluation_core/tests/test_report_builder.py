import json
from pathlib import Path

import pytest

from evaluation_core.evaluation_contracts import validate_evaluation_contract

CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "evaluation-contracts"


def _load_fixture(name: str) -> dict:
    return json.loads((CONTRACTS_DIR / "fixtures" / name).read_text(encoding="utf-8"))


def test_summarize_evidence_coverage_all_applicable_matched():
    from evaluation_core.report_builder import summarize_evidence_coverage

    dimensions = {
        "output": {"status": "matched", "applicable": True, "observed": True},
        "filesystem": {"status": "not-applicable", "applicable": False, "observed": False},
        "processes": {"status": "not-applicable", "applicable": False, "observed": False},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False},
        "network": {"status": "not-applicable", "applicable": False, "observed": False},
    }

    assert summarize_evidence_coverage(dimensions) == {
        "applicableDimensions": 1,
        "observedDimensions": 1,
        "matchedDimensions": 1,
        "mismatchedDimensions": 0,
        "inconclusiveDimensions": 0,
        "sufficientDimensions": 1,
        "insufficiencyReasons": [],
        "coverageRatio": 1.0,
    }


def test_summarize_evidence_coverage_counts_partial_and_not_observed():
    from evaluation_core.report_builder import summarize_evidence_coverage

    dimensions = {
        "output": {"status": "matched", "applicable": True, "observed": True},
        "filesystem": {"status": "not-observed", "applicable": True, "observed": False},
        "processes": {"status": "partial", "applicable": True, "observed": True},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False},
        "network": {"status": "not-applicable", "applicable": False, "observed": False},
    }

    assert summarize_evidence_coverage(dimensions) == {
        "applicableDimensions": 3,
        "observedDimensions": 2,
        "matchedDimensions": 1,
        "mismatchedDimensions": 1,
        "inconclusiveDimensions": 1,
        "sufficientDimensions": 1,
        "insufficiencyReasons": [
            "filesystem: not-observed — insufficient to decide this dimension",
            "processes: partial — insufficient to decide this dimension",
        ],
        "coverageRatio": 2 / 3,
    }


def test_summarize_evidence_coverage_empty_output_is_insufficient_not_matched():
    # C3/C4: an observed-but-empty output dimension (comparator returns
    # inconclusive) must not count as sufficient, and must surface a reason.
    from evaluation_core.report_builder import summarize_evidence_coverage

    dimensions = {
        "output": {"status": "inconclusive", "applicable": True, "observed": False},
        "filesystem": {"status": "not-applicable", "applicable": False, "observed": False},
        "processes": {"status": "not-applicable", "applicable": False, "observed": False},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False},
        "network": {"status": "not-applicable", "applicable": False, "observed": False},
    }

    coverage = summarize_evidence_coverage(dimensions)
    assert coverage["matchedDimensions"] == 0
    assert coverage["sufficientDimensions"] == 0
    assert coverage["coverageRatio"] == 0.0
    assert coverage["insufficiencyReasons"] == [
        "output: inconclusive — insufficient to decide this dimension"
    ]


def test_conclusive_label_without_observation_is_not_sufficient():
    from evaluation_core.report_builder import summarize_evidence_coverage

    coverage = summarize_evidence_coverage({
        "output": {"status": "matched", "applicable": True, "observed": False},
        "filesystem": {"status": "matched", "applicable": False, "observed": True},
    })
    assert coverage["applicableDimensions"] == 1
    assert coverage["observedDimensions"] == 0
    assert coverage["matchedDimensions"] == 0
    assert coverage["sufficientDimensions"] == 0
    assert coverage["inconclusiveDimensions"] == 1
    assert coverage["insufficiencyReasons"] == [
        "output: matched — insufficient to decide this dimension",
    ]


@pytest.mark.parametrize("version", ["2.0", "3.0", "3.2"])
def test_markdown_shows_comparison_scope_and_insufficiency_reasons(version):
    from evaluation_core.report_builder import render_evaluation_report_markdown

    coverage = {
        "applicableDimensions": 1, "observedDimensions": 0,
        "matchedDimensions": 0, "mismatchedDimensions": 0,
        "inconclusiveDimensions": 1, "sufficientDimensions": 0,
        "coverageRatio": 0.0,
        "insufficiencyReasons": ["output: inconclusive — insufficient to decide this dimension"],
    }
    if version == "2.0":
        report = {"schemaVersion": version, "evidenceCoverage": coverage}
    else:
        report = _load_fixture("same-runner-report-3.0.json" if version == "3.0" else "build-only-report-3.2.json")
        report["outcome"]["evidenceCoverage"] = coverage
    markdown = render_evaluation_report_markdown(report, None)
    assert "Conclusive observed dimensions: 0." in markdown
    assert "input delivery, the frozen execution path" in markdown
    assert "program-versus-driver output provenance, or network isolation" in markdown
    assert "- output: inconclusive — insufficient to decide this dimension" in markdown
    if version == "3.2":
        assert "## Build Only" in markdown
    if version == "2.0":
        assert "No differences were recorded in the available comparison evidence." in markdown


def _make_environment(*, contaminated=False, cleanup_passed=True, runner_state="READY") -> dict:
    from evaluation_core.report_builder import build_environment_section

    preflight = {"status": "PASSED", "attempts": 1, "failure": None}
    cleanup = {"status": "PASSED" if cleanup_passed else "FAILED", "attempts": 1 if cleanup_passed else 3,
               "failure": None if cleanup_passed else {"type": "SNAPSHOT_RESTORE_FAILED",
                                                        "category": "environment",
                                                        "reason": "baseline snapshot could not be restored"}}
    return build_environment_section(
        provider="vmware-workstation",
        vm_name="windows-eval",
        baseline_snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        execution_performed=True,
        preflight=preflight,
        cleanup=cleanup,
        contaminated=contaminated,
    )


# ── schema validation ───────────────────────────────────────────────


def test_build_evaluation_report_3_0_groups_runs_and_outcome():
    from evaluation_core.report_builder import (
        build_evaluation_report_3_0,
        build_outcome,
        build_role_run,
    )

    source = build_role_run(
        run_role="source",
        runtime={"os": "windows", "arch": "x64", "artifactLanguage": "powershell"},
        runner={"runnerId": "windows-vm-agent-x64", "provider": "vmware-workstation",
                "vmName": "windows-eval", "baselineSnapshot": "CC-WinEval-RC2"},
        performed=True,
        evidence_bundle_ref="evidence/source.json",
        preflight={"status": "PASSED", "attempts": 1, "failure": None},
        cleanup={"status": "PASSED", "attempts": 1, "failure": None},
        contaminated=False,
        runner_state_after="READY",
        failure=None,
    )
    target = build_role_run(
        run_role="target",
        runtime={"os": "linux", "arch": "x64", "artifactLanguage": "python"},
        runner={"runnerId": "linux-vm-agent-x64", "provider": "vmware-workstation",
                "vmName": "linux-eval", "baselineSnapshot": "CC-LinuxEval-R1"},
        performed=True,
        evidence_bundle_ref="evidence/target.json",
        preflight={"status": "PASSED", "attempts": 1, "failure": None},
        cleanup={"status": "PASSED", "attempts": 1, "failure": None},
        contaminated=False,
        runner_state_after="READY",
        failure=None,
    )
    report = build_evaluation_report_3_0(
        job_id="eval-dual", case_id="safe-dual", job_status="COMPLETED",
        job_phase="FINISHED", source_run=source, target_run=target,
        comparison_ref="comparison/result.json",
        outcome=build_outcome(
            source_run=source, target_run=target,
            run_verdict="runnable", code_verdict="passed",
            behavior_verdict="matched",
            evidence_coverage={"applicableDimensions": 3, "observedDimensions": 3,
                               "matchedDimensions": 3, "mismatchedDimensions": 0,
                               "inconclusiveDimensions": 0, "coverageRatio": 1.0},
            failure=None, verdict_reason="matched",
        ),
        artifacts=[], created_at="2026-07-14T00:00:00Z",
    )

    assert validate_evaluation_contract(report)["schemaVersion"] == "3.0"
    assert report["runs"]["source"]["runner"]["runnerId"] == "windows-vm-agent-x64"
    assert report["runs"]["target"]["runner"]["runnerId"] == "linux-vm-agent-x64"
    assert report["outcome"]["environmentStatus"] == "clean"


def test_build_outcome_aggregates_role_environment_by_severity():
    from evaluation_core.report_builder import build_outcome

    source = _load_fixture("source-unavailable-report-3.0.json")["runs"]["source"]
    target = _load_fixture("dual-runner-contaminated-report-3.0.json")["runs"]["target"]
    outcome = build_outcome(
        source_run=source,
        target_run=target,
        run_verdict="blocked",
        code_verdict="inconclusive",
        behavior_verdict="inconclusive",
        evidence_coverage={"applicableDimensions": 0, "observedDimensions": 0,
                           "matchedDimensions": 0, "mismatchedDimensions": 0,
                           "inconclusiveDimensions": 0, "coverageRatio": 0.0},
        failure=target["failure"],
        verdict_reason="environment failure",
    )

    assert outcome["environmentStatus"] == "contaminated"


def test_render_markdown_report_exposes_verdict_coverage_and_dimension_diffs():
    from evaluation_core.report_builder import render_evaluation_report_markdown

    report = {
        "jobId": "job-001",
        "caseId": "case-001",
        "selectedRunner": "windows-vm-agent-x64",
        "jobStatus": "COMPLETED",
        "runVerdict": "partial-runnable",
        "codeVerdict": "failed",
        "behaviorVerdict": "mismatched",
        "verdictReason": "Target introduced an additional filesystem side effect.",
        "evidenceCoverage": {
            "applicableDimensions": 3,
            "observedDimensions": 3,
            "matchedDimensions": 2,
            "mismatchedDimensions": 1,
            "inconclusiveDimensions": 0,
            "coverageRatio": 1.0,
        },
        "environment": {
            "provider": "vmware-workstation",
            "vmName": "windows-eval",
            "baselineSnapshot": "toolchain-base",
            "environmentStatus": "clean",
            "runnerStateAfter": "READY",
            "contaminated": False,
        },
        "failure": None,
    }
    comparison = {
        "dimensions": {
            "output": {"status": "matched", "applicable": True, "observed": True, "diffs": []},
            "filesystem": {
                "status": "mismatched", "applicable": True, "observed": True,
                "diffs": [{
                    "path": "filesystem.output/extra.txt",
                    "kind": "extra",
                    "criticality": "major",
                    "sourceValueSummary": None,
                    "targetValueSummary": "filesystem.created | output/extra.txt",
                    "rule": "filesystem-side-effects",
                }],
            },
            "processes": {"status": "matched", "applicable": True, "observed": True, "diffs": []},
            "registry": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
            "network": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        },
    }

    markdown = render_evaluation_report_markdown(report, comparison)

    assert "# CodeConvert Evaluation Report" in markdown
    assert "## Outcome" in markdown
    assert "**Conversion result:** FAIL" in markdown
    assert "| Code verdict | `failed` |" in markdown
    assert "| Filesystem | mismatched | yes | yes | 1 |" in markdown
    assert "`filesystem.output/extra.txt`" in markdown
    assert "Target introduced an additional filesystem side effect." in markdown


def test_markdown_3_0_shows_both_runners_and_target_contamination():
    from evaluation_core.report_builder import render_evaluation_report_markdown

    report = _load_fixture("dual-runner-contaminated-report-3.0.json")
    markdown = render_evaluation_report_markdown(report, None)

    assert "windows-vm-agent-x64" in markdown
    assert "linux-vm-agent-x64" in markdown
    assert "CC-WinEval-RC2" in markdown
    assert "CC-LinuxEval-R1" in markdown
    assert "QUARANTINED" in markdown
    assert "Code verdict" in markdown


def test_render_markdown_report_states_environment_contamination_separately_from_code_verdict():
    from evaluation_core.report_builder import render_evaluation_report_markdown

    report = {
        "jobId": "job-002",
        "caseId": "case-002",
        "selectedRunner": "windows-vm-agent-x64",
        "jobStatus": "COMPLETED",
        "runVerdict": "runnable",
        "codeVerdict": "passed",
        "behaviorVerdict": "matched",
        "verdictReason": "Observed behavior matched before cleanup.",
        "evidenceCoverage": {"coverageRatio": 1.0},
        "environment": {
            "provider": "vmware-workstation",
            "vmName": "windows-eval",
            "baselineSnapshot": "toolchain-base",
            "environmentStatus": "contaminated",
            "runnerStateAfter": "QUARANTINED",
            "contaminated": True,
        },
        "failure": {
            "type": "SNAPSHOT_RESTORE_FAILED",
            "category": "environment",
            "reason": "Snapshot rollback failed after evidence was collected.",
        },
    }
    comparison = {"dimensions": {}}

    markdown = render_evaluation_report_markdown(report, comparison)

    assert "| Code verdict | `passed` |" in markdown
    assert "**Conversion result:** PASS" in markdown
    assert "**Environment:** CONTAMINATED" in markdown
    assert "| Environment | `contaminated` |" in markdown
    assert "code verdict remains based on the evidence collected before cleanup" in markdown
    assert "Snapshot rollback failed after evidence was collected." in markdown


def test_render_markdown_report_calls_out_missing_applicable_evidence():
    from evaluation_core.report_builder import render_evaluation_report_markdown

    report = {
        "jobId": "job-gaps",
        "caseId": "case-gaps",
        "selectedRunner": "windows-vm-agent-x64",
        "jobStatus": "COMPLETED",
        "runVerdict": "partial-runnable",
        "codeVerdict": "inconclusive",
        "behaviorVerdict": "inconclusive",
        "verdictReason": "Filesystem evidence was not observed.",
        "evidenceCoverage": {
            "applicableDimensions": 2,
            "observedDimensions": 1,
            "matchedDimensions": 1,
            "mismatchedDimensions": 0,
            "inconclusiveDimensions": 1,
            "coverageRatio": 0.5,
        },
        "environment": {
            "provider": "vmware-workstation",
            "vmName": "windows-eval",
            "baselineSnapshot": "clean-snapshot",
            "environmentStatus": "clean",
            "runnerStateAfter": "READY",
            "contaminated": False,
        },
        "failure": None,
    }
    comparison = {
        "dimensions": {
            "output": {"status": "matched", "applicable": True, "observed": True, "diffs": []},
            "filesystem": {"status": "not-observed", "applicable": True, "observed": False, "diffs": []},
        },
    }

    markdown = render_evaluation_report_markdown(report, comparison)

    assert "**Conversion result:** INCONCLUSIVE" in markdown
    assert "## Evidence Gaps" in markdown
    assert "Filesystem was applicable but not observed." in markdown
    assert "source and target EvidenceBundle diagnostics" in markdown


# ── environment section ─────────────────────────────────────────────


def test_build_environment_section_clean():
    from evaluation_core.report_builder import build_environment_section

    preflight = {"status": "PASSED", "attempts": 1, "failure": None}
    cleanup = {"status": "PASSED", "attempts": 1, "failure": None}
    env = build_environment_section(
        provider="vmware-workstation",
        vm_name="windows-eval",
        baseline_snapshot="clean-snap",
        execution_performed=True,
        preflight=preflight,
        cleanup=cleanup,
        contaminated=False,
    )
    assert env["environmentStatus"] == "clean"
    assert env["runnerStateAfter"] == "READY"
    assert env["contaminated"] is False


def test_build_environment_section_contaminated():
    from evaluation_core.report_builder import build_environment_section

    preflight = {"status": "PASSED", "attempts": 1, "failure": None}
    cleanup = {"status": "FAILED", "attempts": 3, "failure": {
        "type": "SNAPSHOT_RESTORE_FAILED", "category": "environment",
        "reason": "baseline snapshot could not be restored"}}
    env = build_environment_section(
        provider="vmware-workstation",
        vm_name="windows-eval",
        baseline_snapshot="clean-snap",
        execution_performed=True,
        preflight=preflight,
        cleanup=cleanup,
        contaminated=True,
    )
    assert env["environmentStatus"] == "contaminated"
    assert env["runnerStateAfter"] == "QUARANTINED"


# ── run verdict ─────────────────────────────────────────────────────


def test_derive_run_verdict_source_baseline_failed():
    from evaluation_core.report_builder import derive_run_verdict

    src_exec = {"status": "launch-failed", "exitCode": None}
    tgt_exec = {"status": "blocked", "exitCode": None}
    assert derive_run_verdict(src_exec, tgt_exec, None) == "blocked"


def test_derive_run_verdict_target_program_launch_failed():
    from evaluation_core.report_builder import derive_run_verdict

    src_exec = {"status": "completed", "exitCode": 0}
    tgt_exec = {"status": "launch-failed", "exitCode": None}
    assert derive_run_verdict(src_exec, tgt_exec, None) == "not-runnable"


def test_derive_run_verdict_target_infra_failed():
    from evaluation_core.report_builder import derive_run_verdict

    src_exec = {"status": "completed", "exitCode": 0}
    tgt_exec = {"status": "blocked", "exitCode": None}
    assert derive_run_verdict(src_exec, tgt_exec, None) == "blocked"


# ── code verdict ────────────────────────────────────────────────────


def test_code_verdict_not_overwritten_by_behavior_verdict():
    from evaluation_core.report_builder import derive_code_verdict

    # codeVerdict is derived from comparison, not from behavior alone
    # matched behavior → passed code
    assert derive_code_verdict("matched", None, None) == "passed"
    assert derive_code_verdict("mismatched", None, None) == "failed"
    assert derive_code_verdict("semantic_pass", None, None) == "semantic_pass"
    assert derive_code_verdict("partial", None, None) == "limited-pass"
    assert derive_code_verdict("inconclusive", None, None) == "inconclusive"


def test_code_verdict_independent_of_contaminated_environment():
    from evaluation_core.report_builder import derive_code_verdict

    # Even when environment is contaminated, code verdict stays as-is
    assert derive_code_verdict("matched", None, None) == "passed"


# ── no legacy fields ────────────────────────────────────────────────


# ── failure category ────────────────────────────────────────────────


def test_build_failure_section_environment_category():
    from evaluation_core.report_builder import build_failure_section

    f = build_failure_section("SNAPSHOT_RESTORE_FAILED", "environment", "cleanup failed")
    assert f["type"] == "SNAPSHOT_RESTORE_FAILED"
    assert f["category"] == "environment"

    f2 = build_failure_section("BUILD_FAILED", "code", "compilation error")
    assert f2["category"] == "code"


def _minimal_report_3_0(isolation=None):
    from evaluation_core.report_builder import (
        build_evaluation_report_3_0,
        build_outcome,
        build_role_run,
    )

    def role(run_role):
        return build_role_run(
            run_role=run_role,
            runtime={"os": "linux", "arch": "x64", "artifactLanguage": "cpp"},
            runner={"runnerId": "linux-vm-agent-x64", "provider": "vmware-workstation",
                    "vmName": "linux-eval", "baselineSnapshot": "CC-LinuxEval-R1"},
            performed=True, evidence_bundle_ref=f"evidence/{run_role}.json",
            preflight={"status": "PASSED", "attempts": 1, "failure": None},
            cleanup={"status": "PASSED", "attempts": 1, "failure": None},
            contaminated=False, runner_state_after="READY", failure=None,
        )

    source, target = role("source"), role("target")
    return build_evaluation_report_3_0(
        job_id="eval-iso", case_id="D2-108", job_status="COMPLETED",
        job_phase="FINISHED", source_run=source, target_run=target,
        comparison_ref="comparison/result.json",
        outcome=build_outcome(
            source_run=source, target_run=target,
            run_verdict="runnable", code_verdict="passed", behavior_verdict="matched",
            evidence_coverage={"applicableDimensions": 2, "observedDimensions": 2,
                               "matchedDimensions": 2, "mismatchedDimensions": 0,
                               "inconclusiveDimensions": 0, "coverageRatio": 1.0},
            failure=None, verdict_reason="matched",
        ),
        artifacts=[], created_at="2026-10-10T00:00:00Z", isolation=isolation,
    )


def test_report_without_isolation_omits_the_field_and_validates():
    report = _minimal_report_3_0(isolation=None)
    assert "isolation" not in report
    assert validate_evaluation_contract(report)["schemaVersion"] == "3.0"


def test_report_with_verifiable_isolation_validates_and_permits():
    from evaluation_core.isolation import build_isolation_section

    attestation = {
        "networkMode": "closed-lab", "egressPolicy": "deny-all-except-loopback",
        "blockedRanges": ["0.0.0.0/0"], "allowedRanges": ["127.0.0.0/8"],
        "verifiedBy": "iptables-save | sha256:" + "a" * 64,
        "verifiedAt": "2026-10-10T08:29:02Z",
        "verificationMethod": "post-run ruleset hash captured from inside the VM",
    }
    isolation = build_isolation_section(attestation, network_events=[])
    report = _minimal_report_3_0(isolation=isolation)
    assert validate_evaluation_contract(report)["schemaVersion"] == "3.0"
    assert report["isolation"]["permitted"] is True


def test_markdown_renders_isolation_block_with_egress_alarm():
    from evaluation_core.isolation import build_isolation_section
    from evaluation_core.report_builder import render_evaluation_report_markdown

    attestation = {
        "networkMode": "closed-lab", "egressPolicy": "deny-all-except-loopback",
        "verifiedBy": "iptables-save | sha256:" + "b" * 64,
        "verifiedAt": "2026-10-10T08:29:02Z",
    }
    connect = {"eventType": "network.connect", "sequence": 0, "timestampOffsetMs": 1,
               "data": {"targetAddress": "10.9.1.6", "targetPort": 4444, "result": "succeeded"}}
    isolation = build_isolation_section(attestation, network_events=[connect])
    report = _minimal_report_3_0(isolation=isolation)
    markdown = render_evaluation_report_markdown(report, None)
    assert "## Network Isolation" in markdown
    assert "EGRESS_POLICY_VIOLATION" in markdown
