"""Nextcloud's built-in oauth2 app, as an upstream OAuth client.

We are an ordinary registered confidential client of Nextcloud here (Admin ->
Security -> OAuth 2.0 clients) — Nextcloud's built-in oauth2 app supports only
`authorization_code` + `refresh_token` grants and has no PKCE, so none is used
on this leg; we hold the client secret server-side. Endpoints and the
Bearer-vs-Basic split below were proven empirically against a real instance in
the Phase 0 spike (see spikes/verify-bearer-dav.py and its results in the
project plan) — not assumed from docs.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

AUTHORIZE_PATH = "/apps/oauth2/authorize"
TOKEN_PATH = "/apps/oauth2/api/v1/token"
OCS_USER_PATH = "/ocs/v2.php/cloud/user"

OCS_HEADERS = {"OCS-APIRequest": "true", "Accept": "application/json"}


class NextcloudOAuthError(Exception):
    """Something about the upstream Nextcloud OAuth exchange failed."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class NextcloudTokens:
    access_token: str
    refresh_token: str
    expires_in: int


class NextcloudOAuthClient:
    def __init__(self, base_url: str, client_id: str, client_secret: str, redirect_uri: str):
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    def build_authorize_url(self, state: str) -> str:
        params = httpx.QueryParams(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "state": state,
            }
        )
        return f"{self.base_url}{AUTHORIZE_PATH}?{params}"

    async def exchange_code(self, code: str) -> NextcloudTokens:
        return await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        )

    async def refresh(self, refresh_token: str) -> NextcloudTokens:
        return await self._token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        )

    async def _token_request(self, data: dict[str, str]) -> NextcloudTokens:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{self.base_url}{TOKEN_PATH}",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code != 200:
            raise NextcloudOAuthError(
                f"Nextcloud token endpoint returned {resp.status_code}", resp.status_code
            )
        body = resp.json()
        return NextcloudTokens(
            access_token=body["access_token"],
            refresh_token=body["refresh_token"],
            expires_in=body["expires_in"],
        )

    async def get_username(self, access_token: str) -> str:
        """OCS control call, also used to learn the authenticated user's id."""
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(
                f"{self.base_url}{OCS_USER_PATH}?format=json",
                headers={**OCS_HEADERS, "Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code != 200:
            raise NextcloudOAuthError(
                f"Nextcloud OCS user endpoint returned {resp.status_code}", resp.status_code
            )
        try:
            return resp.json()["ocs"]["data"]["id"]
        except (KeyError, ValueError) as exc:
            raise NextcloudOAuthError("Unexpected OCS response shape") from exc
