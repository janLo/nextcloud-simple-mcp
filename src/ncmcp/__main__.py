"""Entry point: run the ASGI app under uvicorn."""

from __future__ import annotations

import uvicorn

from .config import Config
from .logging_config import configure_logging


def main() -> None:
    cfg = Config.from_env()
    configure_logging(cfg.log_level)
    uvicorn.run(
        "ncmcp.server:app",
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level,
        # Disabled: uvicorn's default access log includes the full request
        # line (query string included), which leaks Nextcloud's one-time
        # authorization code and PKCE data for our GET-based OAuth routes.
        # SafeAccessLogMiddleware (wrapped around the app in server.py) logs
        # method+path+status instead, never the query string.
        access_log=False,
    )


if __name__ == "__main__":
    main()
