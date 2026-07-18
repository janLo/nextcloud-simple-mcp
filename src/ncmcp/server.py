"""ASGI application factory.

M1: a minimal Starlette app exposing GET /health. Later milestones mount the MCP
streamable-HTTP endpoint (M2) and the OAuth façade routes (M3) onto this same app.
Starlette is chosen because the MCP Python SDK's streamable-HTTP transport is itself
built on Starlette/ASGI, so those additions mount naturally.
"""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import __version__


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


def create_app() -> Starlette:
    routes = [
        Route("/health", health, methods=["GET"]),
    ]
    return Starlette(routes=routes)


app = create_app()
