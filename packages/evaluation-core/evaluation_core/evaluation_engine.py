from __future__ import annotations

from typing import Any


def derive_evaluation_verdict(
    source_bundle: dict[str, Any] | None,
    target_bundle: dict[str, Any] | None,
    comparison_result: dict[str, Any] | None,
) -> dict[str, str]:
    if any(item.get("code") in {"BUILD_VALIDATION_INVALID", "LEGACY_POWERSHELL_PARSER_UNVERIFIED"}
           for bundle in (source_bundle, target_bundle) if bundle
           for item in bundle.get("collectorDiagnostics", [])):
        return _result("blocked", "inconclusive", "Platform syntax validation did not establish a complete file-consumption witness.")
    source_build = _status(source_bundle, "build")
    source_execution = _status(source_bundle, "execution")
    if source_build == "failed":
        return _result(
            "blocked",
            "inconclusive",
            "Source baseline build failed; target behavior cannot be evaluated.",
        )
    if source_execution in {"launch-failed", "timed-out", "blocked", "unavailable"}:
        return _result(
            "blocked",
            "inconclusive",
            "Source baseline execution was unavailable; target behavior cannot be evaluated.",
        )
    if target_bundle is None:
        return _result("blocked", "inconclusive", "Target execution was not performed.")

    target_build = _status(target_bundle, "build")
    target_execution = _status(target_bundle, "execution")
    if target_build == "failed":
        return _result("not-runnable", "failed", "Target build failed.")
    if target_execution == "launch-failed":
        return _result("not-runnable", "failed", "Target program failed to launch.")
    if target_execution == "timed-out":
        return _result("not-runnable", "failed", "Target program exceeded its execution timeout.")
    if target_execution in {"blocked", "unavailable"}:
        return _result(
            "blocked",
            "inconclusive",
            "Target execution evidence was unavailable.",
        )

    behavior = (comparison_result or {}).get("behaviorVerdict", "inconclusive")
    reason = (comparison_result or {}).get("verdictReason") or "Behavior comparison was unavailable."
    if behavior == "matched":
        return _result("runnable", "passed", reason)
    if behavior == "semantic_pass":
        return _result("runnable", "semantic_pass", reason)
    if behavior == "mismatched":
        return _result("partial-runnable", "failed", reason)
    if behavior == "partial":
        return _result("partial-runnable", "limited-pass", reason)
    return _result("partial-runnable", "inconclusive", reason)


def _status(bundle: dict[str, Any] | None, section: str) -> str:
    if not bundle:
        return "unavailable"
    value = bundle.get(section)
    if not isinstance(value, dict):
        return "unavailable"
    return str(value.get("status") or "unavailable")


def _result(run_verdict: str, code_verdict: str, reason: str) -> dict[str, str]:
    return {
        "runVerdict": run_verdict,
        "codeVerdict": code_verdict,
        "verdictReason": reason,
    }
