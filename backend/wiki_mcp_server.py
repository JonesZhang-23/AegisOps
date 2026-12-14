"""Expose local Wiki retrieval over MCP stdio."""

import os
from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field, StringConstraints

from app.services.hybrid_search import Mode
from app.services.wiki_sync_service import open_wiki_index, search_wiki_chunks
from app.services.tool_sandbox_client import SandboxError, invoke_sandbox

server = MCPServer("AegisOps Wiki")


@server.tool()
def search_wiki(
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)],
    top_k: Annotated[int, Field(ge=1, le=10)] = 5,
    mode: Mode = "hybrid",
) -> list[dict]:
    """Find relevant excerpts in the local Wiki index and return source URLs."""
    socket = os.getenv("WIKI_TOOL_SOCKET")
    if socket:
        result = invoke_sandbox(socket, "/wiki/search", {"query": query, "top_k": top_k, "mode": mode})
        if not isinstance(result, list):
            raise SandboxError("Invalid Wiki tool response")
        return result
    with open_wiki_index() as collection:
        return search_wiki_chunks(collection, query, top_k, mode)


if __name__ == "__main__":
    server.run(transport="stdio")
