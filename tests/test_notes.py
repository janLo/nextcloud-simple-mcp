import base64

import httpx
import pytest

from ncmcp.nextcloud import notes
from ncmcp.nextcloud.context import NextcloudUserContext

CTX = NextcloudUserContext(
    base_url="https://cloud.example.com", username="jan", access_token="tok123"
)


def _patch(monkeypatch, handler):
    class _Client(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(notes.httpx, "AsyncClient", _Client)


def _assert_basic_auth(request: httpx.Request):
    expected = "Basic " + base64.b64encode(b"jan:tok123").decode()
    assert request.headers["Authorization"] == expected


async def test_list_notes(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        _assert_basic_auth(request)
        assert request.url.path == "/index.php/apps/notes/api/v1/notes"
        return httpx.Response(200, json=[
            {"id": 1, "title": "A", "category": "", "favorite": False, "modified": 123},
        ])

    _patch(monkeypatch, handler)
    result = await notes.list_notes(CTX)
    assert result == [{"id": 1, "title": "A", "category": "", "favorite": False, "modified": 123}]


async def test_get_note_not_found(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    _patch(monkeypatch, handler)
    with pytest.raises(notes.NoteNotFound):
        await notes.get_note(CTX, 999)


async def test_create_note(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        import json
        payload = json.loads(request.content)
        assert payload == {"title": "T", "content": "C", "category": "cat"}
        return httpx.Response(200, json={
            "id": 5, "title": "T", "content": "C", "category": "cat",
            "favorite": False, "modified": 1,
        })

    _patch(monkeypatch, handler)
    result = await notes.create_note(CTX, "T", "C", "cat")
    assert result["id"] == 5
    assert result["content"] == "C"


async def test_delete_note(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(200)

    _patch(monkeypatch, handler)
    await notes.delete_note(CTX, 5)
    assert calls == ["DELETE"]
