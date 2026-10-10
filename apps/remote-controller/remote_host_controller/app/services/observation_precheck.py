"""Observation-obligation precheck at submission time (T02-d).

What already existed:

* ``job_service`` validates the *policy declaration* -- that every dimension the
  functional profile requires is also requested and has a comparison policy.
* ``dual_run_orchestrator._validate_preflight`` validates that the *live agent*
  actually supports the required dimensions, and refuses if not.

The gap: the second check only runs inside ``execute()``, i.e. after the job has
been accepted and has begun its state machine. An operator therefore learns that
a dimension is unsupported only after committing the job (and, in the worst
case, after a source side has already run).

This module moves that knowledge to *submission* time, where it is cheap and
where the operator can still change the contract.

Division of responsibility, stated explicitly:

* This precheck blocks only on **known** gaps -- a dimension the assigned runner
  demonstrably does not collect, or one outside the release scope.
* When capabilities cannot be read (offline/mock submission, transient probe
  failure), the status is ``indeterminate``, which does **not** block. The
  mid-run ``dual_run_orchestrator._validate_preflight`` remains authoritative and
  fails closed there. Blocking in both places would decide the same question
  twice, in the weaker location, and would break every submission path that has
  no live agent to ask.

What this module never does is report ``satisfied`` without evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

# Dimensions the current release is able to collect at all. Anything outside
# this set is a release-scope problem, not a per-runner problem.
FORMAL_DIMENSIONS = frozenset({"output", "filesystem", "processes"})

OBLIGATION_SATISFIED = "satisfied"
OBLIGATION_UNSATISFIED = "unsatisfied"
OBLIGATION_OUT_OF_SCOPE = "out_of_scope"
OBLIGATION_INDETERMINATE = "indeterminate"


@dataclass
class RoleObservationCheck:
    """Observation-obligation verdict for one run role."""

    role: str
    status: str
    requiredDimensions: list[str] = field(default_factory=list)
    supportedDimensions: list[str] = field(default_factory=list)
    missingDimensions: list[str] = field(default_factory=list)
    outOfScopeDimensions: list[str] = field(default_factory=list)
    optionalMissingDimensions: list[str] = field(default_factory=list)
    runnerId: str | None = None
    message: str = ""

    @property
    def blocks_submission(self) -> bool:
        """Whether this role must stop the job before it is accepted.

        ``indeterminate`` does **not** block. The precheck exists to surface
        *known* gaps early, at a point where the operator can still fix the
        contract. When capabilities simply cannot be read (no agent client in
        mock/offline mode, a transient probe failure), the authoritative check
        still runs mid-run in ``dual_run_orchestrator._validate_preflight``,
        which fails closed. Blocking here as well would duplicate that decision
        in the weaker place and would break every submission path that has no
        live agent to ask.
        """
        return self.status in {OBLIGATION_UNSATISFIED, OBLIGATION_OUT_OF_SCOPE}

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "status": self.status,
            "requiredDimensions": sorted(self.requiredDimensions),
            "supportedDimensions": sorted(self.supportedDimensions),
            "missingDimensions": sorted(self.missingDimensions),
            "outOfScopeDimensions": sorted(self.outOfScopeDimensions),
            "optionalMissingDimensions": sorted(self.optionalMissingDimensions),
            "runnerId": self.runnerId,
            "message": self.message,
        }


def _as_dimension_set(value: Any) -> set[str] | None:
    """Return a dimension set, or None when the value is not a valid list."""
    if value is None:
        return set()
    if not isinstance(value, (list, tuple, set, frozenset)):
        return None
    dimensions: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            return None
        dimensions.add(item.strip())
    return dimensions


def check_role_observation_obligation(
    *,
    role: str,
    required_dimensions: Iterable[str],
    health: Mapping[str, Any] | None,
    runner_id: str | None = None,
) -> RoleObservationCheck:
    """Compare a role's required dimensions against a live agent's capability.

    ``health`` is the agent ``/health`` payload; pass None when it could not be
    read. Unknown capabilities yield ``indeterminate``, never ``satisfied``.
    """
    required = {str(value).strip() for value in required_dimensions if str(value).strip()}

    out_of_scope = sorted(required - FORMAL_DIMENSIONS)
    if out_of_scope:
        return RoleObservationCheck(
            role=role,
            status=OBLIGATION_OUT_OF_SCOPE,
            requiredDimensions=sorted(required),
            outOfScopeDimensions=out_of_scope,
            runnerId=runner_id,
            message=(
                "required observation dimensions are outside the current release "
                "scope; this task cannot be answered by the present collectors and "
                "must be blocked or re-scoped rather than run with a substitute "
                "observation: " + ",".join(out_of_scope)
            ),
        )

    if health is None:
        return RoleObservationCheck(
            role=role,
            status=OBLIGATION_INDETERMINATE,
            requiredDimensions=sorted(required),
            runnerId=runner_id,
            message=(
                "runner capabilities could not be read, so the observation "
                "obligation is unverified; do not treat this as supported"
            ),
        )

    supported = _as_dimension_set(health.get("supportedEvidenceDimensions"))
    if supported is None:
        return RoleObservationCheck(
            role=role,
            status=OBLIGATION_INDETERMINATE,
            requiredDimensions=sorted(required),
            runnerId=runner_id,
            message=(
                "runner reported an unreadable capability list; the observation "
                "obligation is unverified"
            ),
        )

    reported_out_of_scope = sorted(supported - FORMAL_DIMENSIONS)
    if reported_out_of_scope:
        return RoleObservationCheck(
            role=role,
            status=OBLIGATION_INDETERMINATE,
            requiredDimensions=sorted(required),
            supportedDimensions=sorted(supported),
            outOfScopeDimensions=reported_out_of_scope,
            runnerId=runner_id,
            message=(
                "runner reported capability dimensions this Controller release "
                "does not understand; refusing to interpret them"
            ),
        )

    missing = sorted(required - supported)
    if missing:
        return RoleObservationCheck(
            role=role,
            status=OBLIGATION_UNSATISFIED,
            requiredDimensions=sorted(required),
            supportedDimensions=sorted(supported),
            missingDimensions=missing,
            runnerId=runner_id,
            message=(
                "runner does not collect required observation dimensions; the "
                "task's oracle cannot be answered on this runner: "
                + ",".join(missing)
            ),
        )

    return RoleObservationCheck(
        role=role,
        status=OBLIGATION_SATISFIED,
        requiredDimensions=sorted(required),
        supportedDimensions=sorted(supported),
        runnerId=runner_id,
        message="required observation dimensions are supported",
    )


def summarize_observation_precheck(
    checks: Iterable[RoleObservationCheck],
) -> dict[str, Any]:
    """Aggregate role checks into a submission-level verdict.

    Gaps are reported per role, so a source-side gap is never masked by a
    healthy target side (and vice versa).

    ``observationReady`` is False only for *known* gaps. ``indeterminateRoles``
    is reported separately so the caller can record "not verified here" without
    treating it as a failure -- the mid-run preflight remains authoritative.
    """
    role_checks = list(checks)
    blocking_roles = [check.role for check in role_checks if check.blocks_submission]
    indeterminate_roles = [
        check.role for check in role_checks if check.status == OBLIGATION_INDETERMINATE
    ]
    return {
        "observationReady": not blocking_roles,
        "checkedRoles": [check.role for check in role_checks],
        "blockingRoles": sorted(blocking_roles),
        "indeterminateRoles": sorted(indeterminate_roles),
        "roles": [check.to_dict() for check in role_checks],
    }
