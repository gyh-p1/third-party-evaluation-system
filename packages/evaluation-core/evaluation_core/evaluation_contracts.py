from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

import jsonschema
from referencing import Registry, Resource


_PACKAGE_DIR = Path(__file__).resolve().parent
_INSTALLED_CONTRACTS_DIR = _PACKAGE_DIR.parent / "contracts" / "evaluation"
_SOURCE_CONTRACTS_DIR = _PACKAGE_DIR.parents[1] / "evaluation-contracts"
CONTRACTS_DIR = (
    _INSTALLED_CONTRACTS_DIR
    if _INSTALLED_CONTRACTS_DIR.is_dir()
    else _SOURCE_CONTRACTS_DIR
)

SCHEMA_BY_KIND_VERSION = {
    ("codeconvert-oracle-consumption", "1.0"): "oracle-consumption.schema.json",
    ("codeconvert-offline-dependency-catalog", "1.0"): "offline-dependency-catalog.schema.json",
    ("codeconvert-job-artifact-readiness", "1.0"): "job-artifact-readiness.schema.json",
    ("codeconvert-source-preflight-report", "1.0"): "source-preflight-report.schema.json",
    ("codeconvert-job-closure", "1.0"): "job-closure.schema.json",
    ("codeconvert-source-preflight-manifest", "1.0"): "source-preflight-manifest.schema.json",
    ("codeconvert-source-preflight-manifest", "1.1"): "source-preflight-manifest-1.1.schema.json",
    ("codeconvert-job-annotation", "1.0"): "job-annotation.schema.json",
    ("codeconvert-agent-call-record", "1.0"): "agent-call-record.schema.json",
    ("codeconvert-agent-run-request", "1.0"): "agent-run-request.schema.json",
    ("codeconvert-agent-run-request", "1.1"): "agent-run-request-1.1.schema.json",
    ("codeconvert-agent-run-request", "1.2"): "agent-run-request-1.2.schema.json",
    ("codeconvert-agent-run-request", "1.3"): "agent-run-request-1.3.schema.json",
    ("codeconvert-input-profile", "1.0"): "input-profile.schema.json",
    ("codeconvert-input-profile", "1.1"): "input-profile-1.1.schema.json",
    ("codeconvert-functional-profile", "1.0"): "functional-profile.schema.json",
    ("codeconvert-functional-assessment", "1.0"): "functional-assessment.schema.json",
    ("codeconvert-baseline-reference", "1.0"): "baseline-reference.schema.json",
    ("codeconvert-evidence-bundle", "1.0"): "evidence-bundle.schema.json",
    ("codeconvert-comparison-result", "1.0"): "comparison-result.schema.json",
    ("codeconvert-evaluation-report", "3.0"): "evaluation-report-3.0.schema.json",
    ("codeconvert-evaluation-report", "3.1"): "evaluation-report-3.1.schema.json",
    ("codeconvert-evaluation-report", "3.2"): "evaluation-report-3.2.schema.json",
}

SUPPORTED_KINDS = {kind for kind, _version in SCHEMA_BY_KIND_VERSION}

ROOT_ALIASES = {
    "job_id": "jobId",
    "case_id": "caseId",
    "status": "jobStatus",
    "phase": "jobPhase",
    "finalVerdict": "codeVerdict",
    "finalStatus": "codeVerdict",
    "selected_runner": "selectedRunner",
}

ENVIRONMENT_ALIASES = {
    "runner_state_after": "runnerStateAfter",
    "baseline_snapshot": "baselineSnapshot",
}


class EvaluationContractError(ValueError):
    """Raised when evaluation data cannot be normalized or validated."""


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _schema_registry() -> Registry:
    registry = Registry()
    for schema_path in sorted(CONTRACTS_DIR.glob("*.schema.json")):
        contents = _load_json(schema_path)
        registry = registry.with_resource(
            contents["$id"],
            Resource.from_contents(contents),
        )
    return registry


@lru_cache(maxsize=None)
def _validator(schema_name: str) -> jsonschema.Draft202012Validator:
    schema = _load_json(CONTRACTS_DIR / schema_name)
    return jsonschema.Draft202012Validator(
        schema,
        registry=_schema_registry(),
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )


def _error_path(error: jsonschema.ValidationError) -> str:
    parts = [str(part) for part in error.absolute_path]
    return "$" if not parts else "$." + ".".join(parts)


def validate_evaluation_contract(
    value: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise EvaluationContractError("evaluation contract must be an object")

    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in SUPPORTED_KINDS:
        raise EvaluationContractError(f"unsupported evaluation contract kind: {kind!r}")

    schema_version = value.get("schemaVersion")
    if not isinstance(schema_version, str):
        raise EvaluationContractError(
            f"unsupported schemaVersion for {kind}: {schema_version!r}"
        )
    schema_name = SCHEMA_BY_KIND_VERSION.get((kind, schema_version))
    if schema_name is None:
        raise EvaluationContractError(
            f"unsupported schemaVersion for {kind}: {schema_version!r}"
        )

    errors = sorted(
        _validator(schema_name).iter_errors(dict(value)),
        key=lambda item: list(item.absolute_path),
    )
    if errors:
        first = errors[0]
        raise EvaluationContractError(
            f"invalid {kind} at {_error_path(first)}: {first.message}"
        )

    return copy.deepcopy(dict(value))


def canonicalize_legacy_evaluation_fields(
    value: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise EvaluationContractError("legacy evaluation data must be an object")

    canonical = copy.deepcopy(dict(value))
    _apply_aliases(canonical, ROOT_ALIASES)

    environment = canonical.get("environment")
    if isinstance(environment, Mapping):
        normalized_environment = copy.deepcopy(dict(environment))
        _apply_aliases(normalized_environment, ENVIRONMENT_ALIASES)
        canonical["environment"] = normalized_environment

    return canonical


def _apply_aliases(target: dict[str, Any], aliases: Mapping[str, str]) -> None:
    for legacy_name, canonical_name in aliases.items():
        if legacy_name not in target:
            continue
        if canonical_name in target:
            raise EvaluationContractError(
                f"legacy field {legacy_name} conflicts with canonical field "
                f"{canonical_name}"
            )
        target[canonical_name] = target.pop(legacy_name)
