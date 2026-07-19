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
"""

from __future__ import annotations

import httpx

from .context import NextcloudUserContext

OCS_HEADERS = {"OCS-APIRequest": "true", "Accept": "application/json"}
PREFERRED_PROVIDER_IDS = ("fulltextsearch", "files")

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


async def search_content(ctx: NextcloudUserContext, query: str, limit: int = 20) -> list[dict]:
    async with httpx.AsyncClient(timeout=20) as client:
        provider_id = await _resolve_provider_id(ctx, client)
        resp = await client.get(
            f"{ctx.base_url}/ocs/v2.php/search/providers/{provider_id}/search",
            headers=await _headers(ctx),
            params={"term": query, "limit": limit, "format": "json"},
        )
    resp.raise_for_status()
    data = resp.json()["ocs"]["data"]
    return [
        {
            "title": e.get("title"),
            "subline": e.get("subline"),
            "url": e.get("resourceUrl"),
        }
        for e in data.get("entries", [])
    ]
