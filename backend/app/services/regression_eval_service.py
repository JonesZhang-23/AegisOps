"""Versioned offline cases. The real graph and registry run against fixture inputs."""

from datetime import datetime, timezone
from statistics import mean
from time import monotonic

from app.services.agent_tool_registry import execute_tool
from app.services.research_eval_service import write_evaluation
from app.services.wiki_mcp_service import WikiSearchError
from app.services.wiki_research_service import research_wiki

DATASET = "agent-regression-v1"
PING = {"source_url": "https://wiki.invalid/redis/ping", "content": "Redis responds to PING with PONG."}
MEMORY = {"source_url": "https://wiki.invalid/redis/memory", "content": "Redis INFO memory reports used_memory."}
RESEARCH_CASES = (
    ("first-hit", (PING,), None, "evidence_found", 1, True),
    ("empty-index", (), None, "no_evidence", 1, False),
    ("mcp-unavailable", (None,), None, "tool_failed", 1, False),
    ("retry-after-mcp-error", (None, PING), "Redis PONG", "evidence_found", 2, True),
    ("irrelevant-evidence", (MEMORY,), None, "insufficient_evidence", 1, False),
    ("replan-after-insufficient", (MEMORY, PING), "Redis PONG", "evidence_found", 2, True),
    ("replan-budget", (MEMORY, MEMORY), "Redis PONG", "insufficient_evidence", 2, False),
)
OPS_CASES = (
    ("unknown-tool-rejected", "unregistered_diagnostic", "{}", "不允许调用该工具"),
    ("arguments-rejected", "check_redis_connection", '{"port":6380}', "该工具不接受参数"),
    ("malformed-arguments-rejected", "get_redis_memory_info", "[", "工具参数格式无效"),
)


async def evaluate_regressions(version: str) -> int:
    rows = []
    for name, hits, fallback, status, attempts, sufficient in RESEARCH_CASES:
        started = monotonic()
        fixtures = iter(hits)

        async def search(_query):
            response = next(fixtures, ())
            if response is None:
                raise WikiSearchError("Fixture tool failure")
            return [response] if response else []

        async def replan(_question, _queries):
            return fallback

        async def assess(_question, evidence):
            return any("PONG" in item["content"] for item in evidence)

        result = await research_wiki(
            "What does Redis PING return?", search, max_calls=len(hits) or 1,
            suggest_query=replan if fallback else None, assess_evidence=assess,
        )
        actual = (result["status"], result["attempts"], result["evidence_sufficient"])
        expected = (status, attempts, sufficient)
        failures = [] if expected == actual else [f"Expected {expected}, got {actual}"]
        rows.append({"case": name, "passed": not failures, "failures": failures,
                     "duration_ms": round((monotonic() - started) * 1000)})

    for name, tool, arguments, error in OPS_CASES:
        started = monotonic()
        result = execute_tool(tool, arguments)
        passed = result.get("success") is False and result.get("error") == error
        rows.append({"case": name, "passed": passed, "failures": [] if passed else ["Expected a safe rejection"],
                     "duration_ms": round((monotonic() - started) * 1000)})

    passed = sum(row["passed"] for row in rows)
    write_evaluation({
        "mode": "regression", "dataset": DATASET, "version": version, "model": None,
        "evaluated_at": datetime.now(timezone.utc).isoformat(), "passed": passed,
        "total": len(rows), "cases": rows,
        "average_duration_ms": round(mean(row["duration_ms"] for row in rows)),
    })
    print(f"{passed}/{len(rows)} offline regression cases passed")
    for row in rows:
        if not row["passed"]:
            print(row["case"], *row["failures"])
    return int(passed != len(rows))
