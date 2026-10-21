from fastapi import APIRouter, HTTPException, Request

from remote_host_controller.app.models.lifecycle import RunnerLifecycleState

router = APIRouter()


@router.get("/runners")
def list_runners(request: Request):
    return {"runners": request.app.state.job_service.list_runners()}


@router.post("/runners/{runner_id}/recover", status_code=202)
def recover_runner(request: Request, runner_id: str):
    profile = next(
        (
            candidate
            for candidate in request.app.state.runner_profiles
            if candidate.id == runner_id
        ),
        None,
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="runner_not_found")
    lifecycle = request.app.state.vm_lifecycle
    executor = request.app.state.background_executor
    if lifecycle is None or executor is None:
        raise HTTPException(status_code=503, detail="runner_recovery_unavailable")
    state = request.app.state.runner_registry.snapshot(runner_id)["state"]
    if state != RunnerLifecycleState.QUARANTINED.value:
        raise HTTPException(
            status_code=409,
            detail=f"runner_not_quarantined:{state}",
        )
    service = request.app.state.job_service
    if not service._submission_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="controller_operation_in_progress")
    try:
        if service.has_live_execution() or service.maintenance.pending:
            raise HTTPException(status_code=409, detail="controller_operation_in_progress")
        with service._activity_lock:
            service._runner_recoveries.add(runner_id)
        def recover():
            try:
                lifecycle.recover(profile)
            finally:
                with service._activity_lock:
                    service._runner_recoveries.discard(runner_id)
        try:
            executor.submit(recover)
        except Exception:
            with service._activity_lock:
                service._runner_recoveries.discard(runner_id)
            raise
    finally:
        service._submission_lock.release()
    return {
        "runner_id": runner_id,
        "status": RunnerLifecycleState.PREPARING.value,
    }
