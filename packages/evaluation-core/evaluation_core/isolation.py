"""Network-isolation attestation and egress-consistency logic (C7).

The safety boundary requires that samples with hardcoded external targets are
run only in an environment that *provably* blocks non-lab egress — and it
explicitly rejects a runner's ``READY`` / ``clean`` / snapshot state as proof.
This module turns that requirement into two decisions:

1. ``evaluate_isolation_attestation`` — the GATE. An attestation only permits
   execution when ``verifiedBy`` carries runtime-checkable evidence (a captured
   firewall-ruleset hash), never a self-asserted boolean or free text. A missing
   or unverifiable attestation refuses — otherwise "just edit the description
   text and run" would become legal.
2. ``check_egress_consistency`` — the ALARM. If the declaration says deny-all
   but observed network events show a non-allowed target was actually reached,
   observation wins and an alarm is raised.

Collecting network events (C2) is NOT isolation (C7): observing loopback does
not prove the environment blocked anything. These stay separate on purpose.
"""
from __future__ import annotations

import re
from typing import Any

from .evidence_comparator import classify_network_target

# A verifiable `verifiedBy` must embed a sha256 digest of a runtime capture
# (e.g. "iptables-save | sha256:<64 hex>"). A bare flag/opinion is not evidence.
_SHA256_RE = re.compile(r"sha256:[0-9a-fA-F]{64}\b")

_EGRESS_ALLOWED_CLASSES = {
    "deny-all": set(),
    "deny-all-except-loopback": {"loopback"},
    "deny-all-except-private": {"loopback", "private"},
    "allow-all": {"loopback", "private", "public", "special", "unknown"},
}

# A connect we treat as "actually reached the target". Anything refused/blocked
# by the environment is exactly the evidence of isolation working.
_REACHED_RESULTS = {"succeeded", "established", "connected"}


def _has_runtime_evidence(verified_by: Any) -> bool:
    return isinstance(verified_by, str) and bool(_SHA256_RE.search(verified_by))


def evaluate_isolation_attestation(attestation: dict[str, Any] | None) -> dict[str, Any]:
    """Decide whether an isolation attestation permits execution.

    Returns ``{"permitted": bool, "reasons": [...]}``. ``permitted`` is True only
    when the attestation is present, declares an egress policy, and ``verifiedBy``
    carries a runtime-checkable digest.
    """
    reasons: list[str] = []
    if not isinstance(attestation, dict) or not attestation:
        return {"permitted": False, "reasons": ["isolation attestation is absent"]}

    egress = attestation.get("egressPolicy")
    if egress not in _EGRESS_ALLOWED_CLASSES:
        reasons.append(f"unknown or missing egressPolicy: {egress!r}")

    if not _has_runtime_evidence(attestation.get("verifiedBy")):
        reasons.append(
            "verifiedBy does not carry runtime-checkable evidence "
            "(expected a captured ruleset hash like 'sha256:<64 hex>')"
        )

    if not attestation.get("verifiedAt"):
        reasons.append("verifiedAt is missing")

    return {"permitted": not reasons, "reasons": reasons}


def check_egress_consistency(
    attestation: dict[str, Any] | None,
    network_events: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Cross-check a declared egress policy against observed network reality.

    If the declaration forbids a target class but an observed connect to that
    class actually succeeded, the observation wins and an alarm is returned.
    Returns ``{"consistent": bool, "alarms": [...]}``.
    """
    alarms: list[dict[str, Any]] = []
    if not isinstance(attestation, dict):
        return {"consistent": True, "alarms": alarms}
    egress = attestation.get("egressPolicy")
    allowed = _EGRESS_ALLOWED_CLASSES.get(egress)
    if allowed is None:
        return {"consistent": True, "alarms": alarms}

    for event in network_events or []:
        if event.get("eventType") != "network.connect":
            continue
        data = event.get("data", {})
        if str(data.get("result", "")).lower() not in _REACHED_RESULTS:
            continue  # a refused/blocked connect is isolation working, not a breach
        classification = classify_network_target(data.get("targetAddress"))
        if classification not in allowed:
            alarms.append({
                "code": "EGRESS_POLICY_VIOLATION",
                "declaredPolicy": egress,
                "observedClass": classification,
                "target": f"{data.get('targetAddress')}:{data.get('targetPort')}",
                "message": (
                    f"declared {egress} but a {classification} target was reached "
                    f"({data.get('targetAddress')}:{data.get('targetPort')})"
                ),
            })
    return {"consistent": not alarms, "alarms": alarms}


def build_isolation_section(
    attestation: dict[str, Any] | None,
    network_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Assemble the report ``isolation`` block, folding in the gate + alarms.

    Returns None when no attestation was provided (the field is optional and
    absent for jobs that never requested an egress permit).
    """
    if not isinstance(attestation, dict) or not attestation:
        return None
    gate = evaluate_isolation_attestation(attestation)
    consistency = check_egress_consistency(attestation, network_events)
    section = {k: attestation[k] for k in (
        "networkMode", "egressPolicy", "blockedRanges", "allowedRanges",
        "verifiedBy", "verifiedAt", "verificationMethod",
    ) if k in attestation}
    section["permitted"] = gate["permitted"]
    section["gateReasons"] = gate["reasons"]
    section["consistent"] = consistency["consistent"]
    section["alarms"] = consistency["alarms"]
    return section
