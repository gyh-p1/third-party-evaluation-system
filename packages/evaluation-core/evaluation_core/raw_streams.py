"""Bounded original-byte transport in the existing extensible diagnostic envelope.

References are Controller-relative, not Agent URLs. Full rawArtifactRef is only
assigned for complete, untruncated streams. A retained prefix has a distinct
reference and digest and never impersonates a full stream.
"""
from __future__ import annotations

import base64
import hashlib
from typing import Any

MAX_RAW_STREAM_BYTES = 4 * 1024 * 1024
RAW_PHASES = ("build", "execution")
RAW_CHANNELS = ("stdout", "stderr")


def raw_reference(role: str, phase: str, channel: str, *, prefix: bool = False) -> str:
    if role not in ("source", "target") or phase not in RAW_PHASES or channel not in RAW_CHANNELS:
        raise ValueError("invalid raw stream identity")
    return f"evidence/{role}-{phase}-{channel}{'.prefix' if prefix else ''}.bin"


def attach_raw_streams(*, role: str, phase: str, raw: dict | None, step: dict,
                       diagnostics: list[dict]) -> None:
    if raw is None:
        return
    for channel in RAW_CHANNELS:
        content = raw.get(channel + "_raw")
        if not isinstance(content, bytes):
            continue  # Missing bytes cannot be reconstructed from decoded text.
        content = content[:MAX_RAW_STREAM_BYTES]
        stream = step[channel]
        complete = raw.get(channel + "_capture_complete") is True
        truncated = bool(raw.get(channel + "_truncated")) or len(content) != stream["sizeBytes"]
        full = complete and not truncated
        reference = raw_reference(role, phase, channel, prefix=not full)
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        if full and digest != stream["digest"]:
            raise ValueError("raw bytes differ from declared stream digest")
        if full:
            stream["rawArtifactRef"] = reference
        diagnostics.append({"code": "RAW_STREAM_CAPTURE", "severity": "info", "dimension": None,
            "message": "Original captured bytes; prefixes and incomplete pipes do not establish complete content.",
            "detail": {"version": "1.0", "phase": phase, "channel": channel, "artifactRef": reference,
                "contentBase64": base64.b64encode(content).decode("ascii"),
                "capturedDigest": digest, "capturedSizeBytes": len(content),
                "streamDigest": stream["digest"], "streamSizeBytes": stream["sizeBytes"],
                "captureComplete": complete, "truncated": truncated}})


def decode_raw_streams(bundle: dict[str, Any]) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    identities: set[tuple[str, str]] = set()
    for diagnostic in bundle.get("collectorDiagnostics", []):
        if diagnostic.get("code") != "RAW_STREAM_CAPTURE":
            continue
        detail = diagnostic.get("detail")
        fields = {"version", "phase", "channel", "artifactRef", "contentBase64", "capturedDigest",
                  "capturedSizeBytes", "streamDigest", "streamSizeBytes", "captureComplete", "truncated"}
        if not isinstance(detail, dict) or set(detail) != fields or detail["version"] != "1.0":
            raise ValueError("invalid raw stream envelope")
        phase, channel = detail["phase"], detail["channel"]
        if phase not in RAW_PHASES or channel not in RAW_CHANNELS or (phase, channel) in identities:
            raise ValueError("duplicate or invalid raw stream identity")
        identities.add((phase, channel))
        encoded = detail["contentBase64"]
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_RAW_STREAM_BYTES + 2) // 3):
            raise ValueError("raw stream exceeds transport bound")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("raw stream is not canonical base64") from exc
        if base64.b64encode(content).decode("ascii") != encoded or len(content) > MAX_RAW_STREAM_BYTES:
            raise ValueError("raw stream is not canonical bounded base64")
        stream = bundle[phase][channel]
        if (type(detail["capturedSizeBytes"]) is not int or detail["capturedSizeBytes"] != len(content)
                or detail["capturedDigest"] != "sha256:" + hashlib.sha256(content).hexdigest()
                or type(detail["streamSizeBytes"]) is not int or detail["streamSizeBytes"] != stream["sizeBytes"]
                or detail["streamDigest"] != stream["digest"] or len(content) > stream["sizeBytes"]
                or type(detail["captureComplete"]) is not bool or type(detail["truncated"]) is not bool):
            raise ValueError("raw stream digest/size/completeness mismatch")
        full = detail["captureComplete"] and not detail["truncated"]
        if (len(content) != stream["sizeBytes"] or stream["truncated"]) and not detail["truncated"]:
            raise ValueError("raw prefix truncation is not declared")
        reference = raw_reference(bundle["runRole"], phase, channel, prefix=not full)
        if detail["artifactRef"] != reference:
            raise ValueError("raw reference differs from exact stream identity")
        if full:
            if len(content) != stream["sizeBytes"] or detail["capturedDigest"] != stream["digest"] or stream["truncated"] or stream["rawArtifactRef"] != reference:
                raise ValueError("full raw stream is incomplete or mismatched")
        elif stream["rawArtifactRef"] is not None:
            raise ValueError("a prefix cannot be a full rawArtifactRef")
        result[reference] = content
    for phase in RAW_PHASES:
        for channel in RAW_CHANNELS:
            reference = bundle[phase][channel].get("rawArtifactRef")
            if reference is not None and reference not in result:
                raise ValueError("rawArtifactRef has no original byte envelope")
    return result


def verify_raw_capture_request(bundle: dict, manifest: dict) -> dict[str, bytes]:
    if manifest.get("captureRawOutput") is not True:
        if any(item.get("code") == "RAW_STREAM_CAPTURE" for item in bundle.get("collectorDiagnostics", [])):
            raise ValueError("raw capture was not frozen in the request")
        return {}  # Preserve legacy opaque references; do not fetch or certify them.
    records = decode_raw_streams(bundle)
    for phase in RAW_PHASES:
        step = bundle[phase]
        requested = bool(manifest.get("buildCommand") or manifest.get("buildValidation")) if phase == "build" else manifest.get("evaluationMode") != "build-only"
        started = type(step.get("exitCode")) is int or (
            phase == "execution" and step.get("timedOut") is True) or (
            phase == "build" and any(item.get("code") == "BUILD_TIMEOUT" for item in bundle.get("collectorDiagnostics", [])))
        if requested and started:
            for channel in RAW_CHANNELS:
                if not any(raw_reference(bundle["runRole"], phase, channel, prefix=prefix) in records for prefix in (False, True)):
                    raise ValueError("executed phase has no requested raw stream capture")
    return records
