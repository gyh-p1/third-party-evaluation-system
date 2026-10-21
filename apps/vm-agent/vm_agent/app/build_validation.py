"""Opt-in, fixed platform syntax validator. Never evaluates submitted scripts."""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
from pathlib import Path


# This is product code sent directly to the installed interpreter. It is not a
# generated sample driver, is never saved in a sample tree, and never dot-sources
# or executes a submitted PowerShell file. No filename is interpolated as code.
POWERSHELL_PARSER = r'''
$ErrorActionPreference = 'Stop'
try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $results = @()
    $failed = $false
    foreach ($entry in @($request.files)) {
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $before = [IO.File]::ReadAllBytes([string]$entry.absolutePath)
            $digest = [BitConverter]::ToString($sha.ComputeHash($before)).Replace('-', '').ToLowerInvariant()
            $tokens = $null
            $parseErrors = $null
            $ast = [System.Management.Automation.Language.Parser]::ParseFile([string]$entry.absolutePath, [ref]$tokens, [ref]$parseErrors)
            $after = [IO.File]::ReadAllBytes([string]$entry.absolutePath)
            $afterDigest = [BitConverter]::ToString($sha.ComputeHash($after)).Replace('-', '').ToLowerInvariant()
            if ($digest -ne $afterDigest -or $null -eq $ast) { throw 'unstable-or-missing-parse' }
            $errors = @()
            $count = 0
            foreach ($problem in @($parseErrors)) {
                if ($null -eq $problem) { continue }
                $count++
                if ($errors.Count -lt 32) {
                    $errors += @{errorId=[string]$problem.ErrorId; line=[int]$problem.Extent.StartLineNumber; column=[int]$problem.Extent.StartColumnNumber}
                }
            }
            if ($count -gt 0) { $failed = $true }
            $results += @{relativePath=[string]$entry.relativePath; sha256=('sha256:' + $digest); errorCount=$count; errors=@($errors)}
        } finally { $sha.Dispose() }
    }
    @{protocol='codeconvert-powershell-parse'; version='1.0'; files=@($results)} | ConvertTo-Json -Depth 8 -Compress
    if ($failed) { exit 1 }
    exit 0
} catch {
    [Console]::Error.WriteLine('PLATFORM_PARSE_VALIDATION_FAILED')
    exit 2
}
'''.strip()


def prepare_powershell_validation(plan: dict, workspace: Path, *, which=None) -> tuple[list[str], str, dict[str, str]]:
    from evaluation_core.build_validation_contract import validate_build_validation
    validate_build_validation(plan)
    root = workspace.resolve()
    expected: dict[str, str] = {}
    files = []
    total = 0
    for relative in plan["files"]:
        path = workspace / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError("validation file is missing or outside the staged workspace")
        size = path.stat().st_size
        total += size
        if size > 2 * 1024 * 1024 or total > 16 * 1024 * 1024:
            raise ValueError("platform parser input exceeds bounded scope")
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        expected[relative] = digest
        files.append({"relativePath": relative, "absolutePath": str(path.resolve())})
    resolver = which or shutil.which
    executable = resolver(plan.get("interpreter", "pwsh"))
    if not executable:
        raise ValueError("platform PowerShell parser interpreter is unavailable")
    if executable.startswith(("\\\\", "//")):
        raise ValueError("platform parser interpreter must be local")
    executable = str(Path(executable).resolve())
    encoded = base64.b64encode(POWERSHELL_PARSER.encode("utf-16-le")).decode("ascii")
    return [executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], json.dumps({"files": files}), expected


def finalize_powershell_validation(raw: dict, expected: dict[str, str], *, interpreter: str = "pwsh") -> dict:
    result = dict(raw)
    try:
        if raw.get("timed_out") or raw.get("launch_failed") or raw.get("stdout_truncated") or raw.get("stdout_capture_complete") is not True:
            raise ValueError("validator did not return a complete result")
        payload = json.loads(raw.get("stdout", ""))
        if not isinstance(payload, dict) or set(payload) != {"protocol", "version", "files"} or payload["protocol"] != "codeconvert-powershell-parse" or payload["version"] != "1.0":
            raise ValueError("invalid parser result protocol")
        entries = payload["files"]
        if not isinstance(entries, list) or len(entries) != len(expected):
            raise ValueError("parser did not consume the complete frozen file set")
        seen = {}
        count = 0
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"relativePath", "sha256", "errorCount", "errors"}:
                raise ValueError("invalid parser file result")
            path = entry["relativePath"]
            if not isinstance(path, str) or path not in expected or path in seen or entry["sha256"] != expected[path]:
                raise ValueError("parser file identity mismatch")
            error_count, errors = entry["errorCount"], entry["errors"]
            if type(error_count) is not int or error_count < 0 or not isinstance(errors, list) or len(errors) != min(error_count, 32):
                raise ValueError("parser error collection is incomplete")
            for error in errors:
                if (not isinstance(error, dict) or set(error) != {"errorId", "line", "column"}
                        or not isinstance(error["errorId"], str) or not 1 <= len(error["errorId"]) <= 128
                        or any(type(error[key]) is not int or error[key] < 1 for key in ("line", "column"))):
                    raise ValueError("invalid parser error location")
            seen[path] = entry["sha256"]
            count += error_count
        if seen != expected or type(raw.get("exit_code")) is not int or raw["exit_code"] != (1 if count else 0):
            raise ValueError("parser exit does not agree with file/error witnesses")
        result["success"] = count == 0
        result["validation_diagnostics"] = [{"code": "PLATFORM_PARSER_WITNESS", "severity": "info", "dimension": None,
            "message": "Fixed platform parser consumed the exact declared files; no submitted script was executed.",
            "detail": {"kind": "powershell-parser", "version": "1.0", "files": entries,
                "interpreterRequest": interpreter,
                "validatorScriptDigest": "sha256:" + hashlib.sha256(POWERSHELL_PARSER.encode("utf-16-le")).hexdigest(),
                "verificationScope": "syntax-only; no module loading or submitted execution",
                "inputConsumption": "VERIFIED_FOR_PLATFORM_PARSER", "parseErrorCount": count}}]
    except (ValueError, TypeError, KeyError):
        # Retain the actual process exit and streams. A shell 0 without a file
        # witness is not successful syntax verification and cannot become PASS.
        result["success"] = False
        result["validation_diagnostics"] = [{"code": "BUILD_VALIDATION_INVALID", "severity": "error", "dimension": None,
            "message": "No valid complete parser/file witness; process exit alone is not syntax verification."}]
    return result
