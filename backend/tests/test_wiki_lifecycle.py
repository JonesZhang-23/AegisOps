import asyncio
from functools import partial
import importlib
import json
from unittest.mock import Mock
from uuid import uuid4

import chromadb
from fastapi.testclient import TestClient
import httpx
from mcp import Client
import pytest

import wiki_mcp_server
from app.services import embedding_service, wiki_sync_service as sync
from app.services.wiki_provider import WikiProvider, WikiProviderError
from app.services.wiki_mcp_service import search_wiki_via_mcp
from app.services.wiki_research_service import research_wiki

SITE = "https://wiki.example"


def seed(collection, page=7, site=SITE, text="PING", chunk=0):
    key = sync.source_id(site, page)
    meta = {"source_key": key, "page_id": page, "title": "Redis", "locale": "zh",
            "updated_at": "2026-12-10T00:00:00+00:00", "chunk_index": chunk,
            "source_url": f"{site}/zh/home", "content_hash": "sha"}
    collection.upsert(ids=[f"{key}:{chunk}"], documents=[text], metadatas=[meta], embeddings=[[1., 0.]])
    return meta


@pytest.fixture
def wiki(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_KIND", "wiki")
    worker = importlib.import_module("tool_sandbox_worker")
    path = tmp_path / "wiki_sandbox.json"
    monkeypatch.setattr(worker, "index_path", path)
    monkeypatch.setattr(sync, "SNAPSHOT_PATH", path)
    monkeypatch.setattr(sync, "encode_query", lambda _: [1., 0.])
    monkeypatch.setattr(embedding_service, "encode_query", lambda _: [1., 0.])
    worker.load_snapshot.cache_clear()
    collection = chromadb.EphemeralClient().create_collection("wiki-" + uuid4().hex)
    return collection, TestClient(worker.app)


def test_metadata_through_sandbox_mcp_and_research(wiki, monkeypatch):
    collection, http = wiki
    meta = seed(collection)
    sync.publish_wiki_snapshot(collection)
    hit = sync.search_wiki_chunks(collection, "PING")[0]
    assert hit["metadata"] == meta
    monkeypatch.setenv("WIKI_TOOL_SOCKET", "test")
    monkeypatch.setattr(wiki_mcp_server, "invoke_sandbox", lambda _, route, payload: http.post(route, json=payload).json())

    async def run():
        async with Client(wiki_mcp_server.server) as client:
            return await research_wiki("PING", partial(search_wiki_via_mcp, client), max_calls=1)
    evidence = asyncio.run(run())["evidence"][0]
    assert evidence["metadata"] == meta
    assert evidence["source_url"] == meta["source_url"]


def test_cleanup_removes_both_channels_and_invalidates_cached_snapshot(wiki):
    collection, http = wiki
    seed(collection)
    seed(collection, chunk=1)
    seed(collection, page=8)
    sync.publish_wiki_snapshot(collection)
    assert len(http.post("/wiki/search", json={"query": "PING", "mode": "bm25"}).json()) == 3
    provider = Mock()
    provider.publication_states.return_value = {8: False}
    provider.missing_by_id.return_value = True
    assert sync.reconcile_wiki(collection, provider, SITE) == [7, 8]
    assert collection.count() == 3
    assert sync.reconcile_wiki(collection, provider, SITE, apply=True) == [7, 8]
    assert collection.count() == 0
    assert sync.reconcile_wiki(collection, provider, SITE, apply=True) == []
    for mode in ("bm25", "vector", "hybrid"):
        assert not sync.search_wiki_chunks(collection, "PING", mode=mode)
        response = http.post("/wiki/search", json={"query": "PING", "mode": mode})
        assert response.status_code == 200 and response.json() == []


def test_cleanup_retries_after_failed_publish_and_is_site_scoped(wiki, monkeypatch):
    collection, http = wiki
    seed(collection)
    kept = seed(collection, site="https://other.example", text="OTHER")
    sync.publish_wiki_snapshot(collection)
    with monkeypatch.context() as patch:
        patch.setattr(sync, "publish_wiki_snapshot", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            sync.remove_sources(collection, [sync.source_id(SITE, 7)])
    assert http.post("/wiki/search", json={"query": "PING"}).status_code == 503
    sync._resume_cleanup(collection)
    assert collection.count() == 1
    assert http.post("/wiki/search", json={"query": "PING", "mode": "bm25"}).json() == []
    hit = http.post("/wiki/search", json={"query": "OTHER", "mode": "vector"}).json()[0]
    assert hit["metadata"] == kept


@pytest.mark.parametrize("reason", ["You are not authorized to view this page.", "timeout", None])
def test_missing_search_or_ambiguous_error_does_not_delete(wiki, reason):
    collection, _ = wiki
    seed(collection)
    def respond(request):
        q = json.loads(request.content)["query"]
        if "SearchPages" in q:
            data = {"search": {"results": []}}
        elif "PublicationStates" in q:
            data = {"list": []}
        else:
            return httpx.Response(200, json={"data": {"pages": {"single": None}},
                                            "errors": [{"message": reason, "path": ["pages", "single"]}] if reason else []})
        return httpx.Response(200, json={"data": {"pages": data}})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(WikiProviderError):
            sync.sync_wiki_page(collection, WikiProvider(client, SITE, "dummy"), SITE, "Redis")
    assert collection.count() == 1


def test_confirmed_not_found_on_sync_removes_page(wiki):
    collection, _ = wiki
    seed(collection)
    def respond(request):
        q = json.loads(request.content)["query"]
        if "CheckPage" in q:
            return httpx.Response(200, json={"data": {"pages": {"single": None}},
                                            "errors": [{"message": "This page does not exist.", "path": ["pages", "single"]}]})
        pages = {"list": []} if "PublicationStates" in q else {"search": {"results": []}}
        return httpx.Response(200, json={"data": {"pages": pages}})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(WikiProviderError, match="Removed confirmed"):
            sync.sync_wiki_page(collection, WikiProvider(client, SITE, "dummy"), SITE, "Redis")
    assert collection.count() == 0
    assert json.loads(sync.SNAPSHOT_PATH.read_bytes())["vectors"] == []



def test_recreated_title_does_not_leave_old_page_in_snapshot(wiki, monkeypatch):
    from app.schemas.wiki import WikiPage, WikiSearchHit
    collection, _ = wiki
    seed(collection)
    provider = Mock()
    provider.publication_states.return_value = {9: True}
    provider.missing_by_id.return_value = True
    hit = WikiSearchHit(id="9", title="Redis", description="", path="home", locale="zh", url=SITE+"/zh/home")
    provider.search.return_value = [hit]
    provider.read_source.return_value = WikiPage.model_validate({
        **hit.model_dump(), "content": "NEW", "contentType": "markdown", "updatedAt": "2026-12-11T00:00:00Z"})
    monkeypatch.setattr(sync, "encode_texts", lambda texts: [[1., 0.] for _ in texts])
    sync.sync_wiki_page(collection, provider, SITE, "Redis")
    sync.publish_wiki_snapshot(collection)
    assert collection.count() == 1
    assert not sync.search_wiki_chunks(collection, "PING", mode="bm25")
    assert sync.search_wiki_chunks(collection, "NEW", mode="vector")[0]["metadata"]["page_id"] == 9
