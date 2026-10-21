from __future__ import annotations

from typing import Any

def validate_comparison_identity(
    manifest: dict[str, Any],
    *,
    case_id: str,
    target_os: str,
    target_lang: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if manifest.get("kind") != "codeconvert-comparison-manifest":
        raise ValueError("comparison manifest kind is invalid")
    if manifest.get("schemaVersion") not in ("1.0", "1.1"):
        raise ValueError("comparison manifest schemaVersion is unsupported")
    mode = manifest.get("evaluationMode", "build-and-run")
    if mode not in ("build-and-run", "build-only"):
        raise ValueError("comparison manifest evaluationMode is unsupported")

    manifest_case = _required_text(manifest, "caseId", "comparison manifest")
    if case_id != manifest_case:
        raise ValueError("request caseId conflicts with comparison manifest caseId")

    source = _role(manifest, "source")
    target = _role(manifest, "target")
    manifest_target_os = _required_text(target, "os", "target").lower()
    manifest_target_lang = _normalize_language(
        _required_text(target, "artifactLanguage", "target")
    )
    if target_os.lower() != manifest_target_os:
        raise ValueError("request targetOs conflicts with comparison manifest target.os")
    if _normalize_language(target_lang) != manifest_target_lang:
        raise ValueError(
            "request targetLang conflicts with comparison manifest target.artifactLanguage"
        )

    for role_name, role in (("source", source), ("target", target)):
        _validate_phase_budgets(manifest, role, role_name)
        _required_text(role, "os", role_name)
        _required_text(role, "arch", role_name)
        _required_text(role, "artifactLanguage", role_name)
        if mode != "build-only":
            command = role.get("runCommand")
            if not isinstance(command, (str, list)) or not command:
                raise ValueError(f"{role_name}.runCommand is required")
            continue
        if "buildValidation" in role:
            if "runCommand" in role:
                raise ValueError(f"{role_name}.runCommand is forbidden in build-only mode")
            continue
        command_name = "buildCommand"
        command = role.get(command_name)
        valid = (
            isinstance(command, str) and bool(command.strip())
        ) or (
            isinstance(command, list) and bool(command)
            and all(isinstance(arg, str) for arg in command)
            and bool(command[0].strip())
        )
        if not valid:
            raise ValueError(f"{role_name}.{command_name} is required")
        if "runCommand" in role:
            raise ValueError(f"{role_name}.runCommand is forbidden in build-only mode")
    return source, target


def validate_build_only_profile(manifest: dict[str, Any], profile: dict[str, Any]) -> None:
    if manifest.get("evaluationMode") != "build-only":
        return
    if profile.get("schemaVersion") != "1.0":
        raise ValueError("build-only requires InputProfile 1.0; InputProfile 1.1 requires a functional oracle")
    policy = profile.get("observationPolicy") or {}
    if policy.get("dimensions") != []:
        raise ValueError("build-only requires explicit observationPolicy.dimensions=[]")
    if profile.get("comparisonPolicy") != {} or "functionalProfile" in profile:
        raise ValueError("build-only cannot request behavior comparison or functional assessment")
    if profile.get("argv") != [] or profile.get("stdin") is not None:
        raise ValueError("build-only cannot request runtime argv/stdin")


def validate_source_preflight_identity(
    manifest: dict[str, Any], *, case_id: str, source_os: str, source_lang: str,
) -> None:
    from evaluation_core.evaluation_contracts import validate_evaluation_contract
    validate_evaluation_contract(manifest)
    if manifest.get("kind") != "codeconvert-source-preflight-manifest" or manifest.get("schemaVersion") not in ("1.0", "1.1"):
        raise ValueError("source preflight manifest kind/version is unsupported")
    if _required_text(manifest, "caseId", "preflight") != case_id:
        raise ValueError("request caseId must equal manifest caseId and classification case")
    if "target" in manifest:
        raise ValueError("source preflight must not contain a target role")
    mode = manifest.get("evaluationMode")
    if mode not in ("build-only", "build-and-run"):
        raise ValueError("source preflight requires an explicit evaluationMode")
    source = _role(manifest, "source")
    _validate_phase_budgets(manifest, source, "source")
    _required_text(source, "arch", "source")
    if _required_text(source, "os", "source").lower() != source_os.lower():
        raise ValueError("request sourceOs conflicts with source.os")
    language = _normalize_language(_required_text(source, "artifactLanguage", "source"))
    if language != _normalize_language(source_lang):
        raise ValueError("request sourceLang conflicts with source.artifactLanguage")
    direction = _required_text(manifest, "conversionDirection", "preflight")
    parts = direction.split("-to-")
    languages = {"c", "cpp", "dotnet", "go", "powershell", "python", "ruby"}
    if len(parts) != 2 or _normalize_language(parts[0]) != language or any(_normalize_language(part) not in languages for part in parts):
        raise ValueError("conversionDirection must identify the source and intended target language")
    for key in (("buildCommand",) if mode == "build-only" else ("buildCommand", "runCommand")):
        if key == "buildCommand" and "buildValidation" in source:
            continue
        command = source.get(key)
        if not ((isinstance(command, str) and command.strip()) or (
            isinstance(command, list) and command and all(isinstance(arg, str) for arg in command) and command[0].strip()
        )):
            raise ValueError(f"source.{key} is required for source preflight")
    if mode == "build-only" and "runCommand" in source:
        raise ValueError("source.runCommand is forbidden in build-only mode")


def _role(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    value = manifest.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"comparison manifest {name} must be an object")
    return value


def _validate_phase_budgets(manifest: dict[str, Any], role: dict[str, Any], owner: str) -> None:
    from evaluation_core.phase_timeouts import PHASE_TIMEOUT_FIELDS, resolve_phase_timeouts
    if manifest.get("schemaVersion") == "1.0" and any(name in role for name in (*PHASE_TIMEOUT_FIELDS, "captureRawOutput", "buildValidation")):
        raise ValueError(f"{owner}: explicit phase budgets, capture or validation require manifest schemaVersion 1.1")
    if "captureRawOutput" in role and type(role["captureRawOutput"]) is not bool:
        raise ValueError(f"{owner}.captureRawOutput must be boolean")
    if "buildValidation" in role:
        from evaluation_core.build_validation_contract import validate_build_validation
        validate_build_validation(role["buildValidation"])
        if "buildCommand" in role or _normalize_language(str(role.get("artifactLanguage") or "")) != "powershell":
            raise ValueError(f"{owner}: platform parser requires PowerShell and forbids a simultaneous buildCommand")
    if manifest.get("evaluationMode") == "build-only" and "runTimeoutSeconds" in role:
        raise ValueError(f"{owner}.runTimeoutSeconds is forbidden in build-only mode")
    resolve_phase_timeouts(role, {})


def _required_text(value: dict[str, Any], key: str, owner: str) -> str:
    result = value.get(key)
    if not isinstance(result, str) or not result.strip():
        raise ValueError(f"{owner}.{key} is required")
    return result.strip()


def _normalize_language(value: str) -> str:
    normalized = value.strip().lower()
    aliases = {
        "c++": "cpp",
        "c#": "dotnet",
        "csharp": "dotnet",
        "cs": "dotnet",
        ".net": "dotnet",
        "py": "python",
        "ps": "powershell",
        "ps1": "powershell",
        "golang": "go",
    }
    return aliases.get(normalized, normalized)
