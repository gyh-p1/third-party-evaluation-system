"""Operator-only recovery API. Disabled unless a separate admin token is set."""
import hmac
import os

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from remote_host_controller.app.services.job_maintenance import MaintenanceConflict


def require_maintenance_access(authorization: str | None = Header(default=None)):
    token = os.environ.get("CODECONVERT_MAINTENANCE_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(status_code=503, detail="maintenance_not_configured")
    candidate = (authorization or "").removeprefix("Bearer ")
    if not (authorization or "").startswith("Bearer ") or not hmac.compare_digest(
        candidate.encode("utf-8"), token.encode("utf-8")
    ):
        raise HTTPException(status_code=403, detail="maintenance_access_denied")


router = APIRouter(dependencies=[Depends(require_maintenance_access)])


@router.get("/maintenance/blockers")
def get_blockers(request: Request):
    return request.app.state.job_service.submission_readiness()


@router.get("/maintenance/jobs/{job_id}")
def get_maintenance_plan(request: Request, job_id: str):
    try:
        return request.app.state.job_service.maintenance.plan(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_not_found") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="maintenance_evidence_unreadable_or_unsafe") from exc


@router.post("/maintenance/jobs/{job_id}/recover")
def recover_job(request: Request, job_id: str, value: dict = Body(...)):
    try:
        operation = request.app.state.job_service.maintenance.start(
            job_id, value, request.app.state.maintenance_executor,
        )
        return JSONResponse(status_code=202 if operation["status"] == "PENDING" else 200, content=operation)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="job_not_found") from exc
    except MaintenanceConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="maintenance_storage_unavailable") from exc
