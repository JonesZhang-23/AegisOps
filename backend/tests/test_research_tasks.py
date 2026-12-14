import asyncio
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest

from app.schemas.research import ResearchTaskRequest
from app.services import research_memory_service as memory
from app.services import research_task_service as tasks


def test_task_resumes_report_without_retrieving_evidence_again(monkeypatch):
    records = {}
    store = Mock()
    store.get.side_effect = records.get
    store.set.side_effect = lambda key, value, **_: records.update({key: value})
    store.pipeline.return_value = nullcontext(store)
    store.lock.return_value.acquire.return_value = True
    monkeypatch.setattr(tasks, "redis_client", store)
    retrieve = AsyncMock(return_value={"evidence": [{"content": "PONG"}], "errors": 0})
    report = AsyncMock(side_effect=[RuntimeError("interrupted"), {"answer": "PONG"}])
    monkeypatch.setattr(tasks, "retrieve_research_evidence", retrieve)
    monkeypatch.setattr(tasks, "generate_wiki_report", report)

    task = tasks.create_task(1, ResearchTaskRequest(question="Redis PING"))
    task_id = UUID(task["id"])
    assert tasks.get_task(2, task_id) is None
    with pytest.raises(RuntimeError, match="interrupted"):
        asyncio.run(tasks.run_task(1, task_id))
    assert tasks.get_task(1, task_id)["state"] == "evidence_saved"

    completed = asyncio.run(tasks.run_task(1, task_id))
    assert completed["state"] == "completed"
    assert completed["result"]["report"]["answer"] == "PONG"
    assert completed["result"]["metrics"]["resumed"] is True
    assert asyncio.run(tasks.run_task(1, task_id)) == completed
    assert retrieve.await_count == 1
    assert report.await_count == 2


def test_saved_evidence_is_owner_scoped_and_survives_original_task(monkeypatch):
    records = {}
    collections = {}
    store = Mock()
    store.get.side_effect = records.get
    store.set.side_effect = lambda key, value, **_: records.update({key: value})
    store.hset.side_effect = lambda key, field, value: collections.setdefault(key, {}).update({field: value})
    store.hget.side_effect = lambda key, field: collections.get(key, {}).get(field)
    store.hvals.side_effect = lambda key: list(collections.get(key, {}).values())
    store.pipeline.return_value = nullcontext(store)
    store.lock.return_value.acquire.return_value = True
    monkeypatch.setattr(tasks, "redis_client", store)
    monkeypatch.setattr(memory, "redis_client", store)
    hit = {"content": "Redis responds with PONG.", "source_url": "http://wiki.test/en/home"}
    original = tasks.create_task(1, ResearchTaskRequest(question="Redis PING"))
    original["result"] = {"evidence": [hit]}
    original["state"] = "completed"
    saved = memory.save_evidence(1, original)
    records.clear()
    assert memory.list_evidence(2) == []
    assert memory.get_evidence(2, UUID(saved["id"])) is None

    request = ResearchTaskRequest(question="What does Redis return?", saved_evidence_id=saved["id"])
    with pytest.raises(LookupError):
        tasks.create_task(2, request)

    evidence = AsyncMock(return_value={"evidence": [], "errors": 0})
    report = AsyncMock(return_value={"answer": "PONG"})
    monkeypatch.setattr(tasks, "retrieve_research_evidence", evidence)
    monkeypatch.setattr(tasks, "generate_wiki_report", report)
    task = tasks.create_task(1, request)
    result = asyncio.run(tasks.run_task(1, UUID(task["id"])))["result"]
    assert result["evidence"] == [hit]
    assert result["metrics"]["saved_evidence_count"] == 1
    assert result["metrics"]["resumed"] is False
    report.assert_awaited_once_with(request.question, [hit])
