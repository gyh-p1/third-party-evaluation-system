from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from remote_host_controller.app.core.atomic_io import atomic_write_text
from remote_host_controller.app.models.failures import (
    FailureCode,
    StackFailure,
    code_result_failure,
    failure_to_report,
    public_failure_code,
)
from remote_host_controller.app.models.lifecycle import EnvironmentOutcome, JobPhase
from remote_host_controller.app.models.runner import RunnerProfile


def _default_comparator(source_bundle: dict, target_bundle: dict, policy: dict | None) -> dict:
    from evaluation_core.evidence_comparator import compare_bundles
    return compare_bundles(source_bundle, target_bundle, policy)


def _default_report_builder(**kwargs: Any) -> dict:
    from evaluation_core.report_builder import build_evaluation_report_3_0
    return build_evaluation_report_3_0(**kwargs)


def _default_role_run_builder(**kwargs: Any) -> dict:
    from evaluation_core.report_builder import build_role_run
    return build_role_run(**kwargs)


def _default_outcome_builder(**kwargs: Any) -> dict:
    from evaluation_core.report_builder import build_outcome
    return build_outcome(**kwargs)


def _default_env_section_builder(**kwargs: Any) -> dict:
    from evaluation_core.report_builder import build_environment_section
    return build_environment_section(**kwargs)


def _default_failure_builder(type_: str, category: str, reason: str) -> dict:
    from evaluation_core.report_builder import build_failure_section
    return build_failure_section(type_, category, reason)


def _default_code_verdict(behavior_verdict: str | None, src_exec: dict | None, tgt_exec: dict | None) -> str:
    from evaluation_core.report_builder import derive_code_verdict
    return derive_code_verdict(behavior_verdict, src_exec, tgt_exec)


def _default_run_verdict(src_exec: dict | None, tgt_exec: dict | None, comparison: dict | None) -> str:
    from evaluation_core.report_builder import derive_run_verdict
    return derive_run_verdict(src_exec, tgt_exec, comparison)


class DualRunOrchestrator:
    def __init__(
        self,
        *,
        agent_client: Any = None,
        vm_lifecycle: Any = None,
        comparator: Callable[..., dict[str, Any]] | None = None,
        build_report: Callable[..., dict[str, Any]] | None = None,
        build_env_section: Callable[..., dict[str, Any]] | None = None,
        build_failure: Callable[..., dict[str, Any]] | None = None,
        derive_code_verdict: Callable[..., str] | None = None,
        derive_run_verdict: Callable[..., str] | None = None,
        build_role_run: Callable[..., dict[str, Any]] | None = None,
        build_outcome: Callable[..., dict[str, Any]] | None = None,
        expected_contract_set_hash: str | None = None,
    ):
        if expected_contract_set_hash is None:
            from evaluation_core.contract_manifest import compute_contract_set_hash

            expected_contract_set_hash = compute_contract_set_hash()
        self._agent_client = agent_client
        self._vm_lifecycle = vm_lifecycle
        self._comparator = comparator or _default_comparator
        self._build_report = build_report or _default_report_builder
        self._build_env_section = build_env_section or _default_env_section_builder
        self._build_failure = build_failure or _default_failure_builder
        self._derive_code_verdict = derive_code_verdict or _default_code_verdict
        self._derive_run_verdict = derive_run_verdict or _default_run_verdict
        self._build_role_run = build_role_run or _default_role_run_builder
        self._build_outcome = build_outcome or _default_outcome_builder
        self._expected_contract_set_hash = expected_contract_set_hash

    # ── Public API ──────────────────────────────────────────────────

    def execute(
        self,
        *,
        job_id: str,
        job_dir: Path,
        comparison_manifest: dict[str, Any],
        state: dict[str, Any],
        runner_profile: RunnerProfile | None = None,
        source_runner_profile: RunnerProfile | None = None,
        target_runner_profile: RunnerProfile | None = None,
    ) -> dict[str, Any]:
        source_profile = source_runner_profile or runner_profile
        target_profile = target_runner_profile or runner_profile
        state.setdefault("job_id", job_id)
        if self._vm_lifecycle is None:
            raise ValueError("evaluation requires a managed VM lifecycle; cleanup cannot be assumed")
        if comparison_manifest.get("kind") == "codeconvert-source-preflight-manifest":
            if source_profile is None or target_runner_profile is not None:
                raise ValueError("source preflight requires only a source runner")
            return self._execute_source_preflight(job_id=job_id, job_dir=Path(job_dir), manifest=comparison_manifest,
                state=state, profile=source_profile)
        if source_profile is None or target_profile is None:
            raise ValueError("source and target runner profiles are required")
        job_dir = Path(job_dir)
        evidence_dir = job_dir / "evidence"
        comparison_dir = job_dir / "comparison"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        comparison_dir.mkdir(parents=True, exist_ok=True)

        source_cfg = comparison_manifest.get("source", {})
        target_cfg = comparison_manifest.get("target", {})
        build_only = comparison_manifest.get("evaluationMode") == "build-only"
        state["evaluation_mode"] = "build-only" if build_only else "build-and-run"
        case_id = comparison_manifest.get("caseId", state.get("case_id", ""))

        comparison_policy, input_profile_hash = _load_profile_data(job_dir)
        input_profile = _load_input_profile(job_dir)
        if build_only:
            from remote_host_controller.app.services.comparison_manifest import validate_build_only_profile

            validate_build_only_profile(comparison_manifest, input_profile)
        from remote_host_controller.app.services.runner_resolver import build_role_requirements

        requirements = build_role_requirements(comparison_manifest, input_profile)

        _write_state(job_dir, state, job_phase="PREPARING_SOURCE")
        try:
            self._validate_preflight(source_profile, requirements["source"], job_dir=job_dir)
            self._validate_preflight(target_profile, requirements["target"], job_dir=job_dir)
            if self._vm_lifecycle:
                state.setdefault("acquired_roles", []).append("source")
                _atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
                self._vm_lifecycle.acquire(
                    source_profile, job_id=job_id, run_role="source"
                )
        except Exception:
            _write_state(job_dir, state, job_phase="CLEANING")
            if "source" in state.get("acquired_roles", []):
                _cleanup_role(self._vm_lifecycle, source_profile, job_id, "source", state=state)
            raise

        # ── Phase 1: Run Source ──────────────────────────────────
        _write_state(job_dir, state, job_phase="BUILDING_SOURCE")
        if not build_only:
            _write_state(job_dir, state, job_phase="RUNNING_SOURCE")

        try:
            state.setdefault("attempted_roles", []).append("source")
            _atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
            source_raw = self._agent_client.run(
                job_id=job_id, job_dir=str(job_dir),
                manifest=_make_agent_manifest(source_cfg, build_only=build_only),
                run_role="source", runner_profile=source_profile,
                case_id=case_id,
                artifact_language=source_cfg.get("artifactLanguage", "unknown"),
            )
            _write_state(job_dir, state, job_phase="COLLECTING_SOURCE")
            self._persist_json(evidence_dir / "source-response.json", source_raw)
            source_bundle = _validate_agent_bundle(
                source_raw,
                job_id=job_id,
                case_id=case_id,
                run_role="source",
                input_profile_hash=input_profile_hash,
                artifact_language=source_cfg.get("artifactLanguage", "unknown"),
                artifact_root=job_dir / "workdir" / "source",
                runner_profile=source_profile,
                agent_manifest=_make_agent_manifest(source_cfg, build_only=build_only),
            )
            if build_only:
                _validate_build_only_bundle(source_bundle)
            self._persist_json(evidence_dir / "source.json", source_bundle)
        except Exception:
            _write_state(job_dir, state, job_phase="CLEANING")
            if self._vm_lifecycle:
                _cleanup_role(self._vm_lifecycle, source_profile, job_id, "source", state=state)
            raise

        # ── Phase 2: Restore & Run Target ─────────────────────────
        source_exec_status = source_bundle.get("execution", {}).get("status", "unavailable")
        source_build_status = source_bundle.get("build", {}).get("status", "unknown")

        if not build_only and source_exec_status in ("launch-failed", "timed-out", "blocked"):
            # Distinguish build failure from launch/unavailability per design §4.2
            if source_build_status == "failed":
                failure_type = FailureCode.CODE_RESULT.value
                failure_category = "code"
                reason = "Source build failed; baseline cannot be established."
            else:
                failure_type = FailureCode.CODE_RESULT.value
                failure_category = "code"
                reason = f"Source execution {source_exec_status}; baseline unavailable."

            state["last_error"] = StackFailure(
                code=FailureCode.CODE_RESULT,
                message=reason,
                owner="code",
                phase=JobPhase.RUNNING_SOURCE.value,
                retryable=False,
            ).to_dict()

            environment = None
            cleanup_failure = None
            _write_state(job_dir, state, job_phase="CLEANING")
            if self._vm_lifecycle:
                outcome = _cleanup_role(self._vm_lifecycle, source_profile, job_id, "source", state=state)
                environment = _environment_from_outcome(
                    outcome, source_profile,
                    build_env_section=self._build_env_section,
                    build_failure=self._build_failure,
                )
                if outcome.contaminated:
                    cleanup_failure = self._build_failure(
                        FailureCode.AGENT_UNAVAILABLE.value,
                        "environment",
                        outcome.reason or "cleanup failed after source execution",
                    )
            report = _build_blocked_report(
                job_id, case_id, "RUNNING_SOURCE", source_profile,
                source_bundle, None,
                target_runner_profile=target_profile,
                source_cfg=source_cfg,
                target_cfg=target_cfg,
                failure_type=failure_type,
                failure_category=failure_category,
                reason=reason,
                build_report=self._build_report,
                build_env_section=self._build_env_section,
                build_failure=self._build_failure,
                build_role_run=self._build_role_run,
                build_outcome=self._build_outcome,
                environment=environment,
                cleanup_failure=cleanup_failure,
            )
            self._persist_report(job_dir, report)
            _write_state(job_dir, state, job_phase="FINISHED", job_status="COMPLETED")
            return {"job_id": job_id, "status": "COMPLETED"}

        # Restore snapshot
        _write_state(job_dir, state, job_phase="RESTORING_TARGET")
        restore_outcome = _clean_environment_outcome()
        if self._vm_lifecycle:
            restore_outcome = _cleanup_role(self._vm_lifecycle, source_profile, job_id, "source", state=state)
            if restore_outcome.contaminated:
                reason = restore_outcome.reason or "source-to-target baseline restore failed"
                state["last_error"] = StackFailure(
                    code=FailureCode.AGENT_UNAVAILABLE,
                    message=reason,
                    owner="agent",
                    phase=JobPhase.RESTORING_TARGET.value,
                    retryable=False,
                ).to_dict()
                _write_state(job_dir, state, job_phase="CLEANING")
                report = _build_blocked_report(
                    job_id, case_id, "RESTORING_TARGET", source_profile,
                    source_bundle, None,
                    target_runner_profile=target_profile,
                    source_cfg=source_cfg,
                    target_cfg=target_cfg,
                    failure_type=FailureCode.AGENT_UNAVAILABLE.value,
                    failure_category="environment",
                    reason=reason,
                    build_report=self._build_report,
                    build_env_section=self._build_env_section,
                    build_failure=self._build_failure,
                    build_role_run=self._build_role_run,
                    build_outcome=self._build_outcome,
                    environment=_environment_from_outcome(
                        restore_outcome, source_profile,
                        build_env_section=self._build_env_section,
                        build_failure=self._build_failure,
                    ),
                )
                if build_only:
                    from evaluation_core.report_builder import mark_build_only_report

                    mark_build_only_report(report, source_bundle, None)
                    report["artifacts"].append({
                        "kind": "source-bundle", "path": "evidence/source.json", "digest": None,
                    })
                self._persist_report(job_dir, report)
                _write_state(job_dir, state, job_phase="FINISHED", job_status="COMPLETED")
                return {"job_id": job_id, "status": "COMPLETED"}
        _write_state(job_dir, state, job_phase="PREPARING_TARGET")
        target_acquired = False
        try:
            if self._vm_lifecycle:
                state.setdefault("acquired_roles", []).append("target")
                _atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
                target_acquired = True
                self._vm_lifecycle.acquire(
                    target_profile, job_id=job_id, run_role="target"
                )
                target_acquired = True
            self._validate_preflight(target_profile, requirements["target"], job_dir=job_dir)
        except Exception:
            _write_state(job_dir, state, job_phase="CLEANING")
            if target_acquired:
                _cleanup_role(self._vm_lifecycle, target_profile, job_id, "target", state=state)
            raise

        # Run target
        _write_state(job_dir, state, job_phase="BUILDING_TARGET")
        if not build_only:
            _write_state(job_dir, state, job_phase="RUNNING_TARGET")
        try:
            state.setdefault("attempted_roles", []).append("target")
            _atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
            target_raw = self._agent_client.run(
                job_id=job_id, job_dir=str(job_dir),
                manifest=_make_agent_manifest(target_cfg, build_only=build_only),
                run_role="target", runner_profile=target_profile,
                case_id=case_id,
                artifact_language=target_cfg.get("artifactLanguage", "unknown"),
            )
            _write_state(job_dir, state, job_phase="COLLECTING_TARGET")
            self._persist_json(evidence_dir / "target-response.json", target_raw)
            target_bundle = _validate_agent_bundle(
                target_raw,
                job_id=job_id,
                case_id=case_id,
                run_role="target",
                input_profile_hash=input_profile_hash,
                artifact_language=target_cfg.get("artifactLanguage", "unknown"),
                artifact_root=job_dir / "workdir" / "target",
                runner_profile=target_profile,
                agent_manifest=_make_agent_manifest(target_cfg, build_only=build_only),
            )
            if build_only:
                _validate_build_only_bundle(target_bundle)
            self._persist_json(evidence_dir / "target.json", target_bundle)
        except Exception:
            _write_state(job_dir, state, job_phase="CLEANING")
            if self._vm_lifecycle:
                _cleanup_role(self._vm_lifecycle, target_profile, job_id, "target", state=state)
            raise

        target_cleanup_outcome: EnvironmentOutcome | None = None

        if build_only:
            _write_state(job_dir, state, job_phase="CLEANING")
            target_cleanup_outcome = _cleanup_role(
                self._vm_lifecycle, target_profile, job_id, "target", state=state,
            )
            source_run = _build_role_report(
                self._build_role_run, role="source", cfg=source_cfg,
                profile=source_profile, evidence_ref="evidence/source.json",
                cleanup_outcome=restore_outcome, build_failure=self._build_failure,
                performed=False,
            )
            target_run = _build_role_report(
                self._build_role_run, role="target", cfg=target_cfg,
                profile=target_profile, evidence_ref="evidence/target.json",
                cleanup_outcome=target_cleanup_outcome, build_failure=self._build_failure,
                performed=False,
            )
            failure_section = _failure_from_cleanup(
                target_cleanup_outcome, self._build_failure, "cleanup failed after build evidence was persisted",
            )
            if target_cleanup_outcome.contaminated:
                state["last_error"] = StackFailure(
                    code=FailureCode.AGENT_UNAVAILABLE,
                    message=target_cleanup_outcome.reason or "cleanup failed after build-only evaluation",
                    owner="agent", phase=JobPhase.CLEANING.value, retryable=False,
                ).to_dict()
            from evaluation_core.report_builder import mark_build_only_report, summarize_evidence_coverage

            report = self._build_report(
                job_id=job_id, case_id=case_id, job_status="COMPLETED", job_phase="FINISHED",
                source_run=source_run, target_run=target_run, comparison_ref=None,
                outcome=self._build_outcome(
                    source_run=source_run, target_run=target_run,
                    run_verdict="not-evaluated", code_verdict="inconclusive", behavior_verdict="inconclusive",
                    evidence_coverage=summarize_evidence_coverage({}), failure=failure_section,
                    verdict_reason="Build-only evaluation: sample execution and behavior comparison were not requested; functionality is UNVERIFIED.",
                ),
                artifacts=[
                    {"kind": "source-bundle", "path": "evidence/source.json", "digest": None},
                    {"kind": "target-bundle", "path": "evidence/target.json", "digest": None},
                ],
                created_at=_utc_now(),
            )
            mark_build_only_report(report, source_bundle, target_bundle)
            self._persist_report(job_dir, report)
            _write_state(job_dir, state, job_phase="FINISHED", job_status="COMPLETED")
            return {"job_id": job_id, "status": "COMPLETED"}

        # ── Phase 3: Compare ─────────────────────────────────────
        _write_state(job_dir, state, job_phase="COMPARING")

        try:
            (
                comparison_result,
                behavior_verdict,
                code_verdict,
                run_verdict,
                verdict_reason,
            ) = self._compare_and_derive(
                source_bundle=source_bundle,
                target_bundle=target_bundle,
                comparison_policy=comparison_policy,
                comparison_path=comparison_dir / "result.json",
            )
            functional_profile = input_profile.get("functionalProfile")
            if functional_profile is not None:
                from evaluation_core.functional_assessment import assess_functional_profile

                functional_assessment = assess_functional_profile(
                    functional_profile, source_bundle, target_bundle, comparison_result
                )
                self._persist_json(job_dir / "functional_assessment.json", functional_assessment)
        except Exception:
            _write_state(job_dir, state, job_phase="CLEANING")
            _cleanup_role(
                self._vm_lifecycle,
                target_profile,
                job_id,
                "target",
                state=state,
            )
            raise

        # ── Phase 5: Cleanup ──────────────────────────────────────
        _write_state(job_dir, state, job_phase="CLEANING")
        target_cleanup_outcome = _cleanup_role(
            self._vm_lifecycle,
            target_profile,
            job_id,
            "target",
            state=state,
        )
        assert target_cleanup_outcome is not None

        source_run = _build_role_report(
            self._build_role_run,
            role="source",
            cfg=source_cfg,
            profile=source_profile,
            evidence_ref="evidence/source.json",
            cleanup_outcome=restore_outcome,
            build_failure=self._build_failure,
        )
        target_run = _build_role_report(
            self._build_role_run,
            role="target",
            cfg=target_cfg,
            profile=target_profile,
            evidence_ref="evidence/target.json",
            cleanup_outcome=target_cleanup_outcome,
            build_failure=self._build_failure,
        )
        failure_section = _failure_from_cleanup(
            target_cleanup_outcome,
            self._build_failure,
            "cleanup failed after code and behavior evidence were persisted",
        )
        result_failure = code_result_failure(
            code_verdict=code_verdict,
            behavior_verdict=behavior_verdict,
            message=verdict_reason,
            phase=JobPhase.COMPARING.value,
        )
        if failure_section is None and result_failure is not None:
            failure_section = failure_to_report(
                result_failure,
                category="behavior" if behavior_verdict == "mismatched" else "code",
            )
        state_failure = None
        if target_cleanup_outcome.contaminated:
            state_failure = StackFailure(
                code=FailureCode.AGENT_UNAVAILABLE,
                message=(
                    target_cleanup_outcome.reason
                    or "cleanup failed after code and behavior evidence were persisted"
                ),
                owner="agent",
                phase=JobPhase.CLEANING.value,
                retryable=False,
            )
        elif result_failure is not None:
            state_failure = result_failure
        if state_failure is not None:
            state["last_error"] = state_failure.to_dict()
        from evaluation_core.report_builder import summarize_evidence_coverage

        outcome = self._build_outcome(
            source_run=source_run,
            target_run=target_run,
            run_verdict=run_verdict,
            code_verdict=code_verdict,
            behavior_verdict=behavior_verdict,
            evidence_coverage=summarize_evidence_coverage(
                comparison_result["dimensions"]
            ),
            failure=failure_section,
            verdict_reason=verdict_reason,
        )

        report = self._build_report(
            job_id=job_id, case_id=case_id,
            job_status="COMPLETED", job_phase="FINISHED",
            source_run=source_run,
            target_run=target_run,
            comparison_ref="comparison/result.json",
            outcome=outcome,
            artifacts=[
                {"kind": "source-bundle", "path": "evidence/source.json", "digest": None},
                {"kind": "target-bundle", "path": "evidence/target.json", "digest": None},
                {"kind": "comparison", "path": "comparison/result.json", "digest": None},
            ],
            created_at=_utc_now(),
        )
        if input_profile.get("functionalProfile") is not None:
            report["schemaVersion"] = "3.1"
            report["artifacts"].append({
                "kind": "functional-assessment",
                "path": "functional_assessment.json",
                "digest": None,
            })
        self._persist_report(job_dir, report, comparison_result)
        _write_state(job_dir, state, job_phase="FINISHED", job_status="COMPLETED")

        return {"job_id": job_id, "status": "COMPLETED"}

    def _validate_preflight(self, profile: RunnerProfile, requirement: Any, *, job_dir: Path | None = None) -> None:
        from remote_host_controller.app.services.agent_client import (
            validate_live_capabilities,
        )

        if not profile.agent_url:
            raise ValueError(f"runner {profile.id} has no agent_url")
        if hasattr(self._agent_client, "health"):
            health = self._agent_client.health(profile.agent_url)
        elif hasattr(self._agent_client, "get_capabilities"):
            health = self._agent_client.get_capabilities(profile.agent_url)
        else:
            raise ValueError("Agent must expose live health/capability identity")
        if job_dir is not None:
            identity = {key: health.get(key) for key in (
                "status", "version", "contractSetHash", "os", "arch", "languages",
                "supportedEvidenceDimensions", "supportedEvaluationModes", "implementationIdentity",
                "supportedAgentRunRequestVersions", "toolchainInventory",
                "supportedRawStreamCaptureVersions", "supportedBuildValidations",
                "offlineDependencyInventory",
                "supportedPowerShellParserInterpreters",
            )}
            self._persist_json(job_dir / "evidence" / (requirement.run_role + "-identity.json"), identity)
            manifest_path = job_dir / ("source_preflight_manifest.json" if (job_dir / "source_preflight_manifest.json").is_file() else "comparison_manifest.json")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
            if manifest.get("evaluationMode") == "build-only" and "build-only" not in (health.get("supportedEvaluationModes") or []):
                raise ValueError("Agent does not advertise build-only support")
            role_config = manifest.get(requirement.run_role, {})
            if any(name in role_config for name in ("buildTimeoutSeconds", "runTimeoutSeconds", "captureRawOutput", "buildValidation")) and "1.3" not in (
                health.get("supportedAgentRunRequestVersions") or []
            ):
                raise ValueError("Agent does not advertise AgentRunRequest 1.3 phase-budget support")
            if role_config.get("captureRawOutput") is True and "1.0" not in (health.get("supportedRawStreamCaptureVersions") or []):
                raise ValueError("Agent does not advertise raw stream capture support")
            if role_config.get("buildValidation") and "powershell-parser:1.0" not in (health.get("supportedBuildValidations") or []):
                raise ValueError("Agent does not advertise the requested platform parser")
            if role_config.get("buildValidation") and role_config["buildValidation"].get("interpreter", "pwsh") not in (health.get("supportedPowerShellParserInterpreters") or []):
                raise ValueError("Agent does not advertise the frozen platform parser interpreter")
        validate_live_capabilities(
            profile,
            requirement,
            health,
            expected_contract_set_hash=self._expected_contract_set_hash,
        )
        if (health.get("implementationIdentity") or {}).get("restartRequired"):
            raise ValueError("Agent implementation changed after startup; restart required")

    # ── Helpers ────────────────────────────────────────────────────

    def _execute_source_preflight(self, *, job_id: str, job_dir: Path, manifest: dict,
                                  state: dict, profile: RunnerProfile) -> dict:
        from evaluation_core.source_preflight import build_source_preflight_report
        from remote_host_controller.app.services.runner_resolver import build_role_requirements
        from remote_host_controller.app.services.comparison_manifest import validate_build_only_profile
        input_profile = _load_input_profile(job_dir)
        validate_build_only_profile(manifest, input_profile)
        _, input_hash = _load_profile_data(job_dir)
        requirement = build_role_requirements(manifest, input_profile)["source"]
        cfg = manifest["source"]
        build_only = manifest["evaluationMode"] == "build-only"
        state["evaluation_mode"] = manifest["evaluationMode"]
        bundle = None
        acquired = False
        failure = None
        cleanup = {"status": "not-started", "reason": None}
        _write_state(job_dir, state, job_phase="PREPARING_SOURCE")
        try:
            self._validate_preflight(profile, requirement, job_dir=job_dir)
            if self._vm_lifecycle is None:
                raise RuntimeError("source preflight requires a managed VM lifecycle")
            # An acquisition failure can leave a VM active; always attempt cleanup.
            acquired = True
            state.setdefault("acquired_roles", []).append("source")
            _atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
            self._vm_lifecycle.acquire(profile, job_id=job_id, run_role="source")
            _write_state(job_dir, state, job_phase="BUILDING_SOURCE")
            if not build_only:
                _write_state(job_dir, state, job_phase="RUNNING_SOURCE")
            state.setdefault("attempted_roles", []).append("source")
            _atomic_write_text(job_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=2))
            raw = self._agent_client.run(job_id=job_id, job_dir=str(job_dir),
                manifest=_make_agent_manifest(cfg, build_only=build_only), run_role="source", runner_profile=profile,
                case_id=manifest["caseId"], artifact_language=cfg["artifactLanguage"])
            _write_state(job_dir, state, job_phase="COLLECTING_SOURCE")
            # Keep the raw response even when identity/schema validation fails.
            self._persist_json(job_dir / "evidence/source-response.json", raw)
            bundle = _validate_agent_bundle(raw, job_id=job_id, case_id=manifest["caseId"], run_role="source",
                input_profile_hash=input_hash, artifact_language=cfg["artifactLanguage"],
                artifact_root=job_dir / "workdir/source", runner_profile=profile,
                agent_manifest=_make_agent_manifest(cfg, build_only=build_only))
            if build_only:
                _validate_build_only_bundle(bundle)
            self._persist_json(job_dir / "evidence/source.json", bundle)
        except Exception as exc:
            failure = str(exc)
        finally:
            _write_state(job_dir, state, job_phase="CLEANING")
            if acquired:
                outcome = _cleanup_role(self._vm_lifecycle, profile, job_id, "source", state=state)
                cleanup = {"status": "failed" if outcome.contaminated or outcome.runner_state_after != "READY" else "passed",
                    "reason": outcome.reason}
            state["source_cleanup"] = cleanup
        report = build_source_preflight_report(job_id=job_id, case_id=manifest["caseId"], manifest=manifest,
            input_profile=input_profile, bundle=bundle, cleanup=cleanup, failure=failure)
        self._persist_report(job_dir, report)
        status = report["jobStatus"]
        _write_state(job_dir, state, job_phase="FINISHED", job_status=status)
        return {"job_id": job_id, "status": status}

    def _compare_and_derive(
        self,
        *,
        source_bundle: dict[str, Any],
        target_bundle: dict[str, Any],
        comparison_policy: dict[str, Any] | None,
        comparison_path: Path,
    ) -> tuple[dict[str, Any], str, str, str, str]:
        try:
            comparison_result = self._comparator(
                source_bundle,
                target_bundle,
                comparison_policy,
            )
        except Exception as exc:
            comparison_result = _make_inconclusive_comparison(
                source_bundle.get("bundleId", ""),
                target_bundle.get("bundleId", ""),
                reason=f"Comparator raised {type(exc).__name__}: {exc}",
            )

        self._persist_json(comparison_path, comparison_result)
        behavior_verdict = comparison_result.get("behaviorVerdict", "inconclusive")
        if (
            self._derive_code_verdict is _default_code_verdict
            and self._derive_run_verdict is _default_run_verdict
        ):
            from evaluation_core.evaluation_engine import derive_evaluation_verdict

            evaluation_verdict = derive_evaluation_verdict(
                source_bundle,
                target_bundle,
                comparison_result,
            )
            return (
                comparison_result,
                behavior_verdict,
                evaluation_verdict["codeVerdict"],
                evaluation_verdict["runVerdict"],
                evaluation_verdict["verdictReason"],
            )

        code_verdict = self._derive_code_verdict(
            behavior_verdict,
            source_bundle.get("execution"),
            target_bundle.get("execution"),
        )
        run_verdict = self._derive_run_verdict(
            source_bundle.get("execution"),
            target_bundle.get("execution"),
            comparison_result,
        )
        return (
            comparison_result,
            behavior_verdict,
            code_verdict,
            run_verdict,
            comparison_result.get("verdictReason", ""),
        )

    def _verify_persisted(self, path: Path, expected: dict[str, Any]) -> None:
        """Read-back + basic integrity check for critical evidence artifacts."""
        try:
            on_disk = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(f"Persisted artifact at {path} is unreadable: {exc}") from exc
        # Verify essential identity fields match
        if on_disk != expected:
            raise RuntimeError(f"Persisted artifact {path} differs from the original object")

    def _persist_json(self, path: Path, data: dict[str, Any]) -> None:
        content = json.dumps(data, indent=2, ensure_ascii=False)
        atomic_write_text(path, content)
        # Verify write integrity: read back and validate critical evidence files
        self._verify_persisted(path, data)

    def _persist_report(
        self,
        job_dir: Path,
        report: dict[str, Any],
        comparison: dict[str, Any] | None = None,
    ) -> None:
        from evaluation_core.evaluation_contracts import validate_evaluation_contract
        from evaluation_core.report_builder import render_evaluation_report_markdown

        report = validate_evaluation_contract(report)
        self._persist_json(job_dir / "evaluation_report.json", report)
        markdown = render_evaluation_report_markdown(report, comparison)
        from remote_host_controller.app.services.job_closure import render_evidence_layers
        markdown += render_evidence_layers(job_dir)
        _atomic_write_text(job_dir / "evaluation_report.md", markdown)


# ── Module-level helpers ─────────────────────────────────────────────


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_text(path: Path, content: str) -> None:
    atomic_write_text(path, content)


def _write_state(job_dir: Path, state: dict[str, Any], *, job_phase: str,
                 job_status: str | None = None) -> None:
    if job_phase == "FINISHED":
        from remote_host_controller.app.services.job_closure import finish_job
        if not finish_job(job_dir, state):
            return
    if job_status is not None:
        state["status"] = job_status
    from remote_host_controller.app.services.job_state import persist_job_phase

    persist_job_phase(job_dir, state, JobPhase(job_phase))
    if job_phase == "FINISHED":
        finish_job(job_dir, state)


def _make_agent_manifest(cfg: dict[str, Any], *, build_only: bool = False) -> dict[str, Any]:
    m: dict[str, Any] = {}
    if build_only:
        m["evaluationMode"] = "build-only"
    if cfg.get("buildCommand"):
        m["buildCommand"] = cfg["buildCommand"]
    if cfg.get("runCommand"):
        m["runCommand"] = cfg["runCommand"]
    for field in ("timeoutSeconds", "buildTimeoutSeconds", "runTimeoutSeconds", "captureRawOutput", "buildValidation"):
        if field in cfg:
            m[field] = cfg[field]
    return m


def _validate_build_only_bundle(bundle: dict[str, Any]) -> None:
    execution = bundle["execution"]
    if (
        execution["status"] not in ("unavailable", "blocked")
        or execution["exitCode"] is not None
        or execution["durationMs"] != 0
        or execution["timedOut"]
        or execution["stdout"]["sizeBytes"] != 0
        or any(item["status"] != "not-applicable" or item["events"] for item in bundle["observations"].values())
        or not any(item["code"] == "BUILD_ONLY_EXECUTION_SKIPPED" for item in bundle["collectorDiagnostics"])
    ):
        raise ValueError("Agent evidence does not confirm build-only execution was skipped")


def _load_input_profile(job_dir: Path) -> dict[str, Any]:
    path = job_dir / "input_profile.json"
    if not path.exists():
        return {
            "observationPolicy": {"dimensions": ["output"]},
            "comparisonPolicy": {
                "output": {"stdoutMode": "exact", "stderrMode": "exact"}
            },
        }
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("input profile must be an object")
    return value


def _load_profile_data(job_dir: Path) -> tuple[dict[str, Any] | None, str]:
    from evaluation_core.input_profile_builder import compute_input_profile_hash

    ip_path = job_dir / "input_profile.json"
    if ip_path.exists():
        ip = json.loads(ip_path.read_text(encoding="utf-8"))
        policy = ip.get("comparisonPolicy") or None
        profile_hash = compute_input_profile_hash(ip)
        return policy, profile_hash
    return {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}, \
        "sha256:0000000000000000000000000000000000000000000000000000000000000000"


def _clean_environment_outcome() -> EnvironmentOutcome:
    return EnvironmentOutcome(
        status="PASSED",
        attempts=1,
        contaminated=False,
        runner_state_after="READY",
        failure_type=None,
        reason=None,
    )


def _cleanup_role(
    vm_lifecycle: Any,
    profile: RunnerProfile,
    job_id: str,
    run_role: str,
    *, state: dict | None = None,
) -> EnvironmentOutcome:
    if vm_lifecycle is None:
        outcome = EnvironmentOutcome(status="FAILED", attempts=0, contaminated=True,
            runner_state_after="QUARANTINED", failure_type=FailureCode.AGENT_UNAVAILABLE.value,
            reason="managed VM cleanup is unavailable")
        if state is not None:
            state.setdefault("cleanup_records", {})[run_role] = {"status": "failed", "reason": outcome.reason}
        return outcome
    try:
        outcome = vm_lifecycle.cleanup(profile, job_id=job_id, run_role=run_role)
    except Exception as exc:
        outcome = EnvironmentOutcome(
            status="FAILED",
            attempts=0,
            contaminated=True,
            runner_state_after="QUARANTINED",
            failure_type=FailureCode.AGENT_UNAVAILABLE.value,
            reason=str(exc),
        )
    if state is not None:
        state.setdefault("cleanup_records", {})[run_role] = {
            "status": "passed" if not outcome.contaminated and outcome.runner_state_after == "READY" else "failed",
            "runnerStateAfter": outcome.runner_state_after, "attempts": outcome.attempts,
            "contaminated": outcome.contaminated, "reason": outcome.reason,
        }
    return outcome


def _failure_from_cleanup(
    outcome: EnvironmentOutcome,
    build_failure: Callable[..., dict[str, Any]],
    fallback_reason: str,
) -> dict[str, Any] | None:
    if not outcome.contaminated:
        return None
    return build_failure(
        public_failure_code(outcome.failure_type).value,
        "environment",
        outcome.reason or fallback_reason,
    )


def _build_role_report(
    build_role_run: Callable[..., dict[str, Any]],
    *,
    role: str,
    cfg: dict[str, Any],
    profile: RunnerProfile,
    evidence_ref: str | None,
    cleanup_outcome: EnvironmentOutcome,
    build_failure: Callable[..., dict[str, Any]],
    performed: bool = True,
    role_failure: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleanup_failure = _failure_from_cleanup(
        cleanup_outcome,
        build_failure,
        f"{role} cleanup failed",
    )
    return build_role_run(
        run_role=role,
        runtime={
            "os": str(cfg.get("os") or profile.os).lower(),
            "arch": profile.arch,
            "artifactLanguage": str(cfg.get("artifactLanguage") or "unknown").lower(),
        },
        runner={
            "runnerId": profile.id,
            "provider": profile.backend,
            "vmName": profile.vm_name or profile.id,
            "baselineSnapshot": profile.snapshot or "unmanaged",
        },
        performed=performed,
        evidence_bundle_ref=evidence_ref,
        preflight={"status": "PASSED", "attempts": 1, "failure": None},
        cleanup={
            "status": "FAILED" if cleanup_outcome.contaminated else "PASSED",
            "attempts": cleanup_outcome.attempts,
            "failure": cleanup_failure,
        },
        contaminated=cleanup_outcome.contaminated,
        runner_state_after=cleanup_outcome.runner_state_after,
        failure=role_failure or cleanup_failure,
    )


def _validate_agent_bundle(
    agent_bundle: dict[str, Any],
    *,
    job_id: str,
    case_id: str,
    run_role: str,
    input_profile_hash: str,
    artifact_language: str,
    artifact_root: Path,
    runner_profile: RunnerProfile,
    agent_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from evaluation_core.evaluation_contracts import validate_evaluation_contract

    canonical = validate_evaluation_contract(agent_bundle)
    expected = {
        "jobId": job_id,
        "caseId": case_id,
        "runRole": run_role,
        "inputProfileHash": input_profile_hash,
    }
    if {name: canonical.get(name) for name in expected} != expected:
        raise ValueError("Agent EvidenceBundle root identity mismatch")

    baseline = canonical["baselineReference"]
    expected_baseline = {
        "artifactHash": _artifact_tree_digest(artifact_root),
        "inputProfileHash": input_profile_hash,
        "artifactLanguage": artifact_language,
        "os": runner_profile.os,
        "arch": runner_profile.arch,
        "snapshot": runner_profile.snapshot or "unmanaged",
    }
    if {name: baseline.get(name) for name in expected_baseline} != expected_baseline:
        raise ValueError("Agent EvidenceBundle baseline identity mismatch")

    runtime = canonical["runtime"]
    expected_runtime = {
        "os": runner_profile.os,
        "arch": runner_profile.arch,
        "snapshot": runner_profile.snapshot or "unmanaged",
        "selectedRunner": runner_profile.id,
    }
    if {name: runtime.get(name) for name in expected_runtime} != expected_runtime:
        raise ValueError("Agent EvidenceBundle runtime identity mismatch")
    if agent_manifest is not None:
        from evaluation_core.build_validation_contract import parser_hashes_from_tree, verify_parser_evidence, is_legacy_powershell_parser
        plan = agent_manifest.get("buildValidation")
        verify_parser_evidence(canonical, plan, parser_hashes_from_tree(plan, artifact_root) if plan else None,
            legacy_parser=is_legacy_powershell_parser(agent_manifest.get("buildCommand"), artifact_language))
    return canonical


def _artifact_tree_digest(root: Path) -> str:
    from remote_host_controller.app.services.job_staging import artifact_tree_hash

    return artifact_tree_hash(root)


def _make_inconclusive_comparison(
    source_bundle_id: str,
    target_bundle_id: str,
    *,
    reason: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0",
        "kind": "codeconvert-comparison-result",
        "sourceBundleId": source_bundle_id,
        "targetBundleId": target_bundle_id,
        "behaviorVerdict": "inconclusive",
        "verdictReason": reason,
        "dimensions": {
            "output": {"status": "inconclusive", "applicable": True, "observed": False, "diffs": []},
            "filesystem": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
            "processes": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
            "registry": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
            "network": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        },
    }


def _build_blocked_report(
    job_id: str,
    case_id: str,
    job_phase: str,
    runner_profile: RunnerProfile,
    source_bundle: dict[str, Any],
    target_bundle: dict[str, Any] | None,
    *,
    target_runner_profile: RunnerProfile,
    source_cfg: dict[str, Any],
    target_cfg: dict[str, Any],
    failure_type: str,
    failure_category: str,
    reason: str,
    build_report: Callable[..., dict[str, Any]],
    build_env_section: Callable[..., dict[str, Any]],
    build_failure: Callable[..., dict[str, Any]],
    build_role_run: Callable[..., dict[str, Any]],
    build_outcome: Callable[..., dict[str, Any]],
    environment: dict[str, Any] | None = None,
    cleanup_failure: dict[str, Any] | None = None,
) -> dict[str, Any]:
    env = environment or build_env_section(
        provider="unknown",
        vm_name=runner_profile.vm_name or "unknown",
        baseline_snapshot=runner_profile.snapshot or "unknown",
        execution_performed=False,
        preflight={"status": "PASSED", "attempts": 1, "failure": None},
        cleanup={"status": "SKIPPED", "attempts": 0, "failure": None},
        contaminated=False,
    )
    failure = cleanup_failure or build_failure(failure_type, failure_category, reason)
    source_cleanup = env.get("cleanup") or {
        "status": "PASSED", "attempts": 1, "failure": None
    }
    source_run = build_role_run(
        run_role="source",
        runtime={
            "os": str(source_cfg.get("os") or runner_profile.os).lower(),
            "arch": runner_profile.arch,
            "artifactLanguage": str(source_cfg.get("artifactLanguage") or "unknown").lower(),
        },
        runner={
            "runnerId": runner_profile.id,
            "provider": runner_profile.backend,
            "vmName": runner_profile.vm_name or runner_profile.id,
            "baselineSnapshot": runner_profile.snapshot or "unmanaged",
        },
        performed=bool(source_bundle),
        evidence_bundle_ref="evidence/source.json" if source_bundle else None,
        preflight=env.get("preflight") or {"status": "PASSED", "attempts": 1, "failure": None},
        cleanup=source_cleanup,
        contaminated=bool(env.get("contaminated")),
        runner_state_after=env.get("runnerStateAfter") or (
            "QUARANTINED" if env.get("contaminated") else "READY"
        ),
        failure=failure,
    )
    target_run = build_role_run(
        run_role="target",
        runtime={
            "os": str(target_cfg.get("os") or target_runner_profile.os).lower(),
            "arch": target_runner_profile.arch,
            "artifactLanguage": str(target_cfg.get("artifactLanguage") or "unknown").lower(),
        },
        runner={
            "runnerId": target_runner_profile.id,
            "provider": target_runner_profile.backend,
            "vmName": target_runner_profile.vm_name or target_runner_profile.id,
            "baselineSnapshot": target_runner_profile.snapshot or "unmanaged",
        },
        performed=False,
        evidence_bundle_ref=None,
        preflight={"status": "SKIPPED", "attempts": 0, "failure": None},
        cleanup={"status": "SKIPPED", "attempts": 0, "failure": None},
        contaminated=False,
        runner_state_after=None,
        failure=None,
    )
    outcome = build_outcome(
        source_run=source_run,
        target_run=target_run,
        run_verdict="blocked",
        code_verdict="inconclusive",
        behavior_verdict="inconclusive",
        evidence_coverage={"applicableDimensions": 0, "observedDimensions": 0,
                           "matchedDimensions": 0, "mismatchedDimensions": 0,
                           "inconclusiveDimensions": 0, "coverageRatio": 0.0},
        failure=failure,
        verdict_reason=reason,
    )

    return build_report(
        job_id=job_id, case_id=case_id,
        job_status="COMPLETED", job_phase=job_phase,
        source_run=source_run,
        target_run=target_run,
        comparison_ref=None,
        outcome=outcome,
        artifacts=[],
        created_at=_utc_now(),
    )


def _environment_from_outcome(
    outcome: EnvironmentOutcome,
    runner_profile: RunnerProfile,
    *,
    build_env_section: Callable[..., dict[str, Any]],
    build_failure: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    return build_env_section(
        provider="vmware-workstation",
        vm_name=runner_profile.vm_name or "unknown",
        baseline_snapshot=runner_profile.snapshot or "unknown",
        execution_performed=True,
        preflight={"status": "PASSED", "attempts": 1, "failure": None},
        cleanup={
            "status": "FAILED" if outcome.contaminated else "PASSED",
            "attempts": outcome.attempts,
            "failure": build_failure(
                public_failure_code(outcome.failure_type).value,
                "environment",
                outcome.reason or "",
            ) if outcome.contaminated else None,
        },
        contaminated=outcome.contaminated,
    )
