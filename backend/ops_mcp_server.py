"""Expose only the approved read-only Redis diagnostics over local stdio."""

from typing import Any

from mcp.server import MCPServer

from app.services.ops_diagnostic_service import run_redis_diagnostic

server = MCPServer("AegisOps Redis Diagnostics")


@server.tool(structured_output=True)
def check_redis_connection() -> dict[str, Any]:
    """Check Redis connectivity using PING."""
    return run_redis_diagnostic("check_redis_connection")["tool_calls"][0]["result"]


@server.tool(structured_output=True)
def get_redis_memory_info() -> dict[str, Any]:
    """Read current Redis memory metrics."""
    return run_redis_diagnostic("get_redis_memory_info")["tool_calls"][0]["result"]


@server.tool(structured_output=True)
def get_redis_server_info() -> dict[str, Any]:
    """Read Redis server uptime and client counts."""
    return run_redis_diagnostic("get_redis_server_info")["tool_calls"][0]["result"]


if __name__ == "__main__":
    server.run(transport="stdio")
