import asyncio
from statistics import mean
from time import monotonic

from app.services.langchain_agent_service import run_agent_langchain
from app.core.telemetry import estimate_model_cost as _estimate_cost

CASES = (
    ("connectivity", "Check whether Redis is reachable right now.", "check_redis_connection", "connected"),
    ("memory", "Check Redis current memory use and fragmentation ratio.", "get_redis_memory_info", "used_memory"),
    ("server", "Check Redis server version, uptime and current connected clients.", "get_redis_server_info", "redis_version"),
)


async def evaluate_ops() -> dict:
    rows = []
    usage = []

    async def run(question: str, **kwargs) -> dict:
        result = await asyncio.to_thread(run_agent_langchain, question, **kwargs)
        usage.append(result.get("metrics", {}))
        return result

    for name, question, expected_tool, expected_field in CASES:
        started = monotonic()
        try:
            result = await run(question)
            calls = result["tool_calls"]
        except Exception:
            calls = []
        rows.append({
            "case": name, "expected_tool": expected_tool,
            "actual_tools": [call["tool_name"] for call in calls],
            "selected_expected_tool": [call["tool_name"] for call in calls] == [expected_tool],
            "expected_data_returned": any(
                call["tool_name"] == expected_tool and call["success"]
                and expected_field in (call["result"].get("data") or {}) for call in calls
            ),
            "successful_calls": sum(bool(call["success"]) for call in calls),
            "tool_calls": len(calls),
            "duration_ms": round((monotonic() - started) * 1000),
        })

    marker = "OPS-EVAL-MARKER-24"
    first = f"Remember the conversation marker {marker}. Only acknowledge it."
    started = monotonic()
    try:
        reply = await run(first)
        follow_up = await run(
            "Repeat the exact marker I gave you in the previous message.",
            history=[{"role": "user", "content": first}, {"role": "assistant", "content": reply["answer"]}],
        )
        completed = marker in follow_up["answer"]
        multi_calls = [*reply["tool_calls"], *follow_up["tool_calls"]]
    except Exception:
        completed, multi_calls = False, []
    multi_ms = round((monotonic() - started) * 1000)

    complete_usage = len(usage) == len(CASES) + 2 and all(
        "input_tokens" in item and "output_tokens" in item for item in usage
    )
    input_tokens = sum(item["input_tokens"] for item in usage) if complete_usage else None
    output_tokens = sum(item["output_tokens"] for item in usage) if complete_usage else None
    return {
        "cases": rows,
        "correct_tool_selections": sum(row["selected_expected_tool"] for row in rows),
        "expected_data_cases": sum(row["expected_data_returned"] for row in rows),
        "selection_total": len(rows),
        "successful_tool_calls": sum(row["successful_calls"] for row in rows) + sum(
            bool(call["success"]) for call in multi_calls
        ),
        "tool_calls": sum(row["tool_calls"] for row in rows) + len(multi_calls),
        "multiturn_completed": int(completed),
        "multiturn_total": 1,
        "average_duration_ms": round(mean([*(row["duration_ms"] for row in rows), multi_ms])),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": _estimate_cost(input_tokens, output_tokens),
    }
