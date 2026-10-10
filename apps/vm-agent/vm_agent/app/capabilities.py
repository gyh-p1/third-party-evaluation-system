from __future__ import annotations

import platform
import shutil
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
        return _any_available(which, "gcc", "clang")
    if language == "cpp":
        return _any_available(which, "g++", "clang++")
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
