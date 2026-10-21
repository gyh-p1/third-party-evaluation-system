"""Audited scheduling recovery; original job evidence and verdicts are immutable."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from remote_host_controller.app.core.atomic_io import atomic_write_text
from remote_host_controller.app.models.job import TERMINAL_STATUSES


class MaintenanceConflict(RuntimeError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(path):
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("record must be an object")
    return value


def _digest(path):
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _safe_path(root, relative):
    path = root / relative
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("unsafe maintenance evidence path")
    return path


def recovery_scope(profiles):
    """Persist the complete configured VM scope before any accepted execution."""
    return [{"runnerId": p.id, "os": p.os, "arch": p.arch,
             "snapshot": p.snapshot, "vmxPath": str(p.vmx_path) if p.vmx_path else None,
             "agentUrl": p.agent_url, "supportsSnapshotRollback": p.supports_snapshot_rollback}
            for p in sorted(profiles, key=lambda p: p.id)]


class JobMaintenance:
    def __init__(self, service):
        self.service = service
        self.pending = None

    def _fingerprint(self, root):
        # Bind release to execution/acceptance/cleanup facts, including absent
        # records. Reports and raw sample trees remain untouched and are not
        # treated as proof that execution stopped.
        names = ["state.json", "request.json", "closure.json", "lifecycle.jsonl",
                 "evidence/source-call.json", "evidence/target-call.json"]
        values = {}
        for name in names:
            path = _safe_path(root, name)
            values[name] = _digest(path) if path.exists() else None
        token = "sha256:" + hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
        return token, values

    def _review_token(self, root, evidence_fingerprint, scope, scope_issue):
        # The reviewed action scope can change without changing a legacy job's
        # files. Keep this separate from the immutable-evidence fingerprint.
        context = {"version": "1.0", "jobId": root.name,
                   "evidenceFingerprint": evidence_fingerprint,
                   "recoveryScope": scope, "recoveryScopeIssue": scope_issue}
        return "sha256:" + hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()

    def _scope(self, root, state):
        try:
            return recovery_scope(self._recovery_profiles(root, state)), None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return [], "runner-scope-missing-invalid-or-changed"

    def _assert_review_current(self, root, operation):
        fingerprint, _ = self._fingerprint(root)
        try:
            state = _json(_safe_path(root, "state.json"))
        except (OSError, ValueError):
            state = {}
        scope, issue = self._scope(root, state)
        if (operation.get("reviewContextVersion") != "1.0"
                or operation.get("evidenceFingerprint") != fingerprint
                or operation["reviewToken"] != self._review_token(root, fingerprint, scope, issue)):
            raise MaintenanceConflict("review-stale-before-recovery")

    def release_record(self, root):
        """A malformed, incomplete, stale or missing receipt never grants release."""
        try:
            marker = _json(_safe_path(root, "maintenance-release.json"))
            operation_id = marker["operationId"]
            if not isinstance(operation_id, str) or len(operation_id) != 32 or any(c not in "0123456789abcdef" for c in operation_id):
                return None
            path = _safe_path(root, f"maintenance/{operation_id}.json")
            record = _json(path)
            fingerprint, _ = self._fingerprint(root)
            context_fields = {"reviewContextVersion", "evidenceFingerprint", "recoveryScopeIssue"}
            if context_fields & record.keys():
                if (not context_fields <= record.keys() or record["reviewContextVersion"] != "1.0"
                        or record["evidenceFingerprint"] != fingerprint):
                    return None
                token = self._review_token(root, fingerprint, record["recoveryScope"], record["recoveryScopeIssue"])
            else:
                # Existing successful receipts bind original evidence only.
                # Revalidate them without rewriting history or rerunning VMs.
                token = fingerprint
            if (marker.get("operationHash") != _digest(path)
                    or record.get("schemaVersion") != "1.0"
                    or record.get("kind") != "codeconvert-job-maintenance"
                    or record.get("jobId") != root.name
                    or record.get("operationId") != operation_id
                    or record.get("status") != "SUCCEEDED"
                    or record.get("cleanupConfirmed") is not True
                    or record.get("originalEvidenceUnchanged") is not True
                    or record.get("reviewToken") != token
                    or record.get("action") not in {"release-cleaned", "restore-and-release"}):
                return None
            return record
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _cleaned(self, root, state):
        try:
            from evaluation_core.evaluation_contracts import validate_evaluation_contract
            closure = validate_evaluation_contract(_json(_safe_path(root, "closure.json")))
            if (closure.get("kind") != "codeconvert-job-closure"
                    or closure.get("jobId") != root.name
                    or closure.get("caseId") != state.get("case_id")
                    or closure.get("cleanupConfirmed") is not True
                    or state.get("status") not in TERMINAL_STATUSES
                    or state.get("current_role") is not None
                    or state.get("cleanup_unknown")):
                return False
            attempted, acquired = state.get("attempted_roles"), state.get("acquired_roles")
            if not isinstance(attempted, list) or not isinstance(acquired, list):
                return False
            if not set(attempted).issubset(acquired) or not set(acquired).issubset({"source", "target"}):
                return False
            for role in acquired:
                cleanup = state.get("cleanup_records", {}).get(role, {})
                if (cleanup != closure["cleanupRecords"].get(role)
                        or cleanup.get("status") != "passed"
                        or cleanup.get("contaminated") is not False
                        or cleanup.get("runnerStateAfter") != "READY"
                        or type(cleanup.get("attempts")) is not int or cleanup["attempts"] < 1):
                    return False
            for role in ("source", "target"):
                path = _safe_path(root, f"evidence/{role}-call.json")
                if path.exists():
                    call = validate_evaluation_contract(_json(path))
                    if (role not in acquired or call.get("jobId") != root.name
                            or call.get("caseId") != state.get("case_id")
                            or call.get("runRole") != role or call.get("status") == "SENDING"):
                        return False
                elif role in attempted:
                    return False
            return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def _recovery_profiles(self, root, state):
        profiles = {p.id: p for p in self.service.runner_profiles}
        # Acceptance identity must remain readable for submissionId deduplication.
        request = _json(_safe_path(root, "request.json"))
        frozen_scope = request.get("recoveryScope")
        if frozen_scope is not None:
            if not isinstance(frozen_scope, list) or not frozen_scope:
                raise ValueError("invalid recorded recovery scope")
            ids = [entry["runnerId"] for entry in frozen_scope]
            selected = [profiles[runner_id] for runner_id in ids]
            if len(set(ids)) != len(ids) or recovery_scope(selected) != frozen_scope:
                raise ValueError("configured VM scope differs from accepted scope")
        else:
            # Legacy jobs require readable recorded assignments. Never guess a
            # VM from an OS label or use global READY to repair unknown history.
            assignments = state.get("runner_assignments")
            if not isinstance(assignments, dict):
                raise ValueError("recorded runner scope is unavailable")
            roles = ("source",) if state.get("job_kind") == "source-preflight" else ("source", "target")
            ids = [assignments[role] for role in roles]
            if any(not isinstance(value, str) or not value for value in ids):
                raise ValueError("recorded runner scope is incomplete")
            selected = [profiles[runner_id] for runner_id in sorted(set(ids))]
        if any(not p.supports_snapshot_rollback or not p.snapshot for p in selected):
            raise ValueError("recovery requires configured snapshot rollback")
        if not selected:
            raise ValueError("recovery scope is empty")
        return selected

    def plan(self, job_id):
        root = self.service._job_dir(job_id)
        fingerprint, digests = self._fingerprint(root)
        try:
            state = _json(_safe_path(root, "state.json"))
            readable = state.get("job_id") == job_id
        except (OSError, ValueError):
            state, readable = {}, False
        live = self.service.has_live_execution()
        cleaned = readable and self._cleaned(root, state)
        try:
            acceptance = _json(_safe_path(root, "request.json"))
            acceptance_readable = (isinstance(acceptance.get("caseId"), str)
                and bool(acceptance["caseId"].strip())
                and (not readable or acceptance["caseId"] == state.get("case_id"))
                and (acceptance.get("submissionId") is None or
                     (isinstance(acceptance["submissionId"], str)
                      and bool(acceptance["submissionId"])
                      and isinstance(acceptance.get("submissionIdentity"), dict)
                      and bool(acceptance["submissionIdentity"]))))
        except (OSError, ValueError, TypeError):
            acceptance_readable = False
        scope, scope_error = self._scope(root, state)
        token = self._review_token(root, fingerprint, scope, scope_error)
        released = self.release_record(root)
        return {"jobId": job_id, "reviewToken": token, "recordDigests": digests,
                "evidenceFingerprint": fingerprint,
                "stateReadable": readable, "jobStatus": state.get("status"),
                "jobPhase": state.get("jobPhase"), "closureBlocked": state.get("closure_blocked", True),
                "liveExecution": live, "maintenanceInProgress": self.pending,
                "cleanupConfirmed": bool(cleaned),
                "acceptanceReadable": bool(acceptance_readable),
                "releaseEligible": bool(acceptance_readable and cleaned and not live and not self.pending),
                "recoveryEligible": bool(acceptance_readable and scope and self.service.vm_lifecycle is not None and not live and not self.pending),
                "recoveryScope": scope, "recoveryScopeIssue": scope_error,
                "schedulingReleased": released is not None,
                "releaseOperationId": released["operationId"] if released else None,
                "operations": self.operations(root)}

    def operations(self, root):
        folder = _safe_path(root, "maintenance")
        records = []
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                try:
                    record = _json(_safe_path(root, path.relative_to(root).as_posix()))
                    records.append(record)
                except (OSError, ValueError):
                    records.append({"operationId": path.stem, "status": "UNREADABLE"})
        return records

    def blockers(self):
        blocked = []
        for root in sorted(self.service.jobs_dir.iterdir()):
            if not root.is_dir():
                continue
            try:
                root = self.service._job_dir(root.name)
                if self.release_record(root) is not None:
                    continue
                path = _safe_path(root, "state.json")
                if not path.is_file():
                    if (root / "request.json").exists():
                        blocked.append({"jobId": root.name, "reason": "state-missing"})
                    continue
                state = _json(path)
                if state.get("job_id") != root.name:
                    blocked.append({"jobId": root.name, "reason": "state-identity-invalid"})
                elif state.get("status") not in TERMINAL_STATUSES:
                    blocked.append({"jobId": root.name, "reason": "active-or-interrupted"})
                elif state.get("closure_blocked"):
                    blocked.append({"jobId": root.name, "reason": "closure-blocked"})
            except (OSError, ValueError, TypeError):
                blocked.append({"jobId": root.name, "reason": "state-unreadable-or-unsafe"})
        return blocked

    def start(self, job_id, value, executor=None):
        if (not isinstance(value, dict)
                or set(value) != {"action", "reviewToken", "operator", "reason"}
                or value.get("action") not in {"release-cleaned", "restore-and-release"}
                or any(not isinstance(value.get(key), str) or not value[key].strip()
                       or len(value[key]) > limit for key, limit in
                       (("operator", 128), ("reason", 2000), ("reviewToken", 71)))):
            raise ValueError("maintenance requires action, reviewToken, operator and reason")
        if not self.service._submission_lock.acquire(blocking=False):
            raise MaintenanceConflict("controller-operation-in-progress")
        try:
            if self.pending or self.service.has_live_execution() or not self.service.ready:
                raise MaintenanceConflict("execution-or-startup-or-maintenance-in-progress")
            if self.service._controller_identity()["restartRequired"]:
                raise MaintenanceConflict("controller-restart-required")
            root = self.service._job_dir(job_id)
            plan = self.plan(job_id)
            if value["reviewToken"] != plan["reviewToken"]:
                raise MaintenanceConflict("review-stale-read-plan-again")
            prior = self.release_record(root)
            if prior:
                return prior
            if job_id not in {item["jobId"] for item in self.blockers()}:
                raise MaintenanceConflict("job-is-not-blocking")
            if value["action"] == "release-cleaned" and not plan["releaseEligible"]:
                raise MaintenanceConflict("job-cleanup-not-proven-use-reviewed-restore")
            if value["action"] == "restore-and-release" and not plan["recoveryEligible"]:
                raise MaintenanceConflict("recovery-scope-or-lifecycle-unavailable")
            registry = self.service.runner_registry
            if registry and any(registry.snapshot(p.id)["state"] in {"PREPARING", "BUSY", "CLEANING"}
                                for p in self.service.runner_profiles):
                raise MaintenanceConflict("runner-operation-in-progress")
            operation = {"schemaVersion": "1.0", "kind": "codeconvert-job-maintenance",
                         "jobId": job_id, "operationId": uuid.uuid4().hex, **value,
                         "status": "PENDING", "startedAt": _now(), "finishedAt": None,
                         "reviewedDigests": plan["recordDigests"], "cleanupConfirmed": False,
                         "reviewContextVersion": "1.0", "evidenceFingerprint": plan["evidenceFingerprint"],
                         "recoveryScopeIssue": plan["recoveryScopeIssue"],
                         "originalEvidenceUnchanged": True, "recoveryScope": plan["recoveryScope"],
                         "recoveryResults": [], "error": None}
            self._save(root, operation)
            self.pending = operation["operationId"]
            try:
                if executor is None:
                    self._run(root, operation)
                else:
                    executor.submit(self._run, root, operation)
            except Exception as exc:
                self.pending = None
                operation.update(status="FAILED", error=str(exc), finishedAt=_now())
                self._save(root, operation)
                raise
            return dict(operation)
        finally:
            self.service._submission_lock.release()

    def _save(self, root, operation):
        path = _safe_path(root, f"maintenance/{operation['operationId']}.json")
        atomic_write_text(path, json.dumps(operation, ensure_ascii=False, indent=2))
        if _json(path) != operation:
            raise RuntimeError("maintenance record read-back failed")

    def _run(self, root, operation):
        try:
            self._assert_review_current(root, operation)
            if operation["action"] == "restore-and-release":
                try:
                    state = _json(root / "state.json")
                except (OSError, ValueError):
                    state = {}
                profiles = self._recovery_profiles(root, state)
                if recovery_scope(profiles) != operation["recoveryScope"]:
                    raise MaintenanceConflict("recovery-scope-changed")
                for profile in profiles:
                    self._assert_review_current(root, operation)
                    outcome = self.service.vm_lifecycle.prepare(profile)
                    operation["recoveryResults"].append({"runnerId": profile.id,
                                                         "snapshot": profile.snapshot,
                                                         "outcome": asdict(outcome), "checkedAt": _now()})
                    self._save(root, operation)
                    if (outcome.status != "PASSED" or outcome.contaminated
                            or outcome.runner_state_after != "READY" or outcome.attempts < 1):
                        raise MaintenanceConflict("snapshot-recovery-failed")
            elif not self._cleaned(root, _json(root / "state.json")):
                raise MaintenanceConflict("cleanup-evidence-changed")
            self._assert_review_current(root, operation)
            operation.update(status="SUCCEEDED", cleanupConfirmed=True, finishedAt=_now())
            self._save(root, operation)
            path = _safe_path(root, f"maintenance/{operation['operationId']}.json")
            marker = {"operationId": operation["operationId"], "operationHash": _digest(path)}
            atomic_write_text(_safe_path(root, "maintenance-release.json"), json.dumps(marker))
            if self.release_record(root) is None:
                raise RuntimeError("maintenance release read-back failed")
        except Exception as exc:
            operation.update(status="FAILED", cleanupConfirmed=False, error=str(exc), finishedAt=_now())
            self._save(root, operation)
        finally:
            self.pending = None
