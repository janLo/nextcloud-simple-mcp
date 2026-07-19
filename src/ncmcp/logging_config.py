"""Structured logging setup + a safe access-log middleware.

Audited every log call site in this codebase (brief §7: secrets must never
be logged): our own logging is minimal and already careful — but uvicorn's
*default* access log includes the full request line, query string included.
Two of our routes carry sensitive data in query params on GET requests:
`/nextcloud/callback?state=...&code=...` (Nextcloud's one-time authorization
code) and `/authorize?...&code_challenge=...`. The default access log would
put that in plaintext logs. Fixed by disabling uvicorn's access log
(`access_log=False` in __main__.py) and replacing it with
`SafeAccessLogMiddleware`, which logs method + path + status only — never
the query string, never headers (so `Authorization: Bearer ...` never
appears either).
"""

from __future__ import annotations

import logging
import time
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def configure_logging(level: str = "info") -> None:
    logging.basicConfig(level=level.upper(), format=LOG_FORMAT)


class SafeAccessLogMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.logger = logging.getLogger("ncmcp.access")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope["method"]
        path = scope["path"]
        start = time.monotonic()
        status: dict[str, Any] = {}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        await self.app(scope, receive, send_wrapper)
        duration_ms = (time.monotonic() - start) * 1000
        code = status.get("code", "?")
        # The compose healthcheck hits /health every 30s — a successful check
        # is not interesting and just drowns out real traffic. Still log a
        # failing healthcheck, since that's exactly when you'd want to see it.
        if path == "/health" and isinstance(code, int) and 200 <= code < 300:
            return
        self.logger.info("%s %s -> %s (%.1fms)", method, path, code, duration_ms)
