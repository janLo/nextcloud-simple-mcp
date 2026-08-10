"""Async orchestration tying `webdav.stat`/`read_bytes` to `extract.py` —
this is the actual fix for the brief's Bug 1 (webdav.read_file mangling
PDFs into UTF-8-replace mojibake).

Lives in its own module rather than folded into `tools.py` because it mixes
awaited work (stat/read_bytes/extract, each offloaded via
`anyio.to_thread.run_sync` since they're sync/blocking) with orchestration
logic (guardrails, page slicing) that doesn't belong in the sync `webdav.py`
or in `tools.py`, which stays a thin `@mcp.tool()` wiring layer with no
business logic of its own elsewhere in the codebase.

Guardrails (max file size, extraction timeout) are hardcoded constants for
now — never unguarded, even before a later phase makes them env-configurable
(brief §7). At that point these become the *defaults* rather than the only
enforced limits.
"""

from __future__ import annotations

from dataclasses import asdict

import anyio

from .. import extract
from . import webdav
from .context import NextcloudUserContext

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
EXTRACT_TIMEOUT_SECONDS = 30


class FileTooLarge(RuntimeError):
    def __init__(self, path: str, size: int, limit: int):
        self.path = path
        self.size = size
        self.limit = limit
        super().__init__(f"{path} is {size} bytes, exceeding the {limit}-byte extraction limit")


async def _fetch_and_extract(
    ctx: NextcloudUserContext, path: str,
) -> tuple[dict, extract.ExtractResult]:
    info = await anyio.to_thread.run_sync(webdav.stat, ctx, path)
    if info["content_length"] is not None and info["content_length"] > MAX_FILE_SIZE_BYTES:
        raise FileTooLarge(path, info["content_length"], MAX_FILE_SIZE_BYTES)
    with anyio.fail_after(EXTRACT_TIMEOUT_SECONDS):
        data = await anyio.to_thread.run_sync(webdav.read_bytes, ctx, path)
        result = await anyio.to_thread.run_sync(
            extract.extract_text, data, info["content_type"] or "", path
        )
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
) -> dict:
    info, result = await _fetch_and_extract(ctx, path)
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
    }


async def find_in_document(
    ctx: NextcloudUserContext, path: str, query: str, context_chars: int = 500,
) -> list[dict]:
    """Literal (not regex — untrusted user input) case-insensitive
    substring search per page, so Claude can locate a passage before
    reading the whole document into context."""
    info, result = await _fetch_and_extract(ctx, path)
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
) -> list[dict]:
    info = await anyio.to_thread.run_sync(webdav.stat, ctx, path)
    if info["content_length"] is not None and info["content_length"] > MAX_FILE_SIZE_BYTES:
        raise FileTooLarge(path, info["content_length"], MAX_FILE_SIZE_BYTES)
    with anyio.fail_after(EXTRACT_TIMEOUT_SECONDS):
        data = await anyio.to_thread.run_sync(webdav.read_bytes, ctx, path)
        return await anyio.to_thread.run_sync(
            extract.extract_tables, data, info["content_type"] or "", pages
        )
