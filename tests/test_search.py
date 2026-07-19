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
    result = await search.search_content(CTX, "invoice")
    assert result == [{"title": "Invoice.pdf", "subline": "Documents", "url": "/f/1"}]
    assert calls == ["/ocs/v2.php/search/providers", "/ocs/v2.php/search/providers/fulltextsearch/search"]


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
