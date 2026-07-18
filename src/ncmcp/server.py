"""ASGI application: MCP streamable-HTTP transport + plain HTTP routes.

Built on `mcp.server.fastmcp.FastMCP` rather than a bare Starlette app we mount
things onto. This matters: `FastMCP.streamable_http_app()` returns a Starlette
instance whose `lifespan=` starts the streamable-HTTP session manager's task
group — required for the transport to work at all. Starlette's `Router` only
runs its *own* lifespan on the ASGI `"lifespan"` scope; it does not forward that
scope into a `Mount()`-ed sub-app. So building our own outer Starlette app and
mounting a separately-constructed FastMCP app under it would silently break the
session manager. Instead we let FastMCP own the single app and register our own
plain HTTP routes (like /health) onto it via its documented `@custom_route`
decorator, which is built for exactly this ("health checks, OAuth callbacks").
The OAuth façade routes (M3) get added the same way.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .config import Config

cfg = Config.from_env()

mcp = FastMCP(
    name="ncmcp",
    instructions="Self-hosted Nextcloud MCP server (skeleton — tools land in M4).",
    host=cfg.host,
    port=cfg.port,
    streamable_http_path="/mcp",
)


@mcp.custom_route("/health", methods=["GET"])
async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


@mcp.tool()
def hello(name: str = "world") -> str:
    """Placeholder tool proving the MCP transport works end to end. Removed once
    real Nextcloud tools land in M4."""
    return f"Hello, {name}! This is the ncmcp skeleton (M2)."


app = mcp.streamable_http_app()
