import time

import pytest
from cryptography.fernet import Fernet

from ncmcp.session.encryption import DecryptionError, TokenCipher
from ncmcp.session.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.sqlite", TokenCipher(Fernet.generate_key().decode()))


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


async def test_nextcloud_tokens_and_client_secret_are_encrypted_at_rest(tmp_path):
    """Brief §7: Nextcloud tokens and DCR client secrets must be encrypted at
    rest. Prove it by reading the raw file bytes — the plaintext must not
    appear anywhere in storage, only via the Store's own decrypt path."""
    db_path = tmp_path / "encrypted.sqlite"
    store = Store(db_path, TokenCipher(Fernet.generate_key().decode()))

    secret_nc_access = "super-secret-nc-access-token"
    secret_nc_refresh = "super-secret-nc-refresh-token"
    secret_client_secret = "super-secret-dcr-client-secret"

    await store.save_auth_code(
        "code1", client_id="c1", scopes=["files"], expires_at=time.time() + 300,
        code_challenge="chal", redirect_uri="https://claude.ai/api/mcp/auth_callback",
        redirect_uri_explicit=True, resource=None, subject="jan",
        nc_access_token=secret_nc_access, nc_refresh_token=secret_nc_refresh,
        nc_token_expires_at=time.time() + 3600,
    )
    await store.save_client("c1", {"client_id": "c1", "client_secret": secret_client_secret})

    raw = db_path.read_bytes()
    assert secret_nc_access.encode() not in raw
    assert secret_nc_refresh.encode() not in raw
    assert secret_client_secret.encode() not in raw

    # ... but the Store's own decrypt path still recovers them correctly.
    auth_code = await store.get_auth_code("code1")
    assert auth_code["nc_access_token"] == secret_nc_access
    assert auth_code["nc_refresh_token"] == secret_nc_refresh
    client = await store.get_client("c1")
    assert client["client_secret"] == secret_client_secret


async def test_wrong_encryption_key_fails_loudly(tmp_path):
    """A wrong/rotated key must raise, never silently return garbage or an
    empty credential."""
    db_path = tmp_path / "test.sqlite"
    store = Store(db_path, TokenCipher(Fernet.generate_key().decode()))
    await store.save_auth_code(
        "code1", client_id="c1", scopes=[], expires_at=time.time() + 300,
        code_challenge="chal", redirect_uri="https://claude.ai/api/mcp/auth_callback",
        redirect_uri_explicit=True, resource=None, subject="jan",
        nc_access_token="acc", nc_refresh_token="ref", nc_token_expires_at=time.time() + 3600,
    )

    store_wrong_key = Store(db_path, TokenCipher(Fernet.generate_key().decode()))
    with pytest.raises(DecryptionError):
        await store_wrong_key.get_auth_code("code1")


async def test_cleanup_expired_removes_stale_rows_only(store):
    now = time.time()
    # Expired auth code -> removed.
    await store.save_auth_code(
        "expired-code", client_id="c1", scopes=[], expires_at=now - 10,
        code_challenge="chal", redirect_uri="https://claude.ai/api/mcp/auth_callback",
        redirect_uri_explicit=True, resource=None, subject="jan",
        nc_access_token="a", nc_refresh_token="b", nc_token_expires_at=now + 3600,
    )
    # Still-valid auth code -> kept.
    await store.save_auth_code(
        "fresh-code", client_id="c1", scopes=[], expires_at=now + 300,
        code_challenge="chal", redirect_uri="https://claude.ai/api/mcp/auth_callback",
        redirect_uri_explicit=True, resource=None, subject="jan",
        nc_access_token="a", nc_refresh_token="b", nc_token_expires_at=now + 3600,
    )
    # Expired access/refresh token pair -> removed.
    await store.save_access_token(
        "expired-at", client_id="c1", scopes=[], expires_at=int(now - 10), resource=None,
        subject="jan", nc_access_token="a", nc_refresh_token="b", nc_token_expires_at=now + 3600,
    )
    # Access token with no expiry -> kept (expires_at IS NULL means "no TTL set").
    await store.save_access_token(
        "no-expiry-at", client_id="c1", scopes=[], expires_at=None, resource=None,
        subject="jan", nc_access_token="a", nc_refresh_token="b", nc_token_expires_at=now + 3600,
    )
    # Stale pending authorization (well past the TTL) -> removed.
    await store._run(
        store._save_pending, "stale-state",
        {"client_id": "c1", "redirect_uri": "https://x/", "redirect_uri_explicit": True,
         "code_challenge": "c", "scopes": None, "claude_state": None, "resource": None},
    )
    await store._run(
        store._conn.execute,
        "UPDATE pending_authorizations SET created_at = ? WHERE nc_state = ?",
        (int(now - 10000), "stale-state"),
    )
    await store._run(store._conn.commit)

    # Old orphan client (no tokens reference it) -> removed.
    await store.save_client("stale-orphan-client", {"client_id": "stale-orphan-client"})
    await store._run(
        store._conn.execute,
        "UPDATE oauth_clients SET created_at = ? WHERE client_id = ?",
        (int(now - 40 * 86400), "stale-orphan-client"),
    )
    # Old client but still referenced by a live token -> kept.
    await store.save_client("stale-active-client", {"client_id": "stale-active-client"})
    await store._run(
        store._conn.execute,
        "UPDATE oauth_clients SET created_at = ? WHERE client_id = ?",
        (int(now - 40 * 86400), "stale-active-client"),
    )
    await store.save_access_token(
        "still-active-at", client_id="stale-active-client", scopes=[], expires_at=None,
        resource=None, subject="jan", nc_access_token="a", nc_refresh_token="b",
        nc_token_expires_at=now + 3600,
    )
    # Recently-registered orphan client -> kept (not old enough yet).
    await store.save_client("fresh-orphan-client", {"client_id": "fresh-orphan-client"})
    await store._run(store._conn.commit)

    await store.cleanup_expired(pending_max_age=600, client_max_age=30 * 86400)

    assert await store.get_auth_code("expired-code") is None
    assert await store.get_auth_code("fresh-code") is not None
    assert await store.get_access_token("expired-at") is None
    assert await store.get_access_token("no-expiry-at") is not None
    assert await store.pop_pending_authorization("stale-state") is None
    assert await store.get_client("stale-orphan-client") is None
    assert await store.get_client("stale-active-client") is not None
    assert await store.get_client("fresh-orphan-client") is not None


# -- document extraction cache --------------------------------------------------- #


async def test_extract_cache_roundtrip(store):
    result = {"mime": "application/pdf", "text": "hello", "pages": 1}
    await store.save_extract_cache("https://cloud.example.com", 42, '"etag1"', result)
    got = await store.get_extract_cache("https://cloud.example.com", 42, '"etag1"')
    assert got == result
    assert await store.get_extract_cache("https://cloud.example.com", 42, '"other-etag"') is None
    assert await store.get_extract_cache("https://cloud.example.com", 999, '"etag1"') is None


async def test_extract_cache_isolated_across_base_urls_with_identical_fileid_etag(store):
    """Same numeric fileid/etag can legitimately arise on two different
    Nextcloud instances — the cache must not let one leak into the other's
    lookup, even though sqlite has no per-user concept of its own here."""
    result_a = {"mime": "text/plain", "text": "alice's server content"}
    result_b = {"mime": "text/plain", "text": "bob's other server content"}
    await store.save_extract_cache("https://alice.example.com", 1, '"e"', result_a)
    await store.save_extract_cache("https://bob.example.com", 1, '"e"', result_b)

    assert await store.get_extract_cache("https://alice.example.com", 1, '"e"') == result_a
    assert await store.get_extract_cache("https://bob.example.com", 1, '"e"') == result_b


async def test_extract_cache_ttl_eviction(store):
    await store.save_extract_cache("https://cloud.example.com", 1, '"e"', {"text": "x"})
    await store._run(
        store._conn.execute,
        "UPDATE extract_cache SET accessed_at = ? WHERE fileid = ?",
        (int(time.time() - 1000), 1),
    )
    await store._run(store._conn.commit)

    await store.cleanup_extract_cache(ttl_seconds=100, size_cap_bytes=10**9)
    assert await store.get_extract_cache("https://cloud.example.com", 1, '"e"') is None


async def test_extract_cache_ttl_keeps_recently_accessed_rows(store):
    await store.save_extract_cache("https://cloud.example.com", 1, '"e"', {"text": "x"})
    await store.cleanup_extract_cache(ttl_seconds=100, size_cap_bytes=10**9)
    assert await store.get_extract_cache("https://cloud.example.com", 1, '"e"') is not None


async def test_extract_cache_size_cap_evicts_least_recently_accessed(store):
    big_text = "x" * 1000
    await store.save_extract_cache("https://cloud.example.com", 1, '"e1"', {"text": big_text})
    await store.save_extract_cache("https://cloud.example.com", 2, '"e2"', {"text": big_text})
    # fileid=1 accessed again, so it's more recently accessed than fileid=2.
    await store.get_extract_cache("https://cloud.example.com", 1, '"e1"')

    total = (await store._run(
        lambda: store._conn.execute("SELECT SUM(size_bytes) FROM extract_cache").fetchone()
    ))[0]

    await store.cleanup_extract_cache(ttl_seconds=10**9, size_cap_bytes=total - 1)

    assert await store.get_extract_cache("https://cloud.example.com", 2, '"e2"') is None
    assert await store.get_extract_cache("https://cloud.example.com", 1, '"e1"') is not None
