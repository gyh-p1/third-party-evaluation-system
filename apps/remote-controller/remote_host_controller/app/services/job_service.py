from __future__ import annotations

import io
import json
import shutil
import stat
import time
import uuid
import hashlib
from threading import Lock
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from remote_host_controller.app.core.atomic_io import atomic_write_text
from remote_host_controller.app.models.failures import (
    FailureCode,
    StackFailure,
    classify_failure,
    failure_to_report,
)
from remote_host_controller.app.models.lifecycle import JobPhase
from remote_host_controller.app.models.job import TERMINAL_STATUSES, JobStatus
from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.job_worker import JobWorker
from remote_host_controller.app.services.runner_registry import RunnerRegistry
from remote_host_controller.app.services.vm_lifecycle import VmLifecycleCoordinator


class ControllerBusyError(RuntimeError):
    pass


class ControllerNotReadyError(RuntimeError):
    pass


class AdmissionBlockedError(RuntimeError):
    """Raised when a submission is refused by the safety-admission gate (Spec05).

    Carries the machine-readable ``blocking_reason`` and the human-readable
    ``reason``/``action`` so the API can return a 403 with an actionable body.
    """

    def __init__(self, blocking_reason: str, reason: str, action: str, *, details: tuple = (), server_time_utc: str | None = None):
        super().__init__(reason)
        self.blocking_reason = blocking_reason
        self.reason = reason
        self.action = action
        self.details = list(details)
        self.server_time_utc = server_time_utc


class JobService:
    def __init__(
        self,
        jobs_dir: str | Path,
        runner_profiles: list[RunnerProfile] | None = None,
        runner_registry: RunnerRegistry | None = None,
        vm_lifecycle: VmLifecycleCoordinator | None = None,
        job_worker: JobWorker | None = None,
        dual_run_orchestrator: Any = None,
        accepted_classifier_sha256: frozenset[str] | None = None,
        comparison_options: dict[str, Any] | None = None,
    ):
        self.jobs_dir = Path(jobs_dir)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.runner_profiles = runner_profiles or []
        self.runner_registry = runner_registry
        self.vm_lifecycle = vm_lifecycle
        self.job_worker = job_worker
        self.dual_run_orchestrator = dual_run_orchestrator
        self.ready = vm_lifecycle is None
        # Classifier builds whose verdicts this controller trusts; None uses the
        # sanctioned default. Unknown builds are refused (default-deny).
        if accepted_classifier_sha256 is None:
            from evaluation_core.submission_admission import SANCTIONED_CLASSIFIER_SHA256
            accepted_classifier_sha256 = SANCTIONED_CLASSIFIER_SHA256
        self.accepted_classifier_sha256 = accepted_classifier_sha256
        self._submission_lock = Lock()
        self._activity_lock = Lock()
        self._live_jobs: set[str] = set()
        self._runner_recoveries: set[str] = set()
        from remote_host_controller.app.services.job_maintenance import JobMaintenance
        self.maintenance = JobMaintenance(self)
        self.comparison_options = comparison_options or {}
        self._startup_identity = self._controller_file_identity()

    def submit_comparison_capsule(self, **kwargs: Any) -> dict[str, str]:
        if not self._submission_lock.acquire(blocking=False):
            raise ControllerBusyError("controller_busy")
        try:
            return self._submit_comparison_capsule(**kwargs)
        finally:
            self._submission_lock.release()

    def _submit_comparison_capsule(
        self,
        *,
        capsule_bytes: bytes,
        case_id: str,
        target_os: str,
        target_lang: str,
        classification: dict[str, Any],
        batch_auth: dict[str, Any],
        source_preflight: bool = False,
        submission_id: str | None = None,
    ) -> dict[str, str]:
        if not capsule_bytes:
            raise ValueError("comparison capsule is empty")
        if not isinstance(classification, dict) or not isinstance(batch_auth, dict):
            raise ValueError("classification and batchAuthorization must be JSON objects")
        submission_identity = {
            "caseId": case_id, "os": target_os, "language": target_lang, "sourcePreflight": source_preflight,
            "capsuleHash": "sha256:" + hashlib.sha256(capsule_bytes).hexdigest(),
            "classificationHash": "sha256:" + hashlib.sha256(json.dumps(classification, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
            "authorizationHash": "sha256:" + hashlib.sha256(json.dumps(batch_auth, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
        }
        if submission_id is not None:
            if not submission_id.strip() or len(submission_id) > 128:
                raise ValueError("submissionId must be a nonempty string of at most 128 characters")
            for recorded_path in self.jobs_dir.glob("*/request.json"):
                try:
                    recorded = self._load_json(recorded_path)
                    if not isinstance(recorded, dict):
                        raise ValueError("retained acceptance is not an object")
                except (OSError, ValueError, TypeError) as exc:
                    raise ControllerBusyError("retained acceptance requires recovery") from exc
                if recorded.get("submissionId") == submission_id:
                    if recorded.get("submissionIdentity") != submission_identity:
                        raise ValueError("submissionId already refers to different frozen inputs or authorization")
                    state_path = recorded_path.parent / "state.json"
                    try:
                        existing = self._load_json(state_path) if state_path.is_file() else {}
                    except (OSError, ValueError, TypeError):
                        existing = {}
                    if not isinstance(existing, dict):
                        existing = {}
                    recorded_status = existing.get("status")
                    try:
                        recorded_status = JobStatus(recorded_status).value
                    except (ValueError, TypeError):
                        recorded_status = "RECOVERY_REQUIRED"
                    return {"jobId": recorded_path.parent.name, "jobStatus": recorded_status}
        if not self.ready or self._controller_identity()["restartRequired"]:
            raise ControllerNotReadyError("controller_not_ready")
        if self._has_active_job():
            raise ControllerBusyError("controller_busy")

        job_id = self._new_job_id()
        job_dir = self.jobs_dir / job_id
        job_dir.mkdir(parents=True)
        self._write_log(job_dir, "comparison job created")

        try:
            (job_dir / "input.zip").write_bytes(capsule_bytes)
            workdir = job_dir / "workdir"
            workdir.mkdir()
            self._extract_comparison_capsule(job_dir / "input.zip", job_dir, workdir, source_preflight=source_preflight)

            comp_manifest_path = self._manifest_path(job_dir)
            if not comp_manifest_path.exists():
                raise ValueError("comparison_manifest.json not found in capsule")

            comparison_manifest = self._load_json(comp_manifest_path)
            from remote_host_controller.app.services.comparison_manifest import (
                validate_comparison_identity,
            )
            if source_preflight:
                from remote_host_controller.app.services.comparison_manifest import validate_source_preflight_identity
                validate_source_preflight_identity(comparison_manifest, case_id=case_id, source_os=target_os, source_lang=target_lang)
            else:
                validate_comparison_identity(comparison_manifest, case_id=case_id, target_os=target_os, target_lang=target_lang)

            # Safety-admission gate (Spec05 / T01-d): the job is refused unless the
            # accompanying classification admits it AND the batch authorization is
            # valid. This is the server-side, non-bypassable counterpart to the
            # Agent-side classifier gate.
            self._enforce_admission_gate(
                job_dir=job_dir,
                capsule_bytes=capsule_bytes,
                comparison_manifest=comparison_manifest,
                case_id=case_id,
                classification=classification,
                batch_auth=batch_auth,
            )

            input_profile = self._load_json(job_dir / "input_profile.json")
            from evaluation_core.evaluation_contracts import validate_evaluation_contract
            validate_evaluation_contract(input_profile)
            if input_profile.get("kind") != "codeconvert-input-profile":
                raise ValueError("input_profile.json must contain an InputProfile")
            from remote_host_controller.app.services.comparison_manifest import validate_build_only_profile

            validate_build_only_profile(comparison_manifest, input_profile)
            functional_profile = input_profile.get("functionalProfile")
            if functional_profile is not None:
                from evaluation_core.functional_assessment import validate_functional_profile

                validated_profile = validate_functional_profile(functional_profile)
                if validated_profile["caseId"] != case_id:
                    raise ValueError("functional profile caseId does not match request")
                observation_policy = input_profile.get("observationPolicy") or {}
                comparison_policy = input_profile.get("comparisonPolicy") or {}
                requested_dimensions = set(observation_policy.get("dimensions") or ["output"])
                required_dimensions = {
                    dimension
                    for obligation in validated_profile["obligations"]
                    for dimension in obligation["requiredDimensions"]
                }
                if not required_dimensions.issubset(requested_dimensions):
                    raise ValueError("functional profile requires an unrequested observation dimension")
                if any(
                    dimension != "output" and dimension not in comparison_policy
                    for dimension in required_dimensions
                ):
                    raise ValueError("functional profile requires an unconfigured comparison dimension")
            self._atomic_write_json(
                job_dir / "request.json",
                {
                    "caseId": case_id,
                    "sourceOs" if source_preflight else "targetOs": target_os,
                    "sourceLang" if source_preflight else "targetLang": target_lang,
                    "jobKind": "source-preflight" if source_preflight else "comparison",
                    "submissionId": submission_id, "submissionIdentity": submission_identity,
                    "controllerIdentity": self._controller_identity(),
                    "comparisonOptions": self.comparison_options,
                    "recoveryScope": self._recovery_scope(),
                    "evaluationMode": comparison_manifest.get("evaluationMode", "build-and-run"),
                },
            )
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

        requested_target_os = target_os or comparison_manifest.get("target", {}).get("os", "linux")
        requested_target_lang = target_lang or comparison_manifest.get("target", {}).get("artifactLanguage", "")
        input_profile = self._load_json(job_dir / "input_profile.json")
        from remote_host_controller.app.services.runner_resolver import (
            RunnerResolutionError,
            build_role_requirements,
            resolve_runner_assignments,
        )

        requirements = build_role_requirements(comparison_manifest, input_profile)
        from remote_host_controller.app.services.job_staging import (
            create_staging_manifest,
        )

        create_staging_manifest(job_dir)
        try:
            assignments = resolve_runner_assignments(
                requirements,
                self.runner_profiles,
                self._runner_snapshot_for_resolution,
            )
        except RunnerResolutionError as exc:
            assignments = None
            resolution_error = exc
        else:
            resolution_error = None

        state = self._build_state(
            job_id=job_id,
            case_id=case_id or comparison_manifest.get("caseId", ""),
            target_os=requested_target_os,
            target_lang=requested_target_lang,
            runner_assignments=(
                {
                    "source": assignments.source.id,
                    "target": assignments.target.id if assignments.target else None,
                }
                if assignments
                else {"source": None, "target": None}
            ),
            execution_strategy=assignments.strategy if assignments else None,
            status=JobStatus.QUEUED,
            message="comparison evaluation queued",
        )
        state["evaluation_mode"] = comparison_manifest.get("evaluationMode", "build-and-run")
        state["job_kind"] = "source-preflight" if source_preflight else "comparison"
        if source_preflight:
            state["source_os"], state["source_lang"] = target_os, target_lang
            state["target_os"], state["target_lang"] = None, None
        self._save_state(job_dir, state)

        if assignments is None:
            assert resolution_error is not None
            reason = str(resolution_error)
            failure = classify_failure(resolution_error, phase=JobPhase.QUEUED.value)
            state.update({
                "status": JobStatus.INFRA_ERROR.value,
                "message": reason,
                "last_error": failure.to_dict(),
            })
            self._persist_phase(job_dir, state, JobPhase.CLEANING)
            report = self._build_controller_failure_report(
                job_id=job_id,
                state=state,
                source_runner=None,
                target_runner=None,
                comparison_manifest=comparison_manifest,
                failure=failure,
            )
            self._persist_failure_report(job_dir, state, report)
            self._persist_phase(job_dir, state, JobPhase.FINISHED)
            self._write_log(job_dir, reason)
            return {"jobId": job_id, "jobStatus": JobStatus.INFRA_ERROR.value}

        # Observation-obligation precheck: confirm each assigned runner can
        # actually collect the dimensions this task's oracle needs, *before*
        # accepting the job. The orchestrator repeats this check mid-run, but by
        # then the job is already committed and a source side may have executed.
        observation_precheck = self._precheck_observation_obligations(
            requirements=requirements,
            assignments=assignments,
        )
        state["observationPrecheck"] = observation_precheck
        self._save_state(job_dir, state)
        if not observation_precheck["observationReady"]:
            reason = (
                "observation obligations cannot be met: "
                + ",".join(observation_precheck["blockingRoles"])
            )
            failure = StackFailure(
                code=FailureCode.RUNTIME_UNAVAILABLE,
                message=reason,
                owner="runner",
                phase=JobPhase.QUEUED.value,
                retryable=False,
            )
            state.update({
                "status": JobStatus.INFRA_ERROR.value,
                "message": reason,
                "last_error": failure.to_dict(),
            })
            self._persist_phase(job_dir, state, JobPhase.CLEANING)
            report = self._build_controller_failure_report(
                job_id=job_id,
                state=state,
                source_runner=assignments.source,
                target_runner=assignments.target,
                comparison_manifest=comparison_manifest,
                failure=failure,
            )
            self._persist_failure_report(job_dir, state, report)
            self._persist_phase(job_dir, state, JobPhase.FINISHED)
            self._write_log(job_dir, reason)
            return {"jobId": job_id, "jobStatus": JobStatus.INFRA_ERROR.value}

        if self.dual_run_orchestrator is None:
            reason = "comparison jobs require a DualRunOrchestrator"
            failure = StackFailure(
                code=FailureCode.CONTROLLER_UNAVAILABLE,
                message=reason,
                owner="controller",
                phase=JobPhase.QUEUED.value,
                retryable=False,
            )
            state.update({
                "status": JobStatus.INFRA_ERROR.value,
                "message": reason,
                "last_error": failure.to_dict(),
            })
            self._persist_phase(job_dir, state, JobPhase.CLEANING)
            report = self._build_controller_failure_report(
                job_id=job_id,
                state=state,
                source_runner=assignments.source,
                target_runner=assignments.target,
                comparison_manifest=comparison_manifest,
                failure=failure,
            )
            self._persist_failure_report(job_dir, state, report)
            self._persist_phase(job_dir, state, JobPhase.FINISHED)
            self._write_log(job_dir, reason)
            return {"jobId": job_id, "jobStatus": JobStatus.INFRA_ERROR.value}

        if self.job_worker is not None:
            state.update({
                "status": JobStatus.QUEUED.value,
                "message": "comparison evaluation queued",
            })
            self._save_state(job_dir, state)
            with self._activity_lock:
                self._live_jobs.add(job_id)
            try:
                self.job_worker.submit(
                    self._execute_tracked_job, job_id, state,
                    assignments.source, assignments.target,
                )
            except Exception:
                with self._activity_lock:
                    self._live_jobs.discard(job_id)
                raise
            return {"jobId": job_id, "jobStatus": JobStatus.QUEUED.value}

        with self._activity_lock:
            self._live_jobs.add(job_id)
        return self._execute_tracked_job(
            job_id, state, assignments.source, assignments.target
        )

    def _execute_tracked_job(self, job_id, *args):
        try:
            return self._execute_comparison_job(job_id, *args)
        finally:
            with self._activity_lock:
                self._live_jobs.discard(job_id)

    def has_live_execution(self) -> bool:
        with self._activity_lock:
            return bool(self._live_jobs or self._runner_recoveries)

    def _recovery_scope(self):
        from remote_host_controller.app.services.job_maintenance import recovery_scope
        return recovery_scope(self.runner_profiles)

    def _execute_comparison_job(
        self,
        job_id: str,
        state: dict[str, Any],
        source_runner: RunnerProfile,
        target_runner: RunnerProfile | None,
    ) -> dict[str, str]:
        job_dir = self.jobs_dir / job_id
        comparison_manifest = {
            "evaluationMode": state.get("evaluation_mode", "build-and-run"),
            "source": {
                "os": source_runner.os,
                "arch": source_runner.arch,
                "artifactLanguage": "unknown",
            },
            "target": {
                "os": target_runner.os if target_runner else "unknown",
                "arch": target_runner.arch if target_runner else "unknown",
                "artifactLanguage": "unknown",
            },
        }
        state.update({
            "status": JobStatus.RUNNING.value,
            "message": "comparison evaluation starting",
            "updated_at": self._now(),
        })
        self._save_state(job_dir, state)

        try:
            if self._controller_identity()["restartRequired"]:
                raise ControllerNotReadyError("Controller product files changed after startup; restart required")
            from remote_host_controller.app.services.job_staging import (
                verify_staging_manifest,
            )

            verify_staging_manifest(job_dir)
            comparison_manifest = self._load_json(
                self._manifest_path(job_dir)
            )
            self.dual_run_orchestrator.execute(
                job_id=job_id,
                job_dir=job_dir,
                comparison_manifest=comparison_manifest,
                state=state,
                source_runner_profile=source_runner,
                target_runner_profile=target_runner,
            )
        except Exception as exc:
            phase = str(state.get("jobPhase") or JobPhase.QUEUED.value)
            failure = classify_failure(exc, phase=phase)
            reason = failure.message
            execution_attempted = (
                bool(state.get("attempted_roles"))
            )
            self._write_log(job_dir, reason)
            if state.get("jobPhase") not in {
                JobPhase.CLEANING.value,
                JobPhase.FINISHED.value,
            }:
                self._persist_phase(job_dir, state, JobPhase.CLEANING)
            state.update({
                "status": JobStatus.INFRA_ERROR.value,
                "message": reason,
                "last_error": failure.to_dict(),
            })
            report = self._build_controller_failure_report(
                job_id=job_id, state=state, source_runner=source_runner,
                target_runner=target_runner, comparison_manifest=comparison_manifest,
                failure=failure, execution_attempted=execution_attempted,
            )
            self._persist_failure_report(job_dir, state, report)
            if state.get("jobPhase") != JobPhase.FINISHED.value:
                self._persist_phase(job_dir, state, JobPhase.FINISHED)
            return {"jobId": job_id, "jobStatus": JobStatus.INFRA_ERROR.value}

        # Update state with final status
        state.update({
            "status": state.get("status", "COMPLETED"),
            "updated_at": self._now(),
            "message": state.get("message") if state.get("closure_blocked") else "evaluation completed",
        })
        self._save_state(job_dir, state)
        self._write_log(job_dir, "comparison job finished")

        return {"jobId": job_id, "jobStatus": state["status"]}

    def get_state(self, job_id: str) -> dict[str, Any]:
        return self._load_json(self._job_dir(job_id) / "state.json")

    def get_report(self, job_id: str) -> dict[str, Any]:
        return self._load_json(self._job_dir(job_id) / "evaluation_report.json")

    def get_artifact_readiness(self, job_id: str) -> dict[str, Any]:
        from remote_host_controller.app.services.artifact_readiness import build_artifact_readiness
        return build_artifact_readiness(self._job_dir(job_id), self.get_state(job_id))

    def get_oracle_consumption(self, job_id: str) -> dict[str, Any]:
        from remote_host_controller.app.services.oracle_consumption import oracle_consumption
        return oracle_consumption(self._job_dir(job_id), self.get_state(job_id))

    def get_functional_assessment(self, job_id: str) -> dict[str, Any]:
        return self._load_json(self._job_dir(job_id) / "functional_assessment.json")

    def get_human_report(self, job_id: str) -> str:
        return (self._job_dir(job_id) / "evaluation_report.md").read_text(encoding="utf-8")

    def get_evidence_bundle(self, job_id: str, role: str) -> dict[str, Any]:
        if role not in {"source", "target"}:
            raise ValueError("role must be 'source' or 'target'")
        return self._load_json(self._job_dir(job_id) / "evidence" / f"{role}.json")

    def get_comparison_result(self, job_id: str) -> dict[str, Any]:
        return self._load_json(self._job_dir(job_id) / "comparison" / "result.json")

    def get_logs(self, job_id: str) -> str:
        return (self._job_dir(job_id) / "controller.log").read_text(encoding="utf-8")

    def get_closure(self, job_id: str) -> dict[str, Any]:
        return self._load_json(self._job_dir(job_id) / "closure.json")

    def get_original_artifact(self, job_id: str, relative: str) -> bytes:
        from evaluation_core.raw_streams import raw_reference
        allowed = {"comparison_manifest.json", "source_preflight_manifest.json", "input_profile.json",
            "metadata.json", "request.json", "classification.json", "batch-authorization.json",
            "staging-manifest.json", "lifecycle.jsonl", "functional_assessment.json", "comparison/result.json"}
        allowed.update("evidence/" + role + suffix for role in ("source", "target")
            for suffix in (".json", "-request.json", "-response.json", "-response.body", "-identity.json", "-call.json"))
        allowed.update(raw_reference(role, phase, channel, prefix=prefix)
            for role in ("source", "target") for phase in ("build", "execution")
            for channel in ("stdout", "stderr") for prefix in (False, True))
        if relative not in allowed:
            raise ValueError("artifact is not an exportable job evidence record")
        root = self._job_dir(job_id)
        path = root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("unsafe artifact path")
        return path.read_bytes()

    def append_annotation(self, job_id: str, value: dict[str, Any]) -> dict[str, Any]:
        from evaluation_core.evaluation_contracts import validate_evaluation_contract
        if not isinstance(value, dict) or set(value) - {"author", "reason", "note", "supersedes"}:
            raise ValueError("annotation accepts only author, reason, note and supersedes")
        record = {**value, "supersedes": value.get("supersedes"), "schemaVersion": "1.0",
            "kind": "codeconvert-job-annotation", "jobId": job_id, "annotationId": uuid.uuid4().hex,
            "createdAt": self._now(), "originalVerdictUnchanged": True}
        validate_evaluation_contract(record)
        with self._submission_lock:
            previous = self.get_annotations(job_id)
            if record["supersedes"] and not any(item["annotationId"] == record["supersedes"] for item in previous):
                raise ValueError("supersedes must reference an existing annotation in this job")
            path = self._job_dir(job_id) / "annotations.jsonl"
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        return record

    def get_annotations(self, job_id: str) -> list[dict[str, Any]]:
        path = self._job_dir(job_id) / "annotations.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def reconcile_interrupted_jobs(self) -> None:
        self.ready = False
        if self.vm_lifecycle is not None:
            for profile in self.runner_profiles:
                self.vm_lifecycle.prepare(profile)

        interrupted: list[tuple[Path, dict[str, Any]]] = []
        # A crash can persist acceptance before state creation. Keep the
        # submission identity and material intact; never replay it or infer
        # cleanup from a missing state. Materialize a queryable failure so an
        # operator can resolve the retained, fail-closed recovery gap.
        for request_path in self.jobs_dir.glob("*/request.json"):
            job_dir = request_path.parent
            if self.maintenance.release_record(job_dir) is not None:
                continue
            if (job_dir / "state.json").is_file():
                continue
            try:
                request = self._load_json(request_path)
                if not isinstance(request, dict):
                    raise ValueError("orphaned request is not an object")
                case_id = request.get("caseId")
                if not isinstance(case_id, str) or not case_id.strip():
                    raise ValueError("orphaned request has no case identity")
            except (OSError, ValueError, TypeError):
                self._write_log(job_dir, "orphaned request is unreadable or has no identity; recovery remains blocked")
                continue
            state = self._build_state(
                job_id=job_dir.name, case_id=case_id,
                target_os=request.get("targetOs") or request.get("sourceOs") or "unknown",
                target_lang=request.get("targetLang") or request.get("sourceLang") or "unknown",
                runner_assignments={"source": None, "target": None},
                execution_strategy=None, status=JobStatus.QUEUED,
                message="orphaned acceptance requires recovery; execution and cleanup are unknown",
            )
            state.update({
                "job_kind": request.get("jobKind", "comparison"),
                "evaluation_mode": request.get("evaluationMode", "build-and-run"),
                "cleanup_unknown": True, "closure_blocked": True,
            })
            self._save_state(job_dir, state)
            self._write_log(job_dir, state["message"])
        for state_path in self.jobs_dir.glob("*/state.json"):
            if self.maintenance.release_record(state_path.parent) is not None:
                continue
            try:
                state = self._load_json(state_path)
                if not isinstance(state, dict):
                    raise ValueError("retained job state is not an object")
                status = JobStatus(state.get("status"))
            except (OSError, ValueError, TypeError):
                self._write_log(state_path.parent, "retained job state is unreadable; recovery remains blocked")
                continue
            if status not in TERMINAL_STATUSES:
                interrupted.append((state_path.parent, state))

        for job_dir, state in interrupted:
            if "acquired_roles" not in state and state.get("jobPhase") not in ("QUEUED", "PREPARING_SOURCE"):
                state["cleanup_unknown"] = True
            reason = (
                "Controller restarted before complete comparison evidence was persisted; "
                "the code was not replayed and the result is inconclusive"
            )
            assignments = state.get("runner_assignments")
            if assignments is None:
                assignments = {}
            if (
                not isinstance(assignments, dict)
                or any(
                    value is not None and not isinstance(value, str)
                    for value in (assignments.get("source"), assignments.get("target"))
                )
                or (state.get("selected_runner") is not None and not isinstance(state["selected_runner"], str))
            ):
                state.update({
                    "status": JobStatus.INFRA_ERROR.value,
                    "cleanup_unknown": True, "closure_blocked": True,
                    "message": "recovery runner assignments invalid; execution and cleanup remain unknown; no replay performed",
                })
                self._save_state(job_dir, state)
                self._write_log(job_dir, state["message"])
                continue
            legacy_runner = state.get("selected_runner")
            source_id = assignments.get("source") or legacy_runner
            target_id = assignments.get("target") or legacy_runner
            profiles = {profile.id: profile for profile in self.runner_profiles}
            source_runner = profiles.get(source_id)
            target_runner = profiles.get(target_id)
            manifest_path = self._manifest_path(job_dir)
            if manifest_path.is_file():
                try:
                    comparison_manifest = self._load_json(manifest_path)
                    if not isinstance(comparison_manifest, dict) or any(
                        not isinstance(comparison_manifest.get(role), dict)
                        for role in (("source",) if state.get("job_kind") == "source-preflight" else ("source", "target"))
                    ):
                        raise ValueError("recovery manifest has invalid role objects")
                except (OSError, ValueError, TypeError):
                    state.update({
                        "status": JobStatus.INFRA_ERROR.value, "closure_blocked": True,
                        "message": "recovery manifest unreadable; retained acceptance requires recovery; no replay performed",
                    })
                    if state.get("jobPhase") != JobPhase.CLEANING.value:
                        self._persist_phase(job_dir, state, JobPhase.CLEANING)
                    self._save_state(job_dir, state)
                    self._write_log(job_dir, state["message"])
                    continue
            else:
                comparison_manifest = {
                    "evaluationMode": state.get("evaluation_mode", "build-and-run"),
                    "source": {
                        "os": source_runner.os if source_runner else state.get("target_os", "unknown"),
                        "arch": source_runner.arch if source_runner else "x64",
                        "artifactLanguage": "unknown",
                    },
                    "target": {
                        "os": target_runner.os if target_runner else state.get("target_os", "unknown"),
                        "arch": target_runner.arch if target_runner else "x64",
                        "artifactLanguage": state.get("target_lang", "unknown"),
                    },
                }
            state.update(
                {
                    "status": JobStatus.INFRA_ERROR.value,
                    "message": reason,
                }
            )
            failure = StackFailure(
                code=FailureCode.CONTROLLER_UNAVAILABLE,
                message=reason,
                owner="controller",
                phase=str(state.get("jobPhase") or JobPhase.QUEUED.value),
                retryable=False,
            )
            state["last_error"] = failure.to_dict()
            if state.get("jobPhase") != JobPhase.CLEANING.value:
                self._persist_phase(job_dir, state, JobPhase.CLEANING)
            try:
                report = self._build_controller_failure_report(
                    job_id=state["job_id"],
                    state=state,
                    source_runner=source_runner,
                    target_runner=target_runner,
                    comparison_manifest=comparison_manifest,
                    failure=failure,
                    execution_attempted=bool(state.get("attempted_roles")),
                )
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                state["closure_blocked"] = True
                state["message"] = "recovery report unavailable: retained inputs are missing or invalid; no replay performed"
                self._save_state(job_dir, state)
                self._write_log(job_dir, state["message"])
                continue
            if not self._persist_failure_report(job_dir, state, report):
                state["closure_blocked"] = True
                self._save_state(job_dir, state)
                continue
            self._persist_phase(job_dir, state, JobPhase.FINISHED)
            self._write_log(job_dir, reason)
        self.ready = True

    def _precheck_observation_obligations(
        self,
        *,
        requirements: Mapping[str, Any],
        assignments: Any,
    ) -> dict[str, Any]:
        """Check each assigned runner against the task's observation obligations.

        Read-only and best-effort: a runner whose capabilities cannot be read
        yields ``indeterminate`` (which blocks), never an optimistic pass.
        """
        from remote_host_controller.app.services.observation_precheck import (
            check_role_observation_obligation,
            summarize_observation_precheck,
        )

        client = getattr(self.dual_run_orchestrator, "_agent_client", None)
        checks = []
        for role in ("source", "target"):
            requirement = requirements.get(role)
            if requirement is None:
                continue
            profile = getattr(assignments, role, None)
            health: Mapping[str, Any] | None = None
            agent_url = getattr(profile, "agent_url", None)
            if agent_url and client is not None and hasattr(client, "health"):
                try:
                    payload = client.health(agent_url)
                except Exception:  # noqa: BLE001 - unknown capability, not a crash
                    payload = None
                if isinstance(payload, Mapping):
                    health = payload
            checks.append(
                check_role_observation_obligation(
                    role=role,
                    required_dimensions=requirement.evidence_dimensions,
                    health=health,
                    runner_id=getattr(profile, "id", None),
                )
            )
        return summarize_observation_precheck(checks)

    def list_runners(self) -> list[dict[str, Any]]:
        runners: list[dict[str, Any]] = []
        for profile in self.runner_profiles:
            item = profile.to_public_dict()
            if self.runner_registry is not None:
                lifecycle = self.runner_registry.snapshot(profile.id)
                item.update(
                    {
                        "lifecycleState": lifecycle["state"],
                        "ready": lifecycle["ready"],
                        "contaminated": lifecycle["contaminated"],
                        "baselineSnapshot": lifecycle["baseline_snapshot"],
                        "lastFailureType": lifecycle["last_failure_type"],
                        "lastFailureReason": lifecycle["last_failure_reason"],
                        "lastFailureDiagnostics": lifecycle.get(
                            "last_failure_diagnostics"
                        )
                        or {},
                    }
                )
            runners.append(item)
        return runners

    def _runner_snapshot_for_resolution(self, runner_id: str) -> dict[str, Any]:
        if self.runner_registry is None:
            return {"state": "READY", "contaminated": False}
        return self.runner_registry.snapshot(runner_id)

    def _build_controller_failure_report(
        self,
        *,
        job_id: str,
        state: dict[str, Any],
        source_runner: RunnerProfile | None,
        target_runner: RunnerProfile | None,
        comparison_manifest: dict[str, Any],
        failure: StackFailure,
        execution_attempted: bool = False,
    ) -> dict[str, Any]:
        from evaluation_core.report_builder import (
            build_evaluation_report_3_0,
            build_failure_section,
            build_outcome,
            build_role_run,
        )

        job_dir = self._job_dir(job_id)
        if state.get("job_kind") == "source-preflight":
            from evaluation_core.source_preflight import build_source_preflight_report
            evidence_path = job_dir / "evidence/source.json"
            bundle = self._load_json(evidence_path) if evidence_path.is_file() else None
            return build_source_preflight_report(
                job_id=job_id, case_id=state["case_id"], manifest=comparison_manifest,
                input_profile=self._load_json(job_dir / "input_profile.json"), bundle=bundle,
                cleanup=state.get("source_cleanup") or {
                    "status": state.get("cleanup_records", {}).get("source", {}).get("status", "unknown" if state.get("cleanup_unknown") or state.get("acquired_roles") else "not-started"),
                    "reason": state.get("cleanup_records", {}).get("source", {}).get("reason"),
                },
                failure=failure.message,
            )
        source_ref = "evidence/source.json" if (job_dir / "evidence" / "source.json").is_file() else None
        target_ref = "evidence/target.json" if (job_dir / "evidence" / "target.json").is_file() else None
        comparison_ref = (
            "comparison/result.json"
            if (job_dir / "comparison" / "result.json").is_file()
            else None
        )
        report_failure = failure_to_report(failure)

        def role_run(
            role: str,
            profile: RunnerProfile | None,
            evidence_ref: str | None,
            performed: bool,
        ) -> dict[str, Any]:
            cfg = comparison_manifest.get(role) or {}
            lifecycle = None
            if profile is not None and self.runner_registry is not None:
                lifecycle = self.runner_registry.snapshot(profile.id)
            contaminated = bool(lifecycle and lifecycle.get("contaminated"))
            runner_state_after = str(lifecycle["state"]) if lifecycle else None
            if performed and lifecycle and runner_state_after != "READY":
                contaminated = True
            recorded_cleanup = state.get("cleanup_records", {}).get(role)
            if recorded_cleanup and recorded_cleanup["status"] == "passed":
                contaminated = False
                runner_state_after = recorded_cleanup.get("runnerStateAfter")
                cleanup = {"status": "PASSED", "attempts": 1, "failure": None}
            elif performed or role in state.get("acquired_roles", []):
                contaminated = True
                cleanup_reason = str(
                    (lifecycle or {}).get("last_failure_reason")
                    or "job-specific cleanup was not confirmed"
                )
                cleanup = {
                    "status": "FAILED",
                    "attempts": 1,
                    "failure": build_failure_section(
                        FailureCode.AGENT_UNAVAILABLE.value,
                        "environment",
                        cleanup_reason,
                    ),
                }
            else:
                cleanup = {"status": "SKIPPED", "attempts": 0, "failure": None}

            runner = None
            if profile is not None:
                runner = {
                    "runnerId": profile.id,
                    "provider": profile.backend,
                    "vmName": profile.vm_name or profile.id,
                    "baselineSnapshot": profile.snapshot or "unmanaged",
                }
            affected_role = (
                "target" if "TARGET" in failure.phase else "source"
            )
            preflight_failed = profile is None or (
                role == affected_role
                and not performed
                and failure.code
                in {
                    FailureCode.AGENT_UNAVAILABLE,
                    FailureCode.CONTRACT_MISMATCH,
                    FailureCode.RUNTIME_UNAVAILABLE,
                    FailureCode.INVALID_EVIDENCE,
                }
            )
            return build_role_run(
                run_role=role,
                runtime={
                    "os": str(cfg.get("os") or (profile.os if profile else "unknown")).lower(),
                    "arch": str(cfg.get("arch") or (profile.arch if profile else "x64")).lower(),
                    "artifactLanguage": str(cfg.get("artifactLanguage") or "unknown").lower(),
                },
                runner=runner,
                performed=performed,
                evidence_bundle_ref=evidence_ref,
                preflight={
                    "status": "FAILED" if preflight_failed else (
                        "PASSED" if performed else "SKIPPED"
                    ),
                    "attempts": 0 if preflight_failed or not performed else 1,
                    "failure": report_failure if preflight_failed else None,
                },
                cleanup=cleanup,
                contaminated=contaminated,
                runner_state_after=runner_state_after,
                failure=report_failure if preflight_failed else None,
            )

        source_performed = source_ref is not None or execution_attempted
        target_performed = target_ref is not None
        source_run = role_run("source", source_runner, source_ref, source_performed)
        target_run = role_run("target", target_runner, target_ref, target_performed)

        artifacts = [{"kind": "input-profile", "path": "input_profile.json", "digest": None}]
        if source_ref:
            artifacts.append({"kind": "source-bundle", "path": source_ref, "digest": None})
        if target_ref:
            artifacts.append({"kind": "target-bundle", "path": target_ref, "digest": None})
        if comparison_ref:
            artifacts.append({"kind": "comparison", "path": comparison_ref, "digest": None})
        outcome = build_outcome(
            source_run=source_run,
            target_run=target_run,
            run_verdict="blocked",
            code_verdict="inconclusive",
            behavior_verdict="inconclusive",
            evidence_coverage={
                "applicableDimensions": 0,
                "observedDimensions": 0,
                "matchedDimensions": 0,
                "mismatchedDimensions": 0,
                "inconclusiveDimensions": 0,
                "coverageRatio": 0.0,
            },
            failure=report_failure,
            verdict_reason=failure.message,
        )
        report = build_evaluation_report_3_0(
            job_id=job_id,
            case_id=state["case_id"],
            job_status=JobStatus.INFRA_ERROR.value,
            job_phase="FINISHED",
            source_run=source_run,
            target_run=target_run,
            comparison_ref=comparison_ref,
            outcome=outcome,
            artifacts=artifacts,
            created_at=self._now(),
        )
        if comparison_manifest.get("evaluationMode") == "build-only":
            from evaluation_core.report_builder import mark_build_only_report

            source_bundle = self._load_json(job_dir / source_ref) if source_ref else None
            target_bundle = self._load_json(job_dir / target_ref) if target_ref else None
            mark_build_only_report(report, source_bundle, target_bundle)
        return report

    def _persist_canonical_report(self, job_dir: Path, report: dict[str, Any]) -> None:
        from evaluation_core.evaluation_contracts import validate_evaluation_contract
        from evaluation_core.report_builder import render_evaluation_report_markdown

        validate_evaluation_contract(report)
        self._atomic_write_json(job_dir / "evaluation_report.json", report)
        atomic_write_text(
            job_dir / "evaluation_report.md",
            render_evaluation_report_markdown(report, None) + self._evidence_layer_markdown(job_dir),
        )

    @staticmethod
    def _evidence_layer_markdown(job_dir: Path) -> str:
        from remote_host_controller.app.services.job_closure import render_evidence_layers
        return render_evidence_layers(job_dir)

    def _persist_failure_report(
        self,
        job_dir: Path,
        state: dict[str, Any],
        report: dict[str, Any],
    ) -> bool:
        try:
            self._persist_canonical_report(job_dir, report)
            return True
        except Exception as report_error:
            failure = classify_failure(
                report_error,
                phase=JobPhase.CLEANING.value,
            )
            state.update(
                {
                    "status": JobStatus.INFRA_ERROR.value,
                    "message": failure.message,
                    "last_error": failure.to_dict(),
                }
            )
            self._save_state(job_dir, state)
            self._write_log(
                job_dir,
                f"report persistence failed: {failure.message}",
            )
            return False

    def _has_active_job(self) -> bool:
        return bool(self.has_live_execution() or self.maintenance.pending or self.maintenance.blockers())

    def submission_readiness(self) -> dict:
        blockers = self.maintenance.blockers()
        return {"busy": bool(blockers or self.has_live_execution() or self.maintenance.pending),
                "blockingJobs": blockers, "liveExecution": self.has_live_execution(),
                "maintenanceOperationId": self.maintenance.pending}

    def _job_dir(self, job_id: str) -> Path:
        jobs_root = self.jobs_dir.resolve()
        job_dir = (jobs_root / job_id).resolve()
        if job_dir.parent != jobs_root or not job_dir.is_dir():
            raise FileNotFoundError(job_id)
        return job_dir

    @staticmethod
    def _manifest_path(job_dir: Path) -> Path:
        preflight = job_dir / "source_preflight_manifest.json"
        return preflight if preflight.is_file() else job_dir / "comparison_manifest.json"

    @staticmethod
    def _controller_file_identity() -> dict:
        from evaluation_core.implementation_identity import implementation_identity
        return implementation_identity("controller", Path(__file__).resolve().parents[2])

    def _controller_identity(self) -> dict:
        current = self._controller_file_identity()
        return {**self._startup_identity, "restartRequired": not current["available"] or current != self._startup_identity}

    def _extract_comparison_capsule(self, zip_path: Path, job_dir: Path, workdir: Path, *, source_preflight: bool = False) -> None:
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                manifest_name = "source_preflight_manifest.json" if source_preflight else "comparison_manifest.json"
                required = {manifest_name, "input_profile.json", "metadata.json"}
                if len(names) != len(zf.namelist()):
                    raise ValueError("capsule contains duplicate entries")
                if any("\\" in name or ":" in name or name.startswith("/") or any(part in ("", ".", "..") for part in name.rstrip("/").split("/")) for name in names):
                    raise ValueError("capsule contains ambiguous or unsafe paths")
                allowed_roles = ("source",) if source_preflight else ("source", "target")
                if any(name not in required and not name.startswith("fixtures/") and not any(name.startswith(role + "/") for role in allowed_roles) for name in names):
                    raise ValueError("capsule contains unexpected root files or artifact roles")
                missing = sorted(required - names)
                if missing:
                    raise ValueError(f"comparison capsule missing required files: {', '.join(missing)}")
                for role in allowed_roles:
                    prefix = f"{role}/"
                    if not any(name.startswith(prefix) and not name.endswith("/") for name in names):
                        raise ValueError(f"comparison capsule missing artifact tree: {prefix}")
                for member in zf.infolist():
                    target_root = job_dir if member.filename in required else workdir
                    self._safe_extract_member(zf, member, target_root)
            # Closure reads metadata as JSON. Reject malformed uploads before
            # acceptance or dispatch, rather than retaining a permanently busy
            # job after otherwise successful execution and cleanup. Keep the
            # original bytes for staging and evidence; validation never rewrites.
            try:
                metadata = self._load_json(job_dir / "metadata.json")
            except ValueError as exc:
                raise ValueError(f"metadata.json must contain valid UTF-8 JSON: {exc}") from exc
            if not isinstance(metadata, dict):
                raise ValueError("metadata.json must contain a JSON object")
            from evaluation_core.evaluation_contracts import validate_evaluation_contract

            input_profile = self._load_json(job_dir / "input_profile.json")
            validate_evaluation_contract(input_profile)
        except zipfile.BadZipFile as exc:
            raise ValueError("comparison capsule is not a valid zip file") from exc

    def _safe_extract_member(self, zf: zipfile.ZipFile, member: zipfile.ZipInfo, target_root: Path) -> None:
        unix_mode = (member.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(unix_mode):
            raise ValueError("comparison capsule contains a symbolic link")
        target_path = (target_root / member.filename).resolve()
        root = target_root.resolve()
        if root != target_path and root not in target_path.parents:
            raise ValueError("eval capsule contains unsafe paths")
        if member.is_dir():
            target_path.mkdir(parents=True, exist_ok=True)
            return
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(member) as src, target_path.open("wb") as dst:
            shutil.copyfileobj(src, dst)

    def _build_state(
        self,
        *,
        job_id: str,
        case_id: str,
        target_os: str,
        target_lang: str,
        runner_assignments: dict[str, str | None],
        execution_strategy: str | None,
        status: JobStatus,
        message: str,
    ) -> dict[str, Any]:
        now = self._now()
        return {
            "job_id": job_id,
            "case_id": case_id,
            "target_os": target_os,
            "target_lang": target_lang,
            "runner_assignments": runner_assignments,
            "execution_strategy": execution_strategy,
            "current_role": None,
            "status": status.value,
            "jobPhase": JobPhase.QUEUED.value,
            "created_at": now,
            "updated_at": now,
            "message": message,
        }

    def _save_state(self, job_dir: Path, state: dict[str, Any]) -> None:
        self._atomic_write_json(job_dir / "state.json", state)

    @staticmethod
    def _persist_phase(
        job_dir: Path,
        state: dict[str, Any],
        next_phase: JobPhase,
    ) -> None:
        from remote_host_controller.app.services.job_state import persist_job_phase
        if next_phase == JobPhase.FINISHED:
            from remote_host_controller.app.services.job_closure import finish_job
            if not finish_job(job_dir, state):
                return
        persist_job_phase(job_dir, state, next_phase)
        if next_phase == JobPhase.FINISHED:
            finish_job(job_dir, state)

    @staticmethod
    def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
        content = json.dumps(value, ensure_ascii=False, indent=2)
        atomic_write_text(path, content)

    def _source_file_hashes(self, capsule_bytes: bytes) -> dict[str, str]:
        """Content digests of the capsule's source tree, keyed by relative path.

        Used to bind the submitted content to the classification: the gate
        refuses a submission whose source digests differ from what was classified.
        """
        import hashlib

        hashes: dict[str, str] = {}
        with zipfile.ZipFile(io.BytesIO(capsule_bytes)) as archive:
            for name in archive.namelist():
                normalized = name.replace("\\", "/")
                if not normalized.startswith("source/") or normalized.endswith("/"):
                    continue
                hashes[normalized.removeprefix("source/")] = hashlib.sha256(archive.read(name)).hexdigest()
        return hashes

    def _enforce_admission_gate(
        self,
        *,
        job_dir: Path,
        capsule_bytes: bytes,
        comparison_manifest: dict[str, Any],
        case_id: str,
        classification: dict[str, Any],
        batch_auth: dict[str, Any],
    ) -> None:
        from evaluation_core.submission_admission import Task, admit_single, AllowedTask

        source = comparison_manifest.get("source", {}) or {}
        target = comparison_manifest.get("target", {}) or {}
        direction = comparison_manifest.get("conversionDirection") if comparison_manifest.get("kind") == "codeconvert-source-preflight-manifest" else f"{source.get('artifactLanguage', '')}-to-{target.get('artifactLanguage', '')}"
        task = Task(
            task_id=str(classification.get("id") or classification.get("taskId") or case_id),
            direction=direction,
            case_id=case_id or comparison_manifest.get("caseId", ""),
            source_file_hashes=self._source_file_hashes(capsule_bytes),
        )
        validation_time = datetime.now(timezone.utc)
        decision = admit_single(
            task, classification, batch_auth, validation_time,
            accepted_classifier_sha256=self.accepted_classifier_sha256,
            expected_contract_hash=getattr(self.dual_run_orchestrator, "_expected_contract_set_hash", None),
        )
        if not isinstance(decision, AllowedTask):
            self._write_log(job_dir, f"admission blocked: {decision.blocking_reason}")
            raise AdmissionBlockedError(decision.blocking_reason, decision.reason, decision.action,
                details=decision.details, server_time_utc=validation_time.isoformat())
        self._atomic_write_json(job_dir / "classification.json", classification)
        self._atomic_write_json(job_dir / "batch-authorization.json", batch_auth)

    def _load_json(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            raise FileNotFoundError(path)
        for attempt in range(20):
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (PermissionError, json.JSONDecodeError):
                if attempt == 19:
                    raise
                time.sleep(0.01)
        raise RuntimeError(f"unreachable JSON load retry state for {path}")

    def _write_log(self, job_dir: Path, message: str) -> None:
        line = f"[{self._now()}] {message}\n"
        with (job_dir / "controller.log").open("a", encoding="utf-8") as fh:
            fh.write(line)

    def _new_job_id(self) -> str:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return f"eval-{timestamp}-{uuid.uuid4().hex[:8]}"

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()
