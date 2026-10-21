"""Per-job evidence read-back and layered assessment, called before closure."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from evaluation_core.evaluation_contracts import validate_evaluation_contract
from evaluation_core.source_preflight import assess_build, assess_source_baseline
from remote_host_controller.app.core.atomic_io import atomic_write_text
from remote_host_controller.app.services.job_staging import verify_staging_manifest


def render_evidence_layers(job_dir: Path) -> str:
    lines = ["", "## Independent evidence layers", ""]
    for role in ("source", "target"):
        path = job_dir / "evidence" / (role + ".json")
        if path.is_file():
            try:
                bundle = validate_evaluation_contract(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                lines.append(f"- {role}: UNVERIFIED / unreadable evidence.")
                continue
            manifest_path = job_dir / ("source_preflight_manifest.json" if (job_dir / "source_preflight_manifest.json").is_file() else "comparison_manifest.json")
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
            except (OSError, ValueError):
                manifest = {}
            if not isinstance(manifest, dict):
                manifest = {}
            role_manifest = manifest.get(role)
            build_status = assess_build(bundle) if isinstance(role_manifest, dict) and (role_manifest.get("buildCommand") or role_manifest.get("buildValidation")) else "UNVERIFIED / build command not supplied"
            build = bundle.get("build") or {}
            execution = bundle.get("execution", {})
            lines.append(
                f"- {role}: build={build_status}; build.status={build.get('status', 'unavailable')}; "
                f"build.exitCode={build.get('exitCode')}; execution={execution.get('status', 'unavailable')}; "
                f"exitCode={execution.get('exitCode')}; timedOut={execution.get('timedOut')}."
            )
            raw_refs = [item.get("detail", {}).get("artifactRef") for item in bundle.get("collectorDiagnostics", []) if item.get("code") == "RAW_STREAM_CAPTURE"]
            if raw_refs:
                lines.append(f"- {role}: original byte records: " + ", ".join(str(reference) for reference in raw_refs) +
                    "; .prefix.bin is retained prefix only. Download/readiness and closure checks are separate.")
            for diagnostic in bundle.get("collectorDiagnostics", []):
                detail = diagnostic.get("detail") or {}
                if diagnostic.get("code") == "PROCESS_LAUNCH_PROVENANCE":
                    lines.append(f"- {role}/{detail.get('phase')}: OS launch snapshot={detail.get('status')}; executable={detail.get('osExecutableName')}; "
                        f"sha256={detail.get('osExecutableSha256')}; offered stdin digest={detail.get('stdinDigest')}. "
                        "Offered input does not prove application consumption; output may include descendants.")
                elif diagnostic.get("code") == "PLATFORM_PARSER_WITNESS":
                    lines.append(f"- {role}: platform parser scope=syntax-only; files={len(detail.get('files', []))}; "
                        f"parse errors={detail.get('parseErrorCount')}; validator={detail.get('validatorScriptDigest')}. "
                        "This does not verify module loading or script execution.")
    assessment_path = job_dir / "functional_assessment.json"
    try:
        if assessment_path.is_file():
            status = json.loads(assessment_path.read_text(encoding="utf-8"))["summary"]["caseStatus"]
        else:
            report = validate_evaluation_contract(json.loads((job_dir / "evaluation_report.json").read_text(encoding="utf-8")))
            if report.get("evaluationMode") == "build-only":
                status = "NOT_APPLICABLE"
            elif report.get("kind") == "codeconvert-source-preflight-report":
                status = report["baselineAssessment"]["status"]
            else:
                status = "UNVERIFIED / not requested"
    except (OSError, ValueError, KeyError, TypeError):
        status = "UNVERIFIED / unreadable assessment"
    try:
        from remote_host_controller.app.services.oracle_consumption import oracle_consumption
        state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
        consumed = oracle_consumption(job_dir, state)
        lines.append(f"- Independent oracle record: {consumed['consumptionStatus']}; profile={consumed['functionalProfileHash']}; "
            f"obligations={consumed['obligationCount']}; assertions={consumed['assertionCount']}; input/branch coverage=UNVERIFIED.")
    except (OSError, ValueError, KeyError, TypeError):
        lines.append("- Independent oracle record: UNVERIFIED / record identity unavailable.")
    lines.extend([f"- Frozen oracle assertions: {status}.",
        "- Program-versus-driver output provenance: UNVERIFIED without independent evidence.",
        "- Comparison verdicts describe the configured observable comparison only; they do not establish full business coverage.",
        "- Delivery and cleanup checks: see the separate closure record; a report alone does not close a job.", ""])
    return "\n".join(lines)


def finish_job(job_dir: Path, state: dict) -> bool:
    closure = close_job(job_dir, state)
    if closure["complete"]:
        return True
    state["status"] = "INFRA_ERROR"
    state["jobPhase"] = "CLEANING"
    state["message"] = "job closure blocked: " + "; ".join(closure["issues"])
    atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
    path = job_dir / "evaluation_report.json"
    if path.is_file():
        from evaluation_core.report_builder import render_evaluation_report_markdown
        try:
            report = validate_evaluation_contract(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return False
        report["jobStatus"], report["jobPhase"] = "INFRA_ERROR", "CLEANING"
        validate_evaluation_contract(report)
        atomic_write_text(path, json.dumps(report, ensure_ascii=False, indent=2))
        atomic_write_text(job_dir / "evaluation_report.md", render_evaluation_report_markdown(report, None) + render_evidence_layers(job_dir))
        close_job(job_dir, state)
    atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
    return False


def close_job(job_dir: Path, state: dict) -> dict:
    issues = []
    digests = {}
    try:
        staging = verify_staging_manifest(job_dir)
    except Exception as exc:
        staging = None
        issues.append("staging-integrity: " + str(exc))
    manifest_name = "source_preflight_manifest.json" if state.get("job_kind") == "source-preflight" else "comparison_manifest.json"
    required = [manifest_name, "input_profile.json", "metadata.json", "request.json", "staging-manifest.json", "classification.json",
                "batch-authorization.json", "evaluation_report.json", "evaluation_report.md"]
    raw_artifact_paths: set[str] = set()
    if state.get("attempted_roles"):
        required.append("lifecycle.jsonl")
    roles = {}
    attempted = state.get("attempted_roles", [])
    acquired = state.get("acquired_roles", [])
    cleanup_records = state.get("cleanup_records", {})
    cleanup_confirmed = not state.get("cleanup_unknown") and set(attempted).issubset(acquired) and all(cleanup_records.get(role, {}).get("status") == "passed" for role in acquired)
    if not cleanup_confirmed:
        issues.append("cleanup-not-confirmed")
    try:
        report = validate_evaluation_contract(json.loads((job_dir / "evaluation_report.json").read_text(encoding="utf-8")))
        if report["jobId"] != state["job_id"] or report["caseId"] != state["case_id"]:
            issues.append("report-identity-mismatch")
        for artifact in report.get("artifacts", []):
            required.append(artifact["path"])
        if report.get("kind") == "codeconvert-source-preflight-report" and report.get("evidenceBundleRef"):
            required.append(report["evidenceBundleRef"])
        if report.get("jobStatus") == "COMPLETED":
            required.extend(["evidence/source.json"] if state.get("job_kind") == "source-preflight" else ["evidence/source.json", "evidence/target.json"])
        if report.get("comparisonRef"):
            # Locally produced reports use this exact relative file; opaque
            # externally received comparison identities are never path-mapped.
            if report["comparisonRef"] != "comparison/result.json":
                issues.append("unexpected-local-comparison-reference")
            else:
                required.append("comparison/result.json")
    except Exception as exc:
        report = {}
        issues.append("report-invalid: " + str(exc))
    try:
        profile = json.loads((job_dir / "input_profile.json").read_text(encoding="utf-8"))
        manifest = json.loads((job_dir / manifest_name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        profile, manifest = {}, {}
    if not isinstance(profile, dict) or not isinstance(manifest, dict):
        profile, manifest = {}, {}
        issues.append("frozen-profile-or-manifest-not-an-object")
    if profile.get("functionalProfile") is not None and report.get("comparisonRef"):
        required.append("functional_assessment.json")
    expected_roles = ("source",) if state.get("job_kind") == "source-preflight" else ("source", "target")
    for role in expected_roles:
        bundle_path = job_dir / "evidence" / (role + ".json")
        bundle = None
        if role in attempted:
            required.extend(["evidence/" + role + "-call.json", "evidence/" + role + "-identity.json"])
            try:
                call = validate_evaluation_contract(json.loads((job_dir / "evidence" / (role + "-call.json")).read_text(encoding="utf-8")))
                if call["jobId"] != state["job_id"] or call["caseId"] != state["case_id"] or call["runRole"] != role:
                    raise ValueError("call record identity mismatch")
                if call["status"] == "SENDING":
                    issues.append(role + "-call-outcome-unknown")
                if call["status"] != "PREPARING":
                    required.append("evidence/" + role + "-request.json")
                if call["status"] == "RESPONSE_RECEIVED":
                    if call["responseBodyRef"] != "evidence/" + role + "-response.body":
                        issues.append(role + "-response-body-missing")
                    else:
                        required.append(call["responseBodyRef"])
                if (job_dir / "evidence" / (role + "-response.json")).is_file():
                    required.append("evidence/" + role + "-response.json")
            except Exception as exc:
                issues.append(role + "-call-record-invalid: " + str(exc))
        if bundle_path.is_file():
            try:
                bundle = validate_evaluation_contract(json.loads(bundle_path.read_text(encoding="utf-8")))
                if bundle.get("kind") != "codeconvert-evidence-bundle" or bundle.get("jobId") != state["job_id"] or bundle.get("caseId") != state["case_id"] or bundle.get("runRole") != role:
                    raise ValueError("bundle identity mismatch")
            except Exception as exc:
                issues.append(role + "-bundle-invalid: " + str(exc))
                bundle = None
        execution = (bundle or {}).get("execution", {})
        if bundle and role in attempted:
            try:
                request = validate_evaluation_contract(json.loads((job_dir / "evidence" / (role + "-request.json")).read_text(encoding="utf-8")))
                if request.get("kind") != "codeconvert-agent-run-request" or request["jobId"] != state["job_id"] or request["caseId"] != state["case_id"] or request["runRole"] != role or request["inputProfile"] != profile:
                    raise ValueError("request identity/frozen profile mismatch")
                from remote_host_controller.app.services.dual_run_orchestrator import _make_agent_manifest
                frozen_commands = _make_agent_manifest(manifest[role], build_only=state.get("evaluation_mode") == "build-only")
                if request["manifest"] != frozen_commands:
                    raise ValueError("request commands differ from the frozen manifest")
                from evaluation_core.build_validation_contract import parser_hashes_from_payload, verify_parser_evidence, is_legacy_powershell_parser
                plan = request["manifest"].get("buildValidation")
                expected_parser = parser_hashes_from_payload(plan, request["files"], {item["relativePath"] for item in profile.get("fixtures", [])}) if plan else None
                verify_parser_evidence(bundle, plan, expected_parser,
                    legacy_parser=is_legacy_powershell_parser(request["manifest"].get("buildCommand"), request["baselineReference"]["artifactLanguage"]))
                from evaluation_core.input_profile_builder import compute_input_profile_hash
                if not staging or request["baselineReference"]["artifactHash"] != staging["roles"][role]["artifactHash"] or request["baselineReference"]["inputProfileHash"] != compute_input_profile_hash(profile):
                    raise ValueError("request baseline differs from frozen artifact/input identity")
                for field in ("artifactHash", "inputProfileHash", "artifactLanguage", "os", "arch", "snapshot"):
                    if request["baselineReference"][field] != bundle["baselineReference"][field]:
                        raise ValueError("request/evidence baseline mismatch")
                response = json.loads((job_dir / "evidence" / (role + "-response.json")).read_text(encoding="utf-8"))
                if response != bundle:
                    raise ValueError("raw response differs from the canonical evidence object")
                if json.loads((job_dir / "evidence" / (role + "-response.body")).read_bytes()) != response:
                    raise ValueError("response body differs from the parsed original response")
                from evaluation_core.raw_streams import verify_raw_capture_request
                for relative, original in verify_raw_capture_request(bundle, request["manifest"]).items():
                    required.append(relative)
                    raw_artifact_paths.add(relative)
                    raw_path = job_dir / relative
                    if raw_path.is_symlink() or not raw_path.resolve().is_relative_to(job_dir.resolve()) or raw_path.read_bytes() != original:
                        raise ValueError("raw byte artifact differs from the original response envelope")
            except Exception as exc:
                issues.append(role + "-request-evidence-link-invalid: " + str(exc))
        try:
            baseline_status = assess_source_baseline(bundle, profile.get("functionalProfile"))["status"] if role == "source" and state.get("evaluation_mode") != "build-only" else "NOT_APPLICABLE"
        except Exception as exc:
            baseline_status = "UNVERIFIED"
            issues.append("source-oracle-invalid: " + str(exc))
        roles[role] = {
            "build": assess_build(bundle) if manifest.get(role, {}).get("buildCommand") or manifest.get(role, {}).get("buildValidation") else "inconclusive",
            "execution": execution.get("status", "unavailable"),
            "frozenSourceObligations": baseline_status,
        }
    for relative in sorted(set(required)):
        path = job_dir / relative
        if path.is_symlink() or not path.resolve().is_relative_to(job_dir.resolve()):
            issues.append("unsafe-artifact: " + relative)
            continue
        try:
            content = path.read_bytes()
            if not content and path.suffix != ".body" and relative not in raw_artifact_paths:
                raise ValueError("empty required structured artifact")
            if path.suffix == ".json":
                json.loads(content)
            digests[relative] = "sha256:" + hashlib.sha256(content).hexdigest()
        except (OSError, ValueError) as exc:
            issues.append("artifact-missing-or-invalid: " + relative + ": " + str(exc))
    functional_path = job_dir / "functional_assessment.json"
    oracle_status = "NOT_APPLICABLE" if state.get("evaluation_mode") == "build-only" else "UNVERIFIED"
    if report.get("kind") == "codeconvert-source-preflight-report" and state.get("evaluation_mode") != "build-only" and cleanup_confirmed:
        oracle_status = roles.get("source", {}).get("frozenSourceObligations", "UNVERIFIED")
    if functional_path.is_file():
        try:
            assessment = validate_evaluation_contract(json.loads(functional_path.read_text(encoding="utf-8")))
            if assessment["jobId"] != state["job_id"] or assessment["caseId"] != state["case_id"]:
                raise ValueError("functional assessment identity mismatch")
            oracle_status = assessment["summary"]["caseStatus"]
        except Exception as exc:
            issues.append("functional-assessment-invalid: " + str(exc))
    closure = {
        "schemaVersion": "1.0", "kind": "codeconvert-job-closure", "jobId": state["job_id"], "caseId": state["case_id"],
        "complete": not issues, "cleanupConfirmed": cleanup_confirmed, "issues": issues,
        "cleanupRecords": cleanup_records,
        "artifactDigests": digests, "roles": roles, "oracleStatus": oracle_status,
        "programOutputProvenance": "UNVERIFIED", "checkedAt": datetime.now(timezone.utc).isoformat(),
    }
    validate_evaluation_contract(closure)
    path = job_dir / "closure.json"
    atomic_write_text(path, json.dumps(closure, ensure_ascii=False, indent=2))
    if json.loads(path.read_text(encoding="utf-8")) != closure:
        raise RuntimeError("closure record failed read-back")
    state["closure_blocked"] = not closure["complete"]
    return closure
