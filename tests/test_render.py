from pathlib import Path

import pytest

from ncmcp.nextcloud import documents
from ncmcp.nextcloud.context import NextcloudUserContext

CTX = NextcloudUserContext(
    base_url="https://cloud.example.com", username="jan", access_token="tok123"
)
FIXTURES = Path(__file__).parent / "fixtures"
PDF_BYTES = (FIXTURES / "text_layer.pdf").read_bytes()  # 2 pages
PDF_STAT = {"content_type": "application/pdf", "content_length": len(PDF_BYTES), "etag": '"e1"', "fileid": 1}


def _patch(monkeypatch, stat_result=PDF_STAT, file_bytes=PDF_BYTES):
    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: stat_result)
    monkeypatch.setattr(documents.webdav, "read_bytes", lambda ctx, path: file_bytes)


async def test_render_document_pages_returns_png_bytes(monkeypatch):
    _patch(monkeypatch)
    result = await documents.render_document_pages(CTX, "doc.pdf", [1, 2])
    assert result["error"] is None
    assert result["truncated"] is False
    assert len(result["images"]) == 2
    assert result["images"][0]["page"] == 1
    assert result["images"][0]["data"].startswith(b"\x89PNG")


async def test_render_document_pages_caps_page_count(monkeypatch):
    _patch(monkeypatch)
    many_pages = list(range(1, documents.DEFAULT_GUARDRAILS.max_render_pages + 5))
    result = await documents.render_document_pages(CTX, "doc.pdf", many_pages)
    assert len(result["images"]) <= documents.DEFAULT_GUARDRAILS.max_render_pages
    assert result["truncated"] is True


async def test_render_document_pages_out_of_range_pages_are_skipped(monkeypatch):
    _patch(monkeypatch)
    result = await documents.render_document_pages(CTX, "doc.pdf", [1, 999])
    assert len(result["images"]) == 1
    assert result["images"][0]["page"] == 1


async def test_render_document_pages_downscales_to_max_long_edge(monkeypatch):
    _patch(monkeypatch)
    result = await documents.render_document_pages(CTX, "doc.pdf", [1], dpi=200)
    import io

    from PIL import Image as PILImage

    img = PILImage.open(io.BytesIO(result["images"][0]["data"]))
    assert max(img.size) <= documents.RENDER_MAX_LONG_EDGE_PX


async def test_render_document_pages_clamps_dpi(monkeypatch):
    _patch(monkeypatch)
    result_low = await documents.render_document_pages(CTX, "doc.pdf", [1], dpi=1)
    result_high = await documents.render_document_pages(CTX, "doc.pdf", [1], dpi=9999)
    assert result_low["error"] is None
    assert result_high["error"] is None


async def test_render_document_pages_rejects_non_pdf(monkeypatch):
    _patch(monkeypatch, stat_result={**PDF_STAT, "content_type": "text/plain"})
    result = await documents.render_document_pages(CTX, "doc.txt", [1])
    assert result["images"] == []
    assert "only supports PDFs" in result["error"]


async def test_render_document_pages_oversized_file_raises(monkeypatch):
    oversized_stat = {**PDF_STAT, "content_length": documents.MAX_FILE_SIZE_BYTES + 1}
    _patch(monkeypatch, stat_result=oversized_stat)
    with pytest.raises(documents.FileTooLarge):
        await documents.render_document_pages(CTX, "doc.pdf", [1])


async def test_render_document_pages_byte_cap_sets_truncated(monkeypatch):
    _patch(monkeypatch)
    monkeypatch.setattr(documents, "RENDER_MAX_TOTAL_BYTES", 1)
    result = await documents.render_document_pages(CTX, "doc.pdf", [1, 2])
    assert result["truncated"] is True
    assert len(result["images"]) == 0
