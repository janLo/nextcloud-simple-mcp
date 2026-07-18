import time

import pytest

from ncmcp.session.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.sqlite")


async def test_client_roundtrip(store):
    await store.save_client("abc", {"client_id": "abc", "redirect_uris": ["http://x/"]})
    got = await store.get_client("abc")
    assert got == {"client_id": "abc", "redirect_uris": ["http://x/"]}
    assert await store.get_client("missing") is None


async def test_pending_authorization_is_single_use(store):
    await store.save_pending_authorization(
        "state1",
        client_id="c1",
        redirect_uri="https://claude.ai/api/mcp/auth_callback",
        redirect_uri_explicit=True,
        code_challenge="chal",
        scopes=["files"],
        claude_state="orig-state",
        resource=None,
    )
    got = await store.pop_pending_authorization("state1")
    assert got["client_id"] == "c1"
    assert got["scopes"] == ["files"]
    assert got["redirect_uri_explicit"] is True
    # gone after pop
    assert await store.pop_pending_authorization("state1") is None


async def test_auth_code_lifecycle(store):
    await store.save_auth_code(
        "code1",
        client_id="c1",
        scopes=["files"],
        expires_at=time.time() + 300,
        code_challenge="chal",
        redirect_uri="https://claude.ai/api/mcp/auth_callback",
        redirect_uri_explicit=True,
        resource=None,
        subject="jan",
        nc_access_token="nc-access",
        nc_refresh_token="nc-refresh",
        nc_token_expires_at=time.time() + 3600,
    )
    got = await store.get_auth_code("code1")
    assert got["subject"] == "jan"
    assert got["nc_access_token"] == "nc-access"
    # load doesn't consume
    assert await store.get_auth_code("code1") is not None
    await store.delete_auth_code("code1")
    assert await store.get_auth_code("code1") is None


async def test_refresh_token_single_use_delete(store):
    await store.save_refresh_token(
        "rt1",
        client_id="c1",
        scopes=["files"],
        expires_at=None,
        subject="jan",
        access_token="at1",
        nc_access_token="nc-access",
        nc_refresh_token="nc-refresh",
        nc_token_expires_at=time.time() + 3600,
    )
    assert await store.get_refresh_token("rt1") is not None
    await store.delete_refresh_token("rt1")
    assert await store.get_refresh_token("rt1") is None
