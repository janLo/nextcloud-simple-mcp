"""Our implementation of mcp.server.auth.provider.OAuthAuthorizationServerProvider.

This is the whole façade's business logic. The SDK's TokenHandler/
AuthorizationHandler/RegistrationHandler already implement PKCE S256
verification, redirect_uri/expiry checks, and RFC 6749-compliant error
responses (verified by reading the installed SDK source — see the project
plan's M2 findings) — this class only does the parts specific to us:
DCR redirect_uri allow-listing, minting/storing our own codes and tokens, and
delegating the actual authorization step to Nextcloud's own login/consent
page (the docstring on OAuthAuthorizationServerProvider.authorize() describes
exactly this "MCP server bounces to a 3rd-party OAuth server" shape).

We extend the SDK's AuthorizationCode/RefreshToken/AccessToken models with our
own nc_* fields (the SDK's own comment sanctions this: "it's OK to add fields
to subclasses which should not be exposed externally") so the Nextcloud
tokens travel with our own code/token objects instead of needing a second
store lookup at exchange time.
"""

from __future__ import annotations

import secrets
import time

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from ..nextcloud.oauth import NextcloudOAuthClient, NextcloudOAuthError
from ..session.store import Store

AUTH_CODE_TTL_SECONDS = 300
PENDING_AUTH_TTL_SECONDS = 600
# Refresh the upstream Nextcloud token proactively if it's within this many
# seconds of expiring — Nextcloud access tokens last 3600s (Phase 0 finding).
NC_TOKEN_REFRESH_MARGIN_SECONDS = 300


class NCAuthorizationCode(AuthorizationCode):
    nc_access_token: str
    nc_refresh_token: str
    nc_token_expires_at: float


class NCRefreshToken(RefreshToken):
    access_token: str  # the currently-paired access token, invalidated on rotation
    nc_access_token: str
    nc_refresh_token: str
    nc_token_expires_at: float


class NCAccessToken(AccessToken):
    nc_access_token: str
    nc_refresh_token: str
    nc_token_expires_at: float


class NextcloudAuthProvider(
    OAuthAuthorizationServerProvider[NCAuthorizationCode, NCRefreshToken, NCAccessToken]
):
    def __init__(
        self,
        store: Store,
        nc_client: NextcloudOAuthClient,
        allowed_redirect_uris: set[str],
        access_token_ttl: int = 3600,
        refresh_token_ttl: int | None = None,
    ):
        self.store = store
        self.nc_client = nc_client
        self.allowed_redirect_uris = allowed_redirect_uris
        self.access_token_ttl = access_token_ttl
        # None means "never expire" — kept as an explicit opt-out rather than
        # a magic sentinel, since Nextcloud's own refresh-token expiry
        # behavior is ambiguous (see the plan's M3 findings) and forcing our
        # own TTL is a deliberate safety net, not a mirror of upstream.
        self.refresh_token_ttl = refresh_token_ttl

    # -- DCR ---------------------------------------------------------------- #

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = await self.store.get_client(client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if str(uri) not in self.allowed_redirect_uris:
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description=f"redirect_uri '{uri}' is not allow-listed for this server",
                )
        await self.store.save_client(
            client_info.client_id, client_info.model_dump(mode="json", exclude_none=True)
        )

    # -- authorize: bounce to Nextcloud -------------------------------------- #

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        nc_state = secrets.token_urlsafe(32)
        await self.store.save_pending_authorization(
            nc_state,
            client_id=client.client_id,
            redirect_uri=str(params.redirect_uri),
            redirect_uri_explicit=params.redirect_uri_provided_explicitly,
            code_challenge=params.code_challenge,
            scopes=params.scopes,
            claude_state=params.state,
            resource=params.resource,
        )
        return self.nc_client.build_authorize_url(nc_state)

    async def complete_nextcloud_callback(
        self, nc_state: str, nc_code: str | None, nc_error: str | None = None
    ) -> str:
        """Called from the /nextcloud/callback route (not part of the Protocol) once
        Nextcloud redirects back. Exchanges the Nextcloud code, mints our own
        authorization code, and returns the URL to send the browser back to Claude."""
        pending = await self.store.pop_pending_authorization(nc_state)
        if pending is None:
            raise AuthorizeError(
                error="access_denied", error_description="expired or unknown authorization state"
            )

        if nc_error is not None:
            return construct_redirect_uri(
                pending["redirect_uri"],
                error="access_denied",
                error_description=f"Nextcloud authorization denied: {nc_error}",
                state=pending["claude_state"],
            )

        assert nc_code is not None
        try:
            nc_tokens = await self.nc_client.exchange_code(nc_code)
            username = await self.nc_client.get_username(nc_tokens.access_token)
        except NextcloudOAuthError as exc:
            return construct_redirect_uri(
                pending["redirect_uri"],
                error="server_error",
                error_description=f"Nextcloud token exchange failed: {exc}",
                state=pending["claude_state"],
            )

        our_code = secrets.token_urlsafe(32)
        await self.store.save_auth_code(
            our_code,
            client_id=pending["client_id"],
            scopes=pending["scopes"],
            expires_at=time.time() + AUTH_CODE_TTL_SECONDS,
            code_challenge=pending["code_challenge"],
            redirect_uri=pending["redirect_uri"],
            redirect_uri_explicit=pending["redirect_uri_explicit"],
            resource=pending["resource"],
            subject=username,
            nc_access_token=nc_tokens.access_token,
            nc_refresh_token=nc_tokens.refresh_token,
            nc_token_expires_at=time.time() + nc_tokens.expires_in,
        )
        return construct_redirect_uri(
            pending["redirect_uri"], code=our_code, state=pending["claude_state"]
        )

    # -- authorization code -> tokens ---------------------------------------- #

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> NCAuthorizationCode | None:
        data = await self.store.get_auth_code(authorization_code)
        if data is None:
            return None
        return NCAuthorizationCode(
            code=data["code"],
            scopes=data["scopes"] or [],  # SDK model requires list[str], not None
            expires_at=data["expires_at"],
            client_id=data["client_id"],
            code_challenge=data["code_challenge"],
            redirect_uri=AnyUrl(data["redirect_uri"]),
            redirect_uri_provided_explicitly=data["redirect_uri_explicit"],
            resource=data["resource"],
            subject=data["subject"],
            nc_access_token=data["nc_access_token"],
            nc_refresh_token=data["nc_refresh_token"],
            nc_token_expires_at=data["nc_token_expires_at"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: NCAuthorizationCode
    ) -> OAuthToken:
        # Single-use: the SDK already checked expiry/PKCE/redirect_uri before calling us.
        await self.store.delete_auth_code(authorization_code.code)

        return await self._mint_tokens(
            client_id=authorization_code.client_id,
            scopes=authorization_code.scopes,
            resource=authorization_code.resource,
            subject=authorization_code.subject,
            nc_access_token=authorization_code.nc_access_token,
            nc_refresh_token=authorization_code.nc_refresh_token,
            nc_token_expires_at=authorization_code.nc_token_expires_at,
        )

    # -- refresh -------------------------------------------------------------- #

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> NCRefreshToken | None:
        data = await self.store.get_refresh_token(refresh_token)
        if data is None:
            return None
        return NCRefreshToken(
            token=data["token"],
            client_id=data["client_id"],
            scopes=data["scopes"] or [],
            expires_at=data["expires_at"],
            subject=data["subject"],
            access_token=data["access_token"],
            nc_access_token=data["nc_access_token"],
            nc_refresh_token=data["nc_refresh_token"],
            nc_token_expires_at=data["nc_token_expires_at"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: NCRefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        # Single-use rotation: invalidate the old refresh token AND its paired
        # access token in the same operation (RFC 6749 §10.4 / brief §7).
        await self.store.delete_refresh_token(refresh_token.token)
        await self.store.delete_access_token(refresh_token.access_token)

        nc_access_token = refresh_token.nc_access_token
        nc_refresh_token = refresh_token.nc_refresh_token
        nc_token_expires_at = refresh_token.nc_token_expires_at

        if nc_token_expires_at - time.time() < NC_TOKEN_REFRESH_MARGIN_SECONDS:
            try:
                nc_tokens = await self.nc_client.refresh(nc_refresh_token)
            except NextcloudOAuthError as exc:
                raise TokenError(
                    error="invalid_grant",
                    error_description=f"upstream Nextcloud refresh failed: {exc}",
                ) from exc
            nc_access_token = nc_tokens.access_token
            nc_refresh_token = nc_tokens.refresh_token
            nc_token_expires_at = time.time() + nc_tokens.expires_in

        return await self._mint_tokens(
            client_id=refresh_token.client_id,
            scopes=scopes or refresh_token.scopes,
            resource=None,
            subject=refresh_token.subject,
            nc_access_token=nc_access_token,
            nc_refresh_token=nc_refresh_token,
            nc_token_expires_at=nc_token_expires_at,
        )

    async def _mint_tokens(
        self,
        *,
        client_id: str,
        scopes: list[str],
        resource: str | None,
        subject: str,
        nc_access_token: str,
        nc_refresh_token: str,
        nc_token_expires_at: float,
    ) -> OAuthToken:
        await self.store.cleanup_expired(pending_max_age=PENDING_AUTH_TTL_SECONDS)

        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)
        now = int(time.time())
        # Cap our token's expiry to the embedded Nextcloud token's actual
        # expiry (minus a safety margin), never just the flat TTL. Otherwise
        # a façade token can outlive the NC token it wraps — e.g. minted on a
        # refresh where the upstream 300s margin didn't trigger a fresh NC
        # token — and every tool call would 401 against Nextcloud while our
        # own token still validates, with nothing prompting Claude to retry.
        # The max(..., now + 60) floor guards against an already-near-expiry
        # NC token producing a token that's effectively dead on arrival.
        expires_at = max(min(now + self.access_token_ttl, int(nc_token_expires_at) - 60), now + 60)
        refresh_expires_at = (
            int(time.time()) + self.refresh_token_ttl if self.refresh_token_ttl else None
        )

        await self.store.save_access_token(
            access_token,
            client_id=client_id,
            scopes=scopes,
            expires_at=expires_at,
            resource=resource,
            subject=subject,
            nc_access_token=nc_access_token,
            nc_refresh_token=nc_refresh_token,
            nc_token_expires_at=nc_token_expires_at,
        )
        await self.store.save_refresh_token(
            refresh_token,
            client_id=client_id,
            scopes=scopes,
            expires_at=refresh_expires_at,
            subject=subject,
            access_token=access_token,
            nc_access_token=nc_access_token,
            nc_refresh_token=nc_refresh_token,
            nc_token_expires_at=nc_token_expires_at,
        )
        return OAuthToken(
            access_token=access_token,
            token_type="Bearer",
            expires_in=expires_at - now,
            scope=" ".join(scopes) if scopes else None,
            refresh_token=refresh_token,
        )

    # -- resource server side: verifying bearer tokens from Claude ------------ #

    async def load_access_token(self, token: str) -> NCAccessToken | None:
        data = await self.store.get_access_token(token)
        if data is None:
            return None
        if data["expires_at"] and data["expires_at"] < time.time():
            return None
        return NCAccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=data["scopes"] or [],
            expires_at=data["expires_at"],
            resource=data["resource"],
            subject=data["subject"],
            nc_access_token=data["nc_access_token"],
            nc_refresh_token=data["nc_refresh_token"],
            nc_token_expires_at=data["nc_token_expires_at"],
        )

    async def revoke_token(self, token: NCAccessToken | NCRefreshToken) -> None:
        if isinstance(token, AccessToken):
            await self.store.delete_access_token(token.token)
            return
        data = await self.store.get_refresh_token(token.token)
        if data is not None:
            await self.store.delete_access_token(data["access_token"])
        await self.store.delete_refresh_token(token.token)
