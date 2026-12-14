import asyncio

from mcp import Client

import ops_mcp_server


def test_ops_mcp_exposes_only_fixed_read_only_diagnostics(monkeypatch):
    names = {"check_redis_connection", "get_redis_memory_info", "get_redis_server_info"}
    called = set()

    def run(tool):
        called.add(tool)
        return {"tool_calls": [{"result": {"tool": tool, "success": True}}]}

    monkeypatch.setattr(ops_mcp_server, "run_redis_diagnostic", run)

    async def verify():
        async with Client(ops_mcp_server.server) as client:
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == names
            for name in names:
                result = await client.call_tool(name, {})
                assert not result.is_error
                assert result.structured_content == {"tool": name, "success": True}

    asyncio.run(verify())
    assert called == names
