from evaluation_core.isolation import (
    build_isolation_section,
    check_egress_consistency,
    evaluate_isolation_attestation,
)


_VALID_VERIFIED_BY = "iptables-save | sha256:" + "a" * 64


def _attestation(**overrides):
    base = {
        "networkMode": "closed-lab",
        "egressPolicy": "deny-all-except-loopback",
        "blockedRanges": ["0.0.0.0/0"],
        "allowedRanges": ["127.0.0.0/8", "::1/128"],
        "verifiedBy": _VALID_VERIFIED_BY,
        "verifiedAt": "2026-10-10T08:29:02Z",
        "verificationMethod": "post-run ruleset hash captured from inside the VM",
    }
    base.update(overrides)
    return base


def _connect(address, port=443, result="succeeded"):
    return {
        "eventType": "network.connect", "sequence": 0, "timestampOffsetMs": 1,
        "data": {"targetAddress": address, "targetPort": port, "result": result},
    }


# ── Gate ────────────────────────────────────────────────────────────


def test_gate_permits_attestation_with_runtime_evidence():
    assert evaluate_isolation_attestation(_attestation()) == {"permitted": True, "reasons": []}


def test_gate_refuses_absent_attestation():
    result = evaluate_isolation_attestation(None)
    assert result["permitted"] is False
    assert "absent" in result["reasons"][0]


def test_gate_refuses_when_verified_by_is_not_runtime_evidence():
    # A self-asserted boolean/opinion is exactly what the safety boundary rejects.
    result = evaluate_isolation_attestation(_attestation(verifiedBy="yes, isolated"))
    assert result["permitted"] is False
    assert any("runtime-checkable" in reason for reason in result["reasons"])


def test_gate_refuses_bare_boolean_verified_by():
    result = evaluate_isolation_attestation(_attestation(verifiedBy=True))
    assert result["permitted"] is False


def test_gate_refuses_unknown_egress_policy():
    result = evaluate_isolation_attestation(_attestation(egressPolicy="trust-me"))
    assert result["permitted"] is False
    assert any("egressPolicy" in reason for reason in result["reasons"])


def test_gate_refuses_missing_verified_at():
    result = evaluate_isolation_attestation(_attestation(verifiedAt=None))
    assert result["permitted"] is False


# ── Consistency alarm ───────────────────────────────────────────────


def test_consistency_ok_when_only_loopback_reached_under_deny_all_except_loopback():
    result = check_egress_consistency(_attestation(), [_connect("127.0.0.1", 8080)])
    assert result == {"consistent": True, "alarms": []}


def test_consistency_alarms_when_public_target_reached_under_deny_all():
    # Declaration says deny-all-except-loopback but a public host was actually reached.
    result = check_egress_consistency(_attestation(), [_connect("8.8.8.8", 443)])
    assert result["consistent"] is False
    assert result["alarms"][0]["code"] == "EGRESS_POLICY_VIOLATION"
    assert result["alarms"][0]["observedClass"] == "public"


def test_consistency_ignores_refused_connect():
    # A refused connect is the isolation working — not a breach.
    result = check_egress_consistency(_attestation(), [_connect("8.8.8.8", 443, result="refused")])
    assert result["consistent"] is True


def test_consistency_alarms_on_private_target_under_loopback_only_policy():
    result = check_egress_consistency(_attestation(), [_connect("10.9.1.6", 4444)])
    assert result["consistent"] is False
    assert result["alarms"][0]["observedClass"] == "private"


# ── Report section assembly ─────────────────────────────────────────


def test_build_isolation_section_absent_returns_none():
    assert build_isolation_section(None) is None
    assert build_isolation_section({}) is None


def test_build_isolation_section_folds_in_gate_and_alarms():
    section = build_isolation_section(_attestation(), [_connect("8.8.8.8", 443)])
    assert section["permitted"] is True
    assert section["consistent"] is False
    assert section["alarms"][0]["code"] == "EGRESS_POLICY_VIOLATION"
    assert section["egressPolicy"] == "deny-all-except-loopback"
    assert section["verifiedBy"] == _VALID_VERIFIED_BY
