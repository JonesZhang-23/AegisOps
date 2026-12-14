import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.services import wiki_mcp_service, wiki_report_service, wiki_research_service
from app.services.public_web_service import PublicSearchError
from app.services.wiki_mcp_service import WikiSearchError
from app.services.wiki_research_service import research_wiki


def test_research_retries_and_returns_cited_evidence():
    evidence = [{"content": "Redis responds with PONG.", "source_url": "http://wiki.test/en/home"}]
    search = AsyncMock(side_effect=[WikiSearchError("tool error"), evidence])
    result = asyncio.run(research_wiki("Redis", search, follow_up_queries=("Redis PING",)))

    assert result["status"] == "evidence_found"
    assert result["evidence"] == evidence
    assert result["attempts"] == 2
    assert result["errors"] == 1


def test_research_stops_at_budget():
    search = AsyncMock(return_value=[])
    result = asyncio.run(research_wiki(
        "Redis", search, follow_up_queries=("Redis PING",), max_calls=1,
    ))

    assert result["status"] == "budget_exhausted"
    assert result["evidence"] == []
    search.assert_awaited_once_with("Redis")


def test_research_uses_generated_query_within_budget():
    evidence = [{"content": "PONG", "source_url": "http://wiki.test/en/home"}]
    search = AsyncMock(side_effect=[[], evidence])
    suggest = AsyncMock(return_value="Redis PING")
    result = asyncio.run(research_wiki("Redis", search, suggest_query=suggest))
    assert result["queries"] == ["Redis", "Redis PING"]
    assert result["attempts"] == 2
    assert result["evidence"] == evidence
    suggest.assert_awaited_once_with("Redis", ["Redis"])


def test_plan_retries_when_hits_do_not_answer_question():
    irrelevant = {"content": "Redis uses memory.", "source_url": "http://wiki.test/en/memory"}
    relevant = {"content": "PING returns PONG.", "source_url": "http://wiki.test/en/ping"}
    search = AsyncMock(side_effect=[[irrelevant], [relevant]])
    planner = AsyncMock(return_value="Redis PING response")
    assess = AsyncMock(side_effect=[False, True])
    result = asyncio.run(research_wiki(
        "Redis PING", search, plan_query=planner, assess_evidence=assess,
    ))
    assert result["attempts"] == 2
    assert result["evidence_sufficient"] is True
    assert result["evidence"] == [irrelevant, relevant]


def test_report_shares_retrieval_trace_and_assesses_when_public_search_fails(monkeypatch):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    for module in (wiki_mcp_service, wiki_research_service):
        monkeypatch.setattr(module, "tracer", provider.get_tracer("test"))
    hit = {"content": "Redis uses memory.", "source_url": "http://wiki.test/en/memory"}

    @asynccontextmanager
    async def client():
        yield SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(name="search_wiki")])),
            call_tool=AsyncMock(return_value=SimpleNamespace(is_error=False, structured_content={"result": [hit]})),
        )

    monkeypatch.setattr(wiki_research_service, "wiki_mcp_client", client)
    monkeypatch.setattr(wiki_research_service, "search_stack_overflow", AsyncMock(side_effect=PublicSearchError))
    assess = AsyncMock(return_value=False)
    monkeypatch.setattr(wiki_report_service, "assess_wiki_evidence", assess)
    monkeypatch.setattr(wiki_report_service, "generate_wiki_report", AsyncMock(return_value={"citations": []}))

    async def run():
        return await wiki_research_service.run_wiki_research(
            "Redis funding", [], 1, True, public_query="Redis",
        )

    result = asyncio.run(run())
    assert result["public_search"] == "unavailable"
    assert result["status"] == "insufficient_evidence"
    assess.assert_awaited_once_with("Redis funding", [hit])
    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert {"Research", "Plan", "Retrieve", "MCP Tool", "Assess merged evidence", "Report"} <= spans.keys()
    assert {f"{span.context.trace_id:032x}" for span in spans.values()} == {result["trace_id"]}
    assert spans["Report"].parent.span_id == spans["Research"].context.span_id
    provider.shutdown()
