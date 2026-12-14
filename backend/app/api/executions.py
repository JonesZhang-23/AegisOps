from time import monotonic
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from starlette.concurrency import run_in_threadpool

from app.api.agent import agent_chat_api, fixed_redis_diagnostic
from app.api.research import create_research_task, run_research_task
from app.core.telemetry import research_span, tracer
from app.dependencies import get_current_user, require_admin
from app.models.user import User
from app.schemas.execution import OpsExecution, RedisExecution, ResearchExecution
from app.services import execution_jobs as jobs

router = APIRouter(prefix="/api/executions", tags=["Agent 执行"])
ExecutionRequest = Annotated[
    ResearchExecution | OpsExecution | RedisExecution,
    Body(discriminator="kind"),
]


@router.get("")
def discover_executions(user: User = Depends(get_current_user)) -> dict:
    kinds = ["ops_chat", "redis_diagnostic"]
    if user.role == "admin":
        kinds.append("research")
    return {"kinds": kinds}


async def _research_execution(task_id: UUID, user: User, started: float) -> dict:
    try:
        task = await run_research_task(task_id, user)
    except HTTPException as error:
        if error.status_code not in {502, 504}:
            raise
        raise HTTPException(
            status_code=error.status_code,
            detail={"execution_id": str(task_id), "state": "interrupted", "message": error.detail},
        ) from error
    return {
        "execution_id": task["id"], "kind": "research", "state": task["state"],
        "trace_id": (task["result"] or {}).get("trace_id"),
        "duration_ms": round((monotonic() - started) * 1000),
        "result": task["result"],
    }


@router.post("")
async def execute(request: ExecutionRequest, user: User = Depends(get_current_user)) -> dict:
    started = monotonic()
    if isinstance(request, ResearchExecution):
        require_admin(user)
        task = await run_in_threadpool(create_research_task, request, user)
        return await _research_execution(UUID(task["id"]), user, started)

    with research_span(tracer, "Agent execution", attributes={"agent.kind": request.kind}) as span:
        if isinstance(request, OpsExecution):
            result = await run_in_threadpool(agent_chat_api, request, user)
        else:
            result = await run_in_threadpool(fixed_redis_diagnostic, request.tool, user)
        return {
            "execution_id": str(uuid4()), "kind": request.kind, "state": "completed",
            "trace_id": f"{span.get_span_context().trace_id:032x}",
            "duration_ms": round((monotonic() - started) * 1000), "result": result,
        }


@router.post("/research/{task_id}/resume")
async def resume_research(task_id: UUID, user: User = Depends(require_admin)) -> dict:
    return await _research_execution(task_id, user, monotonic())


@router.post("/jobs", status_code=202)
def submit_job(
    request: ExecutionRequest,
    user: User = Depends(get_current_user),
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
) -> dict:
    if isinstance(request, ResearchExecution):
        require_admin(user)
    try:
        with research_span(tracer, "Submit agent job", attributes={"agent.kind": request.kind}):
            return jobs.public_job(jobs.submit(user.id, request.model_dump(mode="json"), idempotency_key))
    except jobs.JobConflict as error:
        raise HTTPException(409, str(error)) from error
    except jobs.JobCapacity as error:
        raise HTTPException(429, str(error)) from error


@router.get("/jobs/{job_id}")
def get_job(job_id: UUID, user: User = Depends(get_current_user)) -> dict:
    job = jobs.read_job(str(job_id))
    if job is None or job["owner"] != user.id:
        raise HTTPException(404, "Execution not found")
    return jobs.public_job(job)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: UUID, user: User = Depends(get_current_user)) -> dict:
    job = jobs.cancel(user.id, str(job_id))
    if job is None:
        raise HTTPException(404, "Execution not found")
    return jobs.public_job(job)
