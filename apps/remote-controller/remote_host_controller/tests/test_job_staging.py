import hashlib
import json
from pathlib import Path

import pytest


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _make_job_dir(tmp_path: Path) -> Path:
    job_dir = tmp_path / "eval-staging"
    (job_dir / "workdir" / "source").mkdir(parents=True)
    (job_dir / "workdir" / "target").mkdir(parents=True)
    (job_dir / "workdir" / "fixtures").mkdir(parents=True)
    (job_dir / "workdir" / "source" / "main.py").write_text(
        "print('source')\n", encoding="utf-8"
    )
    (job_dir / "workdir" / "target" / "main.py").write_text(
        "print('target')\n", encoding="utf-8"
    )
    (job_dir / "workdir" / "fixtures" / "input.txt").write_text(
        "fixture\n", encoding="utf-8"
    )
    _write_json(
        job_dir / "request.json",
        {"caseId": "safe-staging", "targetOs": "windows", "targetLang": "python"},
    )
    _write_json(job_dir / "comparison_manifest.json", {"caseId": "safe-staging"})
    _write_json(job_dir / "input_profile.json", {"kind": "codeconvert-input-profile"})
    _write_json(job_dir / "metadata.json", {"kind": "safe-test"})
    return job_dir


def test_staging_manifest_is_deterministic_sorted_and_atomically_persisted(tmp_path):
    from remote_host_controller.app.services.job_staging import (
        create_staging_manifest,
        load_staging_manifest,
        role_staging_hash,
    )

    job_dir = _make_job_dir(tmp_path)

    first = create_staging_manifest(job_dir)
    second = create_staging_manifest(job_dir)

    assert first == second == load_staging_manifest(job_dir)
    assert first["schemaVersion"] == "1.0"
    assert first["kind"] == "codeconvert-job-staging-manifest"
    assert first["files"] == sorted(first["files"], key=lambda item: item["path"])
    source_record = next(
        item for item in first["files"] if item["path"] == "workdir/source/main.py"
    )
    source_content = (job_dir / "workdir" / "source" / "main.py").read_bytes()
    assert source_record == {
        "path": "workdir/source/main.py",
        "sizeBytes": len(source_content),
        "sha256": f"sha256:{hashlib.sha256(source_content).hexdigest()}",
    }
    assert role_staging_hash(first, "source") == first["roles"]["source"]["artifactHash"]
    assert role_staging_hash(first, "target") == first["roles"]["target"]["artifactHash"]
    assert list(job_dir.glob(".staging-manifest.json.*.tmp")) == []


def test_verify_staging_manifest_detects_artifact_tampering(tmp_path):
    from remote_host_controller.app.services.job_staging import (
        StagingIntegrityError,
        create_staging_manifest,
        verify_staging_manifest,
    )

    job_dir = _make_job_dir(tmp_path)
    manifest = create_staging_manifest(job_dir)
    (job_dir / "workdir" / "source" / "main.py").write_text(
        "changed\n", encoding="utf-8"
    )

    with pytest.raises(StagingIntegrityError, match="staging manifest mismatch"):
        verify_staging_manifest(job_dir, manifest)


def test_agent_client_rejects_tampered_staging_before_http_post(tmp_path, monkeypatch):
    from remote_host_controller.app.services.agent_client import AgentClient
    from remote_host_controller.app.services.job_staging import (
        StagingIntegrityError,
        create_staging_manifest,
    )
    from remote_host_controller.tests.test_agent_client import _make_profile

    job_dir = _make_job_dir(tmp_path)
    _write_json(
        job_dir / "input_profile.json",
        {
            "schemaVersion": "1.0",
            "kind": "codeconvert-input-profile",
            "profileId": "safe-staging-test",
            "argv": [],
            "stdin": None,
            "environment": {},
            "workingDirectory": "workspace",
            "timeoutSeconds": 30,
            "fixtures": [],
            "observationPolicy": {"dimensions": ["output"]},
            "comparisonPolicy": {},
        },
    )
    create_staging_manifest(job_dir)
    (job_dir / "workdir" / "source" / "main.py").write_text(
        "tampered\n", encoding="utf-8"
    )
    post_calls = 0

    def forbidden_post(*args, **kwargs):
        nonlocal post_calls
        post_calls += 1
        raise AssertionError("HTTP POST must not run for tampered staging")

    monkeypatch.setattr(
        "remote_host_controller.app.services.agent_client.httpx.post", forbidden_post
    )

    with pytest.raises(StagingIntegrityError):
        AgentClient().run(
            job_id="eval-staging",
            case_id="safe-staging",
            job_dir=str(job_dir),
            manifest={"runCommand": ["python", "main.py"]},
            run_role="source",
            artifact_language="python",
            runner_profile=_make_profile(),
        )

    assert post_calls == 0
