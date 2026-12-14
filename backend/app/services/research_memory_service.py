import json
from datetime import datetime, timezone
from uuid import UUID

from app.core.redis_client import redis_client


def _key(owner_id: int) -> str:
    return f"aegisops:research:memory:{owner_id}"


def save_evidence(owner_id: int, task: dict) -> dict | None:
    result = task.get("result") or {}
    evidence = result.get("evidence") or []
    if task["state"] != "completed" or not evidence:
        return None
    entry = {
        "id": task["id"],
        "question": task["request"]["question"],
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "evidence": evidence[:5],
    }
    redis_client.hset(_key(owner_id), entry["id"], json.dumps(entry, ensure_ascii=False))
    return entry


def list_evidence(owner_id: int) -> list[dict]:
    entries = (json.loads(raw) for raw in redis_client.hvals(_key(owner_id)))
    return [
        {key: entry[key] for key in ("id", "question", "saved_at")}
        for entry in sorted(entries, key=lambda item: item["saved_at"], reverse=True)
    ]


def get_evidence(owner_id: int, entry_id: UUID) -> dict | None:
    raw = redis_client.hget(_key(owner_id), str(entry_id))
    return json.loads(raw) if raw else None
