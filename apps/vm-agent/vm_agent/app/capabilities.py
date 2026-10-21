from __future__ import annotations

import platform
import shutil
import subprocess
import re
from collections.abc import Callable, Iterable
from typing import Any


SUPPORTED_EVIDENCE_DIMENSIONS = ("output", "filesystem", "processes")

_LANGUAGE_ALIASES = {
    "c#": "dotnet",
    "csharp": "dotnet",
}

# 与 runner_resolver.normalize_os 的别名保持一致，但此处对未知系统名
# 只做小写透传、不抛错：agent 应如实上报检测到的系统，未知系统按原名下发。
_OS_ALIASES = {
    "darwin": "macos",
    "osx": "macos",
    "mac": "macos",
    "win32": "windows",
}


def normalize_language_name(value: str) -> str:
    normalized = str(value).strip().lower()
    return _LANGUAGE_ALIASES.get(normalized, normalized)


def normalize_system_name(value: str) -> str:
    """规范系统名：macOS 上 platform.system() 返回 "Darwin"，映射为契约用的
    "macos"，使 agent 上报与 evidence-bundle/agent-run-request 的 os 枚举一致。
    未列入别名的系统名按小写原样返回，不臆造。"""
    normalized = str(value).strip().lower()
    return _OS_ALIASES.get(normalized, normalized)


def normalize_runtime_arch(value: str) -> str:
    normalized = str(value).strip().lower()
    return {
        "amd64": "x64",
        "x86_64": "x64",
        "i386": "x86",
        "i686": "x86",
        "aarch64": "arm64",
    }.get(normalized, normalized)


def detect_agent_capabilities(
    configured_languages: Iterable[str],
    *,
    system_name: str | None = None,
    machine_name: str | None = None,
    which: Callable[[str], str | None] | None = None,
    probe_versions: bool = False,
    version_probe: Callable[[list[str]], str | None] | None = None,
) -> dict[str, Any]:
    resolved_system = normalize_system_name(system_name or platform.system())
    resolved_machine = str(machine_name or platform.machine()).strip().lower()
    resolve_executable = which or shutil.which
    normalized_languages = tuple(
        dict.fromkeys(
            language
            for value in configured_languages
            if (language := normalize_language_name(value))
        )
    )
    available_languages = [
        language
        for language in normalized_languages
        if _language_is_available(language, resolved_system, resolve_executable)
    ]
    return {
        "os": resolved_system,
        "arch": normalize_runtime_arch(resolved_machine),
        "languages": available_languages,
        "supportedEvidenceDimensions": list(SUPPORTED_EVIDENCE_DIMENSIONS),
        "toolchainInventory": _toolchain_inventory(
            normalized_languages, resolved_system, resolve_executable,
            (version_probe or _probe_tool_version) if probe_versions else None),
    }


def _language_is_available(
    language: str,
    system_name: str,
    which: Callable[[str], str | None],
) -> bool:
    if language == "python":
        return _any_available(which, "python", "python3")
    if language == "powershell":
        executables = ("powershell", "pwsh") if system_name == "windows" else ("pwsh",)
        return _any_available(which, *executables)
    if language == "c":
        # macOS 上 gcc 通常是 clang 的 shim；clang 作为回退，Linux/Windows 不受影响。
        executables = ("gcc", "clang", "cl", "clang-cl") if system_name == "windows" else ("gcc", "clang")
        return _any_available(which, *executables)
    if language == "cpp":
        executables = ("g++", "clang++", "cl", "clang-cl") if system_name == "windows" else ("g++", "clang++")
        return _any_available(which, *executables)
    if language == "go":
        return bool(which("go"))
    if language == "dotnet":
        return bool(which("dotnet"))
    if language == "java":
        return bool(which("javac")) and bool(which("java"))
    if language == "ruby":
        return bool(which("ruby"))
    return False


def _any_available(
    which: Callable[[str], str | None],
    *executables: str,
) -> bool:
    return any(which(executable) for executable in executables)


def _toolchain_inventory(languages, system, which, probe) -> list[dict[str, Any]]:
    tools = {
        "python": ("python", "python3"), "c": ("gcc", "clang"), "cpp": ("g++", "clang++"),
        "go": ("go",), "dotnet": ("dotnet",), "ruby": ("ruby",), "java": ("javac", "java"),
        "powershell": ("powershell", "pwsh") if system == "windows" else ("pwsh",),
    }
    if system == "windows":
        tools["c"] += ("cl", "clang-cl")
        tools["cpp"] += ("cl", "clang-cl")
    result = []
    for language in languages:
        for executable in tools.get(language, ()):
            path = which(executable)
            if not path:
                continue
            args = [path, "version" if executable == "go" else "--version"]
            if executable == "cl":
                args = [path, "/Bv"]
            if executable == "powershell":
                args = [path, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.ToString()"]
            if executable == "java":
                args = [path, "-version"]
            try:
                banner = probe(args) if probe else None
            except (OSError, ValueError, subprocess.SubprocessError):
                banner = None
            version = banner.strip().splitlines()[0][:256] if isinstance(banner, str) and banner.strip() else None
            family = None
            if version:
                lower = version.lower()
                if "clang" in lower:
                    family = "clang"
                elif "gcc" in lower or "g++" in lower or "free software foundation" in lower:
                    family = "gcc"
                elif "microsoft" in lower and "compiler" in lower:
                    family = "msvc"
            abi, sdk, linker = None, None, None
            if probe and version:
                def report(extra):
                    try:
                        value = probe([path, *extra])
                        return value.strip() if isinstance(value, str) else ""
                    except (OSError, ValueError, subprocess.SubprocessError):
                        return ""
                if family in ("gcc", "clang"):
                    if executable == "clang-cl":
                        target_line = re.search(r"(?m)^Target:\s*([^\r\n]+)$", banner or "")
                        triple = target_line.group(1).strip() if target_line else ""
                    else:
                        triple = report(["-dumpmachine"] if family == "gcc" else ["-print-target-triple"])
                    if re.fullmatch(r"[A-Za-z0-9_.]+(?:-[A-Za-z0-9_.]+){1,5}", triple):
                        abi = triple  # reported default target, not a complete ABI proof
                    locator = report(["-print-prog-name=ld"]) if executable != "clang-cl" else ""
                    if len(locator) <= 512 and re.fullmatch(r"(?:[^\r\n]*[\\/])?(?:[A-Za-z0-9_.+-]*-)?(?:ld(?:\.[A-Za-z0-9_-]+)?|ld64(?:\.lld)?|lld|link\.exe)", locator):
                        linker = locator
                if language == "dotnet":
                    versions = re.findall(r"(?m)^([0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*)\s+\[[^\r\n]*\]$", report(["--list-sdks"]))
                    sdk = versions[:16] or None
            result.append({"language": language, "executableName": executable,
                "versionStatus": "reported" if version else "probe-failed" if probe else "not-requested",
                "reportedVersion": version, "compilerFamily": family,
                "abi": abi, "sdk": sdk, "linker": linker,
                "toolchainDetailScope": "reported default target/SDK list/linker locator; per-build flags and linker use require execution evidence",
                "scope": "startup-availability; not proof of the tool used by a submitted command"})
    return result


def _probe_tool_version(args: list[str]) -> str | None:
    """Opt-in system-tool query only: fixed version args, bounded output/time."""
    from vm_agent.app.bounded_capture import communicate_bounded
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    stdout, stderr, timed_out = communicate_bounded(process, input_bytes=None, timeout_seconds=2,
        max_output_bytes=4096, terminate=process.kill)
    # cl /Bv without an input may report its version with exit 2. This exception
    # is only a fixed version query and never applies to sample build results.
    version_codes = (0, 2) if len(args) == 2 and args[1] == "/Bv" and args[0].replace("\\", "/").rsplit("/", 1)[-1].lower() in ("cl", "cl.exe") else (0,)
    if timed_out or process.returncode not in version_codes or not (stdout.complete and stderr.complete) or getattr(stdout, "truncated", False) or getattr(stderr, "truncated", False):
        return None
    return (stdout.content or stderr.content).decode("utf-8", errors="replace")
