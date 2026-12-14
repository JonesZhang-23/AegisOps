import json
import logging
from datetime import datetime, timezone

from redis.exceptions import RedisError
from redis.client import Pipeline

from app.core.redis_client import redis_client


def _key(user_id: int) -> str:
    return f"aegisops:ops:diagnostics:{user_id}"


def stage_diagnostic(pipe: Pipeline, user_id: int, mode: str, result: dict) -> None:
    if not result.get("tool_calls"):
        return
    record = {
        "mode": mode, "created_at": datetime.now(timezone.utc).isoformat(),
        **{key: result[key] for key in ("question", "answer", "tool_calls", "sources", "metrics", "stopped_by_limit") if key in result},
    }
    key = _key(user_id)
    pipe.lpush(key, json.dumps(record, ensure_ascii=False))
    pipe.ltrim(key, 0, 19)
    pipe.expire(key, 7 * 86400)


def remember_diagnostic(user_id: int, mode: str, result: dict) -> None:
    try:
        with redis_client.pipeline() as pipe:
            stage_diagnostic(pipe, user_id, mode, result)
            pipe.execute()
    except RedisError:
        logging.getLogger(__name__).warning("Could not save Ops history")


def list_diagnostics(user_id: int) -> list[dict]:
    return [json.loads(item) for item in redis_client.lrange(_key(user_id), 0, 19)]
