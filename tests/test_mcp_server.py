"""The MCP server must import with the installed SDK and expose every tool."""

import asyncio

from brain import mcp_server


def test_mcp_server_registers_tools():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert {tool.name for tool in tools} == {
        "search", "get", "related", "recent", "projects",
        "discover", "add_project", "set_sync", "remove_project",
    }
