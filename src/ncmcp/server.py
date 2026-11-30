"""ASGI application: MCP streamable-HTTP transport + OAuth façade + plain routes.

Built on `mcp.server.fastmcp.FastMCP` (see the M2 note in the project plan for
why FastMCP must own the whole app rather than being mounted under our own).
The downstream (Claude-facing) OAuth surface — metadata, DCR, PKCE S256
verification, redirect_uri/expiry checks, RFC 6749-compliant errors — is the
SDK's own `mcp.server.auth` machinery, wired up by passing an
`auth_server_provider`. Our own code is `NextcloudAuthProvider` (the
business logic: minting/storing codes and tokens, delegating the actual
authorization step to Nextcloud's login/consent page) plus the
`/nextcloud/callback` route completing that upstream leg.
"""

from __future__ import annotations

import logging

import html
from urllib.parse import urlsplit

from mcp.server.auth.provider import AuthorizeError
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import __version__
from .auth.provider import NextcloudAuthProvider
from .config import Config
from .logging_config import SafeAccessLogMiddleware
from .nextcloud.oauth import NextcloudOAuthClient
from .session.encryption import TokenCipher
from .session.store import Store
from .tools import register_tools

logger = logging.getLogger("ncmcp")

cfg = Config.from_env()

cipher = TokenCipher(cfg.encryption_key)
store = Store(cfg.db_path, cipher)
nc_client = NextcloudOAuthClient(
    base_url=cfg.nextcloud_base_url,
    client_id=cfg.nextcloud_client_id,
    client_secret=cfg.nextcloud_client_secret,
    redirect_uri=cfg.nextcloud_redirect_uri,
)
auth_provider = NextcloudAuthProvider(
    store=store,
    nc_client=nc_client,
    allowed_redirect_uris=set(cfg.allowed_redirect_uris),
    refresh_token_ttl=cfg.refresh_token_ttl_days * 86400,
)

mcp = FastMCP(
    name="ncmcp",
    instructions=(
        "Self-hosted Nextcloud MCP server. Exposes Files (WebDAV), Calendar (CalDAV), "
        "Notes, server-side search, and sharing/links, acting as the authenticated "
        "user's own Nextcloud identity. get_file_link always works (login-gated, not "
        "public); create_share_link (public, unauthenticated links) may be disabled "
        "by this deployment's configuration — if it's not in your tool list, offer "
        "get_file_link instead of claiming public sharing isn't possible."
    ),
    host=cfg.host,
    port=cfg.port,
    streamable_http_path="/mcp",
    # Must stay stateless: a stateful session runs every tool call in the
    # context of its `initialize` request, so get_access_token() would keep
    # returning that first token — dead once the Nextcloud token is refreshed.
    stateless_http=True,
    auth_server_provider=auth_provider,
    auth=AuthSettings(
        issuer_url=cfg.public_base_url,
        resource_server_url=cfg.public_base_url.rstrip("/") + "/mcp",
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    ),
    # DNS-rebinding protection for the /mcp transport. FastMCP only
    # auto-enables this when host is 127.0.0.1/localhost; ours runs as
    # 0.0.0.0 for Docker port mapping, so it stayed OFF until this fix
    # (flagged in the plan's M2 findings, dropped before M5 shipped).
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=cfg.transport_allowed_hosts,
        allowed_origins=cfg.transport_allowed_origins,
    ),
)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


@mcp.custom_route("/nextcloud/callback", methods=["GET"])
async def nextcloud_callback(request: Request) -> RedirectResponse:
    """Nextcloud's own oauth2 app redirects here after the user logs in and
    approves (or denies) access. `state` ties this back to the pending
    authorization we stored when we bounced the browser to Nextcloud."""
    params = request.query_params
    nc_state = params.get("state")
    if not nc_state:
        return JSONResponse({"error": "invalid_request", "error_description": "missing state"}, status_code=400)

    try:
        redirect_url = await auth_provider.complete_nextcloud_callback(
            nc_state,
            nc_code=params.get("code"),
            nc_error=params.get("error"),
        )
    except AuthorizeError as exc:
        logger.warning("Nextcloud callback failed: %s", exc.error_description)
        return JSONResponse(
            {"error": exc.error, "error_description": exc.error_description}, status_code=400
        )

    # Log the redirect target (host/port/path only, no code/state values) so the
    # final browser hop back to the downstream client is diagnosable.
    parts = urlsplit(redirect_url)
    logger.info("Nextcloud callback OK; redirecting browser to %s://%s%s",
                parts.scheme, parts.netloc, parts.path)

    # For loopback (local-test) clients, hand off via a stable page with a
    # clickable link rather than an auto-followed 302. Nextcloud's grant page can
    # fire a second request that cancels an in-flight redirect chain, so the
    # automatic hop to the loopback catcher is unreliable; a user-initiated click
    # is not. Real clients (e.g. Claude, on https) get the normal 302 — their
    # backends follow redirects reliably and don't hit this browser race.
    if parts.hostname in ("127.0.0.1", "localhost", "::1"):
        return HTMLResponse(_loopback_handoff_page(redirect_url))
    return RedirectResponse(url=redirect_url, status_code=302)


def _loopback_handoff_page(redirect_url: str) -> str:
    safe_url = html.escape(redirect_url, quote=True)
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="0;url={safe_url}">
<title>Authorized</title>
<style>
  body {{ font-family: system-ui, sans-serif; max-width: 40rem; margin: 4rem auto;
          padding: 0 1rem; line-height: 1.5; }}
  a.button {{ display: inline-block; margin-top: 1rem; padding: 0.6rem 1.2rem;
              background: #0a7; color: #fff; border-radius: 6px; text-decoration: none; }}
</style></head>
<body>
  <h2>✓ Authorized</h2>
  <p>Returning you to the application. If nothing happens automatically
     (or you saw a Nextcloud error a moment ago), click below:</p>
  <p><a class="button" href="{safe_url}">Return to the application</a></p>
</body></html>"""


register_tools(mcp, cfg.nextcloud_base_url, store, cfg)

# SafeAccessLogMiddleware, not uvicorn's default access log (disabled in
# __main__.py) — the default one includes the full query string, which for
# /nextcloud/callback and /authorize carries Nextcloud's one-time
# authorization code / PKCE data. See logging_config.py.
app = SafeAccessLogMiddleware(mcp.streamable_http_app())
