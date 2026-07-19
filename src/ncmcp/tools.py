"""MCP tool registration: Files, Calendar, Notes, Search — each executing as
the authenticated request's Nextcloud user (see nextcloud/context.py).

`webdav.py` is sync (wraps a blocking `httpx.Client`), so its tools run it via
`anyio.to_thread.run_sync` to avoid blocking the event loop for every other
in-flight request. `calendar.py`/`notes.py`/`search.py` are natively async.

Registration is a function (not module-level `@mcp.tool()` decorators) so the
base URL is captured once via closure rather than threaded through every call
or read from a global at call time.
"""

from __future__ import annotations

from datetime import datetime

import anyio
from mcp.server.fastmcp import FastMCP

from .nextcloud import calendar as cal
from .nextcloud import notes as notes_client
from .nextcloud import search as search_client
from .nextcloud import webdav
from .nextcloud.context import current_user


def register_tools(mcp: FastMCP, base_url: str) -> None:
    def ctx():
        return current_user(base_url)

    # -- Files (WebDAV) ---------------------------------------------------- #

    @mcp.tool()
    async def list_files(path: str = "/") -> list[dict]:
        """List a Nextcloud folder's contents (name, type, size, modified)."""
        return await anyio.to_thread.run_sync(webdav.list_files, ctx(), path)

    @mcp.tool()
    async def read_file(path: str) -> str:
        """Read a Nextcloud file's content as text."""
        return await anyio.to_thread.run_sync(webdav.read_file, ctx(), path)

    @mcp.tool()
    async def write_file(path: str, content: str) -> str:
        """Create or overwrite a Nextcloud file with the given text content."""
        await anyio.to_thread.run_sync(webdav.write_file, ctx(), path, content)
        return f"wrote {path}"

    @mcp.tool()
    async def delete_file(path: str) -> str:
        """Delete a Nextcloud file or folder."""
        await anyio.to_thread.run_sync(webdav.delete_file, ctx(), path)
        return f"deleted {path}"

    @mcp.tool()
    async def create_folder(path: str) -> str:
        """Create a folder in Nextcloud Files."""
        await anyio.to_thread.run_sync(webdav.create_folder, ctx(), path)
        return f"created {path}"

    @mcp.tool()
    async def move_file(source: str, destination: str) -> str:
        """Move or rename a Nextcloud file or folder."""
        await anyio.to_thread.run_sync(webdav.move_file, ctx(), source, destination)
        return f"moved {source} -> {destination}"

    @mcp.tool()
    async def copy_file(source: str, destination: str) -> str:
        """Copy a Nextcloud file or folder."""
        await anyio.to_thread.run_sync(webdav.copy_file, ctx(), source, destination)
        return f"copied {source} -> {destination}"

    # -- Calendar (CalDAV) --------------------------------------------------- #

    @mcp.tool()
    async def list_calendars() -> list[dict]:
        """List the user's Nextcloud calendars (id, name)."""
        return await cal.list_calendars(ctx())

    @mcp.tool()
    async def list_events(calendar_id: str, start: datetime, end: datetime) -> list[dict]:
        """List events in a calendar within a date range."""
        return await cal.list_events(ctx(), calendar_id, start, end)

    @mcp.tool()
    async def get_event(calendar_id: str, uid: str) -> dict:
        """Get a single calendar event by its UID."""
        return await cal.get_event(ctx(), calendar_id, uid)

    @mcp.tool()
    async def create_event(
        calendar_id: str,
        summary: str,
        start: datetime,
        end: datetime,
        description: str | None = None,
        location: str | None = None,
    ) -> dict:
        """Create a calendar event."""
        return await cal.create_event(
            ctx(), calendar_id, summary, start, end, description, location
        )

    @mcp.tool()
    async def update_event(
        calendar_id: str,
        uid: str,
        summary: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        description: str | None = None,
        location: str | None = None,
    ) -> dict:
        """Update fields on an existing calendar event. Omitted fields are unchanged."""
        return await cal.update_event(
            ctx(), calendar_id, uid, summary, start, end, description, location
        )

    @mcp.tool()
    async def delete_event(calendar_id: str, uid: str) -> str:
        """Delete a calendar event by its UID."""
        await cal.delete_event(ctx(), calendar_id, uid)
        return f"deleted event {uid}"

    # -- Notes ---------------------------------------------------------------- #

    @mcp.tool()
    async def list_notes(category: str | None = None) -> list[dict]:
        """List Nextcloud Notes, optionally filtered by category."""
        return await notes_client.list_notes(ctx(), category)

    @mcp.tool()
    async def get_note(note_id: int) -> dict:
        """Get a single note's full content by id."""
        return await notes_client.get_note(ctx(), note_id)

    @mcp.tool()
    async def create_note(title: str, content: str = "", category: str = "") -> dict:
        """Create a new note."""
        return await notes_client.create_note(ctx(), title, content, category)

    @mcp.tool()
    async def update_note(
        note_id: int,
        title: str | None = None,
        content: str | None = None,
        category: str | None = None,
    ) -> dict:
        """Update fields on an existing note. Omitted fields are unchanged."""
        return await notes_client.update_note(ctx(), note_id, title, content, category)

    @mcp.tool()
    async def delete_note(note_id: int) -> str:
        """Delete a note by id."""
        await notes_client.delete_note(ctx(), note_id)
        return f"deleted note {note_id}"

    # -- Search ----------------------------------------------------------------- #

    @mcp.tool()
    async def search_content(query: str, limit: int = 20) -> list[dict]:
        """Search Nextcloud content server-side (files, and other indexed apps),
        backed by this instance's fulltextsearch + Elasticsearch install."""
        return await search_client.search_content(ctx(), query, limit)
