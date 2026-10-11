import pytest

from remote_host_controller.app.models.runner import RunnerProfile
from remote_host_controller.app.services.runner_resolver import (
    RunnerResolutionError,
    build_role_requirements,
    normalize_arch,
    normalize_language,
    resolve_runner_assignments,
)


def _profile(runner_id, os_name, languages, priority=100, arch="x64"):
    return RunnerProfile(
        id=runner_id,
        backend="mock",
        os=os_name,
        arch=arch,
        supported_languages=languages,
        selection_priority=priority,
        supports_snapshot_rollback=True,
    )


def _requirements(source=None, target=None):
    manifest = {
        "source": source or {
            "os": "windows", "arch": "amd64", "artifactLanguage": "powershell",
            "runCommand": ["powershell"],
        },
        "target": target or {
            "os": "linux", "arch": "x86_64", "artifactLanguage": "python",
            "runCommand": ["python"],
        },
    }
    profile = {"observationPolicy": {"dimensions": ["output", "filesystem", "processes"]}}
    return build_role_requirements(manifest, profile)


def _ready(_runner_id):
    return {"state": "READY", "contaminated": False}


def test_source_preflight_does_not_require_any_target_runner():
    requirements = build_role_requirements({"kind": "codeconvert-source-preflight-manifest",
        "source": {"os": "linux", "arch": "x64", "artifactLanguage": "cpp"}}, {"observationPolicy": {"dimensions": []}})
    assignments = resolve_runner_assignments(requirements, [_profile("source-only", "linux", ["cpp"])], _ready)
    assert assignments.source.id == "source-only" and assignments.target is None
    assert assignments.strategy == "source-only"


def test_resolves_distinct_source_and_target_runners():
    assignments = resolve_runner_assignments(
        _requirements(),
        [
            _profile("windows-vm-agent-x64", "windows", ["powershell"]),
            _profile("linux-vm-agent-x64", "linux", ["python"]),
        ],
        _ready,
    )

    assert assignments.source.id == "windows-vm-agent-x64"
    assert assignments.target.id == "linux-vm-agent-x64"
    assert assignments.strategy == "dual-runner"


def test_resolves_macos_target_runner_via_darwin_alias():
    requirements = _requirements(
        source={"os": "linux", "arch": "x86_64", "artifactLanguage": "c", "runCommand": ["a"]},
        target={"os": "darwin", "arch": "arm64", "artifactLanguage": "cpp", "runCommand": ["b"]},
    )
    assignments = resolve_runner_assignments(
        requirements,
        [
            _profile("linux-vm-agent-x64", "linux", ["c"]),
            _profile("macos-vm-agent-arm64", "macos", ["cpp"], arch="arm64"),
        ],
        _ready,
    )

    assert assignments.source.id == "linux-vm-agent-x64"
    assert assignments.target.id == "macos-vm-agent-arm64"
    assert assignments.strategy == "dual-runner"


def test_prefers_shared_runner_then_selection_priority_and_id():
    requirements = _requirements(
        source={"os": "windows", "arch": "x64", "artifactLanguage": "cpp", "runCommand": ["a"]},
        target={"os": "windows", "arch": "x64", "artifactLanguage": "python", "runCommand": ["b"]},
    )
    assignments = resolve_runner_assignments(
        requirements,
        [
            _profile("z-runner", "windows", ["cpp", "python"], priority=10),
            _profile("a-runner", "windows", ["cpp", "python"], priority=10),
            _profile("source-only", "windows", ["cpp"], priority=1),
        ],
        _ready,
    )

    assert assignments.source.id == assignments.target.id == "a-runner"
    assert assignments.strategy == "same-runner"


def test_excludes_quarantined_and_contaminated_runners():
    states = {
        "bad-source": {"state": "QUARANTINED", "contaminated": True},
        "good-source": {"state": "READY", "contaminated": False},
        "target": {"state": "READY", "contaminated": False},
    }
    assignments = resolve_runner_assignments(
        _requirements(),
        [
            _profile("bad-source", "windows", ["powershell"], priority=1),
            _profile("good-source", "windows", ["powershell"], priority=100),
            _profile("target", "linux", ["python"]),
        ],
        states.__getitem__,
    )
    assert assignments.source.id == "good-source"


def test_unsupported_role_fails_before_returning_partial_assignment():
    with pytest.raises(RunnerResolutionError, match="target.*linux/x64.*python"):
        resolve_runner_assignments(
            _requirements(),
            [_profile("source", "windows", ["powershell"])],
            _ready,
        )


def test_runtime_aliases_are_closed_and_deterministic():
    assert normalize_arch("AMD64") == "x64"
    assert normalize_arch("aarch64") == "arm64"
    assert normalize_language("C#") == "dotnet"
    assert normalize_language("golang") == "go"
    with pytest.raises(ValueError, match="unsupported architecture"):
        normalize_arch("mystery-cpu")
