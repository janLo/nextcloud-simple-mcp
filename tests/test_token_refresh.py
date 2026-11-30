"""A tool call must act with the Nextcloud token of the request carrying it.

In stateful streamable-HTTP mode the SDK runs every tool call in the task
created by the session's `initialize` request, so `get_access_token()` keeps
returning that first token. After a refresh the old Nextcloud token is dead and
every call 401s upstream. Drives the real ASGI app end to end, since the bug is
in how server.py configures the transport.
"""

from __future__ import annotations

import time

from starlette.testclient import TestClient

from ncmcp import server
from ncmcp.nextcloud.context import current_user


async def _save_token(name: str) -> None:
    await server.store.save_access_token(
        f"facade-{name}",
        client_id="refresh-test-client",
        scopes=[],
        expires_at=int(time.time()) + 600,
        subject="alice",
        nc_access_token=f"nc-{name}",
        nc_refresh_token=f"nc-refresh-{name}",
        nc_token_expires_at=time.time() + 600,
    )


def test_tool_call_uses_token_of_current_request():
    def probe_token() -> str:
        return current_user("https://cloud.example.invalid").access_token

    server.mcp.add_tool(probe_token)
    headers = {"Accept": "application/json, text/event-stream"}

    def post(client, name, method, params, request_id):
        return client.post(
            "/mcp",
            headers={**headers, "Authorization": f"Bearer facade-{name}"},
            json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
        )

    try:
        with TestClient(server.app, base_url="http://127.0.0.1:8000") as client:
            client.portal.call(_save_token, "old")
            client.portal.call(_save_token, "new")

            init = post(
                client,
                "old",
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
                1,
            )
            assert init.status_code == 200
            if session_id := init.headers.get("mcp-session-id"):
                headers["mcp-session-id"] = session_id

            resp = post(client, "new", "tools/call", {"name": "probe_token", "arguments": {}}, 2)
            assert resp.status_code == 200
            assert "nc-new" in resp.text, resp.text
    finally:
        server.mcp._tool_manager._tools.pop("probe_token", None)
