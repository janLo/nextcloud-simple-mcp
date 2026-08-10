"""Server-side search via Nextcloud's Unified Search OCS API — server-side,
permission-aware, backed by this instance's fulltextsearch + Elasticsearch
install (proven working in Phase 0: 200, real results returned). No
client-side crawling; that category of workaround only exists for instances
without a search backend, and this one has one.

The `fulltextsearch` provider id is discovered dynamically (recommended
practice — provider IDs aren't guaranteed stable across app combinations)
and cached module-wide: this is instance-level capability discovery, not
per-user credential state, so sharing it across requests isn't a "global
mutable credential" concern (brief §7) — no token or user data is cached.

A file hit's `resourceUrl` (e.g. `/f/456`) only identifies the fileid — it
doesn't carry a WebDAV path, so a hit couldn't be fed into `read_file`
(the brief's Bug 2: the search→read pipeline was structurally broken, not
just lossy). `webdav.resolve_fileids` closes that gap via DAV `SEARCH`,
scoped to this user's own tree, so a hit for a file this user can't access
simply resolves to nothing rather than leaking its existence.
"""

from __future__ import annotations

import re

import anyio
import httpx

from . import webdav
from .context import NextcloudUserContext
from .links import file_link

OCS_HEADERS = {"OCS-APIRequest": "true", "Accept": "application/json"}
PREFERRED_PROVIDER_IDS = ("fulltextsearch", "files")

_FILE_RESOURCE_URL = re.compile(r"^/f/(\d+)$")

_provider_id_cache: dict[str, str] = {}


async def _headers(ctx: NextcloudUserContext) -> dict:
    return {**OCS_HEADERS, "Authorization": f"Bearer {ctx.access_token}"}


async def _resolve_provider_id(ctx: NextcloudUserContext, client: httpx.AsyncClient) -> str:
    cached = _provider_id_cache.get(ctx.base_url)
    if cached:
        return cached

    resp = await client.get(
        f"{ctx.base_url}/ocs/v2.php/search/providers", headers=await _headers(ctx),
        params={"format": "json"},
    )
    resp.raise_for_status()
    providers = {p["id"] for p in resp.json()["ocs"]["data"]}
    for candidate in PREFERRED_PROVIDER_IDS:
        if candidate in providers:
            _provider_id_cache[ctx.base_url] = candidate
            return candidate
    raise RuntimeError(f"no usable search provider found among {providers}")


def _hit_fileid(entry: dict) -> int | None:
    match = _FILE_RESOURCE_URL.match(entry.get("resourceUrl") or "")
    return int(match.group(1)) if match else None


async def search_content(ctx: NextcloudUserContext, query: str, limit: int = 20) -> list[dict]:
    async with httpx.AsyncClient(timeout=20) as client:
        provider_id = await _resolve_provider_id(ctx, client)
        resp = await client.get(
            f"{ctx.base_url}/ocs/v2.php/search/providers/{provider_id}/search",
            headers=await _headers(ctx),
            params={"term": query, "limit": limit, "format": "json"},
        )
    resp.raise_for_status()
    entries = resp.json()["ocs"]["data"].get("entries", [])

    # Only hits whose resourceUrl is a /f/<fileid> file reference can be
    # chained into read_file; other providers' hits (contacts, deck cards,
    # ...) have nothing to resolve, so they're skipped rather than resolved
    # to nothing per-entry.
    fileids = {fid for e in entries if (fid := _hit_fileid(e)) is not None}
    resolved: dict[int, dict] = {}
    if fileids:
        resolved = await anyio.to_thread.run_sync(webdav.resolve_fileids, ctx, list(fileids))

    results = []
    for e in entries:
        fileid = _hit_fileid(e)
        info = resolved.get(fileid) if fileid is not None else None
        # fulltextsearch entries carry a longer match excerpt under
        # attributes; other providers only ever populate the short subline.
        excerpt = (e.get("attributes") or {}).get("excerpt") or e.get("subline")
        results.append({
            "title": e.get("title"),
            "subline": excerpt,
            "url": e.get("resourceUrl"),
            "path": info["path"] if info else None,
            "fileid": fileid,
            "mime": info["mime"] if info else None,
            "mtime": info["modified"] if info else None,
            "link": file_link(ctx, fileid),
        })
    return results
