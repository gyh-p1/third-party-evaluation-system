"""Resolve frozen per-phase budgets without changing legacy timeout precedence."""
from collections.abc import Mapping
from typing import Any


PHASE_TIMEOUT_FIELDS = ("buildTimeoutSeconds", "runTimeoutSeconds")


def resolve_phase_timeouts(manifest: Mapping[str, Any], profile: Mapping[str, Any]) -> dict[str, Any]:
    legacy = manifest.get("timeoutSeconds") or profile.get("timeoutSeconds") or 20
    fallback = "manifest.timeoutSeconds" if manifest.get("timeoutSeconds") else (
        "inputProfile.timeoutSeconds" if profile.get("timeoutSeconds") else "default")
    result: dict[str, Any] = {}
    for phase, name in zip(("build", "run"), PHASE_TIMEOUT_FIELDS):
        value = manifest.get(name, legacy)
        if type(value) is not int or not 1 <= value <= 3600:
            raise ValueError(f"{name} must be an integer from 1 to 3600")
        result[phase] = value
        result[phase + "Source"] = "manifest." + name if name in manifest else fallback
    return result
