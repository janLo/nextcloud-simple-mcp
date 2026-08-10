"""MCP tool registration: Files, Calendar, Notes, Search — each executing as
the authenticated request's Nextcloud user (see nextcloud/context.py).

`webdav.py` is sync (wraps a blocking `httpx.Client`), so its tools run it via
`anyio.to_thread.run_sync` to avoid blocking the event loop for every other
in-flight request. `calendar.py`/`notes.py`/`search.py` are natively async.
`documents.py` (read_file/find_in_document/extract_tables/render_page) is
async too, but does its own `anyio.to_thread.run_sync` offloading internally
rather than at this layer — it interleaves several sync/blocking steps (stat,
read_bytes, extraction) with orchestration logic that doesn't belong in
tools.py, which stays a thin wiring layer with no business logic of its own
everywhere else. `store` (the same SQLite `Store` the OAuth façade uses) is
passed straight through to read_file/find_in_document so documents.py can
cache extracted text — optional (defaults to None, meaning "no caching")
so tests can call these tools without standing up a Store. `cfg` supplies
the document-reading guardrails (brief §7); also optional, falling back to
documents.py's own hardcoded `DEFAULT_GUARDRAILS` when omitted.

Registration is a function (not module-level `@mcp.tool()` decorators) so the
base URL is captured once via closure rather than threaded through every call
or read from a global at call time.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Image

from .nextcloud import calendar as cal
from .nextcloud import documents
from .nextcloud import notes as notes_client
from .nextcloud import search as search_client
from .nextcloud import shares as shares_client
from .nextcloud import webdav
from .nextcloud.context import current_user
from .nextcloud.documents import DEFAULT_GUARDRAILS, Guardrails
from .nextcloud.links import file_link

if TYPE_CHECKING:
    from .config import Config
    from .session.store import Store


def register_tools(
    mcp: FastMCP, base_url: str, store: "Store | None" = None, cfg: "Config | None" = None,
) -> None:
    def ctx():
        return current_user(base_url)

    guardrails = (
        Guardrails(
            max_file_size_bytes=cfg.max_extract_file_size_mb * 1024 * 1024,
            timeout_seconds=cfg.extract_timeout_seconds,
            max_render_pages=cfg.max_render_pages,
            cache_ttl_seconds=cfg.extract_cache_ttl_days * 86400,
            cache_size_cap_bytes=cfg.extract_cache_size_cap_mb * 1024 * 1024,
        )
        if cfg is not None
        else DEFAULT_GUARDRAILS
    )

    # -- Files (WebDAV) ---------------------------------------------------- #

    @mcp.tool()
    async def list_files(path: str = "/") -> list[dict]:
        """List a Nextcloud folder's contents (name, type, size, modified)."""
        return await anyio.to_thread.run_sync(webdav.list_files, ctx(), path)

    @mcp.tool()
    async def read_file(path: str, page_range: str | None = None, max_chars: int = 50_000) -> dict:
        """Read a Nextcloud file's content as text (PDFs, Office docs, and
        plain text alike — never raw binary). `page_range` (e.g. "1-12" or
        "7") limits extraction to those pages for multi-page documents;
        omit it to read from the start, up to `max_chars`. The result's
        `pages_info` reports per-page `text_density` and
        `has_table_structure` — a low density or a needed table layout on a
        page means: call `extract_tables` for that page, or `render_page`
        as a last resort if the text layer itself looks broken."""
        return await documents.read_document(ctx(), path, page_range, max_chars, store, guardrails)

    @mcp.tool()
    async def find_in_document(path: str, query: str, context_chars: int = 500) -> list[dict]:
        """Locate a phrase inside a Nextcloud document without reading the
        whole thing into context. Returns each match's page number and
        surrounding text, so you can then call read_file with a narrow
        page_range."""
        return await documents.find_in_document(ctx(), path, query, context_chars, store, guardrails)

    @mcp.tool()
    async def extract_tables(path: str, pages: list[int] | None = None) -> list[dict]:
        """Extract tables from a PDF as markdown, for pages where read_file
        reported has_table_structure. Far cheaper than render_page for the
        common case where OCR read the surrounding prose fine but scrambled
        a table's reading order."""
        return await documents.extract_document_tables(ctx(), path, pages, guardrails)

    @mcp.tool()
    async def render_page(path: str, pages: list[int], dpi: int = 150) -> list:
        """Render PDF pages as images — the last resort when read_file's
        text extraction looks broken (very low text_density, or a
        no-text-layer error) and there's no OCR available on this Nextcloud
        instance. Costs far more tokens than text (roughly 1.5-2k per
        page): never call this automatically, only when text extraction has
        already shown clear signs of failure. Capped at 5 pages per call;
        use dpi=200 for small print, the 150 default otherwise."""
        result = await documents.render_document_pages(ctx(), path, pages, dpi, guardrails)
        if result["error"]:
            return [result["error"]]
        blocks: list = [Image(data=img["data"], format="png") for img in result["images"]]
        if result["truncated"]:
            blocks.append(
                f"Rendered {len(result['images'])} of {result['requested_pages']} "
                "requested pages; response size or page-count cap reached."
            )
        return blocks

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

    # -- Sharing & links ---------------------------------------------------- #

    @mcp.tool()
    async def get_file_link(path: str) -> str:
        """Get the Nextcloud web link for a file. Opens in Nextcloud (Files
        UI or app) for a user who is already logged in and has access to
        it — this is NOT a public link and grants nobody new access. Use
        this whenever the user just wants to open or jump to a file they
        can already see; use create_share_link only when they explicitly
        want to give access to someone without a Nextcloud login."""
        info = await anyio.to_thread.run_sync(webdav.stat, ctx(), path)
        return file_link(ctx(), info["fileid"])

    @mcp.tool()
    async def list_shares(path: str | None = None) -> list[dict]:
        """List public link shares — for one file/folder (path given) or all
        of the user's link shares (path omitted). Each entry includes the
        share id (for delete_share), the public url, expiration, and
        whether it's password protected."""
        return await shares_client.list_shares(ctx(), path)

    @mcp.tool()
    async def delete_share(share_id: str) -> str:
        """Revoke a public link share by id (from create_share_link or
        list_shares). The URL stops working immediately."""
        await shares_client.delete_share(ctx(), share_id)
        return f"deleted share {share_id}"

    if cfg is not None and cfg.enable_public_shares:

        @mcp.tool()
        async def create_share_link(
            path: str,
            password: str | None = None,
            expire_days: int | None = None,
            label: str | None = None,
        ) -> dict:
            """Create a public link to a file/folder that ANYONE with the
            URL can open WITHOUT logging into Nextcloud — use only when the
            user explicitly wants to share with someone outside Nextcloud.
            For opening a file the user themselves already has access to,
            use get_file_link instead, not this.

            The link is read-only (view/download, no upload) and expires
            after expire_days (default: this server's configured default)
            unless expire_days=0 is passed explicitly for a link that never
            expires. Optionally protect it with a password. Revoke it later
            with delete_share."""
            days = cfg.share_default_expire_days if expire_days is None else expire_days
            return await shares_client.create_link_share(ctx(), path, password, days, label)
