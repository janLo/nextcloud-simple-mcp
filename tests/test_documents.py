import pytest
from cryptography.fernet import Fernet

from ncmcp.nextcloud import documents
from ncmcp.nextcloud.context import NextcloudUserContext
from ncmcp.session.encryption import TokenCipher
from ncmcp.session.store import Store

CTX = NextcloudUserContext(
    base_url="https://cloud.example.com", username="jan", access_token="tok123"
)

PDF_STAT = {"content_type": "application/pdf", "content_length": 1000, "etag": '"e1"', "fileid": 1}
TEXT_STAT = {"content_type": "text/plain", "content_length": 20, "etag": '"e2"', "fileid": 2}


def _patch(monkeypatch, stat_result, file_bytes):
    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: stat_result)
    monkeypatch.setattr(documents.webdav, "read_bytes", lambda ctx, path: file_bytes)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.sqlite", TokenCipher(Fernet.generate_key().decode()))


# -- read_document -------------------------------------------------------------- #


async def test_read_document_plain_text_matches_old_read_file_behavior(monkeypatch):
    _patch(monkeypatch, TEXT_STAT, "hello world".encode())
    result = await documents.read_document(CTX, "notes.txt")
    assert result["text"] == "hello world"
    assert result["error"] is None
    assert result["returned"] is None
    assert result["truncated"] is False
    assert result["link"] == "https://cloud.example.com/index.php/f/2"


async def test_read_document_pdf_paginates_with_page_markers(monkeypatch):
    # Patches extract.extract_text directly rather than feeding a real PDF
    # through pypdf: documents.py's contract with extract.py is the
    # ExtractResult shape, which test_extract.py already covers against
    # real PDF fixtures.
    from ncmcp import extract

    fake_result = extract.ExtractResult(
        mime="application/pdf",
        text="[page 1]\nfirst\n\n[page 2]\nsecond\n\n[page 3]\nthird",
        pages=3,
        page_texts=["first", "second", "third"],
        pages_info=[
            extract.PageInfo(page=i, chars=5, text_density="low", has_table_structure=False)
            for i in (1, 2, 3)
        ],
    )
    _patch(monkeypatch, PDF_STAT, b"%PDF-fake")
    monkeypatch.setattr(documents.extract, "extract_text", lambda *a, **k: fake_result)

    result = await documents.read_document(CTX, "doc.pdf", page_range="2-3")
    assert result["returned"] == "2-3"
    assert "[page 2]\nsecond" in result["text"]
    assert "[page 3]\nthird" in result["text"]
    assert "first" not in result["text"]
    assert result["pages"] == 3


async def test_read_document_truncates_and_sets_flag(monkeypatch):
    _patch(monkeypatch, TEXT_STAT, ("x" * 100).encode())
    result = await documents.read_document(CTX, "big.txt", max_chars=10)
    assert result["truncated"] is True
    assert len(result["text"]) == 10


async def test_read_document_no_text_layer_returns_structured_error(monkeypatch):
    from ncmcp import extract

    fake_result = extract.ExtractResult(
        mime="application/pdf", error="no text layer found (3 pages)", pages=3,
    )
    _patch(monkeypatch, PDF_STAT, b"%PDF-fake")
    monkeypatch.setattr(documents.extract, "extract_text", lambda *a, **k: fake_result)

    result = await documents.read_document(CTX, "scanned.pdf")
    assert result["text"] is None
    assert result["error"] == "no text layer found (3 pages)"
    assert result["link"] == "https://cloud.example.com/index.php/f/1"


async def test_read_document_oversized_file_raises_before_download(monkeypatch):
    oversized_stat = {**PDF_STAT, "content_length": documents.MAX_FILE_SIZE_BYTES + 1}
    called = False

    def fail_read_bytes(ctx, path):
        nonlocal called
        called = True
        return b""

    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: oversized_stat)
    monkeypatch.setattr(documents.webdav, "read_bytes", fail_read_bytes)

    with pytest.raises(documents.FileTooLarge):
        await documents.read_document(CTX, "huge.pdf")
    assert called is False  # size guardrail short-circuits before any download


# -- find_in_document ------------------------------------------------------------ #


async def test_find_in_document_returns_page_and_context(monkeypatch):
    from ncmcp import extract

    fake_result = extract.ExtractResult(
        mime="application/pdf",
        text="ignored",
        pages=2,
        page_texts=["the quick brown fox", "a second page with fox again"],
        pages_info=[],
    )
    _patch(monkeypatch, PDF_STAT, b"%PDF-fake")
    monkeypatch.setattr(documents.extract, "extract_text", lambda *a, **k: fake_result)

    hits = await documents.find_in_document(CTX, "doc.pdf", "fox", context_chars=5)
    assert len(hits) == 2
    assert hits[0]["page"] == 1
    assert "fox" in hits[0]["context"]
    assert hits[1]["page"] == 2


async def test_find_in_document_case_insensitive_and_no_match(monkeypatch):
    from ncmcp import extract

    fake_result = extract.ExtractResult(
        mime="text/plain", text="Hello World", pages=1, page_texts=["Hello World"], pages_info=[],
    )
    _patch(monkeypatch, TEXT_STAT, b"Hello World")
    monkeypatch.setattr(documents.extract, "extract_text", lambda *a, **k: fake_result)

    hits = await documents.find_in_document(CTX, "doc.txt", "hello")
    assert len(hits) == 1

    hits_none = await documents.find_in_document(CTX, "doc.txt", "goodbye")
    assert hits_none == []


# -- extract_document_tables ------------------------------------------------------ #


async def test_extract_document_tables_delegates_to_extract(monkeypatch):
    _patch(monkeypatch, PDF_STAT, b"%PDF-fake")
    monkeypatch.setattr(
        documents.extract, "extract_tables",
        lambda data, mime, pages: [{"page": 1, "markdown": "| a |"}],
    )
    result = await documents.extract_document_tables(CTX, "doc.pdf")
    assert result == [{"page": 1, "markdown": "| a |"}]


async def test_extract_document_tables_oversized_file_raises(monkeypatch):
    oversized_stat = {**PDF_STAT, "content_length": documents.MAX_FILE_SIZE_BYTES + 1}
    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: oversized_stat)
    with pytest.raises(documents.FileTooLarge):
        await documents.extract_document_tables(CTX, "huge.pdf")


# -- extraction cache ------------------------------------------------------------- #


async def test_read_document_cache_hit_skips_read_bytes(monkeypatch, store):
    read_bytes_calls = 0

    def counting_read_bytes(ctx, path):
        nonlocal read_bytes_calls
        read_bytes_calls += 1
        return "hello world".encode()

    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: TEXT_STAT)
    monkeypatch.setattr(documents.webdav, "read_bytes", counting_read_bytes)

    first = await documents.read_document(CTX, "notes.txt", store=store)
    second = await documents.read_document(CTX, "notes.txt", store=store)

    assert first["text"] == second["text"] == "hello world"
    assert read_bytes_calls == 1  # second call was served from cache


async def test_read_document_cache_miss_when_etag_changes(monkeypatch, store):
    read_bytes_calls = 0
    current_stat = dict(TEXT_STAT)

    def counting_read_bytes(ctx, path):
        nonlocal read_bytes_calls
        read_bytes_calls += 1
        return b"content"

    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: current_stat)
    monkeypatch.setattr(documents.webdav, "read_bytes", counting_read_bytes)

    await documents.read_document(CTX, "notes.txt", store=store)
    current_stat["etag"] = '"different-etag"'
    await documents.read_document(CTX, "notes.txt", store=store)

    assert read_bytes_calls == 2  # etag changed, so the old cache entry doesn't apply


async def test_read_document_cache_hit_still_calls_stat(monkeypatch, store):
    """Security invariant: a cache hit must never skip the per-request stat()
    call, because that's what re-derives the fileid/etag under this
    request's own authenticated ctx — Nextcloud's ACL check. There is no
    code path that accepts a caller-supplied fileid as a trusted cache key."""
    stat_calls = 0

    def counting_stat(ctx, path):
        nonlocal stat_calls
        stat_calls += 1
        return TEXT_STAT

    monkeypatch.setattr(documents.webdav, "stat", counting_stat)
    monkeypatch.setattr(documents.webdav, "read_bytes", lambda ctx, path: b"hello")

    await documents.read_document(CTX, "notes.txt", store=store)
    await documents.read_document(CTX, "notes.txt", store=store)

    assert stat_calls == 2  # every call re-derives fileid/etag, cached or not


async def test_read_document_without_store_never_caches(monkeypatch, store):
    read_bytes_calls = 0

    def counting_read_bytes(ctx, path):
        nonlocal read_bytes_calls
        read_bytes_calls += 1
        return b"hello"

    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: TEXT_STAT)
    monkeypatch.setattr(documents.webdav, "read_bytes", counting_read_bytes)

    await documents.read_document(CTX, "notes.txt")  # no store passed
    await documents.read_document(CTX, "notes.txt")

    assert read_bytes_calls == 2
    assert await store.get_extract_cache(CTX.base_url, TEXT_STAT["fileid"], TEXT_STAT["etag"]) is None


# -- configurable guardrails (Phase 7) --------------------------------------------- #


async def test_read_document_uses_configured_file_size_limit(monkeypatch):
    big_stat = {**TEXT_STAT, "content_length": 1000}
    _patch(monkeypatch, big_stat, b"x" * 1000)
    tight = documents.Guardrails(max_file_size_bytes=500)
    with pytest.raises(documents.FileTooLarge):
        await documents.read_document(CTX, "big.txt", guardrails=tight)

    # Same file is fine under the default (much larger) limit.
    result = await documents.read_document(CTX, "big.txt")
    assert result["error"] is None


async def test_read_document_uses_configured_timeout(monkeypatch):
    import time

    def slow_read_bytes(ctx, path):
        time.sleep(0.2)
        return b"hello"

    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: TEXT_STAT)
    monkeypatch.setattr(documents.webdav, "read_bytes", slow_read_bytes)

    fast_timeout = documents.Guardrails(timeout_seconds=0.01)
    with pytest.raises(TimeoutError):
        await documents.read_document(CTX, "slow.txt", guardrails=fast_timeout)


async def test_render_document_pages_uses_configured_max_pages(monkeypatch):
    from pathlib import Path

    pdf_bytes = (Path(__file__).parent / "fixtures" / "text_layer.pdf").read_bytes()
    stat = {"content_type": "application/pdf", "content_length": len(pdf_bytes), "etag": '"e"', "fileid": 1}
    monkeypatch.setattr(documents.webdav, "stat", lambda ctx, path: stat)
    monkeypatch.setattr(documents.webdav, "read_bytes", lambda ctx, path: pdf_bytes)

    tight = documents.Guardrails(max_render_pages=1)
    result = await documents.render_document_pages(CTX, "doc.pdf", [1, 2], guardrails=tight)
    assert len(result["images"]) == 1
    assert result["truncated"] is True
