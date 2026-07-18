#!/usr/bin/env python3
"""M3 end-to-end verification: acts as a Claude-like MCP client against our
own running ncmcp server, driving the *entire* OAuth façade — metadata
discovery, DCR, PKCE S256 authorize, the real Nextcloud login/consent bounce,
token exchange, an authenticated tool call, and refresh rotation.

Not a pytest test: it needs a running ncmcp container/process, a real browser
login against your actual Nextcloud, and a second registered Nextcloud OAuth
client (see .env.example, NEXTCLOUD_OAUTH_CLIENT_ID for the façade). Run it
with the project's own deps (mcp SDK client, httpx):

    uv run python scripts/e2e-oauth-flow.py

Requires NCMCP_DEV_REDIRECT_URIS in .env (and the running server) to include
this script's loopback redirect URI — see LOCAL_REDIRECT_URI below.
"""

import base64
import functools
import hashlib
import http.server
import json
import secrets
import sys
import urllib.parse
import webbrowser
from pathlib import Path

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

# When stdout isn't a real terminal (e.g. piped through a harness's `!`
# session capture), print() block-buffers by default — output before a
# blocking call (like waiting for the OAuth callback below) would otherwise
# never appear until the process exits. Force line buffering so each print
# shows up immediately.
print = functools.partial(print, flush=True)  # noqa: A001

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 8877
LOCAL_REDIRECT_URI = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}/callback"


def load_env(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"Missing {path}. Copy .env.example to .env and fill it in.")
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        env[key.strip()] = val.strip()
    return env


def redact(secret: str) -> str:
    if not secret:
        return "<empty>"
    return f"{secret[:6]}...{secret[-4:]}" if len(secret) > 12 else "***"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    result: dict = {}
    expected_state: str = ""

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        got = {k: v[0] for k, v in params.items()}
        # Ignore callbacks from stale tabs/older runs: only accept our state.
        # (Observed in practice — interleaved runs delivered each other's
        # callbacks and a hard exit here lost the good one.)
        if got.get("state") != _CallbackHandler.expected_state:
            print(f"  (ignoring callback with foreign state {got.get('state')!r} — stale tab?)")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h2>Stale/foreign callback ignored. "
                             b"Close this tab and use the newest one.</h2></body></html>")
            return
        _CallbackHandler.result = got
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body><h2>Done. You can close this tab.</h2></body></html>")

    def log_message(self, *args):
        pass


def bind_callback_server() -> http.server.HTTPServer:
    """Bind BEFORE opening the browser, so a stale instance still holding the
    port fails fast here instead of after the user has already logged in."""
    try:
        return http.server.HTTPServer((CALLBACK_HOST, CALLBACK_PORT), _CallbackHandler)
    except OSError as exc:
        sys.exit(
            f"Cannot bind {LOCAL_REDIRECT_URI}: {exc}\n"
            "Hint: an earlier run of this script is probably still waiting. "
            "Kill it (pkill -f e2e-oauth-flow) and re-run."
        )


def wait_for_callback(httpd: http.server.HTTPServer, expected_state: str) -> dict:
    _CallbackHandler.expected_state = expected_state
    print(f"Waiting for callback on {LOCAL_REDIRECT_URI} ...")
    while not _CallbackHandler.result:
        httpd.handle_request()
    httpd.server_close()
    return _CallbackHandler.result


def main():
    repo_root = Path(__file__).resolve().parent.parent
    env = load_env(repo_root / ".env")
    base = env.get("NCMCP_PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

    print(f"ncmcp server: {base}\n")

    # 1. Discovery
    print("== Discovery ==")
    resp = httpx.get(f"{base}/.well-known/oauth-authorization-server", timeout=10)
    resp.raise_for_status()
    as_meta = resp.json()
    print(f"authorization_endpoint: {as_meta['authorization_endpoint']}")
    print(f"token_endpoint:         {as_meta['token_endpoint']}")
    print(f"registration_endpoint:  {as_meta.get('registration_endpoint')}")
    assert as_meta["code_challenge_methods_supported"] == ["S256"], "expected S256-only PKCE"

    resp = httpx.get(f"{base}/.well-known/oauth-protected-resource/mcp", timeout=10)
    resp.raise_for_status()
    prm = resp.json()
    print(f"protected resource:     {prm['resource']}")
    print(f"authorization_servers:  {prm['authorization_servers']}")
    assert base in prm["authorization_servers"][0]

    # 2. Dynamic Client Registration
    print("\n== Dynamic Client Registration ==")
    resp = httpx.post(
        as_meta["registration_endpoint"],
        json={
            "redirect_uris": [LOCAL_REDIRECT_URI],
            "token_endpoint_auth_method": "client_secret_post",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "client_name": "ncmcp e2e test script",
        },
        timeout=10,
    )
    if resp.status_code != 201:
        sys.exit(
            f"DCR failed ({resp.status_code}): {resp.text}\n"
            f"Hint: does NCMCP_DEV_REDIRECT_URIS in .env include {LOCAL_REDIRECT_URI}? "
            "(restart the server after changing .env)"
        )
    reg = resp.json()
    client_id = reg["client_id"]
    client_secret = reg["client_secret"]
    print(f"client_id:     {redact(client_id)}")
    print(f"client_secret: {redact(client_secret)}")

    # 3. PKCE + /authorize (bounces through the real Nextcloud login)
    print("\n== Authorize (opens your browser -> Nextcloud login) ==")
    code_verifier = b64url(secrets.token_bytes(64))
    code_challenge = b64url(hashlib.sha256(code_verifier.encode()).digest())
    claude_state = secrets.token_urlsafe(16)

    authorize_url = as_meta["authorization_endpoint"] + "?" + urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": LOCAL_REDIRECT_URI,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": claude_state,
            "resource": prm["resource"],
        }
    )
    httpd = bind_callback_server()  # bind before the browser opens — fail fast on stale runs

    print(f"\nOpen this URL, log in to Nextcloud, and approve:\n\n  {authorize_url}\n")
    print("NOTE: on the final 'Grant access' screen, click ONCE and wait — Nextcloud's")
    print("grant form can double-submit, and a second click guarantees it.\n")
    try:
        webbrowser.open(authorize_url)
    except Exception:
        pass

    callback = wait_for_callback(httpd, claude_state)
    if "error" in callback:
        sys.exit(f"Authorization failed: {callback}")
    our_code = callback["code"]
    print(f"\nGot our authorization code: {redact(our_code)}")

    # 4. Token exchange (form-urlencoded, PKCE verifier)
    print("\n== Token exchange ==")
    resp = httpx.post(
        as_meta["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "code": our_code,
            "redirect_uri": LOCAL_REDIRECT_URI,
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": code_verifier,
        },
        timeout=10,
    )
    if resp.status_code != 200:
        sys.exit(f"Token exchange failed ({resp.status_code}): {resp.text}")
    tokens = resp.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]
    print(f"access_token:  {redact(access_token)}")
    print(f"refresh_token: {redact(refresh_token)}")
    print(f"expires_in:    {tokens.get('expires_in')}s")

    # 5. Authenticated MCP call, using the real SDK client (same code path Claude uses)
    print("\n== Authenticated MCP call (real SDK streamable-http client) ==")

    async def call_tool(token: str) -> str:
        async with streamablehttp_client(
            f"{base}/mcp", headers={"Authorization": f"Bearer {token}"}
        ) as (read, write, _get_session_id):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = [t.name for t in tools.tools]
                assert "hello" in names, f"hello tool missing from {names}"
                result = await session.call_tool("hello", {"name": "e2e"})
                return result.content[0].text

    text = anyio.run(call_tool, access_token)
    print(f"tool result: {text!r}")
    assert "Hello, e2e" in text

    # 6. Refresh rotation
    print("\n== Refresh ==")
    resp = httpx.post(
        as_meta["token_endpoint"],
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=10,
    )
    if resp.status_code != 200:
        sys.exit(f"Refresh failed ({resp.status_code}): {resp.text}")
    new_tokens = resp.json()
    new_access = new_tokens["access_token"]
    new_refresh = new_tokens["refresh_token"]
    print(f"new access_token:  {redact(new_access)}")
    print(f"new refresh_token: {redact(new_refresh)}")
    assert new_access != access_token
    assert new_refresh != refresh_token

    # old refresh token must now be rejected (single-use rotation)
    resp = httpx.post(
        as_meta["token_endpoint"],
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=10,
    )
    print(f"reusing OLD refresh token -> status {resp.status_code} "
          f"({'rejected (good)' if resp.status_code != 200 else 'STILL ACCEPTED (bug!)'})")
    assert resp.status_code != 200

    # new access token must still work
    text2 = anyio.run(call_tool, new_access)
    print(f"post-refresh tool result: {text2!r}")
    assert "Hello, e2e" in text2

    # old access token must now be dead (invalidated on refresh rotation)
    old_dead = False
    try:
        anyio.run(call_tool, access_token)
    except Exception:
        old_dead = True
    print(f"old access token after refresh: {'rejected (good)' if old_dead else 'STILL WORKS (bug!)'}")
    assert old_dead

    print("\n" + "=" * 60)
    print("RESULT: PASS — full OAuth façade flow works end to end.")


if __name__ == "__main__":
    main()
