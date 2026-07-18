import httpx
import pytest

from ncmcp.nextcloud.oauth import NextcloudOAuthClient, NextcloudOAuthError


def make_client(handler):
    client = NextcloudOAuthClient(
        base_url="https://cloud.example.com",
        client_id="cid",
        client_secret="csecret",
        redirect_uri="https://ncmcp.example.com/nextcloud/callback",
    )
    return client


def test_build_authorize_url():
    client = NextcloudOAuthClient(
        "https://cloud.example.com", "cid", "csecret", "https://x/callback"
    )
    url = client.build_authorize_url("state123")
    assert url.startswith("https://cloud.example.com/apps/oauth2/authorize?")
    assert "client_id=cid" in url
    assert "state=state123" in url
    assert "redirect_uri=https%3A%2F%2Fx%2Fcallback" in url


async def test_exchange_code_success(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/apps/oauth2/api/v1/token"
        form = dict(httpx.QueryParams(request.content.decode()))
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == "abc"
        return httpx.Response(200, json={
            "access_token": "acc", "refresh_token": "ref", "expires_in": 3600,
        })

    _patch_async_client(monkeypatch, handler)
    client = make_client(handler)
    tokens = await client.exchange_code("abc")
    assert tokens.access_token == "acc"
    assert tokens.refresh_token == "ref"
    assert tokens.expires_in == 3600


async def test_exchange_code_failure(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    _patch_async_client(monkeypatch, handler)
    client = make_client(handler)
    with pytest.raises(NextcloudOAuthError):
        await client.exchange_code("bad")


async def test_get_username(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer acc"
        assert request.headers["OCS-APIRequest"] == "true"
        return httpx.Response(200, json={"ocs": {"data": {"id": "jan"}}})

    _patch_async_client(monkeypatch, handler)
    client = make_client(handler)
    username = await client.get_username("acc")
    assert username == "jan"


def _patch_async_client(monkeypatch, handler):
    import ncmcp.nextcloud.oauth as oauth_mod

    class _Client(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(oauth_mod.httpx, "AsyncClient", _Client)
