from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class FailureCode(StrEnum):
    CONTROLLER_UNAVAILABLE = "CONTROLLER_UNAVAILABLE"
    AGENT_UNAVAILABLE = "AGENT_UNAVAILABLE"
    CONTRACT_MISMATCH = "CONTRACT_MISMATCH"
    RUNTIME_UNAVAILABLE = "RUNTIME_UNAVAILABLE"
    INVALID_EVIDENCE = "INVALID_EVIDENCE"
    WORKFLOW_ERROR = "WORKFLOW_ERROR"
    CODE_RESULT = "CODE_RESULT"


@dataclass(frozen=True)
class StackFailure:
    code: FailureCode
    message: str
    owner: str
    phase: str
    retryable: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "owner": self.owner,
            "phase": self.phase,
            "retryable": self.retryable,
        }


_AGENT_FAILURE_ALIASES = {
    "AGENT_NOT_READY",
    "CLEANUP_ERROR",
    "CLEANUP_FAILED",
    "SNAPSHOT_NOT_FOUND",
    "SNAPSHOT_RESTORE_FAILED",
    "VMRUN_NOT_FOUND",
    "VMX_NOT_FOUND",
    "VM_START_FAILED",
    "VM_STOP_FAILED",
}


def classify_failure(error: BaseException, *, phase: str) -> StackFailure:
    raw_code = getattr(error, "code", None)
    retryable = bool(getattr(error, "retryable", False))
    if isinstance(raw_code, str):
        try:
            code = FailureCode(raw_code)
        except ValueError:
            code = FailureCode.AGENT_UNAVAILABLE
        return StackFailure(
            code=code,
            message=str(error),
            owner=_owner_for(code),
            phase=phase,
            retryable=retryable,
        )

    failure_type = getattr(error, "failure_type", None)
    if isinstance(failure_type, str):
        if failure_type in {code.value for code in FailureCode}:
            code = FailureCode(failure_type)
        elif failure_type in _AGENT_FAILURE_ALIASES or failure_type.startswith("VM_"):
            code = FailureCode.AGENT_UNAVAILABLE
        else:
            code = FailureCode.AGENT_UNAVAILABLE
        return StackFailure(
            code=code,
            message=str(error),
            owner=_owner_for(code),
            phase=phase,
            retryable=False,
        )

    error_name = type(error).__name__
    if error_name == "RunnerResolutionError":
        code = FailureCode.RUNTIME_UNAVAILABLE
    elif error_name in {"StagingIntegrityError", "InvalidJobTransition"}:
        code = FailureCode.WORKFLOW_ERROR
    elif error_name == "EvaluationContractError" or (
        isinstance(error, ValueError) and phase.startswith("COLLECTING_")
    ):
        code = FailureCode.INVALID_EVIDENCE
    else:
        code = FailureCode.WORKFLOW_ERROR
    return StackFailure(
        code=code,
        message=str(error),
        owner=_owner_for(code),
        phase=phase,
        retryable=False,
    )


def code_result_failure(
    *,
    code_verdict: str,
    behavior_verdict: str,
    message: str,
    phase: str,
) -> StackFailure | None:
    if code_verdict in {"passed", "semantic_pass"} and behavior_verdict in {
        "matched",
        "semantic_pass",
    }:
        return None
    return StackFailure(
        code=FailureCode.CODE_RESULT,
        message=message,
        owner="code",
        phase=phase,
        retryable=False,
    )


def failure_to_report(
    failure: StackFailure,
    *,
    category: str | None = None,
) -> dict[str, str]:
    return {
        "type": failure.code.value,
        "category": category or _report_category(failure.code),
        "reason": failure.message,
    }


def public_failure_code(value: str | None) -> FailureCode:
    if value:
        try:
            return FailureCode(value)
        except ValueError:
            pass
    if value in _AGENT_FAILURE_ALIASES or (value and value.startswith("VM_")):
        return FailureCode.AGENT_UNAVAILABLE
    return FailureCode.AGENT_UNAVAILABLE


def _owner_for(code: FailureCode) -> str:
    if code in {
        FailureCode.AGENT_UNAVAILABLE,
        FailureCode.CONTRACT_MISMATCH,
        FailureCode.INVALID_EVIDENCE,
    }:
        return "agent"
    if code == FailureCode.RUNTIME_UNAVAILABLE:
        return "runtime"
    if code == FailureCode.CODE_RESULT:
        return "code"
    return "controller"


def _report_category(code: FailureCode) -> str:
    if code == FailureCode.CODE_RESULT:
        return "code"
    if code == FailureCode.INVALID_EVIDENCE:
        return "evidence"
    if code == FailureCode.WORKFLOW_ERROR:
        return "policy"
    return "environment"
