import pytest

from ncmcp.server import mcp

EXPECTED_TOOLS = {
    # Files
    "list_files", "read_file", "write_file", "delete_file",
    "create_folder", "move_file", "copy_file",
    "find_in_document", "extract_tables", "render_page",
    # Calendar
    "list_calendars", "list_events", "get_event",
    "create_event", "update_event", "delete_event",
    # Notes
    "list_notes", "get_note", "create_note", "update_note", "delete_note",
    # Search
    "search_content",
}


@pytest.mark.asyncio
async def test_all_tools_registered():
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
