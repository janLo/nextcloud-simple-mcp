import time

import pytest
from cryptography.fernet import Fernet
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from ncmcp.auth.provider import NextcloudAuthProvider
from ncmcp.nextcloud.oauth import NextcloudOAuthError, NextcloudTokens
from ncmcp.session.encryption import TokenCipher
from ncmcp.session.store import Store

CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"


class FakeNextcloudClient:
    def __init__(self):
        self.exchanged_codes: list[str] = []
        self.refreshed_tokens: list[str] = []
        self.fail_exchange = False
        self.fail_refresh = False

    def build_authorize_url(self, state: str) -> str:
        return f"https://cloud.example.com/apps/oauth2/authorize?state={state}"

    async def exchange_code(self, code: str) -> NextcloudTokens:
        self.exchanged_codes.append(code)
        if self.fail_exchange:
            raise NextcloudOAuthError("boom", 400)
        return NextcloudTokens(access_token=f"nc-acc-{code}", refresh_token=f"nc-ref-{code}", expires_in=3600)

    async def refresh(self, refresh_token: str) -> NextcloudTokens:
        self.refreshed_tokens.append(refresh_token)
        if self.fail_refresh:
            raise NextcloudOAuthError("boom", 400)
        return NextcloudTokens(access_token="nc-acc-new", refresh_token="nc-ref-new", expires_in=3600)

    async def get_username(self, access_token: str) -> str:
        return "jan"


@pytest.fixture
def nc_client():
    return FakeNextcloudClient()


@pytest.fixture
def provider(tmp_path, nc_client):
    store = Store(tmp_path / "test.sqlite", TokenCipher(Fernet.generate_key().decode()))
    return NextcloudAuthProvider(store, nc_client, allowed_redirect_uris={CLAUDE_REDIRECT})


def make_client_info(client_id="claude-client", redirect_uris=(CLAUDE_REDIRECT,)):
    return OAuthClientInformationFull(
        client_id=client_id,
        redirect_uris=[AnyUrl(u) for u in redirect_uris],
        token_endpoint_auth_method="client_secret_post",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
    )


async def test_register_client_allowed(provider):
    info = make_client_info()
    await provider.register_client(info)
    got = await provider.get_client("claude-client")
    assert got.client_id == "claude-client"


async def test_register_client_rejects_unlisted_redirect(provider):
    info = make_client_info(redirect_uris=("https://evil.example.com/callback",))
    with pytest.raises(RegistrationError):
        await provider.register_client(info)


async def test_authorize_stores_pending_and_returns_nc_url(provider):
    client = make_client_info()
    await provider.register_client(client)
    params = AuthorizationParams(
        state="claude-state",
        scopes=["files"],
        code_challenge="chal123",
        redirect_uri=AnyUrl(CLAUDE_REDIRECT),
        redirect_uri_provided_explicitly=True,
        resource="https://ncmcp.example.com/mcp",
    )
    url = await provider.authorize(client, params)
    assert url.startswith("https://cloud.example.com/apps/oauth2/authorize?state=")


async def test_full_code_exchange_and_refresh_cycle(provider, nc_client):
    client = make_client_info()
    await provider.register_client(client)
    params = AuthorizationParams(
        state="claude-state",
        scopes=["files"],
        code_challenge="chal123",
        redirect_uri=AnyUrl(CLAUDE_REDIRECT),
        redirect_uri_provided_explicitly=True,
        resource=None,
    )
    nc_authorize_url = await provider.authorize(client, params)
    nc_state = nc_authorize_url.split("state=")[1]

    redirect = await provider.complete_nextcloud_callback(nc_state, "nc-code-1")
    assert redirect.startswith(CLAUDE_REDIRECT)
    assert "code=" in redirect
    assert "state=claude-state" in redirect
    our_code = redirect.split("code=")[1].split("&")[0]

    # replay of nc_state should fail (single-use pending record)
    with pytest.raises(AuthorizeError):
        await provider.complete_nextcloud_callback(nc_state, "nc-code-1")

    auth_code = await provider.load_authorization_code(client, our_code)
    assert auth_code is not None
    assert auth_code.subject == "jan"
    assert auth_code.nc_access_token == "nc-acc-nc-code-1"

    tokens = await provider.exchange_authorization_code(client, auth_code)
    assert tokens.access_token
    assert tokens.refresh_token

    # code is single-use
    assert await provider.load_authorization_code(client, our_code) is None

    access = await provider.load_access_token(tokens.access_token)
    assert access.subject == "jan"
    assert access.nc_access_token == "nc-acc-nc-code-1"

    # refresh: rotates our tokens; NC token is fresh (3600s) so no upstream refresh call
    refresh_obj = await provider.load_refresh_token(client, tokens.refresh_token)
    new_tokens = await provider.exchange_refresh_token(client, refresh_obj, ["files"])
    assert new_tokens.access_token != tokens.access_token
    assert new_tokens.refresh_token != tokens.refresh_token
    assert nc_client.refreshed_tokens == []  # NC token still fresh, no upstream refresh needed

    # old refresh token is now dead (single-use)
    assert await provider.load_refresh_token(client, tokens.refresh_token) is None
    # old access token was invalidated too
    assert await provider.load_access_token(tokens.access_token) is None


async def test_flow_with_no_scopes(provider):
    """Regression: a DCR client registered without a scope produces scopes=None,
    which must round-trip through the store and rebuild into the SDK's
    list[str] models without a validation error (was a 500 on /token)."""
    client = make_client_info()
    await provider.register_client(client)
    params = AuthorizationParams(
        state="claude-state",
        scopes=None,  # no scope requested/registered
        code_challenge="chal123",
        redirect_uri=AnyUrl(CLAUDE_REDIRECT),
        redirect_uri_provided_explicitly=True,
        resource=None,
    )
    nc_authorize_url = await provider.authorize(client, params)
    nc_state = nc_authorize_url.split("state=")[1]
    redirect = await provider.complete_nextcloud_callback(nc_state, "nc-code-x")
    our_code = redirect.split("code=")[1].split("&")[0]

    auth_code = await provider.load_authorization_code(client, our_code)
    assert auth_code is not None
    assert auth_code.scopes == []  # coerced from None

    tokens = await provider.exchange_authorization_code(client, auth_code)
    access = await provider.load_access_token(tokens.access_token)
    assert access.scopes == []
    refresh_obj = await provider.load_refresh_token(client, tokens.refresh_token)
    assert refresh_obj.scopes == []


async def test_refresh_calls_upstream_when_nc_token_near_expiry(provider, nc_client):
    client = make_client_info()
    await provider.register_client(client)
    # Manually mint tokens with a near-expiry NC token.
    oauth_token = await provider._mint_tokens(
        client_id=client.client_id,
        scopes=["files"],
        resource=None,
        subject="jan",
        nc_access_token="nc-old",
        nc_refresh_token="nc-old-refresh",
        nc_token_expires_at=time.time() + 10,  # inside the 300s refresh margin
    )
    refresh_obj = await provider.load_refresh_token(client, oauth_token.refresh_token)
    await provider.exchange_refresh_token(client, refresh_obj, ["files"])
    assert nc_client.refreshed_tokens == ["nc-old-refresh"]


async def test_mint_tokens_caps_expiry_to_embedded_nc_token(provider):
    """Regression: a façade access token must never outlive the Nextcloud
    token it wraps, or tool calls 401 against Nextcloud while our own token
    still validates, with nothing prompting Claude to refresh."""
    client = make_client_info()
    await provider.register_client(client)

    oauth_token = await provider._mint_tokens(
        client_id=client.client_id,
        scopes=["files"],
        resource=None,
        subject="jan",
        nc_access_token="nc-acc",
        nc_refresh_token="nc-ref",
        nc_token_expires_at=time.time() + 600,  # well outside the 300s refresh margin
    )
    # Capped to ~600-60=540s, not the flat 3600s access_token_ttl.
    assert 500 <= oauth_token.expires_in <= 545


async def test_mint_tokens_uses_flat_ttl_when_nc_token_outlives_it(provider):
    """The cap only bites when the NC token expires sooner than our flat TTL
    — when it doesn't, we still use the normal access_token_ttl."""
    client = make_client_info()
    await provider.register_client(client)

    oauth_token = await provider._mint_tokens(
        client_id=client.client_id,
        scopes=["files"],
        resource=None,
        subject="jan",
        nc_access_token="nc-acc",
        nc_refresh_token="nc-ref",
        nc_token_expires_at=time.time() + 999999,  # far in the future
    )
    assert 3595 <= oauth_token.expires_in <= 3600
