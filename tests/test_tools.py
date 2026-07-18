import pytest

from ncmcp.server import mcp


@pytest.mark.asyncio
async def test_hello_tool_is_registered():
    tools = await mcp.list_tools()
    names = [t.name for t in tools]
    assert "hello" in names
