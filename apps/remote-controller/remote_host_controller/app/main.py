import os
from dataclasses import asdict
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Mapping

from fastapi import FastAPI

from remote_host_controller.app.api.jobs import router as jobs_router
from remote_host_controller.app.api.maintenance import router as maintenance_router
from remote_host_controller.app.api.runners import router as runners_router
from remote_host_controller.app.core.config import load_runner_profiles, load_settings
from remote_host_controller.app.services.agent_client import AgentClient
from remote_host_controller.app.services.job_service import JobService
from remote_host_controller.app.services.job_worker import JobWorker
from remote_host_controller.app.services.runner_registry import RunnerRegistry
from remote_host_controller.app.services.vm_lifecycle import VmLifecycleCoordinator
from remote_host_controller.app.services.vmware_workstation_provider import (
    VmwareWorkstationProvider,
)
from remote_host_controller.app.services.dual_run_orchestrator import (
    DualRunOrchestrator,
)


SERVICE_NAME = "remote-host-controller"
VERSION = "1.0.0"


def create_app(
    jobs_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    vm_profiles_path: str | Path | None = None,
    vm_provider: Any | None = None,
    agent_client: Any | None = None,
    start_background: bool = True,
    contract_manifest: Mapping[str, Any] | None = None,
) -> FastAPI:
    from evaluation_core.contract_manifest import (
        ContractManifestError,
        build_contract_set_manifest,
        verify_contract_set_manifest,
    )

    try:
        candidate_manifest = (
            build_contract_set_manifest()
            if contract_manifest is None
            else contract_manifest
        )
        verified_manifest = verify_contract_set_manifest(candidate_manifest)
    except ContractManifestError as exc:
        verified_manifest = None
        contract_manifest_error: str | None = str(exc)
    else:
        contract_manifest_error = None
    contract_set_hash = (
        str(verified_manifest["contractSetHash"])
        if verified_manifest is not None
        else None
    )

    settings = load_settings(config_path)
    resolved_jobs_dir = Path(jobs_dir) if jobs_dir is not None else settings.jobs_dir
    resolved_vm_profiles_path = vm_profiles_path if vm_profiles_path is not None else settings.vm_profiles_path
    runner_profiles = load_runner_profiles(resolved_vm_profiles_path, runner_mode=settings.runner_mode)
    resolved_agent_client = agent_client or AgentClient(
        timeout_seconds=settings.agent_request_timeout_seconds
    )
    resolved_vm_provider = vm_provider
    if (
        resolved_vm_provider is None
        and settings.vm.provider == "vmware-workstation"
        and settings.vm.vmrun_path is not None
    ):
        resolved_vm_provider = VmwareWorkstationProvider(
            vmrun_path=settings.vm.vmrun_path,
            command_timeout_seconds=settings.timeouts.vm_command_seconds,
            stop_timeout_seconds=settings.timeouts.vm_stop_seconds,
            vmrun_password=(
                os.environ.get(settings.vm.vmrun_password_env)
                if settings.vm.vmrun_password_env
                else None
            ),
        )
    registry = RunnerRegistry(runner_profiles)
    lifecycle = None
    if resolved_vm_provider is not None:
        lifecycle = VmLifecycleCoordinator(
            provider=resolved_vm_provider,
            agent_client=resolved_agent_client,
            registry=registry,
            cleanup_attempts=settings.vm.cleanup_attempts,
            cleanup_retry_seconds=settings.vm.cleanup_retry_seconds,
            agent_ready_seconds=settings.timeouts.agent_ready_seconds,
            agent_poll_seconds=settings.timeouts.agent_poll_seconds,
            expected_contract_set_hash=contract_set_hash or "",
        )

    background_executor: ThreadPoolExecutor | None = None
    maintenance_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="controller-maintenance") if start_background else None
    job_worker = JobWorker() if start_background and lifecycle is not None else None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        if job_worker is not None:
            job_worker.shutdown()
        if background_executor is not None:
            background_executor.shutdown(wait=True, cancel_futures=False)
        if maintenance_executor is not None:
            maintenance_executor.shutdown(wait=True, cancel_futures=False)

    app = FastAPI(
        title="Remote Host Controller",
        version=VERSION,
        lifespan=lifespan,
    )
    app.state.runner_mode = settings.runner_mode
    app.state.contract_set_hash = contract_set_hash
    app.state.contract_manifest_error = contract_manifest_error

    dual_run_orchestrator = DualRunOrchestrator(
        agent_client=resolved_agent_client,
        vm_lifecycle=lifecycle,
        expected_contract_set_hash=contract_set_hash or "",
        comparator=partial(_configured_comparator, options=settings.comparison),
    )

    job_service = JobService(
        jobs_dir=resolved_jobs_dir,
        runner_profiles=runner_profiles,
        runner_registry=registry if lifecycle is not None else None,
        vm_lifecycle=lifecycle,
        job_worker=job_worker,
        dual_run_orchestrator=dual_run_orchestrator,
        comparison_options=asdict(settings.comparison),
    )
    app.state.job_service = job_service
    app.state.runner_profiles = runner_profiles
    app.state.runner_registry = registry
    app.state.vm_lifecycle = lifecycle
    app.state.agent_client = resolved_agent_client
    app.state.start_background = start_background
    app.state.job_worker = job_worker
    app.state.maintenance_executor = maintenance_executor
    job_service.ready = job_service.ready and contract_manifest_error is None
    if start_background and lifecycle is not None and contract_manifest_error is None:
        background_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="controller-vm-lifecycle",
        )
        background_executor.submit(job_service.reconcile_interrupted_jobs)
    app.state.background_executor = background_executor

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        # `ready` keeps its historical meaning (service + contract manifest are up).
        # `runnerReadiness` is additive and answers "can anything actually be
        # dispatched right now", which `ready` alone must not be read as.
        runner_readiness = registry.readiness_summary()
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "version": VERSION,
            "contractSetHash": app.state.contract_set_hash,
            "supportedEvaluationModes": ["build-and-run", "build-only"],
            "supportedJobKinds": ["comparison", "source-preflight"],
            "supportedComparisonManifestVersions": ["1.0", "1.1"],
            "supportedSourcePreflightManifestVersions": ["1.0", "1.1"],
            "supportedArtifactReadinessVersions": ["1.0"],
            "supportedRawStreamCaptureVersions": ["1.0"],
            "supportedBuildValidations": ["powershell-parser:1.0"],
            "supportedOracleConsumptionVersions": ["1.0"],
            "acceptedClassifierSha256": sorted(job_service.accepted_classifier_sha256),
            "implementationIdentity": job_service._controller_identity(),
            "runnerMode": app.state.runner_mode,
            "ready": job_service.ready and app.state.contract_manifest_error is None and not job_service._controller_identity()["restartRequired"],
            "comparison": asdict(settings.comparison),
            "runnerReadiness": runner_readiness,
            "submissionReadiness": job_service.submission_readiness(),
            "supportedMaintenanceActions": ["release-cleaned", "restore-and-release"],
        }

    app.include_router(jobs_router, prefix="/api")
    app.include_router(runners_router, prefix="/api")
    app.include_router(maintenance_router, prefix="/api")
    return app


def _configured_comparator(source_bundle, target_bundle, policy, *, options):
    from evaluation_core.evidence_comparator import compare_bundles

    return compare_bundles(source_bundle, target_bundle, policy, options=options)


app = create_app(config_path=os.environ.get("REMOTE_HOST_CONTROLLER_CONFIG"))
