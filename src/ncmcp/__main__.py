"""Entry point: run the ASGI app under uvicorn."""

from __future__ import annotations

import uvicorn

from .config import Config


def main() -> None:
    cfg = Config.from_env()
    uvicorn.run(
        "ncmcp.server:app",
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level,
    )


if __name__ == "__main__":
    main()
