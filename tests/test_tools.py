from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP

from ncmcp.config import Config
from ncmcp.server import mcp
from ncmcp.tools import register_tools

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
    # Sharing & links
    "get_file_link", "list_shares", "delete_share",
}


def _test_config(**overrides) -> Config:
    defaults = dict(
        host="127.0.0.1", port=8000, log_level="info",
        public_base_url="http://127.0.0.1:8000",
        nextcloud_base_url="https://cloud.example.invalid",
        nextcloud_client_id="test-id", nextcloud_client_secret="test-secret",
        encryption_key="test-key", refresh_token_ttl_days=90,
        data_dir=Path("."),
    )
    return Config(**{**defaults, **overrides})


@pytest.mark.asyncio
async def test_all_tools_registered():
    # NCMCP_ENABLE_PUBLIC_SHARES is unset in the test env (conftest.py), so
    # the real server-built `mcp` singleton exercises the "disabled" path —
    # create_share_link must be absent here, not just in EXPECTED_TOOLS.
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    assert "create_share_link" not in names


@pytest.mark.asyncio
async def test_create_share_link_absent_when_cfg_is_none():
    test_mcp = FastMCP(name="test")
    register_tools(test_mcp, "https://cloud.example.invalid")
    names = {t.name for t in await test_mcp.list_tools()}
    assert "create_share_link" not in names
    assert {"get_file_link", "list_shares", "delete_share"} <= names


@pytest.mark.asyncio
async def test_create_share_link_absent_when_disabled_by_config():
    test_mcp = FastMCP(name="test")
    register_tools(test_mcp, "https://cloud.example.invalid", cfg=_test_config(enable_public_shares=False))
    names = {t.name for t in await test_mcp.list_tools()}
    assert "create_share_link" not in names
    assert {"get_file_link", "list_shares", "delete_share"} <= names


@pytest.mark.asyncio
async def test_create_share_link_present_when_enabled_by_config():
    test_mcp = FastMCP(name="test")
    register_tools(test_mcp, "https://cloud.example.invalid", cfg=_test_config(enable_public_shares=True))
    names = {t.name for t in await test_mcp.list_tools()}
    assert "create_share_link" in names
