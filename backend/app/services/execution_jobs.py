"""Durable job state and fenced commits on a single Redis instance."""

import json
from collections.abc import Callable
from hashlib import sha256
from time import time
from uuid import uuid4

from app.core.redis_client import redis_client
from app.core.telemetry import propagator
from redis.client import Pipeline

PREFIX = "aegisops:executions"
READY = f"{PREFIX}:ready"
ACTIVE = f"{PREFIX}:active"
TTL = 7 * 86400
LEASE = 15
JOB_TIMEOUT = 420
ATTEMPT_LIMIT = 3
QUEUE_LIMIT = 100
OWNER_LIMIT = 5
TERMINAL = frozenset({"completed", "failed", "cancelled", "timed_out"})


class JobConflict(ValueError):
    pass


class JobCapacity(ValueError):
    pass


def job_key(job_id: str) -> str:
    return f"{PREFIX}:job:{job_id}"


def read_job(job_id: str, client=redis_client) -> dict | None:
    raw = client.get(job_key(job_id))
    return json.loads(raw) if raw else None


def save_job(pipe: Pipeline, job: dict) -> None:
    job["updated_at"] = time()
    pipe.set(job_key(job["id"]), json.dumps(job, ensure_ascii=False), ex=TTL)


def submit(owner: int, payload: dict, idempotency_key: str | None) -> dict:
    signature = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    dedup = f"{PREFIX}:dedup:{owner}:{sha256(idempotency_key.encode()).hexdigest()}" if idempotency_key else None

    def transaction(pipe: Pipeline) -> dict:
        if dedup:
            existing = pipe.get(dedup)
            previous = read_job(existing, pipe) if existing else None
            if previous:
                if previous["signature"] != signature:
                    raise JobConflict("Idempotency-Key already belongs to a different request")
                return previous
        pending = pipe.zrange(READY, 0, -1) + pipe.zrange(ACTIVE, 0, -1)
        if len(pending) >= QUEUE_LIMIT:
            raise JobCapacity("Execution queue is full")
        owner_jobs = 0
        for raw in pipe.mget([job_key(job_id) for job_id in pending]) if pending else ():
            previous = json.loads(raw) if raw else None
            if previous and previous["owner"] == owner and previous["state"] not in TERMINAL:
                owner_jobs += 1
                if (
                    payload["kind"] == previous["kind"] == "ops_chat"
                    and payload["session_id"] == previous["request"]["session_id"]
                ):
                    raise JobConflict("This Ops session already has a pending turn")
        if owner_jobs >= OWNER_LIMIT:
            raise JobCapacity("Too many outstanding jobs for this account")
        now = time()
        trace_context: dict[str, str] = {}
        propagator.inject(trace_context)
        job = {
            "id": str(uuid4()), "kind": payload["kind"], "owner": owner,
            "request": payload, "signature": signature, "state": "queued", "attempts": 0,
            "created_at": now, "deadline": now + JOB_TIMEOUT, "result": None, "error": None,
            "trace_context": trace_context,
        }
        pipe.multi()
        save_job(pipe, job)
        pipe.zadd(READY, {job["id"]: now})
        if dedup:
            pipe.set(dedup, job["id"], ex=TTL)
        return job

    return redis_client.transaction(transaction, READY, ACTIVE, *([dedup] if dedup else []), value_from_callable=True)


def claim() -> dict | None:
    def transaction(pipe: Pipeline) -> dict | None:
        now = time()
        active = pipe.zrange(ACTIVE, 0, 0, withscores=True)
        if active and active[0][1] > now:
            return None
        expired = bool(active)
        ids = [active[0][0]] if active else pipe.zrangebyscore(READY, "-inf", now, start=0, num=1)
        if not ids:
            return None
        job_id = ids[0]
        pipe.watch(job_key(job_id))
        job = read_job(job_id, pipe)
        pipe.multi()
        pipe.zrem(ACTIVE if expired else READY, job_id)
        if not job or job["state"] in TERMINAL:
            return None
        if job["deadline"] <= now:
            job.update(state="timed_out", error="Job deadline elapsed")
        elif job["attempts"] >= ATTEMPT_LIMIT:
            job.update(state="failed", error="Job attempts exhausted")
        else:
            job.update(state="running", attempts=job["attempts"] + 1, lease_token=str(uuid4()), error=None)
            pipe.zadd(ACTIVE, {job_id: now + LEASE})
        save_job(pipe, job)
        return job if job["state"] == "running" else None

    return redis_client.transaction(transaction, READY, ACTIVE, value_from_callable=True)


def heartbeat(job: dict) -> bool:
    key = job_key(job["id"])

    def transaction(pipe: Pipeline) -> bool:
        current = read_job(job["id"], pipe)
        if not leased_to(pipe, current, job) or current["state"] != "running":
            return False
        pipe.multi()
        pipe.zadd(ACTIVE, {job["id"]: time() + LEASE})
        return True

    return redis_client.transaction(transaction, key, ACTIVE, value_from_callable=True)


def leased_to(pipe: Pipeline, current: dict | None, claimed: dict) -> bool:
    if not current or current.get("lease_token") != claimed["lease_token"]:
        return False
    expiry = pipe.zscore(ACTIVE, claimed["id"])
    return expiry is not None and expiry > time()


def finish(job: dict, state: str, *, result: dict | None = None, error: str | None = None,
           retry: bool = False, commit: Callable[[Pipeline], None] | None = None) -> None:
    def transaction(pipe: Pipeline) -> None:
        current = read_job(job["id"], pipe)
        if not leased_to(pipe, current, job):
            return
        pipe.multi()
        pipe.zrem(ACTIVE, job["id"])
        if current["state"] == "cancelled":
            return
        now = time()
        delay = 2 ** job["attempts"]
        if now >= job["deadline"]:
            current.update(state="timed_out", error="Job deadline elapsed")
        elif retry and job["attempts"] < ATTEMPT_LIMIT and now + delay < job["deadline"]:
            current.update(state="retrying", error=error)
            pipe.zadd(READY, {job["id"]: now + delay})
        else:
            current.update(state=state, result=result, error=error)
            if state == "completed" and commit:
                commit(pipe)
        save_job(pipe, current)

    redis_client.transaction(transaction, job_key(job["id"]), ACTIVE, READY)


def cancel(owner: int, job_id: str) -> dict | None:
    def transaction(pipe: Pipeline) -> dict | None:
        job = read_job(job_id, pipe)
        if job is None or job["owner"] != owner:
            return None
        if job["state"] not in TERMINAL:
            job.update(state="cancelled", error=None)
            pipe.multi()
            pipe.zrem(READY, job_id)
            save_job(pipe, job)
        return job

    return redis_client.transaction(transaction, job_key(job_id), READY, ACTIVE, value_from_callable=True)


def public_job(job: dict) -> dict:
    return {field: job[field] for field in (
        "id", "kind", "state", "attempts", "created_at", "updated_at", "deadline", "result", "error",
    )}
