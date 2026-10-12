from __future__ import annotations

from typing import Any


_DIMENSION_LABELS = {
    "output": "Output",
    "filesystem": "Filesystem",
    "processes": "Processes",
    "registry": "Registry",
    "network": "Network",
}


def mark_build_only_report(
    report: dict[str, Any],
    source_bundle: dict[str, Any] | None,
    target_bundle: dict[str, Any] | None,
) -> dict[str, Any]:
    """Keep build evidence separate from unperformed sample execution."""
    def verdict(bundle: dict[str, Any] | None) -> str:
        from evaluation_core.source_preflight import assess_build
        return assess_build(bundle)

    report["schemaVersion"] = "3.2"
    report["evaluationMode"] = "build-only"
    report["buildAssessment"] = {
        "source": verdict(source_bundle), "target": verdict(target_bundle),
    }
    report["comparisonRef"] = None
    for role in ("source", "target"):
        report["runs"][role]["execution"]["performed"] = False
    report["outcome"].update({
        "runVerdict": "not-evaluated", "codeVerdict": "inconclusive",
        "behaviorVerdict": "inconclusive",
        "evidenceCoverage": summarize_evidence_coverage({}),
    })
    return report


def summarize_evidence_coverage(dimensions: dict[str, Any]) -> dict[str, Any]:
    applicable = sum(1 for item in dimensions.values() if item.get("applicable"))
    observed = sum(
        1
        for item in dimensions.values()
        if item.get("applicable") and item.get("observed")
    )
    # This legacy field counts observed, conclusive comparisons only. It does
    # not certify input delivery, frozen path coverage, or output provenance.
    conclusive = ("matched", "mismatched", "semantic-match")
    sufficient = sum(
        1
        for item in dimensions.values()
        if item.get("applicable") and item.get("observed") and item.get("status") in conclusive
    )
    insufficiency_reasons = [
        f"{name}: {item.get('status') or 'unknown'} — insufficient to decide this dimension"
        for name, item in dimensions.items()
        if item.get("applicable") and (not item.get("observed") or item.get("status") not in conclusive)
    ]
    return {
        "applicableDimensions": applicable,
        "observedDimensions": observed,
        "matchedDimensions": sum(
            1 for item in dimensions.values()
            if item.get("applicable") and item.get("observed") and item.get("status") == "matched"
        ),
        "mismatchedDimensions": sum(
            1
            for item in dimensions.values()
            if item.get("applicable") and item.get("observed") and item.get("status") in ("mismatched", "partial")
        ),
        "inconclusiveDimensions": sum(
            1
            for item in dimensions.values()
            if item.get("applicable") and (not item.get("observed") or item.get("status") in ("inconclusive", "not-observed"))
        ),
        "sufficientDimensions": sufficient,
        "insufficiencyReasons": insufficiency_reasons,
        "coverageRatio": observed / applicable if applicable else 0.0,
    }


def _coverage_notes(
    coverage: dict[str, Any], dimensions: dict[str, Any] | None = None,
) -> list[str]:
    lines = [
        "",
        "Coverage and `sufficientDimensions` count comparison evidence only; they do not verify "
        "input delivery, the frozen execution path, program-versus-driver output provenance, or network isolation.",
        "Review original observations against the frozen obligations and any applicable oracle.",
    ]
    if "sufficientDimensions" in coverage:
        lines.append(f"Conclusive observed dimensions: {_md(coverage['sufficientDimensions'])}.")
    if dimensions:
        matched = sum(
            1 for item in dimensions.values()
            if item.get("applicable") and item.get("observed") and item.get("status") == "matched"
        )
        semantic = sum(
            1 for item in dimensions.values()
            if item.get("applicable") and item.get("observed") and item.get("status") == "semantic-match"
        )
        lines.extend([
            f"Configured comparison pass dimensions: {matched + semantic} "
            f"(matched={matched}; semantic-match={semantic}).",
            "These are dimension counts, not task counts or full functional coverage. "
            "Valid matched and semantic_pass cases both pass within their frozen observed scope; "
            "build, delivery, input validity and oracle coverage remain separate.",
        ])
    else:
        lines.append(
            "Configured comparison pass subtotal is unavailable without dimension details; "
            "matchedDimensions counts matched only, so semantic-match counts must not be inferred from coverage."
        )
    lines.append(
        "Code/comparison verdict labels do not replace independent syntax/build assessments, "
        "actual execution exit/timeout evidence, or the applicable frozen oracle."
    )
    lines.append("")
    for reason in coverage.get("insufficiencyReasons") or []:
        lines.append(f"- {_md(reason)}")
    lines.append("")
    return lines


def build_role_run(
    *,
    run_role: str,
    runtime: dict[str, Any],
    runner: dict[str, Any] | None,
    performed: bool,
    evidence_bundle_ref: str | None,
    preflight: dict[str, Any],
    cleanup: dict[str, Any],
    contaminated: bool,
    runner_state_after: str | None,
    failure: dict[str, Any] | None,
) -> dict[str, Any]:
    if contaminated or cleanup.get("status") == "FAILED":
        environment_status = "contaminated"
    elif runner is None or preflight.get("status") == "FAILED":
        environment_status = "unavailable"
    else:
        environment_status = "clean"

    return {
        "runRole": run_role,
        "runtime": runtime,
        "runner": runner,
        "execution": {
            "performed": performed,
            "evidenceBundleRef": evidence_bundle_ref,
        },
        "lifecycle": {
            "preflight": preflight,
            "cleanup": cleanup,
            "contaminated": environment_status == "contaminated",
            "environmentStatus": environment_status,
            "runnerStateAfter": runner_state_after,
        },
        "failure": failure,
    }


def build_outcome(
    *,
    source_run: dict[str, Any],
    target_run: dict[str, Any],
    run_verdict: str,
    code_verdict: str,
    behavior_verdict: str,
    evidence_coverage: dict[str, Any],
    failure: dict[str, Any] | None,
    verdict_reason: str,
) -> dict[str, Any]:
    statuses = {
        (source_run.get("lifecycle") or {}).get("environmentStatus", "unavailable"),
        (target_run.get("lifecycle") or {}).get("environmentStatus", "unavailable"),
    }
    if "contaminated" in statuses:
        environment_status = "contaminated"
    elif "unavailable" in statuses:
        environment_status = "unavailable"
    else:
        environment_status = "clean"

    return {
        "runVerdict": run_verdict,
        "codeVerdict": code_verdict,
        "behaviorVerdict": behavior_verdict,
        "environmentStatus": environment_status,
        "evidenceCoverage": evidence_coverage,
        "failure": failure,
        "verdictReason": verdict_reason,
    }


def build_evaluation_report_3_0(
    *,
    job_id: str,
    case_id: str,
    job_status: str,
    job_phase: str,
    source_run: dict[str, Any],
    target_run: dict[str, Any],
    comparison_ref: str | None,
    outcome: dict[str, Any],
    artifacts: list[dict[str, Any]],
    created_at: str,
    isolation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    report = {
        "schemaVersion": "3.0",
        "kind": "codeconvert-evaluation-report",
        "jobId": job_id,
        "caseId": case_id,
        "jobStatus": job_status,
        "jobPhase": job_phase,
        "runs": {"source": source_run, "target": target_run},
        "comparisonRef": comparison_ref,
        "outcome": outcome,
        "artifacts": artifacts,
        "createdAt": created_at,
    }
    # Optional C7 block: present only for jobs that carried a network-isolation
    # attestation. Absent (not null) for the common case so existing reports and
    # consumers are unaffected.
    if isolation is not None:
        report["isolation"] = isolation
    return report


def render_evaluation_report_markdown(
    report: dict[str, Any],
    comparison: dict[str, Any] | None,
) -> str:
    """Render canonical persisted models into a human-readable report.

    This renderer is intentionally pure: it does not inspect a workspace or
    infer new verdicts. JSON remains the machine contract and source of truth.
    """
    if report.get("kind") == "codeconvert-source-preflight-report":
        from evaluation_core.source_preflight import render_source_preflight_markdown
        return render_source_preflight_markdown(report)
    if report.get("schemaVersion") in ("3.0", "3.1", "3.2"):
        return _render_evaluation_report_3_markdown(report, comparison)
    return _render_evaluation_report_2_markdown(report, comparison)


def _render_evaluation_report_2_markdown(
    report: dict[str, Any],
    comparison: dict[str, Any] | None,
) -> str:
    environment = report.get("environment") or {}
    coverage = report.get("evidenceCoverage") or {}
    dimensions = (comparison or {}).get("dimensions") or {}
    failure = report.get("failure")

    lines = [
        "# CodeConvert Evaluation Report",
        "",
        "## Outcome",
        "",
        f"- **Conversion result:** {_outcome_label(report.get('codeVerdict'))}",
        f"- **Behavior:** {_display_status(report.get('behaviorVerdict'))}",
        f"- **Environment:** {_display_status(environment.get('environmentStatus'))}",
        f"- **Reason:** {_md(report.get('verdictReason'))}",
        "",
        "## Result",
        "",
        "| Item | Value |",
        "| --- | --- |",
        f"| Job | `{_md(report.get('jobId'))}` |",
        f"| Case | `{_md(report.get('caseId'))}` |",
        f"| Runner | `{_md(report.get('selectedRunner'))}` |",
        f"| Job status | `{_md(report.get('jobStatus'))}` |",
        f"| Run verdict | `{_md(report.get('runVerdict'))}` |",
        f"| Code verdict | `{_md(report.get('codeVerdict'))}` |",
        f"| Behavior verdict | `{_md(report.get('behaviorVerdict'))}` |",
        f"| Environment | `{_md(environment.get('environmentStatus'))}` |",
        "",
        "## Evidence Coverage",
        "",
        "| Applicable | Observed | Matched | Mismatched | Inconclusive | Coverage |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
        "| {applicable} | {observed} | {matched} | {mismatched} | {inconclusive} | {ratio} |".format(
            applicable=coverage.get("applicableDimensions", 0),
            observed=coverage.get("observedDimensions", 0),
            matched=coverage.get("matchedDimensions", 0),
            mismatched=coverage.get("mismatchedDimensions", 0),
            inconclusive=coverage.get("inconclusiveDimensions", 0),
            ratio=_format_ratio(coverage.get("coverageRatio")),
        ),
        *_coverage_notes(coverage, dimensions),
        "",
        "## Evidence Matrix",
        "",
        "| Dimension | Status | Applicable | Observed | Diffs |",
        "| --- | --- | --- | --- | ---: |",
    ]

    for key, label in _DIMENSION_LABELS.items():
        dimension = dimensions.get(key) or {
            "status": "inconclusive",
            "applicable": False,
            "observed": False,
            "diffs": [],
        }
        lines.append(
            f"| {label} | {_md(dimension.get('status'))} | "
            f"{_yes_no(dimension.get('applicable'))} | "
            f"{_yes_no(dimension.get('observed'))} | "
            f"{len(dimension.get('diffs') or [])} |"
        )

    evidence_gaps = [
        label
        for key, label in _DIMENSION_LABELS.items()
        if (dimensions.get(key) or {}).get("applicable")
        and not (dimensions.get(key) or {}).get("observed")
    ]
    if evidence_gaps:
        lines.extend(["", "## Evidence Gaps", ""])
        for label in evidence_gaps:
            lines.append(
                f"- {label} was applicable but not observed. "
                "Inspect the source and target EvidenceBundle diagnostics for the collection limitation."
            )

    lines.extend(["", "## Differences", ""])
    diff_count = 0
    for key, label in _DIMENSION_LABELS.items():
        for diff in (dimensions.get(key) or {}).get("diffs") or []:
            diff_count += 1
            lines.extend([
                f"### {label}: `{_md(diff.get('path'))}`",
                "",
                f"- Kind: `{_md(diff.get('kind'))}`",
                f"- Criticality: `{_md(diff.get('criticality'))}`",
                f"- Rule: `{_md(diff.get('rule'))}`",
                f"- Source: {_summary(diff.get('sourceValueSummary'))}",
                f"- Target: {_summary(diff.get('targetValueSummary'))}",
                "",
            ])
    if diff_count == 0:
        lines.extend(["No differences were recorded in the available comparison evidence.", ""])

    lines.extend([
        "## Environment",
        "",
        f"- Provider: `{_md(environment.get('provider'))}`",
        f"- VM: `{_md(environment.get('vmName'))}`",
        f"- Baseline snapshot: `{_md(environment.get('baselineSnapshot'))}`",
        f"- Runner state after evaluation: `{_md(environment.get('runnerStateAfter'))}`",
    ])
    if environment.get("contaminated"):
        lines.extend([
            "- Environment contamination: **yes**",
            "",
            "> The environment cleanup failed. The code verdict remains based on the evidence collected before cleanup; the runner must not be reused until recovery succeeds.",
        ])
    else:
        lines.append("- Environment contamination: no")

    if failure:
        lines.extend([
            "",
            "## Failure",
            "",
            f"- Type: `{_md(failure.get('type'))}`",
            f"- Category: `{_md(failure.get('category'))}`",
            f"- Reason: {_md(failure.get('reason'))}",
        ])

    lines.extend([
        "",
        "---",
        "This Markdown view is rendered from the persisted canonical report and comparison result. The JSON artifacts remain authoritative.",
        "",
    ])
    return "\n".join(lines)


def _render_evaluation_report_3_markdown(
    report: dict[str, Any],
    comparison: dict[str, Any] | None,
) -> str:
    outcome = report.get("outcome") or {}
    coverage = outcome.get("evidenceCoverage") or {}
    runs = report.get("runs") or {}
    lines = [
        "# CodeConvert Evaluation Report",
        "",
        "## Outcome",
        "",
        f"- **Conversion result:** {_outcome_label(outcome.get('codeVerdict'))}",
        f"- **Behavior:** {_display_status(outcome.get('behaviorVerdict'))}",
        f"- **Environment:** {_display_status(outcome.get('environmentStatus'))}",
        f"- **Reason:** {_md(outcome.get('verdictReason'))}",
        "",
        "## Result",
        "",
        "| Item | Value |",
        "| --- | --- |",
        f"| Job | `{_md(report.get('jobId'))}` |",
        f"| Case | `{_md(report.get('caseId'))}` |",
        f"| Job status | `{_md(report.get('jobStatus'))}` |",
        f"| Run verdict | `{_md(outcome.get('runVerdict'))}` |",
        f"| Code verdict | `{_md(outcome.get('codeVerdict'))}` |",
        f"| Behavior verdict | `{_md(outcome.get('behaviorVerdict'))}` |",
        f"| Environment | `{_md(outcome.get('environmentStatus'))}` |",
        "",
        "## Runs",
        "",
    ]

    if report.get("evaluationMode") == "build-only":
        assessment = report.get("buildAssessment") or {}
        lines.extend([
            "## Build Only", "",
            f"- Source build: `{_md(assessment.get('source'))}`",
            f"- Target build: `{_md(assessment.get('target'))}`",
            "- Sample execution was not requested; functionality is UNVERIFIED.", "",
        ])

    for role in ("source", "target"):
        role_run = runs.get(role) or {}
        runtime = role_run.get("runtime") or {}
        runner = role_run.get("runner") or {}
        execution = role_run.get("execution") or {}
        lifecycle = role_run.get("lifecycle") or {}
        preflight = lifecycle.get("preflight") or {}
        cleanup = lifecycle.get("cleanup") or {}
        lines.extend([
            f"### {role.title()}",
            "",
            "| Item | Value |",
            "| --- | --- |",
            f"| Runtime | `{_md(runtime.get('os'))}/{_md(runtime.get('arch'))}` |",
            f"| Artifact language | `{_md(runtime.get('artifactLanguage'))}` |",
            f"| Runner | `{_md(runner.get('runnerId'))}` |",
            f"| Provider | `{_md(runner.get('provider'))}` |",
            f"| VM | `{_md(runner.get('vmName'))}` |",
            f"| Baseline snapshot | `{_md(runner.get('baselineSnapshot'))}` |",
            f"| Execution performed | `{_yes_no(execution.get('performed'))}` |",
            f"| Evidence bundle | `{_md(execution.get('evidenceBundleRef'))}` |",
            f"| Preflight | `{_md(preflight.get('status'))}` |",
            f"| Cleanup | `{_md(cleanup.get('status'))}` |",
            f"| Environment | `{_md(lifecycle.get('environmentStatus'))}` |",
            f"| Runner state after | `{_md(lifecycle.get('runnerStateAfter'))}` |",
            f"| Contaminated | `{_yes_no(lifecycle.get('contaminated'))}` |",
            "",
        ])
        role_failure = role_run.get("failure")
        if role_failure:
            lines.extend([
                f"> {role.title()} failure: `{_md(role_failure.get('type'))}` — "
                f"{_md(role_failure.get('reason'))}",
                "",
            ])

    lines.extend([
        "## Evidence Coverage",
        "",
        "| Applicable | Observed | Matched | Mismatched | Inconclusive | Coverage |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
        "| {applicable} | {observed} | {matched} | {mismatched} | {inconclusive} | {ratio} |".format(
            applicable=coverage.get("applicableDimensions", 0),
            observed=coverage.get("observedDimensions", 0),
            matched=coverage.get("matchedDimensions", 0),
            mismatched=coverage.get("mismatchedDimensions", 0),
            inconclusive=coverage.get("inconclusiveDimensions", 0),
            ratio=_format_ratio(coverage.get("coverageRatio")),
        ),
    ])

    dimensions = (comparison or {}).get("dimensions") or {}
    lines.extend(_coverage_notes(coverage, dimensions))
    if dimensions:
        lines.extend([
            "",
            "## Evidence Matrix",
            "",
            "| Dimension | Status | Applicable | Observed | Diffs |",
            "| --- | --- | --- | --- | ---: |",
        ])
        for key, label in _DIMENSION_LABELS.items():
            dimension = dimensions.get(key) or {}
            lines.append(
                f"| {label} | {_md(dimension.get('status'))} | "
                f"{_yes_no(dimension.get('applicable'))} | "
                f"{_yes_no(dimension.get('observed'))} | "
                f"{len(dimension.get('diffs') or [])} |"
            )

    failure = outcome.get("failure")
    if failure:
        lines.extend([
            "",
            "## Failure",
            "",
            f"- Type: `{_md(failure.get('type'))}`",
            f"- Category: `{_md(failure.get('category'))}`",
            f"- Reason: {_md(failure.get('reason'))}",
        ])

    lines.extend(_render_isolation_markdown(report.get("isolation")))

    lines.extend([
        "",
        "---",
        "This Markdown view is rendered from the persisted canonical report and comparison result. The JSON artifacts remain authoritative.",
        "",
    ])
    return "\n".join(lines)


def _render_isolation_markdown(isolation: dict[str, Any] | None) -> list[str]:
    if not isolation:
        return []
    lines = [
        "",
        "## Network Isolation",
        "",
        f"- Network mode: `{_md(isolation.get('networkMode'))}`",
        f"- Egress policy: `{_md(isolation.get('egressPolicy'))}`",
        f"- Verified by: `{_md(isolation.get('verifiedBy'))}`",
        f"- Verified at: `{_md(isolation.get('verifiedAt'))}`",
        f"- Execution permitted: `{_yes_no(isolation.get('permitted'))}`",
        f"- Declaration consistent with observation: `{_yes_no(isolation.get('consistent'))}`",
    ]
    for reason in isolation.get("gateReasons") or []:
        lines.append(f"- Gate refusal: {_md(reason)}")
    for alarm in isolation.get("alarms") or []:
        lines.append(
            f"- **Egress alarm** `{_md(alarm.get('code'))}`: {_md(alarm.get('message'))}"
        )
    if not isolation.get("permitted"):
        lines.extend([
            "",
            "> Execution must be refused: the isolation attestation does not carry "
            "runtime-checkable evidence. A `READY`/`clean`/snapshot state is not proof of isolation.",
        ])
    return lines


def _md(value: Any) -> str:
    if value is None or value == "":
        return "not available"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _summary(value: Any) -> str:
    return "not present" if value is None else _md(value)


def _yes_no(value: Any) -> str:
    return "yes" if bool(value) else "no"


def _format_ratio(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "not available"
    return f"{value:.0%}"


def _outcome_label(value: Any) -> str:
    return {
        "passed": "PASS",
        "semantic_pass": "PASS",
        "limited-pass": "PARTIAL",
        "failed": "FAIL",
        "inconclusive": "INCONCLUSIVE",
    }.get(str(value), "INCONCLUSIVE")


def _display_status(value: Any) -> str:
    return str(value or "not available").upper()


def build_environment_section(
    *,
    provider: str,
    vm_name: str,
    baseline_snapshot: str,
    execution_performed: bool,
    preflight: dict[str, Any],
    cleanup: dict[str, Any],
    contaminated: bool,
) -> dict[str, Any]:
    if contaminated:
        environment_status = "contaminated"
        runner_state_after = "QUARANTINED"
    elif cleanup.get("status") == "FAILED":
        environment_status = "contaminated"
        runner_state_after = "QUARANTINED"
    else:
        environment_status = "clean"
        runner_state_after = "READY"

    return {
        "provider": provider,
        "vmName": vm_name,
        "baselineSnapshot": baseline_snapshot,
        "executionPerformed": execution_performed,
        "preflight": preflight,
        "cleanup": cleanup,
        "contaminated": contaminated or cleanup.get("status") == "FAILED",
        "environmentStatus": environment_status,
        "runnerStateAfter": runner_state_after,
    }


def build_failure_section(type_: str, category: str, reason: str) -> dict[str, Any]:
    return {
        "type": type_,
        "category": category,
        "reason": reason,
    }


def derive_environment_status(contaminated: bool, cleanup_passed: bool) -> str:
    if contaminated or not cleanup_passed:
        return "contaminated"
    return "clean"


def derive_run_verdict(
    source_exec: dict[str, Any] | None,
    target_exec: dict[str, Any] | None,
    comparison_result: dict[str, Any] | None,
) -> str:
    if source_exec is None:
        return "blocked"

    src_status = source_exec.get("status", "unavailable")
    tgt_status = target_exec.get("status", "unavailable") if target_exec else "blocked"

    # Source baseline unavailable → blocked
    if src_status in ("launch-failed", "timed-out", "blocked", "unavailable"):
        return "blocked"

    # Target not executed at all → blocked
    if tgt_status in ("blocked",):
        return "blocked"

    # Target failed to launch due to program error → not-runnable
    if tgt_status in ("launch-failed",):
        return "not-runnable"

    # Both completed → runnable or partial-runnable
    if src_status == "completed" and tgt_status == "completed":
        behavior = comparison_result.get("behaviorVerdict") if comparison_result else None
        if behavior in ("matched", "semantic_pass"):
            return "runnable"
        return "partial-runnable"

    return "blocked"


def derive_code_verdict(
    behavior_verdict: str | None,
    source_exec: dict[str, Any] | None,
    target_exec: dict[str, Any] | None,
) -> str:
    if behavior_verdict is None:
        return "inconclusive"

    mapping = {
        "matched": "passed",
        "semantic_pass": "semantic_pass",
        "partial": "limited-pass",
        "mismatched": "failed",
        "inconclusive": "inconclusive",
    }
    return mapping.get(behavior_verdict, "inconclusive")


def build_artifact_refs(
    source_path: str | None = None,
    target_path: str | None = None,
    comparison_path: str | None = None,
    report_path: str | None = None,
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    if source_path:
        refs.append({"kind": "source-bundle", "path": source_path, "digest": None})
    if target_path:
        refs.append({"kind": "target-bundle", "path": target_path, "digest": None})
    if comparison_path:
        refs.append({"kind": "comparison", "path": comparison_path, "digest": None})
    return refs
