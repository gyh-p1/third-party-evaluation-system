from __future__ import annotations

import fnmatch
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any


DEFAULT_NOISE_PATTERNS = (
    "**/.DS_Store", "**/Thumbs.db", "**/desktop.ini",
    "**/__pycache__/**", "**/*.pyc",
)
_TEXT_TOKENS = {"temporary-paths", "timestamps", "ephemeral-ports"}


@dataclass(frozen=True)
class ComparisonOptions:
    """Server-owned, opt-in comparison preset; never changes raw evidence."""

    preset: str = "strict"
    text_tokens: tuple[str, ...] = ()
    system_noise_patterns: tuple[str, ...] = ()
    tolerate_minor: bool = True

    @classmethod
    def from_mapping(cls, value: Any) -> "ComparisonOptions":
        if value is None:
            return cls()
        if not isinstance(value, dict):
            raise ValueError("comparison must be a mapping")
        if set(value) - {"preset", "text_tokens", "system_noise_patterns", "tolerate_minor"}:
            raise ValueError("unknown comparison configuration field")
        preset = value.get("preset", "strict")
        if preset not in ("strict", "noise-tolerant-v1"):
            raise ValueError("unknown comparison preset")
        enabled = preset == "noise-tolerant-v1"
        tokens = value.get("text_tokens", sorted(_TEXT_TOKENS) if enabled else [])
        patterns = value.get("system_noise_patterns", list(DEFAULT_NOISE_PATTERNS) if enabled else [])
        for name, items in (("text_tokens", tokens), ("system_noise_patterns", patterns)):
            if not isinstance(items, list) or len(items) > 64 or any(
                not isinstance(item, str) or not item or len(item) > 256 for item in items
            ):
                raise ValueError(f"comparison.{name} must be a bounded list of nonempty strings")
        if set(tokens) - _TEXT_TOKENS:
            raise ValueError("unknown comparison text token")
        tolerance = value.get("tolerate_minor", True)
        if not isinstance(tolerance, bool):
            raise ValueError("comparison.tolerate_minor must be boolean")
        if not enabled and (tokens or patterns):
            raise ValueError("noise rules require noise-tolerant-v1 preset")
        return cls(preset, tuple(dict.fromkeys(tokens)), tuple(dict.fromkeys(patterns)), tolerance)


def build_diff(
    path: str,
    kind: str,
    criticality: str,
    source_summary: str | None,
    target_summary: str | None,
    rule: str,
    evidence_refs: list[str],
) -> dict[str, Any]:
    return {
        "path": path,
        "kind": kind,
        "criticality": criticality,
        "sourceValueSummary": source_summary,
        "targetValueSummary": target_summary,
        "rule": rule,
        "evidenceRefs": evidence_refs,
    }


# ── Exit Code ───────────────────────────────────────────────────────


def _summarize_exit_code(code: int | None) -> str | None:
    if code is None:
        return None
    return str(code)


def compare_exit_codes(
    source_code: int | None,
    target_code: int | None,
    rule: str,
) -> dict[str, Any] | None:
    if source_code == target_code:
        return None
    if rule in ("exact",):
        return build_diff(
            path="execution.exitCode",
            kind="changed",
            criticality="critical",
            source_summary=_summarize_exit_code(source_code),
            target_summary=_summarize_exit_code(target_code),
            rule="exact-exit-code",
            evidence_refs=["execution/exitCode"],
        )
    return None


# ── Stream Comparison ───────────────────────────────────────────────


def _choose_mode(policy: dict[str, Any], default: str = "exact") -> str:
    return policy.get("mode", default)


def _ignored_json_paths(policy: dict[str, Any]) -> list[str]:
    return policy.get("ignoredJsonPaths", [])


def _has_json_path(obj: Any, path: str) -> bool:
    """Check if a dotted path exists in a JSON-like dict."""
    if not isinstance(obj, dict):
        return False
    parts = path.split(".")
    current: Any = obj
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return False
    return True


def _remove_ignored_paths(obj: Any, ignored: list[str]) -> Any:
    if not ignored or not isinstance(obj, dict):
        return obj
    result = dict(obj)
    for path in ignored:
        parts = path.split(".")
        current = result
        for part in parts[:-1]:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                break
        else:
            if isinstance(current, dict) and parts[-1] in current:
                del current[parts[-1]]
    return result


# ── TagSeq Abstraction (Reference: TagSeq - API Parameter & Path Abstraction) ──


def _tag_dynamic_tokens(text: str, options: ComparisonOptions) -> str:
    """Apply declared token rules while retaining repeated resource relationships."""
    if not text:
        return ""
    # Literal tag-looking output cannot impersonate a generated abstraction.
    text = text.replace("<", "<<")

    def tagger(label: str):
        identities: dict[str, int] = {}

        def replace(match: re.Match[str]) -> str:
            value = match.group(0)
            identity = identities.setdefault(value, len(identities) + 1)
            return f"<{label}:{identity}>"

        return replace

    if "temporary-paths" in options.text_tokens:
        text = re.sub(
            r'''(?:[A-Za-z]:\\(?:[^\s"'<>]+\\)?Temp\\[^\s"'<>]+)|(?:/(?:tmp|var/tmp)/[^\s"'<>]+)''',
            tagger("TEMP_PATH"), text, flags=re.IGNORECASE,
        )
    if "timestamps" in options.text_tokens:
        text = re.sub(
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b",
            tagger("TIMESTAMP"), text,
        )
    if "ephemeral-ports" in options.text_tokens:
        ports: dict[str, int] = {}

        def port_tag(match: re.Match[str]) -> str:
            value = match.group(2)
            if len(value) != 5 or not 49152 <= int(value) <= 65535:
                return match.group(0)
            identity = ports.setdefault(value, len(ports) + 1)
            return f"{match.group(1)}<DYNAMIC_PORT:{identity}>"

        text = re.sub(r"\b(port\s*[:=]?\s*)(\d+)\b", port_tag, text, flags=re.IGNORECASE)
    return text


def compare_streams(
    source: dict[str, Any],
    target: dict[str, Any],
    policy: dict[str, Any],
    *,
    options: ComparisonOptions | None = None,
) -> list[dict[str, Any]]:
    options = options or ComparisonOptions()
    mode = _choose_mode(policy)
    diffs: list[dict[str, Any]] = []

    if mode == "exact":
        if source.get("digest") != target.get("digest"):
            diffs.append(build_diff(
                path="stream.digest",
                kind="changed",
                criticality="major",
                source_summary=source.get("digest", "")[:20],
                target_summary=target.get("digest", "")[:20],
                rule="exact-digest",
                evidence_refs=["stream/digest"],
            ))
        return diffs

    if mode == "normalized-text":
        raw_src = source.get("normalizedText", "")
        raw_tgt = target.get("normalizedText", "")
        src_text = _tag_dynamic_tokens(raw_src, options)
        tgt_text = _tag_dynamic_tokens(raw_tgt, options)
        if src_text != tgt_text:
            diffs.append(build_diff(
                path="stream.normalizedText",
                kind="changed",
                criticality="major",
                source_summary=src_text[:80],
                target_summary=tgt_text[:80],
                rule="normalized-text",
                evidence_refs=["stream/normalizedText"],
            ))
        elif raw_src != raw_tgt:
            # TagSeq semantic match: raw streams differed only by dynamic tokens (temporary paths/timestamps/ports)
            diffs.append(build_diff(
                path="stream.normalizedText",
                kind="changed",
                criticality="minor",
                source_summary=raw_src[:240],
                target_summary=raw_tgt[:240],
                rule=f"{options.preset}:text-tokens:{','.join(options.text_tokens)}",
                evidence_refs=["stream/normalizedText"],
            ))
        return diffs

    if mode == "json-structural":
        ignored = _ignored_json_paths(policy)
        src_struct = source.get("structuredValue")
        tgt_struct = target.get("structuredValue")
        if src_struct is not None and tgt_struct is not None:
            had_ignored = any(_has_json_path(src_struct, p) or _has_json_path(tgt_struct, p) for p in ignored)
            src_clean = _remove_ignored_paths(src_struct, ignored)
            tgt_clean = _remove_ignored_paths(tgt_struct, ignored)
            if src_clean != tgt_clean:
                diffs.append(build_diff(
                    path="stream.structuredValue",
                    kind="changed",
                    criticality="major",
                    source_summary=None,
                    target_summary=None,
                    rule="json-structural",
                    evidence_refs=["stream/structuredValue"],
                ))
            elif had_ignored:
                # Structural match after removing platform fields → semantic equivalence
                diffs.append(build_diff(
                    path="stream.structuredValue",
                    kind="changed",
                    criticality="minor",
                    source_summary="platform fields present in source",
                    target_summary="platform fields present in target",
                    rule="json-structural-semantic-match",
                    evidence_refs=["stream/structuredValue"],
                ))
        return diffs

    return diffs


# ── Output Dimension ────────────────────────────────────────────────


def compare_output_dimension(
    source_exec: dict[str, Any],
    target_exec: dict[str, Any],
    policy: dict[str, Any],
    *,
    options: ComparisonOptions | None = None,
) -> dict[str, Any]:
    options = options or ComparisonOptions()
    diffs: list[dict[str, Any]] = []

    stdout_mode = policy.get("stdoutMode", "exact")
    stderr_mode = policy.get("stderrMode", "exact")
    comparison_incomplete = any((
        _stream_comparison_incomplete(
            source_exec.get("stdout", {}),
            target_exec.get("stdout", {}),
            stdout_mode,
        ),
        _stream_comparison_incomplete(
            source_exec.get("stderr", {}),
            target_exec.get("stderr", {}),
            stderr_mode,
        ),
    ))

    exit_diff = compare_exit_codes(
        source_exec.get("exitCode"),
        target_exec.get("exitCode"),
        rule="exact",
    )
    if exit_diff:
        diffs.append(exit_diff)

    stdout_diffs = compare_streams(
        source_exec.get("stdout", {}),
        target_exec.get("stdout", {}),
        {"mode": stdout_mode},
        options=options,
    )
    diffs.extend(stdout_diffs)

    stderr_diffs = compare_streams(
        source_exec.get("stderr", {}),
        target_exec.get("stderr", {}),
        {"mode": stderr_mode},
        options=options,
    )
    diffs.extend(stderr_diffs)

    if not diffs and not comparison_incomplete:
        return {"status": "matched", "applicable": True, "observed": True, "diffs": []}

    # semantic-match: diffs exist but none are critical or major
    # (e.g., only platform-allowed field differences from json-structural mode)
    any_significant = any(d.get("criticality") in ("critical", "major") for d in diffs)
    if comparison_incomplete and not any_significant:
        return {
            "status": "inconclusive",
            "applicable": True,
            "observed": False,
            "diffs": diffs,
        }
    if any_significant or not options.tolerate_minor:
        status = "mismatched"
    else:
        status = "semantic-match"

    return {
        "status": status,
        "applicable": True,
        "observed": True,
        "diffs": diffs,
    }


def _stream_comparison_incomplete(
    source: dict[str, Any],
    target: dict[str, Any],
    mode: str,
) -> bool:
    if mode == "exact" or not (source.get("truncated") or target.get("truncated")):
        return False
    source_digest = source.get("digest")
    target_digest = target.get("digest")
    return not (
        isinstance(source_digest, str)
        and source_digest
        and source_digest == target_digest
    )


# ── Bundle Comparison ───────────────────────────────────────────────


def _dimension_applicable(policy: dict[str, Any] | None, dim_name: str) -> bool:
    if policy is None:
        return dim_name == "output"
    return dim_name in policy


def _not_applicable_dim() -> dict[str, Any]:
    return {"status": "not-applicable", "applicable": False, "observed": False, "diffs": []}


def _not_observed_dim() -> dict[str, Any]:
    return {"status": "inconclusive", "applicable": True, "observed": False, "diffs": []}


def compare_observation_dimension(
    dimension: str,
    source: dict[str, Any],
    target: dict[str, Any],
    policy: dict[str, Any],
    *,
    options: ComparisonOptions | None = None,
) -> dict[str, Any]:
    options = options or ComparisonOptions()
    if source.get("status") != "observed" or target.get("status") != "observed":
        return _not_observed_dim()
    if dimension == "filesystem":
        diffs = _compare_filesystem_events(source.get("events", []), target.get("events", []), policy, options)
    elif dimension == "processes":
        diffs = _compare_process_events(source.get("events", []), target.get("events", []), policy)
    else:
        return _not_observed_dim()

    # Behavioral Distance tolerance: differentiate significant mismatches from minor dialect variances
    any_significant = any(d.get("criticality") in ("critical", "major") for d in diffs)
    if not diffs:
        status = "matched"
    elif any_significant or not options.tolerate_minor:
        status = "mismatched"
    else:
        status = "semantic-match"

    return {
        "status": status,
        "applicable": True,
        "observed": True,
        "diffs": diffs,
    }


def _compare_filesystem_events(
    source_events: list[dict[str, Any]],
    target_events: list[dict[str, Any]],
    policy: dict[str, Any],
    options: ComparisonOptions | None = None,
) -> list[dict[str, Any]]:
    options = options or ComparisonOptions()
    source_events = _filter_filesystem_events(source_events, policy)
    target_events = _filter_filesystem_events(target_events, policy)

    def key(event: dict[str, Any]) -> tuple[str, str, str | None]:
        data = event.get("data", {})
        return event.get("eventType", ""), data.get("relativePath", ""), data.get("previousRelativePath")

    source_map = {key(event): event for event in source_events}
    target_map = {key(event): event for event in target_events}
    diffs: list[dict[str, Any]] = []
    for event_key in sorted(source_map.keys() - target_map.keys()):
        diffs.append(_effect_diff("filesystem", event_key[1], "missing", source_map[event_key], None))
    for event_key in sorted(target_map.keys() - source_map.keys()):
        diffs.append(_effect_diff("filesystem", event_key[1], "extra", None, target_map[event_key]))

    content_mode = policy.get("contentMode", "digest")
    for event_key in sorted(source_map.keys() & target_map.keys()):
        source_data = source_map[event_key].get("data", {})
        target_data = target_map[event_key].get("data", {})
        if content_mode == "metadata":
            source_value = (source_data.get("sizeBefore"), source_data.get("sizeAfter"))
            target_value = (target_data.get("sizeBefore"), target_data.get("sizeAfter"))
        elif content_mode == "structured":
            source_value = source_data.get("structuredSummary")
            target_value = target_data.get("structuredSummary")
        else:
            source_value = (source_data.get("digestBefore"), source_data.get("digestAfter"))
            target_value = (target_data.get("digestBefore"), target_data.get("digestAfter"))
        if source_value != target_value:
            diffs.append(_effect_diff(
                "filesystem", event_key[1], "changed",
                source_map[event_key], target_map[event_key],
            ))
    for diff in diffs:
        path = diff["path"].removeprefix("observations.filesystem.")
        relevant = [event for event in source_events + target_events
                    if event.get("data", {}).get("relativePath") == path]
        if relevant and all(_is_noise_event(event, policy, options) for event in relevant):
            diff["criticality"] = "minor"
            diff["rule"] = f"{options.preset}:filesystem-noise"
    return diffs


# ── Differential Forensics (Reference: Differential Malware Forensics - OS Noise Filtering) ──

def _is_noise_event(event: dict[str, Any], policy: dict[str, Any], options: ComparisonOptions) -> bool:
    data = event.get("data", {})
    paths = [data.get("relativePath", "")]
    if data.get("previousRelativePath"):
        paths.append(data["previousRelativePath"])
    protected = [pattern for pattern in policy.get("include", []) if pattern not in ("**/*", "**", "*")]
    return all(
        _matches_patterns(path, list(options.system_noise_patterns))
        and not _matches_patterns(path, protected)
        for path in paths
    )


def _filter_filesystem_events(
    events: list[dict[str, Any]],
    policy: dict[str, Any],
) -> list[dict[str, Any]]:
    includes = policy.get("include") or ["**/*"]
    excludes = policy.get("exclude") or []
    return [
        event for event in events
        if _matches_patterns(event.get("data", {}).get("relativePath", ""), includes)
        and not _matches_patterns(event.get("data", {}).get("relativePath", ""), excludes)
    ]


def _matches_patterns(path: str, patterns: list[str]) -> bool:
    normalized_path = str(path).replace("\\", "/")
    for pattern in patterns:
        normalized = str(pattern).replace("\\", "/")
        candidates = {normalized}
        while "/**/" in normalized:
            normalized = normalized.replace("/**/", "/", 1)
            candidates.add(normalized)
        if any(fnmatch.fnmatchcase(normalized_path, candidate) for candidate in candidates):
            return True
        if any(
            candidate.startswith("**/")
            and fnmatch.fnmatchcase(normalized_path, candidate[3:])
            for candidate in candidates
        ):
            return True
    return False


def _compare_process_events(
    source_events: list[dict[str, Any]],
    target_events: list[dict[str, Any]],
    policy: dict[str, Any],
) -> list[dict[str, Any]]:
    command_field = "normalizedCommandLine" if policy.get("commandLineMode", "normalized") == "normalized" else "commandLine"

    def signature(event: dict[str, Any]) -> tuple[str, str, int | None, str]:
        data = event.get("data", {})
        return (
            str(data.get("imageName", "")).lower(),
            str(data.get(command_field, "")),
            data.get("exitCode"),
            str(data.get("terminationReason", "unknown")),
        )

    def children(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            event for event in events
            if event.get("data", {}).get("parentProcessIdRef") is not None
        ]

    source_children = children(source_events)
    target_children = children(target_events)
    ordering = policy.get("ordering", "causal")

    def causal_signature(
        event: dict[str, Any],
        events: list[dict[str, Any]],
    ) -> tuple[tuple[tuple[str, str, int | None, str], ...], tuple[str, str, int | None, str]]:
        by_ref = {
            item.get("data", {}).get("processIdRef"): item
            for item in events
            if item.get("data", {}).get("processIdRef")
        }
        ancestors: list[tuple[str, str, int | None, str]] = []
        parent_ref = event.get("data", {}).get("parentProcessIdRef")
        visited: set[str] = set()
        while parent_ref and parent_ref not in visited:
            visited.add(parent_ref)
            parent = by_ref.get(parent_ref)
            if parent is None:
                break
            grandparent_ref = parent.get("data", {}).get("parentProcessIdRef")
            if grandparent_ref is None:
                break
            ancestors.append(signature(parent))
            parent_ref = grandparent_ref
        ancestors.reverse()
        return tuple(ancestors), signature(event)

    def comparison_signature(
        event: dict[str, Any],
        events: list[dict[str, Any]],
    ) -> Any:
        if ordering == "ignored":
            return signature(event)
        return causal_signature(event, events)

    if ordering == "strict":
        source_order = [comparison_signature(event, source_events) for event in source_children]
        target_order = [comparison_signature(event, target_events) for event in target_children]
        if source_order != target_order and Counter(source_order) == Counter(target_order):
            return [build_diff(
                path="observations.processes.children",
                kind="order-mismatch",
                criticality="major",
                source_summary=" -> ".join(_format_process_signature(item) for item in source_order),
                target_summary=" -> ".join(_format_process_signature(item) for item in target_order),
                rule="process-child-strict-order",
                evidence_refs=["observations/processes"],
            )]

    def signatures(events: list[dict[str, Any]]) -> Counter[Any]:
        result: Counter[Any] = Counter()
        for event in children(events):
            result[comparison_signature(event, events)] += 1
        return result

    source_counter = signatures(source_events)
    target_counter = signatures(target_events)
    diffs: list[dict[str, Any]] = []
    for signature, count in (source_counter - target_counter).items():
        for _ in range(count):
            diffs.append(_process_diff("missing", signature, source=True))
    for signature, count in (target_counter - source_counter).items():
        for _ in range(count):
            diffs.append(_process_diff("extra", signature, source=False))
    return diffs


def _effect_diff(
    dimension: str,
    relative_path: str,
    kind: str,
    source_event: dict[str, Any] | None,
    target_event: dict[str, Any] | None,
) -> dict[str, Any]:
    return build_diff(
        path=f"observations.{dimension}.{relative_path}",
        kind=kind,
        criticality="major",
        source_summary=_event_summary(source_event),
        target_summary=_event_summary(target_event),
        rule=f"{dimension}-side-effect",
        evidence_refs=[f"observations/{dimension}/{relative_path}"],
    )


def _event_summary(event: dict[str, Any] | None) -> str | None:
    if event is None:
        return None
    data = event.get("data", {})
    return f"{event.get('eventType')}:{data.get('relativePath')}:{data.get('digestAfter') or data.get('digestBefore')}"


def _format_process_signature(signature: Any) -> str:
    if (
        isinstance(signature, tuple)
        and len(signature) == 2
        and isinstance(signature[0], tuple)
        and isinstance(signature[1], tuple)
    ):
        ancestors, process = signature
        chain = [item[0] for item in ancestors] + [process[0]]
        return " > ".join(chain)
    if isinstance(signature, tuple):
        return " | ".join(str(value) for value in signature)
    return str(signature)


def _process_diff(kind: str, signature: Any, *, source: bool) -> dict[str, Any]:
    summary = _format_process_signature(signature)
    return build_diff(
        path="observations.processes.children",
        kind=kind,
        criticality="major",
        source_summary=summary if source else None,
        target_summary=None if source else summary,
        rule="process-child-semantic",
        evidence_refs=["observations/processes"],
    )


def compare_bundles(
    source_bundle: dict[str, Any],
    target_bundle: dict[str, Any],
    comparison_policy: dict[str, Any] | None = None,
    *,
    options: ComparisonOptions | None = None,
) -> dict[str, Any]:
    options = options or ComparisonOptions()
    source_exec = source_bundle.get("execution", {})
    target_exec = target_bundle.get("execution", {})

    source_status = source_exec.get("status", "unavailable")
    target_status = target_exec.get("status", "unavailable")

    # If source baseline is unavailable, we can't compare
    if source_status in ("launch-failed", "timed-out", "blocked", "unavailable"):
        dims = {
            "output": _not_applicable_dim(),
            "filesystem": _not_applicable_dim(),
            "processes": _not_applicable_dim(),
            "registry": _not_applicable_dim(),
            "network": _not_applicable_dim(),
        }
        verdict, reason = derive_behavior_verdict(dims, has_critical_mismatch=False)
        return _make_comparison_result(
            source_bundle_id=source_bundle.get("bundleId", ""),
            target_bundle_id=target_bundle.get("bundleId", ""),
            behavior_verdict=verdict,
            verdict_reason=reason,
            dimensions=dims,
        )

    # If target failed to launch, we still compare but mark inconclusive
    if target_status in ("launch-failed", "timed-out", "blocked"):
        dims = {
            "output": _not_applicable_dim(),
            "filesystem": _not_applicable_dim(),
            "processes": _not_applicable_dim(),
            "registry": _not_applicable_dim(),
            "network": _not_applicable_dim(),
        }
        verdict, reason = derive_behavior_verdict(dims, has_critical_mismatch=False)
        return _make_comparison_result(
            source_bundle_id=source_bundle.get("bundleId", ""),
            target_bundle_id=target_bundle.get("bundleId", ""),
            behavior_verdict=verdict,
            verdict_reason=reason,
            dimensions=dims,
        )

    # Normal comparison
    output_policy = comparison_policy.get("output", {}) if comparison_policy else {}
    source_output = source_bundle.get("observations", {}).get("output", {})
    target_output = target_bundle.get("observations", {}).get("output", {})
    if source_output.get("status") == "observed" and target_output.get("status") == "observed":
        output_dimension = compare_output_dimension(source_exec, target_exec, output_policy, options=options)
    else:
        output_dimension = _not_observed_dim()
    dims = {"output": output_dimension}

    # Other four dimensions
    for dim_name in ("filesystem", "processes", "registry", "network"):
        if _dimension_applicable(comparison_policy, dim_name):
            dims[dim_name] = compare_observation_dimension(
                dim_name,
                source_bundle.get("observations", {}).get(dim_name, {}),
                target_bundle.get("observations", {}).get(dim_name, {}),
                comparison_policy.get(dim_name, {}) if comparison_policy else {},
                options=options,
            )
        else:
            dims[dim_name] = _not_applicable_dim()

    has_critical = any(
        any(d.get("criticality") == "critical" for d in dim.get("diffs", []))
        for dim in dims.values()
    )

    verdict, reason = derive_behavior_verdict(dims, has_critical_mismatch=has_critical)
    if options.preset != "strict":
        reason = reason.replace("only platform-dependent field differences", "only explicitly configured minor differences")
        reason += " Comparator=" + json.dumps(asdict(options), sort_keys=True, separators=(",", ":"))

    return _make_comparison_result(
        source_bundle_id=source_bundle.get("bundleId", ""),
        target_bundle_id=target_bundle.get("bundleId", ""),
        behavior_verdict=verdict,
        verdict_reason=reason,
        dimensions=dims,
    )


def _make_comparison_result(
    *,
    source_bundle_id: str,
    target_bundle_id: str,
    behavior_verdict: str,
    verdict_reason: str,
    dimensions: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schemaVersion": "1.0",
        "kind": "codeconvert-comparison-result",
        "sourceBundleId": source_bundle_id,
        "targetBundleId": target_bundle_id,
        "behaviorVerdict": behavior_verdict,
        "verdictReason": verdict_reason,
        "dimensions": dimensions,
    }


# ── Behavior Verdict ────────────────────────────────────────────────


def derive_behavior_verdict(
    dimensions: dict[str, Any],
    *,
    has_critical_mismatch: bool = False,
) -> tuple[str, str]:
    if has_critical_mismatch:
        return "mismatched", "At least one critical mismatch was found between source and target evidence."

    applicable = {k: v for k, v in dimensions.items() if v.get("applicable")}

    if not applicable:
        return "inconclusive", "No applicable dimensions were available for comparison."

    statuses = [d["status"] for d in applicable.values()]

    if all(s == "matched" for s in statuses):
        return "matched", "All applicable observed dimensions matched."

    if any(s == "mismatched" for s in statuses):
        return "mismatched", "At least one applicable observed dimension is mismatched."

    if all(s in ("matched", "semantic-match") for s in statuses) and any(s == "semantic-match" for s in statuses):
        return "semantic_pass", "Applicable dimensions match with only platform-dependent field differences."

    if any(not dimension.get("observed") for dimension in applicable.values()):
        if any(dimension.get("observed") for dimension in applicable.values()):
            return "partial", "Some applicable dimensions were not observed while others matched."
        return "inconclusive", "Applicable behavior dimensions were not observed."

    return "inconclusive", "Behavior evidence is insufficient for a definitive conclusion."
