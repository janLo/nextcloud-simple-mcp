"""Notes, via the Notes app REST API. Uses Basic auth with the Nextcloud
access token as the password — the Phase 0 spike found this endpoint
rejects Bearer (401) but accepts Basic(username, access_token) (200), unlike
every DAV/OCS endpoint. Same underlying token either way.
"""

from __future__ import annotations

import base64

import httpx

from .context import NextcloudUserContext

NOTES_PATH = "/index.php/apps/notes/api/v1/notes"


class NoteNotFound(Exception):
    pass


def _headers(ctx: NextcloudUserContext) -> dict:
    raw = base64.b64encode(f"{ctx.username}:{ctx.access_token}".encode()).decode()
    return {"Authorization": f"Basic {raw}", "Accept": "application/json"}


def _note_summary(note: dict) -> dict:
    return {
        "id": note["id"],
        "title": note.get("title"),
        "category": note.get("category"),
        "favorite": note.get("favorite", False),
        "modified": note.get("modified"),
    }


def _note_full(note: dict) -> dict:
    return {**_note_summary(note), "content": note.get("content", "")}


async def list_notes(ctx: NextcloudUserContext, category: str | None = None) -> list[dict]:
    params = {"category": category} if category else {}
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(
            f"{ctx.base_url}{NOTES_PATH}", headers=_headers(ctx), params=params
        )
    resp.raise_for_status()
    return [_note_summary(n) for n in resp.json()]


async def get_note(ctx: NextcloudUserContext, note_id: int) -> dict:
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(f"{ctx.base_url}{NOTES_PATH}/{note_id}", headers=_headers(ctx))
    if resp.status_code == 404:
        raise NoteNotFound(note_id)
    resp.raise_for_status()
    return _note_full(resp.json())


async def create_note(
    ctx: NextcloudUserContext, title: str, content: str = "", category: str = ""
) -> dict:
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            f"{ctx.base_url}{NOTES_PATH}",
            headers=_headers(ctx),
            json={"title": title, "content": content, "category": category},
        )
    resp.raise_for_status()
    return _note_full(resp.json())


async def update_note(
    ctx: NextcloudUserContext,
    note_id: int,
    title: str | None = None,
    content: str | None = None,
    category: str | None = None,
) -> dict:
    body = {}
    if title is not None:
        body["title"] = title
    if content is not None:
        body["content"] = content
    if category is not None:
        body["category"] = category
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.put(
            f"{ctx.base_url}{NOTES_PATH}/{note_id}", headers=_headers(ctx), json=body
        )
    if resp.status_code == 404:
        raise NoteNotFound(note_id)
    resp.raise_for_status()
    return _note_full(resp.json())


async def delete_note(ctx: NextcloudUserContext, note_id: int) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.delete(f"{ctx.base_url}{NOTES_PATH}/{note_id}", headers=_headers(ctx))
    if resp.status_code == 404:
        raise NoteNotFound(note_id)
    resp.raise_for_status()
