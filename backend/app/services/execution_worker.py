"""Run queued agent requests and commit their results under the active lease."""

import asyncio
import logging
from threading import Event
from time import monotonic, time
from uuid import UUID

from openai import APIConnectionError, APITimeoutError, InternalServerError, RateLimitError
from opentelemetry.trace import StatusCode

from app.core.telemetry import propagator, research_span, tracer
from app.database import SessionLocal
from app.models.user import User
from app.schemas.execution import OpsExecution, RedisExecution, ResearchExecution
from app.services import execution_jobs as jobs
from app.services.chat_history_service import get_history, stage_ops_turn
from app.services.langchain_agent_service import run_agent_langchain
from app.services.ops_diagnostic_service import run_redis_diagnostic
from app.services.ops_history_service import stage_diagnostic
from app.services import research_task_service as research

logger = logging.getLogger(__name__)
TRANSIENT_ERRORS = (
    APIConnectionError, APITimeoutError, InternalServerError, RateLimitError,
    research.ResearchTaskBusy, research.ResearchRetrievalError,
)


def owner_role(owner: int) -> str | None:
    with SessionLocal() as session:
        user = session.get(User, owner)
        return user.role if user else None


async def perform(job: dict, stop: Event):
    owner = job["owner"]
    kind = job["kind"]
    role = await asyncio.to_thread(owner_role, owner)
    if role is None or (kind == "research" and role != "admin"):
        raise PermissionError("Access to this execution was revoked")
    if kind == "research":
        request = ResearchExecution.model_validate(job["request"])
        task_id = UUID(job["id"])
        if not await asyncio.to_thread(research.get_task, owner, task_id):
            await asyncio.to_thread(research.create_task, owner, request, task_id)
        task = await research.run_task(owner, task_id)
        return task["result"], None
    if kind == "redis_diagnostic":
        request = RedisExecution.model_validate(job["request"])
        result = await asyncio.to_thread(run_redis_diagnostic, request.tool)
        return result, lambda pipe: stage_diagnostic(pipe, owner, "redis", result)

    request = OpsExecution.model_validate(job["request"])
    history = await asyncio.to_thread(get_history, owner, request.session_id, scope="ops")
    result = await asyncio.to_thread(run_agent_langchain, request.question, history=history, stop=stop)
    result["session_id"] = request.session_id

    def commit(pipe):
        stage_ops_turn(pipe, owner, request.session_id, request.question, result["answer"])
        stage_diagnostic(pipe, owner, "chat", result)

    return result, commit


async def run_claim(job: dict) -> None:
    stop = Event()
    started = monotonic()
    context = propagator.extract(job.get("trace_context", {}))
    with research_span(tracer, "Queued agent attempt", context=context, attributes={"agent.kind": job["kind"]}) as span:
        pending = asyncio.create_task(perform(job, stop))
        state = "failed"
        result = error = commit = None
        retry = False
        try:
            async with asyncio.timeout(max(0, job["deadline"] - time())):
                while not pending.done():
                    await asyncio.wait({pending}, timeout=1)
                    if not pending.done() and not await asyncio.to_thread(jobs.heartbeat, job):
                        stop.set()
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
                        await asyncio.to_thread(jobs.finish, job, "cancelled")
                        return
                result, commit = await pending
                state = "completed"
                if job["kind"] == "redis_diagnostic" and any(
                    not call["success"] for call in result["tool_calls"]
                ):
                    state, error, retry = "failed", "Redis diagnostic tool failed", True
                result.setdefault("trace_id", f"{span.get_span_context().trace_id:032x}")
                result.setdefault("metrics", {})["execution_ms"] = round((monotonic() - started) * 1000)
        except TimeoutError:
            retry = time() < job["deadline"]
            state, error = "timed_out", "Execution time limit elapsed"
        except (PermissionError, LookupError) as exc:
            error = str(exc)
        except Exception as exc:
            retry = isinstance(exc, TRANSIENT_ERRORS) or isinstance(exc.__cause__, TRANSIENT_ERRORS)
            error = "Job execution failed"
            logger.warning("Execution failed: %s", type(exc).__name__)
        finally:
            stop.set()
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        span.set_attribute("agent.job.state", state)
        if state != "completed":
            span.set_status(StatusCode.ERROR)
        await asyncio.to_thread(jobs.finish, job, state, result=result, error=error, retry=retry, commit=commit)


async def worker_loop() -> None:
    while True:
        try:
            job = await asyncio.to_thread(jobs.claim)
            if job:
                await run_claim(job)
                continue
        except Exception as exc:
            logger.warning("Execution worker error: %s", type(exc).__name__)
        await asyncio.sleep(0.5)
