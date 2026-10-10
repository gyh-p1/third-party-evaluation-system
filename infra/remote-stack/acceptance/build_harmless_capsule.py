from __future__ import annotations

import argparse
import io
import json
import stat
import zipfile
from pathlib import Path


_PAYLOAD = '''from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


marker = Path.cwd() / "codeconvert-harmless-marker.txt"
marker.write_bytes(b"codeconvert harmless acceptance marker\\n")
subprocess.run(
    [sys.executable, "-c", "raise SystemExit(0)"],
    check=True,
    timeout=5,
)
print(json.dumps({"kind": "codeconvert-harmless-acceptance", "status": "ok"}, sort_keys=True))
'''


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def build_capsule_bytes(source_os: str = "windows", target_os: str = "linux") -> bytes:
    allowed_os = {"windows", "linux", "macos"}
    if source_os not in allowed_os or target_os not in allowed_os or source_os == target_os:
        raise ValueError("source_os and target_os must be different supported operating systems")
    case_id = (
        "acceptance-harmless-python"
        if (source_os, target_os) == ("windows", "linux")
        else f"acceptance-harmless-python-{source_os}-to-{target_os}"
    )
    manifest = {
        "kind": "codeconvert-comparison-manifest",
        "schemaVersion": "1.0",
        "caseId": case_id,
        "source": {
            "artifactLanguage": "python",
            "os": source_os,
            "arch": "x64",
            "buildCommand": None,
            "runCommand": "python main.py" if source_os == "windows" else "python3 main.py",
        },
        "target": {
            "artifactLanguage": "python",
            "os": target_os,
            "arch": "x64",
            "buildCommand": None,
            "runCommand": "python main.py" if target_os == "windows" else "python3 main.py",
        },
        "inputProfileRef": "input_profile.json",
    }
    input_profile = {
        "schemaVersion": "1.0",
        "kind": "codeconvert-input-profile",
        "profileId": case_id,
        "argv": [],
        "stdin": None,
        "environment": {},
        "workingDirectory": "workspace",
        "timeoutSeconds": 15,
        "fixtures": [],
        "observationPolicy": {
            "dimensions": ["output", "filesystem"],
            "filesystemInclude": ["codeconvert-harmless-marker.txt"],
        },
        "comparisonPolicy": {
            "output": {"stdoutMode": "json-structural", "stderrMode": "exact"},
            "filesystem": {
                "include": ["codeconvert-harmless-marker.txt"],
                "exclude": [],
                "contentMode": "digest",
                "ordering": "ignored",
            },
        },
    }
    metadata = {
        "kind": "codeconvert-acceptance-metadata",
        "schemaVersion": "1.0",
        "safetyClassification": "harmless-acceptance-only",
        "description": "Fixed Python comparison for remote stack acceptance; never run locally.",
    }
    entries = {
        "comparison_manifest.json": _json_bytes(manifest),
        "input_profile.json": _json_bytes(input_profile),
        "metadata.json": _json_bytes(metadata),
        "source/main.py": _PAYLOAD.encode("utf-8"),
        "target/main.py": _PAYLOAD.encode("utf-8"),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buffer.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the fixed harmless remote acceptance capsule")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-os", choices=("windows", "linux", "macos"), default="windows")
    parser.add_argument("--target-os", choices=("windows", "linux", "macos"), default="linux")
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(build_capsule_bytes(args.source_os, args.target_os))
    print(json.dumps({"output": str(output), "safetyClassification": "harmless-acceptance-only"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
