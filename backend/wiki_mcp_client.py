"""Discover Wiki MCP tools or run a Wiki search."""

import argparse
import asyncio
import json

from app.services.wiki_mcp_service import search_wiki_via_mcp, wiki_mcp_client


async def run(query: str | None) -> dict:
    async with asyncio.timeout(120), wiki_mcp_client() as client:
        tools = await client.list_tools()
        names = [tool.name for tool in tools.tools]
        if query is None:
            return {"tools": names}
        if "search_wiki" not in names:
            raise RuntimeError("Wiki search tool was not advertised")
        return {"result": await search_wiki_via_mcp(client, query)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.query)), ensure_ascii=True))
    except (RuntimeError, TimeoutError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
