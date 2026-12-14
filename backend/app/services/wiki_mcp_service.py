import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters
from app.core.telemetry import research_span, tracer

SERVER = Path(__file__).resolve().parents[2] / "wiki_mcp_server.py"


class WikiSearchError(RuntimeError):
    """The Wiki MCP call did not return usable evidence."""


async def search_wiki_via_mcp(client: Client, query: str) -> list[dict]:
    with research_span(tracer, "MCP Tool", attributes={"tool.name": "search_wiki"}):
        result = await client.call_tool("search_wiki", {"query": query}, read_timeout_seconds=90)
        hits = (result.structured_content or {}).get("result")
        if result.is_error or not isinstance(hits, list):
            raise WikiSearchError("Wiki search tool call failed")
    return hits


def wiki_mcp_client() -> Client:
    env = {
        name: os.environ[name]
        for name in ("HF_HOME", "HF_HUB_OFFLINE", "PYTHONPATH", "WIKI_TOOL_SOCKET", "OTEL_EXPORTER_OTLP_ENDPOINT")
        if name in os.environ
    }
    env["OTEL_SERVICE_NAME"] = "aegisops-wiki-mcp"
    return Client(StdioServerParameters(
        command=sys.executable, args=["-B", str(SERVER)], env=env,
    ))
