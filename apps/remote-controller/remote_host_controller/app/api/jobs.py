from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response

import json

from remote_host_controller.app.services.job_service import (
    AdmissionBlockedError,
    ControllerBusyError,
    ControllerNotReadyError,
)

router = APIRouter()


def _job_service(request: Request):
    return request.app.state.job_service


@router.post("/jobs")
async def create_job(
    request: Request,
    file: UploadFile = File(...),
    case_id: str = Form(..., alias="caseId"),
    target_os: str = Form(..., alias="targetOs"),
    target_lang: str = Form(..., alias="targetLang"),
    classification: str = Form(..., alias="classification"),
    batch_authorization: str = Form(..., alias="batchAuthorization"),
    submission_id: str | None = Form(None, alias="submissionId"),
):
    if file.filename is None or not file.filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="comparison_capsule.zip is required")
    try:
        classification_json = json.loads(classification)
        batch_auth_json = json.loads(batch_authorization)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="classification and batchAuthorization must be valid JSON") from exc
    if not isinstance(classification_json, dict) or not isinstance(batch_auth_json, dict):
        raise HTTPException(status_code=400, detail="classification and batchAuthorization must be JSON objects")
    content = await file.read()
    try:
        result = _job_service(request).submit_comparison_capsule(
            capsule_bytes=content,
            case_id=case_id,
            target_os=target_os,
            target_lang=target_lang,
            classification=classification_json,
            batch_auth=batch_auth_json,
            submission_id=submission_id,
        )
        if result.get("jobStatus") == "QUEUED":
            return JSONResponse(status_code=202, content=result)
        return result
    except AdmissionBlockedError as exc:
        raise HTTPException(status_code=403, detail={
            "error": "admission_blocked",
            "blockingReason": exc.blocking_reason,
            "reason": exc.reason,
            "action": exc.action,
            "details": exc.details,
            "serverTimeUtc": exc.server_time_utc,
        }) from exc
    except ControllerBusyError as exc:
        raise HTTPException(status_code=409, detail={"error": "controller_busy", "jobCreated": False,
            "action": "inspect blockingJobs; wait for live execution or ask the platform operator to recover retained blockers",
            "blockingJobs": _job_service(request).maintenance.blockers(), "retryAfterSeconds": None}) from exc
    except ControllerNotReadyError as exc:
        raise HTTPException(status_code=503, detail="controller_not_ready") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/source-preflights")
async def create_source_preflight(
    request: Request, file: UploadFile = File(...),
    case_id: str = Form(..., alias="caseId"), source_os: str = Form(..., alias="sourceOs"),
    source_lang: str = Form(..., alias="sourceLang"), classification: str = Form(...),
    batch_authorization: str = Form(..., alias="batchAuthorization"),
    submission_id: str | None = Form(None, alias="submissionId"),
):
    if file.filename is None or not file.filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="source_preflight_capsule.zip is required")
    try:
        classification_json, batch_auth_json = json.loads(classification), json.loads(batch_authorization)
        if not isinstance(classification_json, dict) or not isinstance(batch_auth_json, dict):
            raise ValueError("classification and batchAuthorization must be JSON objects")
        result = _job_service(request).submit_comparison_capsule(
            capsule_bytes=await file.read(), case_id=case_id, target_os=source_os, target_lang=source_lang,
            classification=classification_json, batch_auth=batch_auth_json, source_preflight=True,
            submission_id=submission_id,
        )
        return JSONResponse(status_code=202 if result.get("jobStatus") == "QUEUED" else 200, content=result)
    except AdmissionBlockedError as exc:
        raise HTTPException(status_code=403, detail={"error": "admission_blocked", "blockingReason": exc.blocking_reason,
            "reason": exc.reason, "action": exc.action, "details": exc.details,
            "serverTimeUtc": exc.server_time_utc}) from exc
    except ControllerBusyError as exc:
        raise HTTPException(status_code=409, detail={"error": "controller_busy", "jobCreated": False,
            "action": "inspect blockingJobs; wait for live execution or ask the platform operator to recover retained blockers",
            "blockingJobs": _job_service(request).maintenance.blockers(), "retryAfterSeconds": None}) from exc
    except ControllerNotReadyError as exc:
        raise HTTPException(status_code=503, detail="controller_not_ready") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    try:
        service = _job_service(request)
        state = _canonical_state(service.get_state(job_id))
        released = service.maintenance.release_record(service._job_dir(job_id))
        state["schedulingReleased"] = released is not None
        state["maintenanceOperationId"] = released["operationId"] if released else None
        return state
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_not_found") from exc
    except (ValueError, TypeError, OSError) as exc:
        raise HTTPException(status_code=409, detail={"error": "job_state_unreadable",
            "jobId": job_id, "action": "ask the platform operator to inspect the maintenance plan"}) from exc


@router.get("/jobs/{job_id}/report")
def get_job_report(request: Request, job_id: str):
    try:
        return _job_service(request).get_report(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_report_not_found") from exc


@router.get("/jobs/{job_id}/artifact-readiness")
def get_job_artifact_readiness(request: Request, job_id: str):
    try:
        return _job_service(request).get_artifact_readiness(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_not_found") from exc
    except (ValueError, TypeError, OSError, KeyError) as exc:
        raise HTTPException(status_code=409, detail={"error": "job_state_unreadable", "jobId": job_id,
            "action": "inspect the authorized maintenance plan; no readiness or cleanup conclusion is available"}) from exc


@router.get("/jobs/{job_id}/report.md")
def get_job_human_report(request: Request, job_id: str):
    try:
        content = _job_service(request).get_human_report(job_id)
        return Response(content=content, media_type="text/markdown; charset=utf-8")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_human_report_not_found") from exc


@router.get("/jobs/{job_id}/evidence/{role}")
def get_evidence_bundle(request: Request, job_id: str, role: str):
    try:
        return _job_service(request).get_evidence_bundle(job_id, role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="evidence_not_found") from exc


@router.get("/jobs/{job_id}/comparison")
def get_comparison_result(request: Request, job_id: str):
    try:
        return _job_service(request).get_comparison_result(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="comparison_not_found") from exc


@router.get("/jobs/{job_id}/closure")
def get_job_closure(request: Request, job_id: str):
    try:
        return _job_service(request).get_closure(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="closure_not_found") from exc


@router.post("/jobs/{job_id}/annotations")
def append_job_annotation(request: Request, job_id: str, value: dict = Body(...)):
    try:
        return _job_service(request).append_annotation(job_id, value)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs/{job_id}/artifacts/{artifact_path:path}")
def get_original_artifact(request: Request, job_id: str, artifact_path: str):
    try:
        content = _job_service(request).get_original_artifact(job_id, artifact_path)
        return Response(content=content, media_type="application/octet-stream")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="artifact_not_found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/jobs/{job_id}/annotations")
def get_job_annotations(request: Request, job_id: str):
    try:
        return _job_service(request).get_annotations(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_not_found") from exc


@router.get("/jobs/{job_id}/functional-assessment")
def get_functional_assessment(request: Request, job_id: str):
    try:
        return _job_service(request).get_functional_assessment(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="functional_assessment_not_found") from exc


@router.get("/jobs/{job_id}/oracle-consumption")
def get_oracle_consumption(request: Request, job_id: str):
    try:
        return _job_service(request).get_oracle_consumption(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_or_profile_not_found") from exc
    except (ValueError, TypeError, OSError, KeyError) as exc:
        raise HTTPException(status_code=409, detail="oracle_consumption_unavailable") from exc


@router.get("/jobs/{job_id}/logs", response_class=PlainTextResponse)
def get_job_logs(request: Request, job_id: str):
    try:
        return _job_service(request).get_logs(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_logs_not_found") from exc


def _canonical_state(state: dict) -> dict:
    return {
        "jobId": state.get("job_id"),
        "caseId": state.get("case_id"),
        "jobKind": state.get("job_kind", "comparison"),
        "sourceOs": state.get("source_os"), "sourceLang": state.get("source_lang"),
        "closureBlocked": bool(state.get("closure_blocked")),
        "targetOs": state.get("target_os"),
        "targetLang": state.get("target_lang"),
        "runnerAssignments": state.get("runner_assignments") or {
            "source": state.get("selected_runner"),
            "target": state.get("selected_runner"),
        },
        "executionStrategy": state.get("execution_strategy") or (
            "same-runner" if state.get("selected_runner") else None
        ),
        "currentRole": state.get("current_role"),
        "jobStatus": state.get("status"),
        "jobPhase": state.get("jobPhase") or state.get("phase"),
        "createdAt": state.get("created_at"),
        "updatedAt": state.get("updated_at"),
        "message": state.get("message"),
        "lastError": state.get("last_error"),
    }
