from evaluation_core.evaluation_engine import derive_evaluation_verdict


def _bundle(*, build="completed", execution="completed"):
    return {
        "build": {"status": build, "exitCode": 0 if build == "completed" else 1},
        "execution": {
            "status": execution,
            "exitCode": 0 if execution == "completed" else None,
        },
    }


def _comparison(verdict="matched"):
    return {
        "behaviorVerdict": verdict,
        "verdictReason": f"behavior is {verdict}",
    }


def test_source_baseline_failure_is_inconclusive_and_blocked():
    result = derive_evaluation_verdict(
        _bundle(build="failed", execution="blocked"),
        None,
        None,
    )

    assert result == {
        "runVerdict": "blocked",
        "codeVerdict": "inconclusive",
        "verdictReason": "Source baseline build failed; target behavior cannot be evaluated.",
    }


def test_target_build_failure_is_code_failure_not_inconclusive():
    result = derive_evaluation_verdict(
        _bundle(),
        _bundle(build="failed", execution="blocked"),
        _comparison("inconclusive"),
    )

    assert result["runVerdict"] == "not-runnable"
    assert result["codeVerdict"] == "failed"
    assert "Target build failed" in result["verdictReason"]


def test_target_launch_failure_is_code_failure():
    result = derive_evaluation_verdict(
        _bundle(),
        _bundle(execution="launch-failed"),
        _comparison("inconclusive"),
    )

    assert result["runVerdict"] == "not-runnable"
    assert result["codeVerdict"] == "failed"


def test_partial_evidence_without_observed_mismatch_is_limited_pass():
    result = derive_evaluation_verdict(_bundle(), _bundle(), _comparison("partial"))

    assert result["runVerdict"] == "partial-runnable"
    assert result["codeVerdict"] == "limited-pass"


def test_behavior_match_is_passed_and_runnable():
    result = derive_evaluation_verdict(_bundle(), _bundle(), _comparison("matched"))

    assert result["runVerdict"] == "runnable"
    assert result["codeVerdict"] == "passed"


def test_behavior_mismatch_is_failed_even_when_target_executed():
    result = derive_evaluation_verdict(_bundle(), _bundle(), _comparison("mismatched"))

    assert result["runVerdict"] == "partial-runnable"
    assert result["codeVerdict"] == "failed"
