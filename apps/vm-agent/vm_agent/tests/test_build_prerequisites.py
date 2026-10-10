"""Build-prerequisite preflight (C9/C10).

These pin the behaviour that matters operationally: a missing build shell must
be *reported* rather than silently papered over, and an environment fault must
not be laundered into a code defect.
"""
from pathlib import Path

import pytest

from vm_agent.app import build_prerequisites as bp


def _write(tmp_path: Path, name: str, text: str = "") -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# C9 - missing C# project file
# --------------------------------------------------------------------------


def test_csharp_without_project_file_reports_prerequisite_gap(tmp_path):
    _write(tmp_path, "Program.cs", "class P { static void Main() {} }")

    findings = bp.inspect_build_prerequisites(tmp_path, build_command="dotnet build")

    codes = [f.code for f in findings]
    assert bp.CSPROJ_MISSING in codes

    finding = next(f for f in findings if f.code == bp.CSPROJ_MISSING)
    assert finding.severity == "warning"
    # The message must tell the operator to record what the shell was hiding,
    # otherwise the gap gets silently absorbed into "it compiles now".
    assert "already absent" in finding.message
    assert finding.detail["csFiles"] == ["Program.cs"]


def test_csharp_with_project_file_reports_nothing(tmp_path):
    _write(tmp_path, "Program.cs", "class P {}")
    _write(tmp_path, "App.csproj", "<Project />")

    findings = bp.inspect_build_prerequisites(tmp_path, build_command="dotnet build")

    assert [f.code for f in findings] == []


def test_csharp_detected_by_inference_without_explicit_language(tmp_path):
    _write(tmp_path, "Program.cs", "class P {}")

    findings = bp.inspect_build_prerequisites(tmp_path)

    assert [f.code for f in findings] == [bp.CSPROJ_MISSING]


def test_non_csharp_tree_does_not_report_a_project_gap(tmp_path):
    _write(tmp_path, "main.py", "print(1)")

    findings = bp.inspect_build_prerequisites(tmp_path, build_command="python main.py")

    assert [f.code for f in findings] == []


# --------------------------------------------------------------------------
# C8 - Winsock link prerequisite
# --------------------------------------------------------------------------


def test_windows_winsock_without_link_library_is_an_error(tmp_path):
    _write(tmp_path, "net.c", '#include <winsock2.h>\nint main(void){return 0;}')

    findings = bp.inspect_build_prerequisites(
        tmp_path,
        build_command="gcc net.c -o net.exe",
        target_os="windows",
    )

    codes = [f.code for f in findings]
    assert bp.WINSOCK_LINK_MISSING in codes
    finding = next(f for f in findings if f.code == bp.WINSOCK_LINK_MISSING)
    assert finding.severity == "error"
    assert finding.detail["sourcesUsingWinsock"] == ["net.c"]


def test_windows_winsock_with_link_library_reports_nothing(tmp_path):
    _write(tmp_path, "net.c", '#include "winsock2.h"\nint main(void){return 0;}')

    findings = bp.inspect_build_prerequisites(
        tmp_path,
        build_command="gcc net.c -o net.exe -lws2_32",
        target_os="windows",
    )

    assert [f.code for f in findings] == []


def test_winsock_check_accepts_an_argv_style_build_command(tmp_path):
    _write(tmp_path, "net.c", '#include <winsock2.h>\nint main(void){return 0;}')

    findings = bp.inspect_build_prerequisites(
        tmp_path,
        build_command=["gcc", "net.c", "-o", "net.exe", "ws2_32.lib"],
        target_os="windows",
    )

    assert [f.code for f in findings] == []


def test_winsock_not_flagged_for_non_windows_target(tmp_path):
    _write(tmp_path, "net.c", '#include <winsock2.h>\nint main(void){return 0;}')

    findings = bp.inspect_build_prerequisites(
        tmp_path, build_command="gcc net.c", target_os="linux"
    )

    assert [f.code for f in findings] == []


# --------------------------------------------------------------------------
# C10 - Go toolchain and cache
# --------------------------------------------------------------------------


def test_go_toolchain_ahead_of_runner_is_reported(monkeypatch, tmp_path):
    _write(tmp_path, "main.go", "package main\nfunc main(){}")
    _write(tmp_path, "go.mod", "module x\n\ngo 1.27\n")
    monkeypatch.setattr(bp, "_runner_go_version", lambda: (1, 26, 4))
    monkeypatch.setattr(bp, "_go_cache_status", lambda: None)

    findings = bp.inspect_build_prerequisites(
        tmp_path, build_command="go build ./...", target_lang="go"
    )

    finding = next(
        f for f in findings if f.code == bp.GO_TOOLCHAIN_NEWER_THAN_RUNNER
    )
    assert finding.severity == "error"
    assert finding.detail["required"] == "1.27.0"
    assert finding.detail["runnerVersion"] == "1.26.4"
    # Must steer to environment attribution, not a code fix.
    assert "BLOCKED_ENV" in finding.message
    assert "semantics" in finding.message


def test_go_toolchain_satisfied_reports_nothing(monkeypatch, tmp_path):
    _write(tmp_path, "go.mod", "module x\n\ngo 1.26\n")
    monkeypatch.setattr(bp, "_runner_go_version", lambda: (1, 26, 4))
    monkeypatch.setattr(bp, "_go_cache_status", lambda: None)

    findings = bp.inspect_build_prerequisites(tmp_path, target_lang="go")

    assert [f.code for f in findings] == []


def test_go_toolchain_directive_is_honoured_over_go_directive(monkeypatch, tmp_path):
    _write(
        tmp_path,
        "go.mod",
        "module x\n\ngo 1.21\n\ntoolchain go1.27.1\n",
    )
    monkeypatch.setattr(bp, "_runner_go_version", lambda: (1, 26, 4))
    monkeypatch.setattr(bp, "_go_cache_status", lambda: None)

    findings = bp.inspect_build_prerequisites(tmp_path, target_lang="go")

    finding = next(
        f for f in findings if f.code == bp.GO_TOOLCHAIN_NEWER_THAN_RUNNER
    )
    assert finding.detail["required"] == "1.27.1"


def test_unknown_runner_go_version_is_never_reported_as_satisfied(
    monkeypatch, tmp_path
):
    _write(tmp_path, "go.mod", "module x\n\ngo 1.27\n")
    monkeypatch.setattr(bp, "_runner_go_version", lambda: None)
    monkeypatch.setattr(bp, "_go_cache_status", lambda: None)

    findings = bp.inspect_build_prerequisites(tmp_path, target_lang="go")

    codes = [f.code for f in findings]
    assert codes == [bp.GO_TOOLCHAIN_UNREADABLE]
    assert findings[0].detail["runnerVersion"] is None


def test_go_cache_pointing_at_a_file_is_reported_as_environment(
    monkeypatch, tmp_path
):
    """A real, reproducible failure mode: GOCACHE names a regular file.

    mkdir on that path raises, which is the same class of failure as the
    batch-01 "mkdir ... permission denied" incident. Using a file keeps the
    test meaningful on Windows too, where chmod does not enforce read-only.
    """
    _write(tmp_path, "go.mod", "module x\n\ngo 1.26\n")
    not_a_dir = _write(tmp_path, "gocache-file", "")
    monkeypatch.setattr(bp, "_runner_go_version", lambda: (1, 26, 4))
    monkeypatch.setenv("GOCACHE", str(not_a_dir))

    findings = bp.inspect_build_prerequisites(tmp_path, target_lang="go")

    finding = next(f for f in findings if f.code == bp.GO_CACHE_UNWRITABLE)
    assert finding.severity == "error"
    assert "BLOCKED_ENV" in finding.message
    assert "environment fault" in finding.message
    assert finding.detail["location"] == "GOCACHE"


def test_writable_go_cache_reports_no_cache_finding(monkeypatch, tmp_path):
    _write(tmp_path, "go.mod", "module x\n\ngo 1.26\n")
    cache_dir = tmp_path / "gocache"
    cache_dir.mkdir()
    monkeypatch.setattr(bp, "_runner_go_version", lambda: (1, 26, 4))
    monkeypatch.setenv("GOCACHE", str(cache_dir))

    findings = bp.inspect_build_prerequisites(tmp_path, target_lang="go")

    assert [f.code for f in findings] == []
    # Probe must clean up after itself.
    assert not (cache_dir / ".preflight-write-probe").exists()


def test_unreadable_go_mod_is_reported_not_ignored(tmp_path):
    path = tmp_path / "go.mod"
    path.write_bytes(b"\xff\xfe\x00bad")

    findings = bp.inspect_build_prerequisites(tmp_path, target_lang="go")

    assert [f.code for f in findings] == [bp.GO_TOOLCHAIN_UNREADABLE]


# --------------------------------------------------------------------------
# Safety properties
# --------------------------------------------------------------------------


def test_preflight_never_writes_into_the_workspace(tmp_path):
    _write(tmp_path, "Program.cs", "class P {}")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))

    bp.inspect_build_prerequisites(tmp_path, build_command="dotnet build")

    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert after == before


def test_empty_workspace_reports_nothing(tmp_path):
    assert bp.inspect_build_prerequisites(tmp_path) == []


def test_findings_serialise_to_plain_json_types(monkeypatch, tmp_path):
    import json

    _write(tmp_path, "Program.cs", "class P {}")

    findings = bp.inspect_build_prerequisites(tmp_path)

    # Must survive a JSON round-trip: these are embedded in job evidence.
    payload = json.dumps([f.to_dict() for f in findings])
    diagnostic = json.loads(payload)[0]
    assert diagnostic["code"] == bp.CSPROJ_MISSING
    # Must satisfy the evidence-bundle `diagnostic` schema: `dimension` is a
    # required key (null is permitted for build-level findings), and `detail`
    # must be an allowed property. Regression guard for the C# target
    # INFRA_ERROR ("'detail' was unexpected" / missing 'dimension').
    assert diagnostic["dimension"] is None
    assert isinstance(diagnostic["detail"], dict)
    assert set(diagnostic) == {"code", "severity", "dimension", "message", "detail"}
