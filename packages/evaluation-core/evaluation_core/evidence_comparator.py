from __future__ import annotations

import fnmatch
import copy
import ipaddress
import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any


DEFAULT_NOISE_PATTERNS = (
    "**/.DS_Store", "**/Thumbs.db", "**/desktop.ini",
    "**/__pycache__/**", "**/*.pyc",
)
_DEFAULT_TEXT_TOKENS = frozenset({"temporary-paths", "timestamps", "ephemeral-ports"})
_TEXT_TOKENS = _DEFAULT_TEXT_TOKENS | {"durations", "process-ids", "memory-addresses", "endpoint-ports"}


@dataclass(frozen=True)
class ComparisonOptions:
    """Server-owned, opt-in comparison preset; never changes raw evidence."""

    preset: str = "strict"
    text_tokens: tuple[str, ...] = ()
    system_noise_patterns: tuple[str, ...] = ()
    tolerate_minor: bool = True
    workspace_path_pairs: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_mapping(cls, value: Any) -> "ComparisonOptions":
        if value is None:
            return cls()
        if not isinstance(value, dict):
            raise ValueError("comparison must be a mapping")
        if set(value) - {"preset", "text_tokens", "system_noise_patterns", "tolerate_minor", "workspace_path_pairs"}:
            raise ValueError("unknown comparison configuration field")
        preset = value.get("preset", "strict")
        if preset not in ("strict", "noise-tolerant-v1", "noise-tolerant-v2", "noise-tolerant-v3"):
            raise ValueError("unknown comparison preset")
        enabled = preset != "strict"
        # Numeric range alone cannot prove a business endpoint is ephemeral.
        # Preserve legacy defaults, but require explicit opt-in in the new v3.
        default_tokens = _DEFAULT_TEXT_TOKENS - {"temporary-paths", "ephemeral-ports"} if preset == "noise-tolerant-v3" else _DEFAULT_TEXT_TOKENS
        tokens = value.get("text_tokens", sorted(default_tokens) if enabled else [])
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
        pairs = value.get("workspace_path_pairs", [])
        if not isinstance(pairs, list) or len(pairs) > 16:
            raise ValueError("workspace_path_pairs must be a bounded list")
        if pairs and preset not in ("noise-tolerant-v2", "noise-tolerant-v3"):
            raise ValueError("workspace path mapping requires explicit noise-tolerant-v2 or noise-tolerant-v3")
        if preset == "noise-tolerant-v3" and "temporary-paths" in tokens and not pairs:
            raise ValueError("v3 temporary-paths requires explicit workspace_path_pairs; whole-path masking is forbidden")
        roots = []
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("each workspace path pair requires source and target prefixes")
            for root in pair:
                if not isinstance(root, str) or len(root) > 512 or not root.endswith(("/", "\\")) or not re.match(r"^(?:[A-Za-z]:[\\/]|/)", root):
                    raise ValueError("workspace prefixes must be explicit absolute directory paths with a trailing separator")
                if len([part for part in re.split(r"[\\/]", root) if part]) < 3 or any(part == ".." for part in re.split(r"[\\/]", root)):
                    raise ValueError("workspace prefixes cannot map a filesystem root or parent traversal")
                roots.append(root)
        if len(set(roots)) != len(roots):
            raise ValueError("workspace prefixes must be unique")
        return cls(preset, tuple(dict.fromkeys(tokens)), tuple(dict.fromkeys(patterns)), tolerance, tuple(tuple(pair) for pair in pairs))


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
    result = copy.deepcopy(obj)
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


def _tag_dynamic_tokens(
    text: str,
    options: ComparisonOptions,
    *,
    typed_ids: dict[str, dict[str, int]] | None = None,
) -> str:
    """Apply declared token rules while retaining repeated resource relationships."""
    if not text:
        return ""
    if typed_ids is None:
        typed_ids = {}
    # Literal tag-looking output cannot impersonate a generated abstraction.
    text = text.replace("<", "<<")
    if options.workspace_path_pairs:
        roots = {root: f"<WORKSPACE_ROOT:{index}>" for index, pair in enumerate(options.workspace_path_pairs, 1) for root in pair}
        pattern = "|".join(re.escape(root) for root in sorted(roots, key=len, reverse=True))
        text = re.sub(pattern, lambda match: roots[match.group(0)] + "/", text)

    def tagger(label: str):
        identities: dict[str, int] = {}

        def replace(match: re.Match[str]) -> str:
            value = match.group(0)
            identity = identities.setdefault(value, len(identities) + 1)
            return f"<{label}:{identity}>"

        return replace

    # Explicit v2 workspace mappings protect the complete business suffix.
    # Applying the legacy whole-temp-path rule afterward would also swallow an
    # UNMATCHED (e.g. separator-less) path, concealing a conversion defect.
    # v1 remains unchanged for historical consumers; no old job is re-evaluated.
    if "temporary-paths" in options.text_tokens and not (
        options.preset == "noise-tolerant-v3" or (options.preset == "noise-tolerant-v2" and options.workspace_path_pairs)
    ):
        text = re.sub(
            r'''(?:[A-Za-z]:\\(?:[^\s"'<>]+\\)?Temp\\[^\s"'<>]+)|(?:/(?:tmp|var/tmp)/[^\s"'<>]+)''',
            tagger("TEMP_PATH"), text, flags=re.IGNORECASE,
        )
    if "timestamps" in options.text_tokens:
        text = re.sub(
            r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b",
            tagger("TIMESTAMP"), text,
        )
    if "ephemeral-ports" in options.text_tokens or "endpoint-ports" in options.text_tokens:
        ports: dict[str, int] = typed_ids.setdefault("ENDPOINT_PORT", {}) if "endpoint-ports" in options.text_tokens else {}

        def port_tag(match: re.Match[str]) -> str:
            value = match.group(2)
            minimum = 32768 if "endpoint-ports" in options.text_tokens else 49152
            if len(value) != 5 or not minimum <= int(value) <= 65535:
                return match.group(0)
            identity = ports.setdefault(value, len(ports) + 1)
            return f"{match.group(1)}<DYNAMIC_PORT:{identity}>"

        text = re.sub(r"\b(port\s*[:=]?\s*)(\d+)\b", port_tag, text, flags=re.IGNORECASE)

    # Additional categories are never preset defaults. Preserve the labels and
    # units; abstract only values whose meaning the submitted task has accepted.
    if "durations" in options.text_tokens:
        text = re.sub(
            r'''\b((?:duration(?:_ms)?|elapsed(?:_ms)?|scan_ms)\s*["']?\s*[:=]\s*["']?)(\d+(?:\.\d+)?)(?![\d.])(?=$|[^\w.]|(?:ns|us|ms|s)\b)''',
            lambda match: match.group(1) + "<DURATION>", text, flags=re.IGNORECASE,
        )

    def typed_value(label: str, base: int):
        identities = typed_ids.setdefault(label, {})

        def replace(match: re.Match[str]) -> str:
            value = str(int(match.group(2), base))
            identity = identities.setdefault(value, len(identities) + 1)
            return f"{match.group(1)}<{label}:{identity}>"

        return replace

    if "process-ids" in options.text_tokens:
        text = re.sub(
            r'''\b((?:pid|process[_ -]?id)\s*["']?\s*[:=]\s*["']?)(\d{1,20})\b''',
            typed_value("PROCESS_ID", 10), text, flags=re.IGNORECASE,
        )
    if "memory-addresses" in options.text_tokens:
        text = re.sub(
            r'''\b((?:address|addr|pointer)\s*["']?\s*[:=]\s*["']?)(0[xX][0-9a-fA-F]{1,32})\b''',
            typed_value("MEMORY_ADDRESS", 16), text, flags=re.IGNORECASE,
        )
    if "endpoint-ports" in options.text_tokens:
        endpoint_ids = typed_ids.setdefault("ENDPOINT_PORT", {})

        def endpoint_tag(match: re.Match[str]) -> str:
            host, port = match.group(1), match.group(2)
            if len(port) != 5 or not 32768 <= int(port) <= 65535:
                return match.group(0)
            if host.startswith("[") or re.fullmatch(r"[\d.]+", host):
                try:
                    ipaddress.ip_address(host.strip("[]"))
                except ValueError:
                    return match.group(0)
            identity = endpoint_ids.setdefault(port, len(endpoint_ids) + 1)
            return f"{host}:<DYNAMIC_PORT:{identity}>"

        text = re.sub(
            r"(?<![\w.-])(\[[A-Fa-f0-9:]+\]|localhost|(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+):(\d+)\b",
            endpoint_tag, text, flags=re.IGNORECASE,
        )
    return text


def compare_streams(
    source: dict[str, Any],
    target: dict[str, Any],
    policy: dict[str, Any],
    *,
    options: ComparisonOptions | None = None,
    source_typed_ids: dict[str, dict[str, int]] | None = None,
    target_typed_ids: dict[str, dict[str, int]] | None = None,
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
        src_text = _tag_dynamic_tokens(raw_src, options, typed_ids=source_typed_ids)
        tgt_text = _tag_dynamic_tokens(raw_tgt, options, typed_ids=target_typed_ids)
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
                rule=f"{options.preset}:text-tokens:{','.join(options.text_tokens)}" + (":workspace-prefix-pairs" if options.workspace_path_pairs else ""),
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
            from evaluation_core.functional_assessment import _json_equal
            if not _json_equal(src_clean, tgt_clean):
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

    if any(type(execution.get("exitCode")) is not int or execution.get("timedOut")
           or execution.get("status", "completed") != "completed"
           for execution in (source_exec, target_exec)):
        return _not_observed_dim()

    stdout_mode = policy.get("stdoutMode", "exact")
    stderr_mode = policy.get("stderrMode", "exact")
    source_typed_ids: dict[str, dict[str, int]] = {}
    target_typed_ids: dict[str, dict[str, int]] = {}
    if any(
        mode == "exact" and not _valid_digest(execution.get(channel, {}).get("digest"))
        for execution in (source_exec, target_exec)
        for channel, mode in (("stdout", stdout_mode), ("stderr", stderr_mode))
    ):
        return _not_observed_dim()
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
        {"mode": stdout_mode, "ignoredJsonPaths": _ignored_json_paths(policy)},
        options=options,
        source_typed_ids=source_typed_ids,
        target_typed_ids=target_typed_ids,
    )
    for diff in stdout_diffs:
        suffix = diff["path"].removeprefix("stream.")
        diff["path"] = "execution.stdout." + suffix
        diff["evidenceRefs"] = [
            f"{role}/execution/stdout/{ref.removeprefix('stream/')}"
            for role in ("source", "target") for ref in diff["evidenceRefs"]
        ]
    diffs.extend(stdout_diffs)

    stderr_diffs = compare_streams(
        source_exec.get("stderr", {}),
        target_exec.get("stderr", {}),
        {"mode": stderr_mode, "ignoredJsonPaths": _ignored_json_paths(policy)},
        options=options,
        source_typed_ids=source_typed_ids,
        target_typed_ids=target_typed_ids,
    )
    for diff in stderr_diffs:
        suffix = diff["path"].removeprefix("stream.")
        diff["path"] = "execution.stderr." + suffix
        diff["evidenceRefs"] = [
            f"{role}/execution/stderr/{ref.removeprefix('stream/')}"
            for role in ("source", "target") for ref in diff["evidenceRefs"]
        ]
    diffs.extend(stderr_diffs)

    if not diffs and not comparison_incomplete:
        if _output_is_degenerate(source_exec, target_exec):
            # Both sides produced no observable output at all (empty stdout and
            # stderr). Equal-but-empty streams compare equal trivially, but they
            # cannot corroborate a behavioural match — e.g. a driver that fed the
            # wrong argv so the program never ran — so this is insufficient to
            # declare `matched`.
            return {"status": "inconclusive", "applicable": True, "observed": False, "diffs": []}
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
    if mode == "json-structural" and (
        any(stream.get("structuredValue") is None for stream in (source, target))
        and not all(_stream_is_empty(stream) for stream in (source, target))
    ):
        return True
    if mode == "normalized-text" and any(not isinstance(stream.get("normalizedText"), str) for stream in (source, target)):
        return True
    if mode == "exact" or not (source.get("truncated") or target.get("truncated")):
        return False
    source_digest = source.get("digest")
    target_digest = target.get("digest")
    return not (
        isinstance(source_digest, str)
        and source_digest
        and source_digest == target_digest
    )


def _stream_is_empty(stream: dict[str, Any]) -> bool:
    if stream.get("normalizedText"):
        return False
    if stream.get("structuredValue") is not None:
        return False
    return not (stream.get("sizeBytes") or 0)


def _output_is_degenerate(
    source_exec: dict[str, Any],
    target_exec: dict[str, Any],
) -> bool:
    """True when neither side produced any observable stdout/stderr.

    Two empty streams trivially compare equal, which would otherwise be
    reported as ``matched``. Guarding against that observation-insufficiency
    stops an empty-vs-empty run from being mistaken for a verified behavioural
    match (the false-positive class seen in dataset-2 D2-029).
    """
    return all(
        _stream_is_empty(stream)
        for stream in (
            source_exec.get("stdout", {}),
            source_exec.get("stderr", {}),
            target_exec.get("stdout", {}),
            target_exec.get("stderr", {}),
        )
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
    # Process sampling has a documented limitation even when paired lifecycle
    # evidence is usable. Its comparator decides what those pairs can establish.
    if dimension != "processes" and (source.get("limitations") or target.get("limitations")):
        return _not_observed_dim()
    if dimension == "filesystem":
        if not _filesystem_content_available(source.get("events", []), policy) or not _filesystem_content_available(
            target.get("events", []), policy
        ):
            return _not_observed_dim()
        diffs = _compare_filesystem_events(source.get("events", []), target.get("events", []), policy, options)
    elif dimension == "processes":
        return _compare_process_dimension(source.get("events", []), target.get("events", []), policy)
    elif dimension == "network":
        diffs = _compare_network_events(source.get("events", []), target.get("events", []), policy)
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


def _valid_digest(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", value) is not None


def _filesystem_content_available(events: list[dict[str, Any]], policy: dict[str, Any]) -> bool:
    mode = policy.get("contentMode", "digest")
    for event in _filter_filesystem_events(events, policy):
        data = event.get("data", {})
        event_type = event.get("eventType")
        if event_type not in ("filesystem.created", "filesystem.deleted", "filesystem.modified", "filesystem.renamed"):
            return False
        if mode == "structured":
            if data.get("structuredSummary") is None:
                return False
            continue
        sides = ("After",) if event_type == "filesystem.created" else (
            ("Before",) if event_type == "filesystem.deleted" else ("Before", "After")
        )
        for side in sides:
            value = data.get(("size" if mode == "metadata" else "digest") + side)
            if mode == "metadata":
                if type(value) is not int or value < 0:
                    return False
            elif not _valid_digest(value):
                return False
    return True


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


def _process_depth(event: dict[str, Any], by_ref: dict[str, dict[str, Any]]) -> int:
    """Topology role: ancestor count up to the root; sampling ids carry no business meaning."""
    depth = 0
    parent_ref = event.get("data", {}).get("parentProcessIdRef")
    visited: set[str] = set()
    while parent_ref and parent_ref not in visited:
        visited.add(parent_ref)
        depth += 1
        parent = by_ref.get(parent_ref)
        if parent is None:
            break
        parent_ref = parent.get("data", {}).get("parentProcessIdRef")
    return depth


def _process_records(events: list[dict[str, Any]], command_field: str) -> list[dict[str, Any]]:
    by_ref = {
        e.get("data", {}).get("processIdRef"): e
        for e in events if e.get("data", {}).get("processIdRef")
    }
    records: list[dict[str, Any]] = []
    for event in events:
        data = event.get("data", {})
        if data.get("parentProcessIdRef") is None:
            continue  # root (driver) is identical both sides; not a behavioral child
        image = data.get("normalizedImagePath") or data.get("imageName") or ""
        command = data.get(command_field) or ""
        records.append({
            "key": (str(image).lower(), str(command), _process_depth(event, by_ref)),
            "exitCode": data.get("exitCode"),
            "termination": str(data.get("terminationReason", "unknown")),
        })
    return records


def _compare_process_dimension(
    source_events: list[dict[str, Any]],
    target_events: list[dict[str, Any]],
    policy: dict[str, Any],
) -> dict[str, Any]:
    # §4: processes reach `mismatched` only via a positive conflict (exit code) on a PAIRED
    # process. Presence/absence is sampling jitter (§3) in either direction, never a FAIL;
    # it is recorded as info and feeds observation sufficiency (C3/C4).
    command_field = ("normalizedCommandLine"
                     if policy.get("commandLineMode", "normalized") == "normalized" else "commandLine")
    src_by_key: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    tgt_by_key: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for record in _process_records(source_events, command_field):
        src_by_key[record["key"]].append(record)
    for record in _process_records(target_events, command_field):
        tgt_by_key[record["key"]].append(record)

    diffs: list[dict[str, Any]] = []
    paired = 0
    for key in set(src_by_key) | set(tgt_by_key):
        s_list, t_list = src_by_key.get(key, []), tgt_by_key.get(key, [])
        for s_rec, t_rec in zip(s_list, t_list):
            paired += 1
            if (s_rec["exitCode"] is not None and t_rec["exitCode"] is not None
                    and s_rec["termination"] != "unknown" and t_rec["termination"] != "unknown"
                    and s_rec["exitCode"] != t_rec["exitCode"]):
                diffs.append(build_diff(
                    path="observations.processes.children", kind="changed", criticality="major",
                    source_summary=f"{_format_process_key(key)} exit={s_rec['exitCode']}",
                    target_summary=f"{_format_process_key(key)} exit={t_rec['exitCode']}",
                    rule="process-exit-code-conflict", evidence_refs=["observations/processes"],
                ))
        for _ in s_list[len(t_list):]:
            diffs.append(_process_unpaired_diff(key, source=True))
        for _ in t_list[len(s_list):]:
            diffs.append(_process_unpaired_diff(key, source=False))

    if any(d["criticality"] == "major" for d in diffs):
        status = "mismatched"
    elif paired > 0:
        status = "matched"
    else:
        status = "inconclusive"  # observed processes but nothing comparable both sides (C3)
    return {"status": status, "applicable": True, "observed": True, "diffs": diffs}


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


def _format_process_key(key: tuple[str, str, int]) -> str:
    image, command, depth = key
    return f"{image} | {command} | depth={depth}"


def _process_unpaired_diff(key: Any, *, source: bool) -> dict[str, Any]:
    # Sampling jitter (§3): a child seen on one side only. Recorded as info — never a FAIL.
    summary = _format_process_key(key)
    return build_diff(
        path="observations.processes.children",
        kind="missing" if source else "extra",
        criticality="info",
        source_summary=summary if source else None,
        target_summary=None if source else summary,
        rule="process-sampling-unpaired",
        evidence_refs=["observations/processes"],
    )


# ── Network Dimension (C2) ──────────────────────────────────────────
#
# Target-address classification is the highest-value product of the network
# dimension: it answers the safety-boundary question "did this run touch a
# non-lab target?" automatically, and it is also what C7's isolation
# consistency check consumes. Collection only OBSERVES; it never initiates a
# connection, and observing loopback traffic does NOT prove the network was
# isolated (that is C7's attestation, not this).

_NETWORK_EVENT_FIELDS = {
    "network.connect": ("targetAddress", "targetPort"),
    "network.listen": ("bindAddress", "bindPort"),
    "network.accept": ("peerAddress", "peerPort"),
}


def classify_network_target(address: str | None) -> str:
    """Classify a network target for safety reasoning.

    Returns ``loopback`` / ``private`` / ``public`` / ``special`` / ``unknown``.
    A bare hostname that was not resolved to an IP is ``unknown`` — we never
    guess that an unresolved name is safe; the collector is expected to record
    the resolved address when one exists.
    """
    if not address:
        return "unknown"
    text = str(address).strip().strip("[]")
    if "%" in text:  # drop IPv6 zone id, e.g. fe80::1%eth0
        text = text.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return "unknown"
    if ip.is_loopback:
        return "loopback"
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved or ip.is_link_local:
        return "special"
    if ip.is_private:
        return "private"
    return "public"


def _network_records(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for event in events:
        event_type = event.get("eventType", "")
        fields = _NETWORK_EVENT_FIELDS.get(event_type)
        if fields is None:
            continue  # ignore event kinds this comparator does not model
        data = event.get("data", {})
        address = data.get(fields[0])
        port = data.get(fields[1])
        classification = classify_network_target(address)
        records.append({
            "key": (event_type, classification, port),
            "classification": classification,
            "address": address,
            "port": port,
            "result": str(data.get("result", "unknown")),
        })
    return records


def _network_diff(record: dict[str, Any], kind: str, *, source: bool) -> dict[str, Any]:
    event_type, classification, port = record["key"]
    # Reaching a PUBLIC (non-lab) target that the other side did not is a real,
    # safety-relevant behavioral difference; loopback/private/special variance is
    # treated as minor dialect/ephemeral noise.
    criticality = "major" if classification == "public" else "minor"
    summary = f"{event_type} {classification}:{record['address']}:{port} ({record['result']})"
    return build_diff(
        path=f"observations.network.{classification}",
        kind=kind,
        criticality=criticality,
        source_summary=summary if source else None,
        target_summary=None if source else summary,
        rule="network-side-effect",
        evidence_refs=["observations/network"],
    )


def _compare_network_events(
    source_events: list[dict[str, Any]],
    target_events: list[dict[str, Any]],
    policy: dict[str, Any],
) -> list[dict[str, Any]]:
    # Unlike processes, network effects are NOT sampled — presence/absence is a
    # real signal — so this uses set comparison keyed by (eventType, target
    # classification, port). Ephemeral source ports never appear in a connect
    # target, so they cannot create spurious diffs.
    src_by_key: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    tgt_by_key: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for record in _network_records(source_events):
        src_by_key[record["key"]].append(record)
    for record in _network_records(target_events):
        tgt_by_key[record["key"]].append(record)

    diffs: list[dict[str, Any]] = []
    for key in sorted(set(src_by_key) | set(tgt_by_key)):
        s_list, t_list = src_by_key.get(key, []), tgt_by_key.get(key, [])
        # A connect reached on both sides but with a differing result (succeeded
        # vs refused) is a positive behavioral conflict.
        for s_rec, t_rec in zip(s_list, t_list):
            if s_rec["result"] != t_rec["result"] and "unknown" not in (s_rec["result"], t_rec["result"]):
                _, classification, _port = key
                diffs.append(build_diff(
                    path=f"observations.network.{classification}",
                    kind="changed",
                    criticality="major" if classification == "public" else "minor",
                    source_summary=f"{key[0]} {classification} result={s_rec['result']}",
                    target_summary=f"{key[0]} {classification} result={t_rec['result']}",
                    rule="network-result-conflict",
                    evidence_refs=["observations/network"],
                ))
        for rec in s_list[len(t_list):]:
            diffs.append(_network_diff(rec, "missing", source=True))
        for rec in t_list[len(s_list):]:
            diffs.append(_network_diff(rec, "extra", source=False))
    return diffs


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

    # Both roles require a completed build and a terminated execution with a
    # real exit code. In particular, an unavailable target cannot compare equal
    # using stale or partially populated streams.
    if any(
        bundle.get("build", {}).get("status") != "completed"
        or type(bundle.get("build", {}).get("exitCode")) is not int
        or bundle["build"]["exitCode"] != 0
        or execution.get("status") != "completed"
        or type(execution.get("exitCode")) is not int
        or execution.get("timedOut")
        for bundle, execution in ((source_bundle, source_exec), (target_bundle, target_exec))
    ):
        dims = {
            "output": _not_applicable_dim(),
            "filesystem": _not_applicable_dim(),
            "processes": _not_applicable_dim(),
            "registry": _not_applicable_dim(),
            "network": _not_applicable_dim(),
        }
        verdict, reason = derive_behavior_verdict(dims, has_critical_mismatch=False)
        reason += " Comparator=" + json.dumps(asdict(options), sort_keys=True, separators=(",", ":"))
        return _make_comparison_result(
            source_bundle_id=source_bundle.get("bundleId", ""),
            target_bundle_id=target_bundle.get("bundleId", ""),
            behavior_verdict=verdict,
            verdict_reason=reason,
            dimensions=dims,
        )

    # Normal comparison
    output_policy = comparison_policy.get("output", {}) if comparison_policy else {}
    if _bundle_dimension_available(source_bundle, "output") and _bundle_dimension_available(target_bundle, "output"):
        output_dimension = compare_output_dimension(source_exec, target_exec, output_policy, options=options)
    else:
        output_dimension = _not_observed_dim()
    dims = {"output": output_dimension}

    # Other four dimensions
    for dim_name in ("filesystem", "processes", "registry", "network"):
        if _dimension_applicable(comparison_policy, dim_name):
            if not all(_bundle_dimension_available(bundle, dim_name) for bundle in (source_bundle, target_bundle)):
                dims[dim_name] = _not_observed_dim()
                continue
            dims[dim_name] = compare_observation_dimension(
                dim_name,
                source_bundle.get("observations", {}).get(dim_name, {}),
                target_bundle.get("observations", {}).get(dim_name, {}),
                comparison_policy.get(dim_name, {}) if comparison_policy else {},
                options=options,
            )
        else:
            dims[dim_name] = _not_applicable_dim()

    # Empty pipes alone remain insufficient. A completed capture may compare
    # silent output when both sides also have matching, explicitly scoped file
    # changes with real content digests. Never use default workspace/build noise.
    silent_corroborated = (
        output_dimension["status"] == "inconclusive"
        and not output_dimension["diffs"]
        and _output_is_degenerate(source_exec, target_exec)
        and all(
            stream.get("sizeBytes") == 0 and _valid_digest(stream.get("digest")) and not stream.get("truncated")
            for execution in (source_exec, target_exec)
            for stream in (execution.get("stdout", {}), execution.get("stderr", {}))
        )
        and all(_bundle_dimension_available(bundle, "output") for bundle in (source_bundle, target_bundle))
        and dims["filesystem"]["status"] == "matched"
        and _silent_filesystem_corroboration(source_bundle, target_bundle, comparison_policy or {}, options)
    )
    if silent_corroborated:
        dims["output"] = {"status": "matched", "applicable": True, "observed": True, "diffs": []}

    has_critical = any(
        any(d.get("criticality") == "critical" for d in dim.get("diffs", []))
        for dim in dims.values()
    )

    verdict, reason = derive_behavior_verdict(dims, has_critical_mismatch=has_critical)
    if silent_corroborated:
        reason += " Silent output was corroborated by scoped filesystem content evidence."
    if verdict in ("matched", "semantic_pass"):
        reason += " This comparison does not independently verify frozen path coverage or output provenance."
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


def _bundle_dimension_available(bundle: dict[str, Any], dimension: str) -> bool:
    observation = bundle.get("observations", {}).get(dimension, {})
    return (
        observation.get("status") == "observed"
        and bundle.get("coverage", {}).get("dimensions", {}).get(dimension) == "observed"
        and (dimension == "processes" or not observation.get("limitations"))
        and not any(
            diagnostic.get("severity") == "error" and diagnostic.get("dimension") in (None, dimension)
            for diagnostic in bundle.get("collectorDiagnostics", [])
        )
    )


def _silent_filesystem_corroboration(
    source: dict[str, Any], target: dict[str, Any], policy: dict[str, Any], options: ComparisonOptions,
) -> bool:
    filesystem_policy = policy.get("filesystem", {})
    includes = filesystem_policy.get("include", [])
    if not includes or any(pattern.replace("\\", "/") in ("*", "**", "**/*") for pattern in includes):
        return False
    if filesystem_policy.get("contentMode", "digest") != "digest":
        return False
    return all(
        any(not _is_noise_event(event, filesystem_policy, options) for event in _filter_filesystem_events(
            bundle.get("observations", {}).get("filesystem", {}).get("events", []), filesystem_policy
        ))
        for bundle in (source, target)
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

    all_observed = all(dimension.get("observed") for dimension in applicable.values())
    if all_observed and all(s == "matched" for s in statuses):
        return "matched", "All applicable observed dimensions matched."

    if any(s == "mismatched" for s in statuses):
        return "mismatched", "At least one applicable observed dimension is mismatched."

    if all_observed and all(s in ("matched", "semantic-match") for s in statuses) and any(s == "semantic-match" for s in statuses):
        return "semantic_pass", "Applicable dimensions match with only platform-dependent field differences."

    if any(not dimension.get("observed") for dimension in applicable.values()):
        if any(dimension.get("observed") for dimension in applicable.values()):
            return "partial", "Some applicable dimensions were not observed while others matched."
        return "inconclusive", "Applicable behavior dimensions were not observed."

    return "inconclusive", "Behavior evidence is insufficient for a definitive conclusion."
