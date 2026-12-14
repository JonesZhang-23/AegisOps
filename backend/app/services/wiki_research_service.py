import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from mcp import MCPError
from opentelemetry.trace import StatusCode

from app.core.telemetry import collect_model_usage, propagator, research_span, summarize_model_usage, tracer
from app.services.wiki_mcp_service import WikiSearchError, search_wiki_via_mcp, wiki_mcp_client
from app.services.public_web_service import PublicSearchError, search_stack_overflow


class ResearchState(TypedDict):
    queries: list[str]
    max_calls: int
    attempts: int
    evidence: list[dict]
    errors: int
    status: str
    evidence_sufficient: bool


async def research_wiki(
    question: str,
    search: Callable[[str], Awaitable[list[dict]]],
    *,
    follow_up_queries: tuple[str, ...] = (),
    max_calls: int = 2,
    suggest_query: Callable[[str, list[str]], Awaitable[str]] | None = None,
    plan_query: Callable[[str, list[str]], Awaitable[str]] | None = None,
    assess_evidence: Callable[[str, list[dict]], Awaitable[bool]] | None = None,
) -> ResearchState:
    question = question.strip()
    if not question or not 1 <= max_calls <= 5:
        raise ValueError("Question must be nonempty and max_calls must be between 1 and 5")

    async def plan(_: ResearchState) -> dict:
        with research_span(tracer, "Plan"):
            queries = list(dict.fromkeys(
                query.strip() for query in (question, *follow_up_queries) if query.strip()
            ))
            if plan_query is not None and not follow_up_queries and max_calls > 1:
                try:
                    backup = (await plan_query(question, queries)).strip()
                except (RuntimeError, TimeoutError):
                    backup = ""
                if 0 < len(backup) <= 1000 and backup.casefold() != question.casefold():
                    queries.append(backup)
            return {"queries": queries}

    async def retrieve(state: ResearchState) -> dict:
        with research_span(tracer, "Retrieve") as span:
            attempt = state["attempts"]
            try:
                hits = await search(state["queries"][attempt])
            except (WikiSearchError, MCPError, TimeoutError):
                span.set_status(StatusCode.ERROR)
                return {"attempts": attempt + 1, "errors": state["errors"] + 1}
            existing = {(item.get("source_url"), item["content"]) for item in state["evidence"]}
            evidence = [*state["evidence"], *(item for item in hits
                        if (item.get("source_url"), item["content"]) not in existing)]
            sufficient = bool(evidence)
            if sufficient and assess_evidence is not None:
                with research_span(tracer, "Assess evidence"):
                    try:
                        sufficient = await assess_evidence(question, evidence)
                    except (RuntimeError, TimeoutError):
                        sufficient = False
            return {"attempts": attempt + 1, "evidence": evidence, "evidence_sufficient": sufficient}

    def route(state: ResearchState) -> str:
        if state["evidence_sufficient"] or state["attempts"] >= state["max_calls"]:
            return "finish"
        if state["attempts"] < len(state["queries"]):
            return "retrieve"
        return "replan" if suggest_query is not None else "finish"

    async def replan(state: ResearchState) -> dict:
        if suggest_query is None:
            return {}
        queries = state["queries"]
        try:
            with research_span(tracer, "Replan"):
                query = (await suggest_query(question, queries)).strip()
        except (RuntimeError, TimeoutError):
            return {"status": "planning_failed"}
        if 0 < len(query) <= 1000 and query.casefold() not in {item.casefold() for item in queries}:
            return {"queries": [*queries, query]}
        return {}

    def route_after_replan(state: ResearchState) -> str:
        return "retrieve" if state["attempts"] < len(state["queries"]) else "finish"

    def finish(state: ResearchState) -> dict:
        if state["evidence"]:
            return {"status": "evidence_found" if state["evidence_sufficient"] else "insufficient_evidence"}
        if state.get("status") == "planning_failed":
            return {"status": "planning_failed"}
        if state["attempts"] >= state["max_calls"] and (
            state["attempts"] < len(state["queries"]) or suggest_query is not None
        ):
            return {"status": "budget_exhausted"}
        return {"status": "tool_failed" if state["errors"] == state["attempts"] else "no_evidence"}

    graph = StateGraph(ResearchState)
    graph.add_node("plan", plan)
    graph.add_node("retrieve", retrieve)
    graph.add_node("replan", replan)
    graph.add_node("finish", finish)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "retrieve")
    graph.add_conditional_edges("retrieve", route, ["retrieve", "replan", "finish"])
    graph.add_conditional_edges("replan", route_after_replan, ["retrieve", "finish"])
    graph.add_edge("finish", END)
    return await graph.compile().ainvoke({
        "max_calls": max_calls, "attempts": 0, "evidence": [], "errors": 0, "evidence_sufficient": False,
    })


async def retrieve_research_evidence(
    question: str, follow_ups: list[str], max_calls: int, report: bool = False,
    *, public_query: str | None = None,
) -> dict:
    carrier: dict[str, str] = {}
    with research_span(tracer, "Research") as span:
        propagator.inject(carrier)
        with collect_model_usage() as calls:
            result = await _retrieve(question, follow_ups, max_calls, report, public_query=public_query)
        return {**result, "trace_id": f"{span.get_span_context().trace_id:032x}",
                "traceparent": carrier["traceparent"], "metrics": {"retrieval_model": summarize_model_usage(calls)}}


async def _retrieve(
    question: str, follow_ups: list[str], max_calls: int, report: bool,
    *, public_query: str | None,
) -> dict:
    suggest_query = None
    assess_evidence = None
    if report:
        from app.services.wiki_report_service import assess_wiki_evidence, suggest_wiki_query

        suggest_query = suggest_wiki_query
        assess_evidence = assess_wiki_evidence
    async with asyncio.timeout(180), wiki_mcp_client() as client:
        tools = await client.list_tools()
        if not any(tool.name == "search_wiki" for tool in tools.tools):
            raise RuntimeError("Wiki search tool was not advertised")
        result = await research_wiki(
            question, partial(search_wiki_via_mcp, client),
            follow_up_queries=tuple(follow_ups), max_calls=max_calls, suggest_query=suggest_query,
            plan_query=suggest_query,
            assess_evidence=assess_evidence if not public_query else None,
        )
    if public_query:
        try:
            with research_span(tracer, "Retrieve public evidence"):
                async with asyncio.timeout(18), httpx.AsyncClient(trust_env=False) as http:
                    public_hits = await search_stack_overflow(http, public_query)
        except (PublicSearchError, TimeoutError):
            public_hits = []
            public_status = "unavailable"
        else:
            public_status = "found" if public_hits else "empty"
        combined = [*result["evidence"], *public_hits]
        sufficient = bool(combined)
        if sufficient and assess_evidence is not None:
            with research_span(tracer, "Assess merged evidence"):
                try:
                    sufficient = await assess_evidence(question, combined)
                except (RuntimeError, TimeoutError):
                    sufficient = False
        result = {
            **result,
            "public_search": public_status,
            "status": ("evidence_found" if sufficient else "insufficient_evidence") if combined else result["status"],
            "evidence_sufficient": sufficient,
            "evidence": combined,
        }
    return result


async def run_wiki_research(
    question: str, follow_ups: list[str], max_calls: int, report: bool = False,
    *, public_query: str | None = None,
) -> dict:
    result = await retrieve_research_evidence(
        question, follow_ups, max_calls, report, public_query=public_query,
    )
    if report:
        from app.services.wiki_report_service import generate_wiki_report

        context = propagator.extract({"traceparent": result["traceparent"]})
        with research_span(tracer, "Report", context=context), collect_model_usage() as calls:
            result["report"] = await generate_wiki_report(
                question, result["evidence"] if result.get("evidence_sufficient", True) else [],
            )
        result["metrics"]["report_model"] = summarize_model_usage(calls)
    return result
