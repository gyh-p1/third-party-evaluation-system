from __future__ import annotations

import copy
import hashlib
import json
from typing import Any


def build_input_profile(
    *,
    profile_id: str,
    argv: list[str],
    stdin: str | None,
    environment: dict[str, str],
    working_directory: str,
    timeout_seconds: int,
    fixtures: list[dict[str, Any]],
    observation_policy: dict[str, Any],
    comparison_policy: dict[str, Any],
    functional_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    profile = {
        "schemaVersion": "1.1" if functional_profile is not None else "1.0",
        "kind": "codeconvert-input-profile",
        "profileId": profile_id,
        "argv": argv,
        "stdin": stdin,
        "environment": environment,
        "workingDirectory": working_directory,
        "timeoutSeconds": timeout_seconds,
        "fixtures": fixtures,
        "observationPolicy": observation_policy,
        "comparisonPolicy": comparison_policy,
    }
    if functional_profile is not None:
        profile["functionalProfile"] = copy.deepcopy(functional_profile)
    return profile


def compute_input_profile_hash(profile: dict[str, Any]) -> str:
    raw = json.dumps(profile, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"
