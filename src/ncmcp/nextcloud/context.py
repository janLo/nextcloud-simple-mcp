"""Per-request Nextcloud user context.

Pulls the current request's authenticated token from the SDK's
`get_access_token()` — backed by a `contextvars.ContextVar` set by
`AuthContextMiddleware` per-request, so there is no global mutable credential
state to leak between concurrent users (brief §7). The object returned is
exactly what `NextcloudAuthProvider.load_access_token()` produced (an
`NCAccessToken`, not the SDK's base `AccessToken`) — no downcasting happens
anywhere in the SDK's auth chain — so its `nc_access_token`/`subject` fields
are available here even though the SDK's own type hint only promises the
base class.
"""

from __future__ import annotations

from dataclasses import dataclass

from mcp.server.auth.middleware.auth_context import get_access_token


class NotAuthenticated(RuntimeError):
    pass


@dataclass(frozen=True)
class NextcloudUserContext:
    base_url: str
    username: str
    access_token: str


def current_user(base_url: str) -> NextcloudUserContext:
    token = get_access_token()
    if token is None:
        # Shouldn't happen: MCP tool routes require auth already. Fail loudly
        # rather than silently falling back to any shared/default credential.
        raise NotAuthenticated("no authenticated Nextcloud user in this request context")
    return NextcloudUserContext(
        base_url=base_url,
        username=token.subject,
        access_token=token.nc_access_token,  # type: ignore[attr-defined]
    )
