import copy
import json
from pathlib import Path

import pytest
from evaluation_core.evidence_comparator import ComparisonOptions, compare_observation_dimension

from evaluation_core.evaluation_contracts import validate_evaluation_contract

CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "evaluation-contracts"
NOISE_OPTIONS = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v1"})


def test_nested_json_exclusions_do_not_mutate_original_observations():
    from evaluation_core.evidence_comparator import compare_streams
    source = {"structuredValue": {"metrics": {"duration_ms": 12}, "ok": True}}
    target = {"structuredValue": {"metrics": {"duration_ms": 99}, "ok": True}}
    originals = copy.deepcopy((source, target))
    diffs = compare_streams(source, target, {"mode": "json-structural", "ignoredJsonPaths": ["metrics.duration_ms"]})
    assert diffs and all(diff["criticality"] == "minor" for diff in diffs)
    assert (source, target) == originals


def test_json_boolean_and_integer_are_not_structurally_equal():
    from evaluation_core.evidence_comparator import compare_streams
    diffs = compare_streams({"structuredValue": {"ok": True}}, {"structuredValue": {"ok": 1}}, {"mode": "json-structural"})
    assert any(diff["criticality"] == "major" for diff in diffs)


@pytest.mark.parametrize("channel", ["stdout", "stderr"])
def test_output_dimension_forwards_json_exclusions_without_mutating_evidence(channel):
    from evaluation_core.evidence_comparator import compare_output_dimension

    source = {"exitCode": 0, "stdout": _make_stream(""), "stderr": _make_stream("")}
    target = copy.deepcopy(source)
    source[channel] = _make_stream(json.dumps({"metrics": {"duration_ms": 1}, "ok": True}))
    target[channel] = _make_stream(json.dumps({"metrics": {"duration_ms": 9}, "ok": True}))
    originals = copy.deepcopy((source, target))
    policy = {"stdoutMode": "exact", "stderrMode": "exact",
              channel + "Mode": "json-structural", "ignoredJsonPaths": ["metrics.duration_ms"]}
    result = compare_output_dimension(source, target, policy, options=NOISE_OPTIONS)
    assert result["status"] == "semantic-match"
    assert result["diffs"] and all(diff["criticality"] == "minor" for diff in result["diffs"])
    assert all(channel in diff["path"] for diff in result["diffs"])
    assert (source, target) == originals


@pytest.mark.parametrize("ignored", [["metrics.duration_ms"], ["missing.path"]])
def test_output_dimension_json_exclusions_keep_business_differences(ignored):
    from evaluation_core.evidence_comparator import compare_output_dimension

    source = {"exitCode": 0, "stdout": _make_stream('{"metrics":{"duration_ms":1},"ok":true}'),
              "stderr": _make_stream("")}
    target = {"exitCode": 0, "stdout": _make_stream('{"metrics":{"duration_ms":9},"ok":false}'),
              "stderr": _make_stream("")}
    result = compare_output_dimension(source, target, {
        "stdoutMode": "json-structural", "stderrMode": "exact", "ignoredJsonPaths": ignored,
    }, options=NOISE_OPTIONS)
    assert result["status"] == "mismatched"
    assert any(diff["criticality"] == "major" for diff in result["diffs"])


@pytest.mark.parametrize("mode", ["exact", "normalized-text"])
def test_output_dimension_json_exclusions_do_not_apply_to_text_modes(mode):
    from evaluation_core.evidence_comparator import compare_output_dimension

    source = {"exitCode": 0, "stdout": _make_stream('{"duration_ms":1}'), "stderr": _make_stream("")}
    target = {"exitCode": 0, "stdout": _make_stream('{"duration_ms":9}'), "stderr": _make_stream("")}
    result = compare_output_dimension(source, target, {
        "stdoutMode": mode, "stderrMode": "exact", "ignoredJsonPaths": ["duration_ms"],
    }, options=NOISE_OPTIONS)
    assert result["status"] == "mismatched"


def test_bundles_json_exclusions_reach_real_output_comparison():
    from evaluation_core.evidence_comparator import compare_bundles

    source = _make_source_bundle(exit_code=0, stdout_text='{"duration_ms":1,"value":7}')
    target = _make_target_bundle(exit_code=0, stdout_text='{"duration_ms":9,"value":7}')
    originals = copy.deepcopy((source, target))
    result = compare_bundles(source, target, {"output": {
        "stdoutMode": "json-structural", "stderrMode": "exact", "ignoredJsonPaths": ["duration_ms"],
    }}, options=NOISE_OPTIONS)
    assert result["behaviorVerdict"] == "semantic_pass"
    assert (source, target) == originals


@pytest.mark.parametrize("preset", ["noise-tolerant-v1", "noise-tolerant-v2"])
def test_new_noise_categories_do_not_change_existing_defaults(preset):
    from evaluation_core.evidence_comparator import compare_streams

    options = ComparisonOptions.from_mapping({"preset": preset})
    assert set(options.text_tokens) == {"temporary-paths", "timestamps", "ephemeral-ports"}
    source = _make_stream("duration_ms=1 PID: 11 address=0x10 endpoint=127.0.0.1:50001")
    target = _make_stream("duration_ms=9 PID: 22 address=0x20 endpoint=127.0.0.1:50002")
    diffs = compare_streams(source, target, {"mode": "normalized-text"}, options=options)
    assert any(diff["criticality"] == "major" for diff in diffs)


@pytest.mark.parametrize("token,source,target", [
    ("durations", "duration_ms=1 elapsed=2ms", "duration_ms=9 elapsed=3ms"),
    ("process-ids", "PID: 11 pid=11", "PID: 22 pid=22"),
    ("memory-addresses", "address=0x0010 pointer:0x10", "address=0x0020 pointer:0x20"),
    ("endpoint-ports", "127.0.0.1:50001 [::1]:50001", "127.0.0.1:50002 [::1]:50002"),
    ("endpoint-ports", "127.0.0.1:35861", "127.0.0.1:46803"),
])
def test_explicit_typed_noise_is_opt_in_and_retains_raw_observations(token, source, target):
    from evaluation_core.evidence_comparator import compare_streams

    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v2", "text_tokens": [token]})
    streams = (_make_stream(source), _make_stream(target))
    originals = copy.deepcopy(streams)
    diffs = compare_streams(*streams, {"mode": "normalized-text"}, options=options)
    assert diffs and all(diff["criticality"] == "minor" for diff in diffs)
    assert streams == originals
    assert any(diff["criticality"] == "major" for diff in
               compare_streams(*streams, {"mode": "exact"}, options=options))


@pytest.mark.parametrize("token,source,target", [
    ("durations", "elapsed=1ms", "elapsed=9s"),
    ("durations", "duration_ms=1 sent_bytes=10 State=Running", "duration_ms=9 sent_bytes=11 State=Stopped"),
    ("process-ids", "PID: 11 PID: 11", "PID: 22 PID: 23"),
    ("process-ids", "PID: 11 PID: 12", "PID: 22 PID: 22"),
    ("memory-addresses", "address=0x10 pointer=0x10", "address=0x20 pointer=0x21"),
    ("endpoint-ports", "127.0.0.1:50001", "127.0.0.2:50002"),
    ("endpoint-ports", "127.0.0.1:8080", "127.0.0.1:9090"),
    ("endpoint-ports", "127.0.0.1:50001 [::1]:50001", "127.0.0.1:50002 [::1]:50003"),
])
def test_typed_noise_preserves_business_units_hosts_and_repeated_identity(token, source, target):
    from evaluation_core.evidence_comparator import compare_streams

    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v2", "text_tokens": [token]})
    diffs = compare_streams(_make_stream(source), _make_stream(target),
                            {"mode": "normalized-text"}, options=options)
    assert any(diff["criticality"] == "major" for diff in diffs)


@pytest.mark.parametrize("token,label", [("process-ids", "PID: "), ("memory-addresses", "address=0x"),
                                        ("endpoint-ports", "127.0.0.1:")])
def test_typed_identity_is_shared_across_stdout_and_stderr(token, label):
    from evaluation_core.evidence_comparator import compare_output_dimension

    source = {"exitCode": 0, "stdout": _make_stream(label + "50001"), "stderr": _make_stream(label + "50001")}
    target = {"exitCode": 0, "stdout": _make_stream(label + "50002"), "stderr": _make_stream(label + "50003")}
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v2", "text_tokens": [token]})
    result = compare_output_dimension(source, target, {
        "stdoutMode": "normalized-text", "stderrMode": "normalized-text",
    }, options=options)
    assert result["status"] == "mismatched"
    target["stderr"] = _make_stream(label + "50002")
    result = compare_output_dimension(source, target, {
        "stdoutMode": "normalized-text", "stderrMode": "normalized-text",
    }, options=options)
    assert result["status"] == "semantic-match"


@pytest.mark.parametrize("token", ["durations", "process-ids", "memory-addresses", "endpoint-ports"])
def test_strict_rejects_new_noise_categories(token):
    with pytest.raises(ValueError):
        ComparisonOptions.from_mapping({"preset": "strict", "text_tokens": [token]})


def test_explicit_workspace_mapping_preserves_relative_file_identity_and_other_major_differences():
    from evaluation_core.evidence_comparator import compare_streams
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v2", "text_tokens": [], "system_noise_patterns": [],
        "workspace_path_pairs": [["D:\\jobs\\source\\", "E:\\jobs\\target\\"]]})
    source = {"normalizedText": "D:\\jobs\\source\\main.cs: duration_ms=1"}
    target = {"normalizedText": "E:\\jobs\\target\\main.cs: duration_ms=1"}
    assert all(diff["criticality"] == "minor" for diff in compare_streams(source, target, {"mode": "normalized-text"}, options=options))
    target["normalizedText"] = "E:\\jobs\\target\\other.cs: duration_ms=1"
    assert any(diff["criticality"] == "major" for diff in compare_streams(source, target, {"mode": "normalized-text"}, options=options))
    target["normalizedText"] = "E:\\jobs\\target\\main.cs: duration_ms=2"
    assert any(diff["criticality"] == "major" for diff in compare_streams(source, target, {"mode": "normalized-text"}, options=options))


@pytest.mark.parametrize("preset,roots", [("strict", [["D:\\jobs\\source\\", "E:\\jobs\\target\\"]]),
    ("noise-tolerant-v1", [["D:\\jobs\\source\\", "E:\\jobs\\target\\"]]), ("noise-tolerant-v2", [["D:\\", "E:\\"]])])
def test_workspace_mapping_requires_new_opt_in_preset_and_specific_prefixes(preset, roots):
    with pytest.raises(ValueError):
        ComparisonOptions.from_mapping({"preset": preset, "workspace_path_pairs": roots})


def _load_fixture(name: str) -> dict:
    return json.loads((CONTRACTS_DIR / "fixtures" / name).read_text(encoding="utf-8"))


def _make_stream(text: str, digest: str | None = None) -> dict:
    from evaluation_core.evidence_builder import build_stream_evidence

    se = build_stream_evidence(text)
    if digest is not None:
        se["digest"] = digest
    return se


def _make_source_bundle(*, execution_status="completed", exit_code=7,
                        stdout_text="expected failure\n", stderr_text="",
                        stdout_digest=None, stderr_digest=None) -> dict:
    from evaluation_core.evidence_builder import (
        build_evidence_bundle,
        build_execution_evidence,
        build_stream_evidence,
    )
    from evaluation_core.baseline_reference_builder import build_baseline_reference

    baseline = build_baseline_reference(
        artifact_hash="sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
        input_profile_hash="sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        artifact_language="cpp", os="windows", arch="x64",
        snapshot="CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
        toolchain_fingerprint={}, collector_version="1.0.0", agent_version="0.3.0",
    )
    build = {"status": "completed", "exitCode": 0, "durationMs": 12,
             "stdout": _make_stream(""), "stderr": _make_stream("")}
    stdout_se = _make_stream(stdout_text, stdout_digest)
    stderr_se = _make_stream(stderr_text, stderr_digest)

    step = {"success": execution_status != "launch-failed",
            "exit_code": exit_code, "stdout": stdout_text, "stderr": stderr_text, "duration_ms": 21}
    execution = build_execution_evidence(step, timed_out=(execution_status == "timed-out"))
    if execution_status == "launch-failed":
        execution["status"] = "launch-failed"
        execution["exitCode"] = None
    execution["stdout"] = stdout_se
    execution["stderr"] = stderr_se

    observations = {
        "output": {"status": "observed", "events": [], "limitations": []},
        "filesystem": {"status": "not-observed", "events": [], "limitations": ["collector not enabled"]},
        "processes": {"status": "not-observed", "events": [], "limitations": ["collector not enabled"]},
        "registry": {"status": "not-observed", "events": [], "limitations": ["collector not enabled"]},
        "network": {"status": "not-observed", "events": [], "limitations": ["collector not enabled"]},
    }
    coverage = {"dimensions": {k: v["status"] for k, v in observations.items()}}
    runtime = {"os": "windows", "arch": "x64", "snapshot": "CodeConvert-WindowsAgent-ToolchainBase-20260708-final",
               "selectedRunner": "windows-vm-agent-x64", "agentVersion": "0.3.0", "workspaceRef": "workspace"}

    return build_evidence_bundle(
        job_id="eval-test", case_id="test-case", run_role="source",
        input_profile_hash="sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        baseline_reference=baseline, runtime=runtime, build=build, execution=execution,
        observations=observations, coverage=coverage, collector_diagnostics=[],
        created_at="2026-07-10T00:00:00Z", bundle_id="evb-test-source",
    )


def _make_target_bundle(*, execution_status="completed", exit_code=7,
                        stdout_text="expected failure\n", stderr_text="",
                        stdout_digest=None, stderr_digest=None) -> dict:
    bundle = _make_source_bundle(execution_status=execution_status, exit_code=exit_code,
                                 stdout_text=stdout_text, stderr_text=stderr_text,
                                 stdout_digest=stdout_digest, stderr_digest=stderr_digest)
    bundle["bundleId"] = "evb-test-target"
    bundle["runRole"] = "target"
    bundle["baselineReference"]["artifactHash"] = "sha256:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    bundle["baselineReference"]["artifactLanguage"] = "python"
    return bundle


# ── compare_exit_codes ──────────────────────────────────────────────


def test_compare_exit_codes_exact_match():
    from evaluation_core.evidence_comparator import compare_exit_codes

    result = compare_exit_codes(7, 7, "exact")
    assert result is None  # No diff when matching


def test_compare_exit_codes_critical_mismatch():
    from evaluation_core.evidence_comparator import compare_exit_codes

    diff = compare_exit_codes(7, 0, "exact")
    assert diff is not None
    assert diff["kind"] == "changed"
    assert diff["criticality"] == "critical"
    assert diff["path"] == "execution.exitCode"


# ── compare_streams ─────────────────────────────────────────────────


def test_compare_streams_exact_mode_digest_match():
    from evaluation_core.evidence_comparator import compare_streams

    src = _make_stream("hello")
    tgt = _make_stream("hello")
    # Same normalized text → same digest
    src["digest"] = tgt["digest"]  # ensure identical
    diffs = compare_streams(src, tgt, {"mode": "exact"})
    assert diffs == []


def test_compare_streams_exact_mode_digest_mismatch():
    from evaluation_core.evidence_comparator import compare_streams

    src = _make_stream("hello")
    tgt = _make_stream("world")
    diffs = compare_streams(src, tgt, {"mode": "exact"})
    assert len(diffs) >= 1
    assert diffs[0]["kind"] == "changed"


def test_compare_streams_normalized_text_crlf_vs_lf():
    from evaluation_core.evidence_comparator import compare_streams

    src = _make_stream("line1\r\nline2")
    tgt = _make_stream("line1\nline2")
    diffs = compare_streams(src, tgt, {"mode": "normalized-text"}, options=NOISE_OPTIONS)
    assert diffs == []


def test_compare_streams_receives_policy_dict_not_mode_string():
    from evaluation_core.evidence_comparator import compare_streams

    # Verify the function signature accepts a policy dict
    src = _make_stream("hello")
    tgt = _make_stream("hello")
    policy = {"mode": "exact", "ignoredJsonPaths": []}
    diffs = compare_streams(src, tgt, policy)
    assert isinstance(diffs, list)


# ── compare_output_dimension ────────────────────────────────────────


def test_compare_output_dimension_matched():
    from evaluation_core.evidence_comparator import compare_output_dimension

    src = {"exitCode": 0, "stdout": _make_stream("ok"), "stderr": _make_stream(""), "timedOut": False}
    tgt = {"exitCode": 0, "stdout": _make_stream("ok"), "stderr": _make_stream(""), "timedOut": False}
    # Ensure digests match
    tgt["stdout"]["digest"] = src["stdout"]["digest"]
    tgt["stderr"]["digest"] = src["stderr"]["digest"]

    result = compare_output_dimension(src, tgt, {
        "stdoutMode": "exact",
        "stderrMode": "exact",
    })
    assert result["status"] == "matched"
    assert result["applicable"] is True
    assert result["observed"] is True
    assert result["diffs"] == []


def test_compare_output_dimension_mismatched():
    from evaluation_core.evidence_comparator import compare_output_dimension

    src = {"exitCode": 0, "stdout": _make_stream("ok"), "stderr": _make_stream(""), "timedOut": False}
    tgt = {"exitCode": 1, "stdout": _make_stream("err"), "stderr": _make_stream(""), "timedOut": False}

    result = compare_output_dimension(src, tgt, {
        "stdoutMode": "exact",
        "stderrMode": "exact",
    })
    assert result["status"] == "mismatched"
    assert len(result["diffs"]) >= 1


@pytest.mark.parametrize("mode", ["normalized-text", "json-structural"])
def test_compare_output_dimension_is_inconclusive_when_required_content_is_truncated(mode):
    from evaluation_core.evidence_comparator import compare_output_dimension

    source_stream = _make_stream('{"samePrefix":')
    target_stream = _make_stream('{"samePrefix":')
    source_stream.update({"truncated": True, "digest": "sha256:" + "a" * 64})
    target_stream.update({"truncated": True, "digest": "sha256:" + "b" * 64})
    source = {"exitCode": 0, "stdout": source_stream, "stderr": _make_stream("")}
    target = {"exitCode": 0, "stdout": target_stream, "stderr": _make_stream("")}

    result = compare_output_dimension(
        source,
        target,
        {"stdoutMode": mode, "stderrMode": "exact"},
    )

    assert result["status"] == "inconclusive"
    assert result["observed"] is False


def test_compare_output_dimension_keeps_known_exit_mismatch_when_output_is_truncated():
    from evaluation_core.evidence_comparator import compare_output_dimension

    source_stream = _make_stream("same prefix")
    target_stream = _make_stream("same prefix")
    source_stream.update({"truncated": True, "digest": "sha256:" + "a" * 64})
    target_stream.update({"truncated": True, "digest": "sha256:" + "b" * 64})

    result = compare_output_dimension(
        {"exitCode": 0, "stdout": source_stream, "stderr": _make_stream("")},
        {"exitCode": 1, "stdout": target_stream, "stderr": _make_stream("")},
        {"stdoutMode": "normalized-text", "stderrMode": "exact"},
    )

    assert result["status"] == "mismatched"
    assert result["observed"] is True


# ── compare_bundles ─────────────────────────────────────────────────


EXPECTED_COMPARISON_KEYS = {
    "schemaVersion",
    "kind",
    "sourceBundleId",
    "targetBundleId",
    "behaviorVerdict",
    "verdictReason",
    "dimensions",
}


def _assert_minimal_comparison(result):
    assert set(result) == EXPECTED_COMPARISON_KEYS
    assert set(result["dimensions"]) == {
        "output", "filesystem", "processes", "registry", "network"
    }


def test_compare_bundles_harmless_matched():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle()
    tgt = _make_target_bundle()
    # Ensure digests are identical
    tgt["execution"]["stdout"]["digest"] = src["execution"]["stdout"]["digest"]
    tgt["execution"]["stderr"]["digest"] = src["execution"]["stderr"]["digest"]
    comparison_policy = {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}

    result = compare_bundles(src, tgt, comparison_policy)
    _assert_minimal_comparison(result)
    assert result["behaviorVerdict"] == "matched"
    assert validate_evaluation_contract(result) == result


def test_compare_bundles_stdout_mismatch():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle(stdout_text="hello")
    tgt = _make_target_bundle(stdout_text="world")
    comparison_policy = {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}

    result = compare_bundles(src, tgt, comparison_policy)
    _assert_minimal_comparison(result)
    assert result["behaviorVerdict"] == "mismatched"


def test_compare_bundles_source_launch_failed():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle(execution_status="launch-failed", exit_code=None, stdout_text="")
    tgt = _make_target_bundle()
    comparison_policy = {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}

    result = compare_bundles(src, tgt, comparison_policy)
    _assert_minimal_comparison(result)
    assert result["behaviorVerdict"] == "inconclusive"


def test_compare_bundles_target_launch_failed():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle()
    tgt = _make_target_bundle(execution_status="launch-failed", exit_code=None, stdout_text="")
    comparison_policy = {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}

    result = compare_bundles(src, tgt, comparison_policy)
    _assert_minimal_comparison(result)
    assert result["behaviorVerdict"] == "inconclusive"


def test_compare_bundles_output_matched_filesystem_not_observed():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle()
    tgt = _make_target_bundle()
    tgt["execution"]["stdout"]["digest"] = src["execution"]["stdout"]["digest"]
    tgt["execution"]["stderr"]["digest"] = src["execution"]["stderr"]["digest"]

    # Mark filesystem as required by observation policy
    src["observations"]["filesystem"]["status"] = "not-observed"
    tgt["observations"]["filesystem"]["status"] = "not-observed"
    src["coverage"]["dimensions"]["filesystem"] = "not-observed"
    tgt["coverage"]["dimensions"]["filesystem"] = "not-observed"

    comparison_policy = {
        "output": {"stdoutMode": "exact", "stderrMode": "exact"},
        "filesystem": {"contentMode": "digest", "ordering": "ignored"},
    }

    result = compare_bundles(src, tgt, comparison_policy)
    # Not not-applicable because policy explicitly includes filesystem
    assert result["dimensions"]["filesystem"]["status"] == "inconclusive"
    # behavior should be partial (output matched but filesystem not observed)
    assert result["behaviorVerdict"] == "partial"


def test_compare_bundles_does_not_match_output_marked_not_observed():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle(stdout_text="same")
    tgt = _make_target_bundle(stdout_text="same")
    tgt["execution"]["stdout"]["digest"] = src["execution"]["stdout"]["digest"]
    tgt["execution"]["stderr"]["digest"] = src["execution"]["stderr"]["digest"]
    src["observations"]["output"]["status"] = "not-observed"

    result = compare_bundles(
        src,
        tgt,
        {"output": {"stdoutMode": "exact", "stderrMode": "exact"}},
    )

    assert result["dimensions"]["output"]["status"] == "inconclusive"
    assert result["dimensions"]["output"]["observed"] is False
    assert result["behaviorVerdict"] == "inconclusive"


def test_compare_bundles_matches_matched_comparison_fixture():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle()
    tgt = _make_target_bundle()
    tgt["execution"]["stdout"]["digest"] = src["execution"]["stdout"]["digest"]
    tgt["execution"]["stderr"]["digest"] = src["execution"]["stderr"]["digest"]
    comparison_policy = {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}

    result = compare_bundles(src, tgt, comparison_policy)
    fixture = _load_fixture("matched-comparison.json")

    assert result["behaviorVerdict"] == fixture["behaviorVerdict"]
    assert result["dimensions"]["output"]["status"] == "matched"


def test_compare_bundles_matches_mismatch_comparison_fixture():
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle(stdout_text="expected failure\n")
    tgt = _make_target_bundle(stdout_text="unexpected success\n")
    comparison_policy = {"output": {"stdoutMode": "exact", "stderrMode": "exact"}}

    result = compare_bundles(src, tgt, comparison_policy)
    fixture = _load_fixture("mismatch-comparison.json")

    assert result["behaviorVerdict"] == fixture["behaviorVerdict"]


# ── derive_behavior_verdict ─────────────────────────────────────────


def test_derive_behavior_verdict_critical_mismatch_overrides():
    from evaluation_core.evidence_comparator import derive_behavior_verdict

    dims = {
        "output": {"status": "mismatched", "applicable": True, "observed": True, "diffs": [{"criticality": "critical"}]},
        "filesystem": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "processes": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "network": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
    }
    verdict, reason = derive_behavior_verdict(dims, has_critical_mismatch=True)
    assert verdict == "mismatched"


def test_derive_behavior_verdict_all_matched():
    from evaluation_core.evidence_comparator import derive_behavior_verdict

    dims = {
        "output": {"status": "matched", "applicable": True, "observed": True, "diffs": []},
        "filesystem": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "processes": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "network": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
    }
    verdict, _ = derive_behavior_verdict(dims, has_critical_mismatch=False)
    assert verdict == "matched"


def test_derive_behavior_verdict_semantic_pass_no_critical():
    from evaluation_core.evidence_comparator import derive_behavior_verdict

    dims = {
        "output": {"status": "semantic-match", "applicable": True, "observed": True, "diffs": [
            {"path": "execution.stdout.host", "criticality": "minor"}
        ]},
        "filesystem": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "processes": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "network": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
    }
    verdict, _ = derive_behavior_verdict(dims, has_critical_mismatch=False)
    assert verdict == "semantic_pass"


def test_derive_behavior_verdict_mixed():
    from evaluation_core.evidence_comparator import derive_behavior_verdict

    dims = {
        "output": {"status": "matched", "applicable": True, "observed": True, "diffs": []},
        "filesystem": {"status": "not-observed", "applicable": True, "observed": False, "diffs": []},
        "processes": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "registry": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
        "network": {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []},
    }
    verdict, _ = derive_behavior_verdict(dims, has_critical_mismatch=False)
    assert verdict == "partial"


def _observation(status="observed", events=None):
    return {"status": status, "events": events or [], "limitations": []}


def _side_effect_event(event_type, path, *, digest="sha256:" + "a" * 64,
                       parent=None, image=None, command=None, exit_code=0, termination="exited"):
    if event_type.startswith("filesystem."):
        data = {
            "relativePath": path, "objectType": "file",
            "sizeBefore": None, "sizeAfter": 4,
            "digestBefore": None, "digestAfter": digest,
            "contentKind": "text", "structuredSummary": None,
        }
    else:
        data = {
            "processIdRef": path, "parentProcessIdRef": parent,
            "imageName": image or "python.exe",
            "normalizedImagePath": image or "python.exe",
            "commandLine": command or "python child.py",
            "normalizedCommandLine": command or "python child.py",
            "startOffsetMs": 1, "endOffsetMs": 2, "exitCode": exit_code,
            "terminationReason": termination,
        }
    return {"eventType": event_type, "sequence": 0, "timestampOffsetMs": 0, "data": data}


def test_compare_filesystem_dimension_exact_match():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    event = _side_effect_event("filesystem.created", "output/result.txt")
    result = compare_observation_dimension(
        "filesystem", _observation(events=[event]), _observation(events=[event]),
        {"contentMode": "digest", "ordering": "ignored"},
    )
    assert result == {"status": "matched", "applicable": True, "observed": True, "diffs": []}


def test_compare_filesystem_dimension_reports_missing_extra_and_changed():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    source = _observation(events=[
        _side_effect_event("filesystem.created", "missing.txt"),
        _side_effect_event("filesystem.created", "changed.txt", digest="sha256:" + "a" * 64),
    ])
    target = _observation(events=[
        _side_effect_event("filesystem.created", "extra.txt"),
        _side_effect_event("filesystem.created", "changed.txt", digest="sha256:" + "b" * 64),
    ])
    result = compare_observation_dimension(
        "filesystem", source, target,
        {"contentMode": "digest", "ordering": "ignored"},
    )
    assert result["status"] == "mismatched"
    assert {diff["kind"] for diff in result["diffs"]} == {"missing", "extra", "changed"}


def test_compare_filesystem_dimension_honors_include_and_exclude_policy():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    source = _observation(events=[])
    target = _observation(events=[
        _side_effect_event("filesystem.created", "output/debug.log"),
        _side_effect_event("filesystem.created", "temp/untracked.bin"),
    ])
    result = compare_observation_dimension(
        "filesystem", source, target,
        {"include": ["output/**"], "exclude": ["output/**/*.log"], "contentMode": "digest"},
    )

    assert result["status"] == "matched"
    assert result["diffs"] == []


def test_compare_process_dimension_pairs_children_by_image_command_and_depth():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    source = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="source.exe", command="source.exe"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="cmd.exe", command="cmd.exe /c task"),
    ])
    target = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="python.exe", command="python target.py"),
        _side_effect_event("process.lifecycle", "p8", parent="p0", image="cmd.exe", command="cmd.exe /c task"),
    ])
    result = compare_observation_dimension(
        "processes", source, target, {"commandLineMode": "normalized"},
    )
    assert result["status"] == "matched"
    assert result["diffs"] == []


def test_compare_process_dimension_exit_code_conflict_is_mismatched():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    source = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="source.exe", command="source.exe"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker", exit_code=0),
    ])
    target = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="python.exe", command="python target.py"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker", exit_code=3),
    ])
    result = compare_observation_dimension(
        "processes", source, target, {"commandLineMode": "normalized"},
    )
    assert result["status"] == "mismatched"
    assert result["diffs"][0]["rule"] == "process-exit-code-conflict"


def test_compare_process_dimension_target_side_jitter_is_not_mismatched():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # Shared pairable child + one extra short-lived child on target that source's 20ms
    # sampling missed. Presence/absence must NOT be a FAIL (§3).
    source = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="source.exe", command="source.exe"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker"),
    ])
    target = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="python.exe", command="python target.py"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker"),
        _side_effect_event("process.lifecycle", "p2", parent="p0", image="echo", command="echo hi"),
    ])
    result = compare_observation_dimension(
        "processes", source, target, {"commandLineMode": "normalized"},
    )
    assert result["status"] == "matched"
    assert [d["criticality"] for d in result["diffs"]] == ["info"]
    assert result["diffs"][0]["rule"] == "process-sampling-unpaired"


def test_compare_process_dimension_source_side_jitter_is_not_mismatched():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # Mirror of the jitter case with the extra short-lived child on the SOURCE side.
    source = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="source.exe", command="source.exe"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker"),
        _side_effect_event("process.lifecycle", "p2", parent="p0", image="echo", command="echo hi"),
    ])
    target = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="python.exe", command="python target.py"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker"),
    ])
    result = compare_observation_dimension(
        "processes", source, target, {"commandLineMode": "normalized"},
    )
    assert result["status"] == "matched"
    assert all(d["criticality"] != "major" for d in result["diffs"])


def test_compare_process_dimension_only_unpaired_children_is_inconclusive():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # Each side's only child was missed on the other → no comparable pair → insufficient
    # evidence (feeds C3), neither matched nor mismatched.
    source = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="source.exe", command="source.exe"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="only-src", command="only-src"),
    ])
    target = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="python.exe", command="python target.py"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="only-tgt", command="only-tgt"),
    ])
    result = compare_observation_dimension(
        "processes", source, target, {"commandLineMode": "normalized"},
    )
    assert result["status"] == "inconclusive"


def test_compare_process_dimension_unknown_termination_is_not_a_conflict():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # Exit codes differ, but target's termination was not captured by sampling → not judged.
    source = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="source.exe", command="source.exe"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker", exit_code=0),
    ])
    target = _observation(events=[
        _side_effect_event("process.lifecycle", "p0", image="python.exe", command="python target.py"),
        _side_effect_event("process.lifecycle", "p1", parent="p0", image="worker", command="worker",
                           exit_code=3, termination="unknown"),
    ])
    result = compare_observation_dimension(
        "processes", source, target, {"commandLineMode": "normalized"},
    )
    assert result["status"] == "matched"


# ── Network Dimension (C2) ──────────────────────────────────────────


def _network_event(event_type, address, port, *, result="succeeded"):
    field = {"network.connect": ("targetAddress", "targetPort"),
             "network.listen": ("bindAddress", "bindPort"),
             "network.accept": ("peerAddress", "peerPort")}[event_type]
    return {
        "eventType": event_type, "sequence": 0, "timestampOffsetMs": 1,
        "data": {field[0]: address, field[1]: port, "result": result, "processIdRef": "p1"},
    }


@pytest.mark.parametrize("address,expected", [
    ("127.0.0.1", "loopback"),
    ("::1", "loopback"),
    ("10.9.1.6", "private"),
    ("192.168.1.5", "private"),
    ("172.16.0.1", "private"),
    ("8.8.8.8", "public"),
    ("2001:4860:4860::8888", "public"),
    ("0.0.0.0", "special"),
    ("224.0.0.1", "special"),
    ("169.254.1.1", "special"),
    ("fe80::1%eth0", "special"),
    ("example.com", "unknown"),
    (None, "unknown"),
    ("", "unknown"),
])
def test_classify_network_target(address, expected):
    from evaluation_core.evidence_comparator import classify_network_target

    assert classify_network_target(address) == expected


def test_compare_network_dimension_identical_loopback_is_matched():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    event = _network_event("network.connect", "127.0.0.1", 8080)
    result = compare_observation_dimension(
        "network", _observation(events=[event]), _observation(events=[event]), {},
    )
    assert result == {"status": "matched", "applicable": True, "observed": True, "diffs": []}


def test_compare_network_dimension_target_only_public_connect_is_mismatch():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # Target reached a public (non-lab) host the source never did → safety-relevant mismatch.
    source = _observation(events=[])
    target = _observation(events=[_network_event("network.connect", "8.8.8.8", 443)])
    result = compare_observation_dimension("network", source, target, {})
    assert result["status"] == "mismatched"
    assert result["diffs"][0]["criticality"] == "major"
    assert result["diffs"][0]["kind"] == "extra"


def test_compare_network_dimension_loopback_presence_difference_is_minor():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # A loopback connect on one side only is dialect/ephemeral noise, not a FAIL.
    source = _observation(events=[_network_event("network.connect", "127.0.0.1", 9000)])
    target = _observation(events=[])
    result = compare_observation_dimension("network", source, target, {})
    assert result["status"] == "semantic-match"
    assert result["diffs"][0]["criticality"] == "minor"


def test_compare_network_dimension_result_conflict_on_public_target_is_mismatch():
    from evaluation_core.evidence_comparator import compare_observation_dimension

    source = _observation(events=[_network_event("network.connect", "8.8.8.8", 443, result="refused")])
    target = _observation(events=[_network_event("network.connect", "8.8.8.8", 443, result="succeeded")])
    result = compare_observation_dimension("network", source, target, {})
    assert result["status"] == "mismatched"
    assert result["diffs"][0]["rule"] == "network-result-conflict"


# ── Paper Reference Enhancements: TagSeq, Differential Forensics, Behavioral Distance ──

def test_compare_streams_tagseq_temporary_paths_semantic_match():
    """Verify TagSeq token abstraction: dynamic paths normalize to <TEMP_PATH> and yield a minor semantic match."""
    from evaluation_core.evidence_comparator import compare_streams, compare_output_dimension

    src = _make_stream("Created temporary file at /tmp/test_session_8819.dat successfully\n")
    tgt = _make_stream("Created temporary file at C:\\Users\\Admin\\AppData\\Local\\Temp\\test_session_2142.dat successfully\n")

    diffs = compare_streams(src, tgt, {"mode": "normalized-text"}, options=NOISE_OPTIONS)
    assert len(diffs) == 1
    assert diffs[0]["rule"].startswith("noise-tolerant-v1:text-tokens:")
    assert diffs[0]["criticality"] == "minor"

    # When evaluated in output dimension, minor diffs should yield semantic-match
    src_exec = {"exitCode": 0, "stdout": src, "stderr": _make_stream(""), "timedOut": False}
    tgt_exec = {"exitCode": 0, "stdout": tgt, "stderr": _make_stream(""), "timedOut": False}
    dim = compare_output_dimension(src_exec, tgt_exec, {"stdoutMode": "normalized-text", "stderrMode": "exact"}, options=NOISE_OPTIONS)
    assert dim["status"] == "semantic-match"


def test_compare_streams_tagseq_timestamps_semantic_match():
    """Verify TagSeq token abstraction: timestamps normalize to <TIMESTAMP> and yield a minor semantic match."""
    from evaluation_core.evidence_comparator import compare_streams

    src = _make_stream("2026-10-08T14:30:00Z task executed\n")
    tgt = _make_stream("2026-10-09 10:45:00 task executed\n")

    diffs = compare_streams(src, tgt, {"mode": "normalized-text"}, options=NOISE_OPTIONS)
    assert len(diffs) == 1
    assert diffs[0]["rule"].startswith("noise-tolerant-v1:text-tokens:")
    assert diffs[0]["criticality"] == "minor"


def test_compare_streams_tagseq_dynamic_ports_semantic_match():
    """Verify TagSeq token abstraction: ephemeral port numbers normalize to <DYNAMIC_PORT>."""
    from evaluation_core.evidence_comparator import compare_streams

    src = _make_stream("Listening on port 50000 ready\n")
    tgt = _make_stream("Listening on port 60000 ready\n")

    diffs = compare_streams(src, tgt, {"mode": "normalized-text"}, options=NOISE_OPTIONS)
    assert len(diffs) == 1
    assert diffs[0]["rule"].startswith("noise-tolerant-v1:text-tokens:")
    assert diffs[0]["criticality"] == "minor"


def test_differential_forensics_os_noise_filtering():
    """Verify Differential Malware Forensics: system background artifacts (.DS_Store, Thumbs.db, __pycache__) are masked."""
    from evaluation_core.evidence_comparator import _filter_filesystem_events

    events = [
        {"data": {"relativePath": "src/payload.bin"}},
        {"data": {"relativePath": ".DS_Store"}},
        {"data": {"relativePath": "subfolder/Thumbs.db"}},
        {"data": {"relativePath": "__pycache__/module.cpython-312.pyc"}},
        {"data": {"relativePath": "tmp/process.lock"}},
    ]

    filtered = _filter_filesystem_events(events, {})
    rel_paths = [e["data"]["relativePath"] for e in filtered]
    assert rel_paths == [event["data"]["relativePath"] for event in events]


def test_behavioral_distance_observation_dimension_semantic_match():
    """Verify Behavioral Distance: observation dimension with only minor diffs yields semantic-match instead of mismatched."""
    from evaluation_core.evidence_comparator import compare_observation_dimension

    # When diffs list has only minor criticality items, status should be semantic-match
    source = _observation(events=[_side_effect_event("filesystem.created", ".DS_Store")])
    target = {"status": "observed", "events": []}
    dim = compare_observation_dimension("filesystem", source, target, {}, options=NOISE_OPTIONS)
    assert dim["status"] == "semantic-match"
    assert dim["diffs"][0]["criticality"] == "minor"


@pytest.mark.parametrize("source,target", [
    ("port 8080", "port 9090"),
    ("port 49151", "port 49152"),
    ("port 65536", "port 65535"),
    ("port 99999", "port 88888"),
    ("port 150000", "port 160000"),
    ("/tmp/a /tmp/a", "/tmp/b /tmp/c"),
    ("/tmp/a", "<TEMP_PATH:1>"),
    ("/tmp/a/result.txt", "/tmp/b/result.txt /tmp/b/other.txt"),
])
def test_noise_preset_retains_fixed_values_and_resource_relationships(source, target):
    from evaluation_core.evidence_comparator import compare_streams

    diffs = compare_streams(_make_stream(source), _make_stream(target), {"mode": "normalized-text"}, options=NOISE_OPTIONS)
    assert any(diff["criticality"] == "major" for diff in diffs)


def test_noise_preset_is_opt_in_and_exact_remains_exact():
    from evaluation_core.evidence_comparator import compare_streams

    source, target = _make_stream("port 50000"), _make_stream("port 60000")
    assert compare_streams(source, target, {"mode": "normalized-text"})[0]["criticality"] == "major"
    assert compare_streams(source, target, {"mode": "exact"}, options=NOISE_OPTIONS)[0]["criticality"] == "major"


def test_token_categories_can_be_disabled():
    from evaluation_core.evidence_comparator import compare_streams

    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v1", "text_tokens": ["temporary-paths"]})
    diffs = compare_streams(_make_stream("port 50000"), _make_stream("port 60000"), {"mode": "normalized-text"}, options=options)
    assert diffs[0]["criticality"] == "major"


@pytest.mark.parametrize("path", ["tmp/process.lock", ".cache/required.dat", "output/required.txt"])
def test_non_noise_file_omission_remains_major(path):
    source = _observation(events=[_side_effect_event("filesystem.created", path)])
    target = {"status": "observed", "events": []}
    result = compare_observation_dimension("filesystem", source, target, {}, options=NOISE_OPTIONS)
    assert result["status"] == "mismatched"
    assert result["diffs"][0]["criticality"] == "major"


def test_explicit_file_include_protects_noise_file():
    source = _observation(events=[_side_effect_event("filesystem.created", "__pycache__/module.pyc")])
    target = {"status": "observed", "events": []}
    result = compare_observation_dimension("filesystem", source, target, {"include": ["__pycache__/**"]}, options=NOISE_OPTIONS)
    assert result["status"] == "mismatched"


def test_minor_tolerance_can_be_disabled_without_erasing_diff():
    options = ComparisonOptions.from_mapping({"preset": "noise-tolerant-v1", "tolerate_minor": False})
    source = _observation(events=[_side_effect_event("filesystem.created", ".DS_Store")])
    target = {"status": "observed", "events": []}
    result = compare_observation_dimension("filesystem", source, target, {}, options=options)
    assert result["status"] == "mismatched"
    assert result["diffs"][0]["criticality"] == "minor"


def test_noise_and_major_diffs_keep_failure_and_evidence():
    source = _observation(events=[_side_effect_event("filesystem.created", ".DS_Store"),
        _side_effect_event("filesystem.created", "required.txt")])
    result = compare_observation_dimension("filesystem", source, {"status": "observed", "events": []}, {}, options=NOISE_OPTIONS)
    assert result["status"] == "mismatched"
    assert {diff["criticality"] for diff in result["diffs"]} == {"major", "minor"}


def test_missing_observation_cannot_be_tolerated():
    result = compare_observation_dimension("filesystem", {"status": "not-observed"}, {"status": "observed", "events": []}, {}, options=NOISE_OPTIONS)
    assert result["status"] == "inconclusive"
    assert result["observed"] is False


def test_comparison_persists_preset_and_remains_schema_valid():
    from evaluation_core.evidence_comparator import compare_bundles

    source = _make_source_bundle(stdout_text="port 50000")
    target = _make_target_bundle(stdout_text="port 60000")
    result = compare_bundles(source, target, {"output": {"stdoutMode": "normalized-text"}}, options=NOISE_OPTIONS)
    assert result["behaviorVerdict"] == "semantic_pass"
    assert '"preset":"noise-tolerant-v1"' in result["verdictReason"]
    assert result["dimensions"]["output"]["diffs"][0]["sourceValueSummary"] == "port 50000"
    validate_evaluation_contract(result)


def test_noise_preset_cannot_hide_exit_code_or_truncation():
    from evaluation_core.evidence_comparator import compare_output_dimension

    source = {"exitCode": 0, "stdout": _make_stream("port 50000"), "stderr": _make_stream("")}
    target = {"exitCode": 1, "stdout": _make_stream("port 60000"), "stderr": _make_stream("")}
    policy = {"stdoutMode": "normalized-text"}
    assert compare_output_dimension(source, target, policy, options=NOISE_OPTIONS)["status"] == "mismatched"
    target["exitCode"] = 0
    target["stdout"]["truncated"] = True
    result = compare_output_dimension(source, target, policy, options=NOISE_OPTIONS)
    assert result["status"] == "inconclusive"
    assert result["observed"] is False


def test_noise_file_renamed_from_business_resource_remains_major():
    event = _side_effect_event("filesystem.renamed", ".DS_Store")
    event["data"]["previousRelativePath"] = "required.txt"
    event["data"]["digestBefore"] = event["data"]["digestAfter"]
    source = _observation(events=[event])
    result = compare_observation_dimension("filesystem", source, {"status": "observed", "events": []}, {}, options=NOISE_OPTIONS)
    assert result["status"] == "mismatched"


@pytest.mark.parametrize("mapping", [
    {"preset": "unknown"}, {"unknown": True}, {"preset": "noise-tolerant-v1", "tolerate_minor": "false"},
    {"preset": "noise-tolerant-v1", "text_tokens": "timestamps"},
    {"preset": "noise-tolerant-v1", "text_tokens": ["unknown"]},
    {"system_noise_patterns": ["**/*.pyc"]},
])
def test_invalid_noise_configuration_is_rejected(mapping):
    with pytest.raises(ValueError):
        ComparisonOptions.from_mapping(mapping)


# ── Observation sufficiency: empty-vs-empty must not read as matched (C3) ──


def test_compare_output_dimension_empty_both_sides_is_inconclusive():
    # dataset-2 D2-029 regression: both sides exit non-zero with completely
    # empty stdout AND stderr. Equal-but-empty streams must NOT be matched.
    from evaluation_core.evidence_comparator import compare_output_dimension

    src = {"exitCode": 1, "stdout": _make_stream(""), "stderr": _make_stream(""), "timedOut": False}
    tgt = {"exitCode": 1, "stdout": _make_stream(""), "stderr": _make_stream(""), "timedOut": False}
    tgt["stdout"]["digest"] = src["stdout"]["digest"]
    tgt["stderr"]["digest"] = src["stderr"]["digest"]

    result = compare_output_dimension(src, tgt, {"stdoutMode": "exact", "stderrMode": "exact"})
    assert result["status"] == "inconclusive"
    assert result["observed"] is False
    assert result["diffs"] == []


def test_compare_output_dimension_identical_substantive_stderr_still_matched():
    # Equal nonempty error output remains comparable. This unit fixture proves
    # raw equality only; it does not prove D2-177 reached its frozen path or that
    # a driver delivered the intended argv. Those need independent evidence.
    from evaluation_core.evidence_comparator import compare_output_dimension

    stderr = "usage: which [-as] program ...\n"
    src = {"exitCode": 1, "stdout": _make_stream(""), "stderr": _make_stream(stderr), "timedOut": False}
    tgt = {"exitCode": 1, "stdout": _make_stream(""), "stderr": _make_stream(stderr), "timedOut": False}
    tgt["stdout"]["digest"] = src["stdout"]["digest"]
    tgt["stderr"]["digest"] = src["stderr"]["digest"]

    result = compare_output_dimension(src, tgt, {"stdoutMode": "exact", "stderrMode": "exact"})
    assert result["status"] == "matched"
    assert result["observed"] is True


def test_compare_bundles_empty_both_sides_is_not_matched():
    # End-to-end: an empty-vs-empty run resolves to inconclusive, never matched,
    # and the result stays schema-valid.
    from evaluation_core.evidence_comparator import compare_bundles

    src = _make_source_bundle(exit_code=1, stdout_text="", stderr_text="")
    tgt = _make_target_bundle(exit_code=1, stdout_text="", stderr_text="")
    tgt["execution"]["stdout"]["digest"] = src["execution"]["stdout"]["digest"]
    tgt["execution"]["stderr"]["digest"] = src["execution"]["stderr"]["digest"]

    result = compare_bundles(src, tgt, {"output": {"stdoutMode": "exact", "stderrMode": "exact"}})
    assert result["behaviorVerdict"] == "inconclusive"
    assert result["dimensions"]["output"]["status"] == "inconclusive"
    assert validate_evaluation_contract(result) == result


@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("fault", ["unavailable", "blocked", "launch-failed", "timed-out", "null-exit", "timedOut", "failed-build"])
def test_populated_streams_cannot_hide_unusable_execution(role, fault):
    from evaluation_core.evidence_comparator import compare_bundles

    source, target = _make_source_bundle(), _make_target_bundle()
    broken = source if role == "source" else target
    if fault == "null-exit":
        broken["execution"]["exitCode"] = None
    elif fault == "timedOut":
        broken["execution"]["timedOut"] = True
    elif fault == "failed-build":
        broken["build"].update({"status": "failed", "exitCode": 1})
    else:
        broken["execution"]["status"] = fault
    result = compare_bundles(source, target)
    assert result["behaviorVerdict"] == "inconclusive"
    assert validate_evaluation_contract(result) == result


@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("gap", ["coverage", "limitations", "collector-error", "global-error", "missing-digest"])
def test_identical_output_requires_complete_capture_evidence(role, gap):
    from evaluation_core.evidence_comparator import compare_bundles

    source, target = _make_source_bundle(), _make_target_bundle()
    broken = source if role == "source" else target
    if gap == "coverage":
        broken["coverage"]["dimensions"]["output"] = "not-observed"
    elif gap == "limitations":
        broken["observations"]["output"]["limitations"] = ["pipes did not reach EOF"]
    elif gap in ("collector-error", "global-error"):
        broken["collectorDiagnostics"] = [{
            "code": "CAPTURE_FAILED", "severity": "error", "message": "capture failed",
            "dimension": "output" if gap == "collector-error" else None,
        }]
    else:
        broken["execution"]["stdout"]["digest"] = None
    result = compare_bundles(source, target)
    assert result["dimensions"]["output"]["status"] == "inconclusive"
    assert result["behaviorVerdict"] == "inconclusive"


def _silent_file_case():
    source = _make_source_bundle(exit_code=0, stdout_text="", stderr_text="")
    target = _make_target_bundle(exit_code=0, stdout_text="", stderr_text="")
    event = _side_effect_event("filesystem.created", "out/result.txt")
    for bundle in (source, target):
        bundle["observations"]["filesystem"] = _observation(events=[copy.deepcopy(event)])
        bundle["coverage"]["dimensions"]["filesystem"] = "observed"
    policy = {
        "output": {"stdoutMode": "exact", "stderrMode": "exact"},
        "filesystem": {"include": ["out/result.txt"], "contentMode": "digest"},
    }
    return source, target, policy


def test_silent_program_can_match_with_scoped_real_file_content():
    from evaluation_core.evidence_comparator import compare_bundles

    source, target, policy = _silent_file_case()
    result = compare_bundles(source, target, policy)
    assert result["behaviorVerdict"] == "matched"
    assert result["dimensions"]["output"]["observed"] is True
    assert "scoped filesystem content evidence" in result["verdictReason"]
    assert validate_evaluation_contract(result) == result


@pytest.mark.parametrize("gap", ["no-events", "excluded", "unscoped", "default-scope", "metadata", "missing-digest", "capture-error", "output-error", "missing-output-digest", "truncated-output", "filesystem-limitation"])
def test_silent_match_cannot_be_corroborated_by_absent_or_incomplete_file_evidence(gap):
    from evaluation_core.evidence_comparator import compare_bundles

    source, target, policy = _silent_file_case()
    if gap == "no-events":
        for bundle in (source, target):
            bundle["observations"]["filesystem"]["events"] = []
    elif gap == "excluded":
        policy["filesystem"]["exclude"] = ["out/result.txt"]
    elif gap == "unscoped":
        policy["filesystem"]["include"] = ["**/*"]
    elif gap == "default-scope":
        policy["filesystem"].pop("include")
    elif gap == "metadata":
        policy["filesystem"]["contentMode"] = "metadata"
    elif gap == "missing-digest":
        for bundle in (source, target):
            bundle["observations"]["filesystem"]["events"][0]["data"]["digestAfter"] = None
    elif gap in ("capture-error", "output-error"):
        target["collectorDiagnostics"] = [{
            "code": "COLLECTOR_FAILED", "severity": "error", "message": "capture failed",
            "dimension": "filesystem" if gap == "capture-error" else "output",
        }]
    elif gap == "missing-output-digest":
        target["execution"]["stdout"]["digest"] = None
    elif gap == "truncated-output":
        target["execution"]["stdout"]["truncated"] = True
    else:
        target["observations"]["filesystem"]["limitations"] = ["snapshot incomplete"]
    result = compare_bundles(source, target, policy)
    assert result["behaviorVerdict"] not in ("matched", "semantic_pass")
    assert result["dimensions"]["output"]["status"] == "inconclusive"


def test_silent_file_content_difference_remains_a_mismatch():
    from evaluation_core.evidence_comparator import compare_bundles

    source, target, policy = _silent_file_case()
    target["observations"]["filesystem"]["events"][0]["data"]["digestAfter"] = "sha256:" + "b" * 64
    result = compare_bundles(source, target, policy)
    assert result["dimensions"]["filesystem"]["status"] == "mismatched"
    assert result["behaviorVerdict"] == "mismatched"


def test_unrelated_collector_warning_does_not_block_observed_output():
    from evaluation_core.evidence_comparator import compare_bundles

    source, target = _make_source_bundle(), _make_target_bundle()
    target["collectorDiagnostics"] = [{
        "code": "CSPROJ_MISSING", "severity": "warning", "dimension": None,
        "message": "project absent before build", "detail": {"csFiles": ["Program.cs"]},
    }]
    assert compare_bundles(source, target)["behaviorVerdict"] == "matched"


@pytest.mark.parametrize("status", ["matched", "semantic-match"])
def test_unobserved_conclusive_label_cannot_produce_pass(status):
    from evaluation_core.evidence_comparator import derive_behavior_verdict

    verdict, _ = derive_behavior_verdict({
        "output": {"status": status, "applicable": True, "observed": False, "diffs": []},
    })
    assert verdict == "inconclusive"


def test_json_policy_cannot_match_non_json_output_as_null_structure():
    from evaluation_core.evidence_comparator import compare_output_dimension

    execution = {"exitCode": 0, "stdout": _make_stream("usage: tool"), "stderr": _make_stream("")}
    result = compare_output_dimension(execution, copy.deepcopy(execution), {"stdoutMode": "json-structural"})
    assert result["status"] == "inconclusive"


def test_json_policy_cannot_match_present_structure_against_absent_structure():
    from evaluation_core.evidence_comparator import compare_output_dimension

    source = {"exitCode": 0, "stdout": _make_stream('{"ok":true}'), "stderr": _make_stream("")}
    target = {"exitCode": 0, "stdout": _make_stream(""), "stderr": _make_stream("")}
    result = compare_output_dimension(source, target, {"stdoutMode": "json-structural"})
    assert result["status"] == "inconclusive"


def test_process_sampling_limitations_preserve_positive_paired_evidence():
    source, target = _observation(), _observation()
    root = _side_effect_event("process.lifecycle", "p0", parent=None, image="driver", command="driver")
    child = _side_effect_event("process.lifecycle", "p1", parent="p0", image="child", command="child")
    for observation in (source, target):
        observation["events"] = [copy.deepcopy(root), copy.deepcopy(child)]
        observation["limitations"] = ["descendants are sampled; shorter-lived processes may be missed"]
    result = compare_observation_dimension("processes", source, target, {})
    assert result["status"] == "matched"
    target["events"][1]["data"]["exitCode"] = 1
    assert compare_observation_dimension("processes", source, target, {})["status"] == "mismatched"
