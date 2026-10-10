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
    if manifest.get("schemaVersion") != "1.0":
        raise ValueError("comparison manifest schemaVersion is unsupported")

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
        _required_text(role, "os", role_name)
        _required_text(role, "arch", role_name)
        _required_text(role, "artifactLanguage", role_name)
        command = role.get("runCommand")
        if not isinstance(command, (str, list)) or not command:
            raise ValueError(f"{role_name}.runCommand is required")
    return source, target


def _role(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    value = manifest.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"comparison manifest {name} must be an object")
    return value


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
