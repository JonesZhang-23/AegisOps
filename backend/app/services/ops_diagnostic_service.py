from time import monotonic
from typing import Literal

from opentelemetry.trace import StatusCode

from app.core.telemetry import research_span, tracer
from app.services.agent_tool_registry import execute_tool

RedisDiagnostic = Literal[
    "check_redis_connection", "get_redis_memory_info", "get_redis_server_info",
]


def run_redis_diagnostic(tool: RedisDiagnostic) -> dict:
    started = monotonic()
    with research_span(tracer, "Fixed Redis diagnostic", attributes={"tool.name": tool}) as span:
        result = execute_tool(tool, "{}")
        if not result.get("success"):
            span.set_status(StatusCode.ERROR)
    elapsed = round((monotonic() - started) * 1000)
    success = result.get("success", False)
    return {
        "question": tool,
        "answer": "已获取指定工具的实时结果。" if success else result.get("error") or "诊断执行失败。",
        "tool_calls": [{
            "tool_name": tool, "success": success, "result": result, "duration_ms": elapsed,
        }],
        "tool_call_count": 1,
        "trace_id": f"{span.get_span_context().trace_id:032x}",
        "metrics": {"model_calls": 0, "duration_ms": elapsed},
    }
