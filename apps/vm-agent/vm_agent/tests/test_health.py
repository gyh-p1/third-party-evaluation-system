from __future__ import annotations

from fastapi.testclient import TestClient

from evaluation_core.contract_manifest import build_contract_set_manifest
from vm_agent.app.capabilities import (
    SUPPORTED_EVIDENCE_DIMENSIONS,
    detect_agent_capabilities,
)
from vm_agent.app.main import create_app


def _fixed_detector(configured_languages):
    assert configured_languages == ("python",)
    return {
        "status": "detector-must-not-override-health",
        "os": "linux",
        "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": list(SUPPORTED_EVIDENCE_DIMENSIONS),
        "workspacesDir": "detector-must-not-expose-private-paths",
    }


def test_health_reports_only_stable_agent_identity_and_real_capabilities(tmp_path):
    client = TestClient(
        create_app(workspaces_dir=tmp_path, capability_detector=_fixed_detector)
    )

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    identity = payload.pop("implementationIdentity")
    assert identity["available"] is True
    assert set(identity["components"]) == {"vmAgent", "evaluationCore"}
    assert payload == {
        "status": "ok",
        "version": "1.0.0",
        "contractSetHash": build_contract_set_manifest()["contractSetHash"],
        "supportedEvaluationModes": ["build-and-run", "build-only"],
        "supportedAgentRunRequestVersions": ["1.0", "1.1", "1.2", "1.3"],
        "supportedRawStreamCaptureVersions": ["1.0"],
        "supportedBuildValidations": [],
        "supportedPowerShellParserInterpreters": [],
        "toolchainInventory": [],
        "offlineDependencyInventory": {"status": "not-configured", "catalogDigest": None, "entries": []},
        "os": "linux",
        "arch": "x64",
        "languages": ["python"],
        "supportedEvidenceDimensions": ["output", "filesystem", "processes"],
    }


def test_health_declares_only_configured_languages_with_available_toolchains(tmp_path):
    config = tmp_path / "agent.yaml"
    config.write_text(
        "server:\n  host: 127.0.0.1\n  port: 9000\n"
        "storage:\n  workspaces_dir: workspaces\n"
        "capabilities:\n  languages: [python, c, cpp, go, csharp, python]\n",
        encoding="utf-8",
    )
    available = {"python": "python", "gcc": "gcc", "g++": "g++", "dotnet": "dotnet"}

    def detector(configured_languages):
        return detect_agent_capabilities(
            configured_languages,
            system_name="Linux",
            machine_name="x86_64",
            which=available.get,
        )

    client = TestClient(create_app(config_path=config, capability_detector=detector))

    body = client.get("/health").json()
    assert body["languages"] == ["python", "c", "cpp", "dotnet"]
    assert "go" not in body["languages"]
    assert "workspacesDir" not in body
    assert "capabilities" not in body


def test_product_file_drift_requires_restart_before_new_run(tmp_path, monkeypatch):
    from vm_agent.tests.test_agent_run import _canonical_run_payload
    identity = {"available": True, "components": {"vmAgent": "before", "evaluationCore": "same"}}
    monkeypatch.setattr("evaluation_core.implementation_identity.implementation_identity", lambda *args: {**identity, "components": dict(identity["components"])})
    client = TestClient(create_app(workspaces_dir=tmp_path, capability_detector=_fixed_detector))
    identity["components"]["vmAgent"] = "after"
    health = client.get("/health").json()["implementationIdentity"]
    assert health["restartRequired"]
    assert health["components"]["vmAgent"] == "before"
    response = client.post("/run", json=_canonical_run_payload(job_id="drift", run_role="source"))
    assert response.status_code == 503
    assert response.json()["detail"]["error"] == "AGENT_IMPLEMENTATION_CHANGED_RESTART_REQUIRED"
    assert not (tmp_path / "drift").exists()


def test_linux_powershell_requires_pwsh():
    powershell_only = detect_agent_capabilities(
        ["powershell"],
        system_name="Linux",
        machine_name="amd64",
        which=lambda executable: executable if executable == "powershell" else None,
    )
    pwsh_available = detect_agent_capabilities(
        ["powershell"],
        system_name="Linux",
        machine_name="amd64",
        which=lambda executable: executable if executable == "pwsh" else None,
    )

    assert powershell_only["languages"] == []
    assert pwsh_available["languages"] == ["powershell"]


def test_windows_powershell_accepts_windows_powershell_or_pwsh():
    for executable in ("powershell", "pwsh"):
        capabilities = detect_agent_capabilities(
            ["powershell"],
            system_name="Windows",
            machine_name="AMD64",
            which=lambda candidate, available=executable: (
                candidate if candidate == available else None
            ),
        )
        assert capabilities["languages"] == ["powershell"]
        assert capabilities["os"] == "windows"
        assert capabilities["arch"] == "x64"


def test_java_requires_both_compiler_and_runtime():
    compiler_only = detect_agent_capabilities(
        ["java"],
        system_name="Linux",
        machine_name="x86_64",
        which=lambda executable: executable if executable == "javac" else None,
    )
    complete = detect_agent_capabilities(
        ["java"],
        system_name="Linux",
        machine_name="x86_64",
        which=lambda executable: executable,
    )

    assert compiler_only["languages"] == []
    assert complete["languages"] == ["java"]


def test_macos_normalizes_darwin_and_detects_clang_pwsh_toolchains():
    available = {"clang", "clang++", "pwsh", "go", "ruby", "python3"}
    capabilities = detect_agent_capabilities(
        ["c", "cpp", "powershell", "go", "ruby", "python"],
        system_name="Darwin",
        machine_name="arm64",
        which=lambda executable: executable if executable in available else None,
    )

    assert capabilities["os"] == "macos"
    assert capabilities["arch"] == "arm64"
    # c/cpp 经由 clang/clang++ 回退可用；powershell 仅 pwsh；顺序保持配置序。
    assert capabilities["languages"] == ["c", "cpp", "powershell", "go", "ruby", "python"]


def test_unknown_architecture_is_normalized_but_not_invented():
    capabilities = detect_agent_capabilities(
        ["python"],
        system_name="Plan9",
        machine_name="mips64",
        which=lambda executable: executable,
    )

    assert capabilities["os"] == "plan9"
    assert capabilities["arch"] == "mips64"
