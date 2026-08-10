"""Async orchestration tying `webdav.stat`/`read_bytes` to `extract.py` —
this is the actual fix for the brief's Bug 1 (webdav.read_file mangling
PDFs into UTF-8-replace mojibake).

Lives in its own module rather than folded into `tools.py` because it mixes
awaited work (stat/read_bytes/extract, each offloaded via
`anyio.to_thread.run_sync` since they're sync/blocking) with orchestration
logic (guardrails, page slicing) that doesn't belong in the sync `webdav.py`
or in `tools.py`, which stays a thin `@mcp.tool()` wiring layer with no
business logic of its own elsewhere in the codebase.

Guardrails (max file size, extraction timeout, render page cap, cache TTL
and size cap) are env-configurable (`Config`, brief §7) but every function
here takes them as an explicit `Guardrails` dataclass rather than reaching
for `Config` itself — this module doesn't otherwise know about `Config`,
and a plain dataclass keeps it that way. `DEFAULT_GUARDRAILS` (matching
this module's original hardcoded constants) is the default, so existing
callers/tests that don't pass one are unaffected.
"""

from __future__ import annotations

import io
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

import anyio

from .. import extract
from . import webdav
from .context import NextcloudUserContext
from .links import file_link

if TYPE_CHECKING:
    from ..session.store import Store

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
EXTRACT_TIMEOUT_SECONDS = 30
EXTRACT_CACHE_TTL_SECONDS = 30 * 86400
EXTRACT_CACHE_SIZE_CAP_BYTES = 200 * 1024 * 1024

# Tier-3 rendering guardrails not covered by Config (brief §7 only asks for
# "max pages per render call" to be configurable). A page image costs
# roughly 1.5-2k tokens: DPI bounds keep the *request* cheap, the byte cap
# keeps the *response* cheap regardless of what an oversized page renders to.
MIN_RENDER_DPI = 72
MAX_RENDER_DPI = 200
RENDER_MAX_LONG_EDGE_PX = 1500
RENDER_MAX_TOTAL_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True)
class Guardrails:
    max_file_size_bytes: int = MAX_FILE_SIZE_BYTES
    timeout_seconds: float = EXTRACT_TIMEOUT_SECONDS
    max_render_pages: int = 5
    cache_ttl_seconds: float = EXTRACT_CACHE_TTL_SECONDS
    cache_size_cap_bytes: int = EXTRACT_CACHE_SIZE_CAP_BYTES


DEFAULT_GUARDRAILS = Guardrails()


class FileTooLarge(RuntimeError):
    def __init__(self, path: str, size: int, limit: int):
        self.path = path
        self.size = size
        self.limit = limit
        super().__init__(f"{path} is {size} bytes, exceeding the {limit}-byte extraction limit")


def _result_to_cache(result: extract.ExtractResult) -> dict:
    return asdict(result)


def _result_from_cache(data: dict) -> extract.ExtractResult:
    return extract.ExtractResult(
        mime=data["mime"],
        text=data.get("text"),
        pages=data.get("pages"),
        pages_info=[extract.PageInfo(**p) for p in data.get("pages_info", [])],
        error=data.get("error"),
        metadata=data.get("metadata", {}),
        page_texts=data.get("page_texts", []),
    )


async def _fetch_and_extract(
    ctx: NextcloudUserContext, path: str, store: "Store | None" = None,
    guardrails: Guardrails = DEFAULT_GUARDRAILS,
) -> tuple[dict, extract.ExtractResult]:
    info = await anyio.to_thread.run_sync(webdav.stat, ctx, path)
    if info["content_length"] is not None and info["content_length"] > guardrails.max_file_size_bytes:
        raise FileTooLarge(path, info["content_length"], guardrails.max_file_size_bytes)

    # Cache lookups are keyed on fileid/etag resolved just now via this
    # request's own authenticated ctx (webdav.stat, above) — so Nextcloud's
    # own per-user ACL already gated the fileid before it's ever used as a
    # cache key. Nothing here accepts a caller-supplied fileid directly.
    cacheable = store is not None and info["fileid"] is not None and info["etag"] is not None
    if cacheable:
        cached = await store.get_extract_cache(ctx.base_url, info["fileid"], info["etag"])
        if cached is not None:
            return info, _result_from_cache(cached)

    with anyio.fail_after(guardrails.timeout_seconds):
        data = await anyio.to_thread.run_sync(webdav.read_bytes, ctx, path)
        result = await anyio.to_thread.run_sync(
            extract.extract_text, data, info["content_type"] or "", path
        )

    if cacheable:
        await store.save_extract_cache(
            ctx.base_url, info["fileid"], info["etag"], _result_to_cache(result)
        )
        await store.cleanup_extract_cache(guardrails.cache_ttl_seconds, guardrails.cache_size_cap_bytes)

    return info, result


def _parse_page_range(page_range: str | None, total_pages: int) -> tuple[int, int]:
    """"1-12" -> (1, 12), inclusive, clamped to [1, total_pages]. A bare
    "7" means just page 7. None means the whole document."""
    if not page_range:
        return 1, total_pages
    start_s, _, end_s = page_range.partition("-")
    start = max(1, min(int(start_s), total_pages))
    end = int(end_s) if end_s else start
    end = max(start, min(end, total_pages))
    return start, end


async def read_document(
    ctx: NextcloudUserContext,
    path: str,
    page_range: str | None = None,
    max_chars: int = 50_000,
    store: "Store | None" = None,
    guardrails: Guardrails = DEFAULT_GUARDRAILS,
) -> dict:
    info, result = await _fetch_and_extract(ctx, path, store, guardrails)
    if result.error:
        return {
            "path": path,
            "mime": result.mime,
            "pages": result.pages,
            "returned": None,
            "truncated": False,
            "pages_info": [asdict(p) for p in result.pages_info],
            "text": None,
            "error": result.error,
            "link": file_link(ctx, info["fileid"]),
        }

    total_pages = result.pages or 1
    start, end = _parse_page_range(page_range, total_pages)

    if total_pages > 1 and result.page_texts:
        selected = result.page_texts[start - 1 : end]
        text = "\n\n".join(f"[page {start + i}]\n{t}" for i, t in enumerate(selected))
        returned = f"{start}-{end}"
    else:
        # Single-page (or non-paginated) documents: no page markers needed,
        # and this is exactly what the old plain-text read_file returned.
        text = result.text or ""
        returned = None

    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars]

    return {
        "path": path,
        "mime": result.mime,
        "pages": total_pages,
        "returned": returned,
        "truncated": truncated,
        "pages_info": [asdict(p) for p in result.pages_info],
        "text": text,
        "error": None,
        "link": file_link(ctx, info["fileid"]),
    }


async def find_in_document(
    ctx: NextcloudUserContext, path: str, query: str, context_chars: int = 500,
    store: "Store | None" = None, guardrails: Guardrails = DEFAULT_GUARDRAILS,
) -> list[dict]:
    """Literal (not regex — untrusted user input) case-insensitive
    substring search per page, so Claude can locate a passage before
    reading the whole document into context."""
    info, result = await _fetch_and_extract(ctx, path, store, guardrails)
    if result.error:
        return [{"error": result.error}]

    query_lower = query.lower()
    page_texts = result.page_texts or [result.text or ""]
    hits: list[dict] = []
    for page_num, page_text in enumerate(page_texts, start=1):
        lower = page_text.lower()
        search_from = 0
        while True:
            idx = lower.find(query_lower, search_from)
            if idx == -1:
                break
            ctx_start = max(0, idx - context_chars)
            ctx_end = min(len(page_text), idx + len(query) + context_chars)
            hits.append({"page": page_num, "context": page_text[ctx_start:ctx_end]})
            search_from = idx + max(len(query), 1)
    return hits


async def extract_document_tables(
    ctx: NextcloudUserContext, path: str, pages: list[int] | None = None,
    guardrails: Guardrails = DEFAULT_GUARDRAILS,
) -> list[dict]:
    info = await anyio.to_thread.run_sync(webdav.stat, ctx, path)
    if info["content_length"] is not None and info["content_length"] > guardrails.max_file_size_bytes:
        raise FileTooLarge(path, info["content_length"], guardrails.max_file_size_bytes)
    with anyio.fail_after(guardrails.timeout_seconds):
        data = await anyio.to_thread.run_sync(webdav.read_bytes, ctx, path)
        return await anyio.to_thread.run_sync(
            extract.extract_tables, data, info["content_type"] or "", pages
        )


def _render_pages_sync(data: bytes, pages: list[int], dpi: int) -> dict:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(io.BytesIO(data))
    total_pages = len(pdf)

    images: list[dict] = []
    total_bytes = 0
    byte_capped = False
    for page_num in pages:
        if page_num < 1 or page_num > total_pages:
            continue
        page = pdf[page_num - 1]
        bitmap = page.render(scale=dpi / 72)
        pil_image = bitmap.to_pil()
        pil_image.thumbnail((RENDER_MAX_LONG_EDGE_PX, RENDER_MAX_LONG_EDGE_PX))
        buf = io.BytesIO()
        pil_image.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        if total_bytes + len(png_bytes) > RENDER_MAX_TOTAL_BYTES:
            byte_capped = True
            break
        images.append({"page": page_num, "data": png_bytes})
        total_bytes += len(png_bytes)

    return {"images": images, "pages": total_pages, "byte_capped": byte_capped}


async def render_document_pages(
    ctx: NextcloudUserContext, path: str, pages: list[int], dpi: int = 150,
    guardrails: Guardrails = DEFAULT_GUARDRAILS,
) -> dict:
    """Tier 3: rasterize PDF pages to PNG images — the explicit,
    never-automatic escape hatch for when text extraction looks broken
    (very low text_density, or a no-text-layer error) and there's no OCR
    on this Nextcloud instance to fall back on. A page image costs roughly
    1.5-2k tokens, so page count, DPI and total response bytes are all
    capped here rather than left to the caller."""
    info = await anyio.to_thread.run_sync(webdav.stat, ctx, path)
    if info["content_length"] is not None and info["content_length"] > guardrails.max_file_size_bytes:
        raise FileTooLarge(path, info["content_length"], guardrails.max_file_size_bytes)
    if info["content_type"] != "application/pdf":
        return {
            "images": [], "requested_pages": len(pages), "truncated": False,
            "error": f"render_page only supports PDFs, got {info['content_type']!r}",
        }

    capped_pages = pages[: guardrails.max_render_pages]
    clamped_dpi = max(MIN_RENDER_DPI, min(dpi, MAX_RENDER_DPI))

    with anyio.fail_after(guardrails.timeout_seconds):
        data = await anyio.to_thread.run_sync(webdav.read_bytes, ctx, path)
        rendered = await anyio.to_thread.run_sync(
            _render_pages_sync, data, capped_pages, clamped_dpi
        )

    truncated = rendered["byte_capped"] or len(capped_pages) < len(pages)
    return {
        "images": rendered["images"],
        "requested_pages": len(pages),
        "truncated": truncated,
        "error": None,
    }
