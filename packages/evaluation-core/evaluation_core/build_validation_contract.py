"""Shared semantic constraints for the explicit platform parser plan."""
from pathlib import PurePosixPath
import base64
import hashlib
import json
import re


LEGACY_PARSER_DIAGNOSTIC = "LEGACY_POWERSHELL_PARSER_UNVERIFIED"


def is_legacy_powershell_parser(command: object, language: str) -> bool:
    if language.strip().lower() not in {"powershell", "ps", "ps1"}:
        return False
    text = " ".join(command) if isinstance(command, list) and all(isinstance(arg, str) for arg in command) else command
    if not isinstance(text, str):
        return False
    return bool(re.search(r"(?i)Parser\]?\s*::\s*Parse(?:File|Input)\b", text) or (
        re.search(r"(?i)(?:^|[\\/\s])(?:pwsh|powershell)(?:\.exe)?(?:[\s\"]|$)", text)
        and re.search(r"(?i)(?:^|\s)-(?:EncodedCommand|Command|ec|c)(?:\s|$)", text)))


def validate_build_validation(plan: object) -> None:
    if (not isinstance(plan, dict) or not {"kind", "schemaVersion", "files"} <= set(plan)
            or set(plan) - {"kind", "schemaVersion", "files", "interpreter"}
            or plan["kind"] != "powershell-parser" or plan["schemaVersion"] != "1.0"
            or plan.get("interpreter", "pwsh") not in ("pwsh", "powershell")):
        raise ValueError("unsupported buildValidation plan")
    files = plan["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 128:
        raise ValueError("buildValidation.files must contain 1 to 128 files")
    seen = set()
    for path in files:
        if (not isinstance(path, str) or not 1 <= len(path) <= 512 or "\\" in path or ":" in path
                or path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/"))
                or PurePosixPath(path).suffix.lower() not in (".ps1", ".psm1", ".psd1", ".txt", ".text") or path in seen):
            raise ValueError("buildValidation requires unique relative PowerShell file paths")
        seen.add(path)


def parser_hashes_from_payload(plan: dict, files: list[dict], fixtures: set[str]) -> dict[str, str]:
    validate_build_validation(plan)
    artifact_files = {item["path"]: item for item in files if item["path"] not in fixtures}
    scripts = {path for path in artifact_files if PurePosixPath(path).suffix.lower() in (".ps1", ".psm1", ".psd1")}
    if not set(plan["files"]) <= artifact_files.keys() or not scripts <= set(plan["files"]):
        raise ValueError("parser plan omits source scripts or includes fixture/non-artifact files")
    return {path: "sha256:" + hashlib.sha256(base64.b64decode(artifact_files[path]["contentBase64"], validate=True)).hexdigest() for path in plan["files"]}


def parser_hashes_from_tree(plan: dict, root) -> dict[str, str]:
    validate_build_validation(plan)
    scripts = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() and path.suffix.lower() in (".ps1", ".psm1", ".psd1")}
    if not scripts <= set(plan["files"]):
        raise ValueError("parser plan omits staged PowerShell scripts")
    result = {}
    for relative in plan["files"]:
        path = root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            raise ValueError("parser file missing/outside artifact tree")
        result[relative] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def verify_parser_evidence(bundle: dict, plan: dict | None, expected: dict[str, str] | None = None, *, legacy_parser: bool = False) -> None:
    witnesses = [item.get("detail") for item in bundle.get("collectorDiagnostics", []) if item.get("code") == "PLATFORM_PARSER_WITNESS"]
    invalid = any(item.get("code") == "BUILD_VALIDATION_INVALID" for item in bundle.get("collectorDiagnostics", []))
    if plan is None:
        if witnesses:
            raise ValueError("parser witness was not requested")
        if legacy_parser and not any(item.get("code") == LEGACY_PARSER_DIAGNOSTIC and item.get("severity") == "error" for item in bundle.get("collectorDiagnostics", [])):
            raise ValueError("legacy PowerShell parser consumption was not qualified as unverified")
        return
    validate_build_validation(plan)
    if invalid:
        if witnesses or bundle["build"]["status"] == "completed":
            raise ValueError("invalid parser validation cannot simultaneously claim completion")
        return  # Retain genuine failed/unverified validation evidence.
    if len(witnesses) != 1 or not isinstance(expected, dict):
        raise ValueError("requested platform parser has no unique file-consumption witness")
    witness = witnesses[0]
    keys = {"kind", "version", "files", "interpreterRequest", "validatorScriptDigest", "verificationScope", "inputConsumption", "parseErrorCount"}
    if (not isinstance(witness, dict) or set(witness) != keys or witness["kind"] != "powershell-parser" or witness["version"] != "1.0"
            or witness["interpreterRequest"] != plan.get("interpreter", "pwsh")
            or witness["inputConsumption"] != "VERIFIED_FOR_PLATFORM_PARSER"
            or witness["verificationScope"] != "syntax-only; no module loading or submitted execution"
            or not isinstance(witness["validatorScriptDigest"], str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", witness["validatorScriptDigest"])):
        raise ValueError("invalid platform parser witness identity/scope")
    seen, count = {}, 0
    if not isinstance(witness["files"], list) or len(witness["files"]) != len(expected):
        raise ValueError("parser witness file set mismatch")
    for entry in witness["files"]:
        if (not isinstance(entry, dict) or set(entry) != {"relativePath", "sha256", "errorCount", "errors"}
                or not isinstance(entry["relativePath"], str) or entry["relativePath"] in seen
                or entry["relativePath"] not in expected or entry["sha256"] != expected[entry["relativePath"]]
                or type(entry["errorCount"]) is not int or entry["errorCount"] < 0 or not isinstance(entry["errors"], list)
                or len(entry["errors"]) != min(32, entry["errorCount"])):
            raise ValueError("parser witness file/hash/error collection mismatch")
        for error in entry["errors"]:
            if (not isinstance(error, dict) or set(error) != {"errorId", "line", "column"} or not isinstance(error["errorId"], str)
                    or not 1 <= len(error["errorId"]) <= 128 or any(type(error[key]) is not int or error[key] < 1 for key in ("line", "column"))):
                raise ValueError("parser witness error location mismatch")
        seen[entry["relativePath"]] = entry["sha256"]
        count += entry["errorCount"]
    stream = bundle["build"]["stdout"]
    body = json.loads(stream["normalizedText"])
    expected_body = {"protocol": "codeconvert-powershell-parse", "version": "1.0", "files": witness["files"]}
    if (seen != expected or type(witness["parseErrorCount"]) is not int or witness["parseErrorCount"] != count
            or body != expected_body or stream["structuredValue"] != expected_body or stream["truncated"]
            or type(bundle["build"]["exitCode"]) is not int or bundle["build"]["exitCode"] != (1 if count else 0)
            or bundle["build"]["status"] != ("failed" if count else "completed")):
        raise ValueError("parser witness and original build streams/status disagree")
