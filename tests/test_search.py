import httpx
import pytest

from ncmcp.nextcloud import search
from ncmcp.nextcloud.context import NextcloudUserContext

CTX = NextcloudUserContext(
    base_url="https://cloud.example.com", username="jan", access_token="tok123"
)


@pytest.fixture(autouse=True)
def _clear_provider_cache():
    search._provider_id_cache.clear()
    yield
    search._provider_id_cache.clear()


def _patch(monkeypatch, handler):
    class _Client(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(search.httpx, "AsyncClient", _Client)


def _patch_resolve_fileids(monkeypatch, mapping):
    monkeypatch.setattr(search.webdav, "resolve_fileids", lambda ctx, fileids: mapping)


async def test_search_content_discovers_provider_and_returns_entries(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer tok123"
        assert request.headers["OCS-APIRequest"] == "true"
        if request.url.path == "/ocs/v2.php/search/providers":
            return httpx.Response(200, json={"ocs": {"data": [
                {"id": "files"}, {"id": "fulltextsearch"},
            ]}})
        assert request.url.path == "/ocs/v2.php/search/providers/fulltextsearch/search"
        assert request.url.params["term"] == "invoice"
        return httpx.Response(200, json={"ocs": {"data": {"entries": [
            {"title": "Invoice.pdf", "subline": "Documents", "resourceUrl": "/f/1"},
        ]}}})

    _patch(monkeypatch, handler)
    _patch_resolve_fileids(monkeypatch, {
        1: {"path": "Documents/Invoice.pdf", "mime": "application/pdf", "modified": "2026-08-01T00:00:00"},
    })
    result = await search.search_content(CTX, "invoice")
    assert result == [{
        "title": "Invoice.pdf",
        "subline": "Documents",
        "url": "/f/1",
        "path": "Documents/Invoice.pdf",
        "fileid": 1,
        "mime": "application/pdf",
        "mtime": "2026-08-01T00:00:00",
        "link": "https://cloud.example.com/index.php/f/1",
    }]
    assert calls == ["/ocs/v2.php/search/providers", "/ocs/v2.php/search/providers/fulltextsearch/search"]


async def test_search_content_full_excerpt_over_truncated_subline(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ocs/v2.php/search/providers":
            return httpx.Response(200, json={"ocs": {"data": [{"id": "fulltextsearch"}]}})
        return httpx.Response(200, json={"ocs": {"data": {"entries": [
            {
                "title": "Invoice.pdf", "subline": "Doc...", "resourceUrl": "/f/1",
                "attributes": {"excerpt": "Full matched context around the search term, unabridged."},
            },
        ]}}})

    _patch(monkeypatch, handler)
    _patch_resolve_fileids(monkeypatch, {})
    result = await search.search_content(CTX, "invoice")
    assert result[0]["subline"] == "Full matched context around the search term, unabridged."


async def test_search_content_non_file_provider_hit_has_no_path_or_fileid(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ocs/v2.php/search/providers":
            return httpx.Response(200, json={"ocs": {"data": [{"id": "fulltextsearch"}]}})
        return httpx.Response(200, json={"ocs": {"data": {"entries": [
            {"title": "Jane Doe", "subline": "Contact", "resourceUrl": "/contacts/jane"},
        ]}}})

    _patch(monkeypatch, handler)
    called = False

    def fail_resolve(ctx, fileids):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(search.webdav, "resolve_fileids", fail_resolve)
    result = await search.search_content(CTX, "jane")
    assert result[0]["path"] is None
    assert result[0]["fileid"] is None
    assert result[0]["mime"] is None
    assert result[0]["mtime"] is None
    assert result[0]["link"] is None
    assert called is False  # no fileids to resolve, so resolve_fileids is never called


async def test_search_content_partial_resolution_leaves_unresolved_hit_pathless(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ocs/v2.php/search/providers":
            return httpx.Response(200, json={"ocs": {"data": [{"id": "fulltextsearch"}]}})
        return httpx.Response(200, json={"ocs": {"data": {"entries": [
            {"title": "Accessible.pdf", "subline": "", "resourceUrl": "/f/1"},
            {"title": "NoAccess.pdf", "subline": "", "resourceUrl": "/f/2"},
        ]}}})

    _patch(monkeypatch, handler)
    _patch_resolve_fileids(monkeypatch, {
        1: {"path": "Accessible.pdf", "mime": "application/pdf", "modified": None},
    })
    result = await search.search_content(CTX, "x")
    assert result[0]["path"] == "Accessible.pdf"
    assert result[1]["fileid"] == 2
    assert result[1]["path"] is None


async def test_search_content_caches_provider_id(monkeypatch):
    provider_list_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal provider_list_calls
        if request.url.path == "/ocs/v2.php/search/providers":
            provider_list_calls += 1
            return httpx.Response(200, json={"ocs": {"data": [{"id": "fulltextsearch"}]}})
        return httpx.Response(200, json={"ocs": {"data": {"entries": []}}})

    _patch(monkeypatch, handler)
    await search.search_content(CTX, "a")
    await search.search_content(CTX, "b")
    assert provider_list_calls == 1  # second call used the cache


async def test_search_content_no_usable_provider(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ocs": {"data": [{"id": "contacts"}]}})

    _patch(monkeypatch, handler)
    with pytest.raises(RuntimeError):
        await search.search_content(CTX, "x")
