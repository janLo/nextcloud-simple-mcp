"""Brief §7: "Strict per-request user isolation. No global mutable credential
state. Add a test that proves two concurrent users' requests cannot see each
other's tokens."

The isolation mechanism is `contextvars.ContextVar` (mcp.server.auth's
`auth_context_var`), set per-request by `AuthContextMiddleware` and read via
`get_access_token()` in nextcloud/context.py. This test doesn't mock that
mechanism — it drives the real contextvar the same way the middleware does,
across two genuinely concurrent asyncio tasks (each gets its own copy of the
context at creation, which is the actual isolation guarantee), and proves
there's no crosstalk even when execution is deliberately interleaved.
"""

from __future__ import annotations

import asyncio

from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from ncmcp.auth.provider import NCAccessToken
from ncmcp.nextcloud.context import current_user


def _fake_authenticated_user(username: str, nc_token: str) -> AuthenticatedUser:
    access_token = NCAccessToken(
        token=f"our-token-{username}",
        client_id="claude",
        scopes=[],
        expires_at=None,
        resource=None,
        subject=username,
        nc_access_token=nc_token,
        nc_refresh_token=f"nc-refresh-{username}",
        nc_token_expires_at=9999999999.0,
    )
    return AuthenticatedUser(access_token)


async def _simulate_request(username: str, nc_token: str, barrier: asyncio.Barrier) -> tuple[str, str]:
    """Mirrors what AuthContextMiddleware does per real HTTP request: set the
    contextvar for the duration of this task, then read it back via the same
    helper tool functions use. The barrier forces both simulated requests to
    interleave their set/wait/read around each other rather than running
    sequentially, which is the actual concurrency scenario being tested."""
    token = auth_context_var.set(_fake_authenticated_user(username, nc_token))
    try:
        await barrier.wait()
        ctx = current_user("https://cloud.example.com")
        return ctx.username, ctx.access_token
    finally:
        auth_context_var.reset(token)


async def test_concurrent_requests_do_not_see_each_others_tokens():
    barrier = asyncio.Barrier(2)
    results = await asyncio.gather(
        _simulate_request("alice", "nc-token-alice", barrier),
        _simulate_request("bob", "nc-token-bob", barrier),
    )
    by_user = dict(results)
    assert by_user["alice"] == "nc-token-alice"
    assert by_user["bob"] == "nc-token-bob"


async def test_many_concurrent_requests_stay_isolated():
    """Same property, with enough concurrent 'users' that any shared mutable
    state (a module-level dict/list, say) would show cross-contamination."""
    n = 20
    barrier = asyncio.Barrier(n)
    results = await asyncio.gather(
        *(_simulate_request(f"user{i}", f"nc-token-{i}", barrier) for i in range(n))
    )
    for i, (username, token) in enumerate(results):
        assert username == f"user{i}"
        assert token == f"nc-token-{i}"
