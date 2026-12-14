import asyncio
import json
import logging
from datetime import datetime, timezone
from time import monotonic
from uuid import UUID, uuid4

from app.core.redis_client import redis_client
from app.core.telemetry import collect_model_usage, propagator, research_span, summarize_model_usage, tracer
from app.schemas.research import ResearchTaskRequest
from app.services.research_memory_service import get_evidence
from app.services.wiki_report_service import generate_wiki_report
from app.services.wiki_research_service import retrieve_research_evidence

TASK_TTL = 7 * 86400
RUN_TIMEOUT = 360
logger = logging.getLogger(__name__)


class ResearchTaskBusy(RuntimeError):
    """A worker already holds the task's execution lease."""


class ResearchRetrievalError(RuntimeError):
    """The available retrieval tools could not return any evidence."""


def _prefix(owner_id: int) -> str:
    return f"aegisops:research:tasks:{owner_id}"


def _key(owner_id: int, task_id: UUID | str) -> str:
    return f"{_prefix(owner_id)}:task:{task_id}"


def _save(owner_id: int, task: dict) -> None:
    now = datetime.now(timezone.utc)
    task["updated_at"] = now.isoformat()
    index = f"{_prefix(owner_id)}:index"
    with redis_client.pipeline() as pipe:
        pipe.set(_key(owner_id, task["id"]), json.dumps(task, ensure_ascii=False), ex=TASK_TTL)
        pipe.zadd(index, {task["id"]: now.timestamp()})
        pipe.zremrangebyscore(index, "-inf", now.timestamp() - TASK_TTL)
        pipe.expire(index, TASK_TTL)
        pipe.execute()


def create_task(owner_id: int, request: ResearchTaskRequest, task_id: UUID | None = None) -> dict:
    saved = None
    if request.saved_evidence_id is not None:
        saved = get_evidence(owner_id, request.saved_evidence_id)
        if saved is None:
            raise LookupError("Saved research evidence not found")
    task = {
        "id": str(task_id or uuid4()),
        "request": request.model_dump(mode="json"),
        "state": "pending",
        "result": None,
    }
    if saved:
        task["saved_evidence"] = saved["evidence"]
    _save(owner_id, task)
    return task


def get_task(owner_id: int, task_id: UUID) -> dict | None:
    raw = redis_client.get(_key(owner_id, task_id))
    return json.loads(raw) if raw is not None else None


def list_tasks(owner_id: int) -> list[dict]:
    ids = redis_client.zrevrange(f"{_prefix(owner_id)}:index", 0, 19)
    if not ids:
        return []
    rows = redis_client.mget([_key(owner_id, task_id) for task_id in ids])
    return [
        {"id": task["id"], "question": task["request"]["question"],
         "state": task["state"], "updated_at": task["updated_at"]}
        for task in (json.loads(row) for row in rows if row is not None)
    ]


async def run_task(owner_id: int, task_id: UUID) -> dict | None:
    lock = redis_client.lock(f"{_key(owner_id, task_id)}:run", timeout=RUN_TIMEOUT + 30)
    if not lock.acquire(blocking=False):
        raise ResearchTaskBusy
    try:
        task = get_task(owner_id, task_id)
        if task is None or task["state"] == "completed":
            return task
        request = ResearchTaskRequest.model_validate(task["request"])
        resumed = task["state"] == "evidence_saved"
        async with asyncio.timeout(RUN_TIMEOUT):
            if task["state"] == "pending":
                started = monotonic()
                task["result"] = await retrieve_research_evidence(
                    request.question, request.follow_up_queries, request.max_calls, request.report,
                    public_query=request.public_query,
                )
                result = task["result"]
                seen = {(item.get("source_url"), item["content"]) for item in result["evidence"]}
                saved = [
                    item for item in task.get("saved_evidence", [])
                    if (item.get("source_url"), item["content"]) not in seen
                ]
                result["evidence"].extend(saved)
                if saved:
                    result["status"] = "evidence_found"
                    if request.report and not result.get("evidence_sufficient", True):
                        from app.services.wiki_report_service import assess_wiki_evidence
                        result["evidence_sufficient"] = await assess_wiki_evidence(request.question, result["evidence"])
                        if not result["evidence_sufficient"]:
                            result["status"] = "insufficient_evidence"
                if not result["evidence"] and result["errors"]:
                    raise ResearchRetrievalError("Research retrieval failed")
                result.setdefault("metrics", {}).update({
                    "retrieval_ms": round((monotonic() - started) * 1000),
                    "saved_evidence_count": len(saved),
                })
                task["state"] = "evidence_saved"
                _save(owner_id, task)
            if request.report:
                started = monotonic()
                traceparent = task["result"].get("traceparent")
                context = propagator.extract({"traceparent": traceparent}) if traceparent else None
                with research_span(tracer, "Report", context=context), collect_model_usage() as calls:
                    task["result"]["report"] = await generate_wiki_report(
                        request.question, task["result"]["evidence"] if task["result"].get("evidence_sufficient", True) else [],
                    )
                task["result"].setdefault("metrics", {})["report_ms"] = round((monotonic() - started) * 1000)
                task["result"]["metrics"]["report_model"] = summarize_model_usage(calls)
            metrics = task["result"].setdefault("metrics", {})
            metrics["resumed"] = resumed
            task["state"] = "completed"
            _save(owner_id, task)
            logger.info("research completed: resumed=%s evidence=%d retrieval_ms=%s report_ms=%s",
                        resumed, len(task["result"]["evidence"]), metrics.get("retrieval_ms"),
                        metrics.get("report_ms"))
        return task
    finally:
        lock.release()
