"""Runtime configuration, read from environment variables.

Kept intentionally small for M1 (skeleton). Auth/Nextcloud settings are added in
later milestones as the façade and clients need them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    log_level: str

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            host=os.environ.get("NCMCP_HOST", "0.0.0.0"),
            port=int(os.environ.get("NCMCP_PORT", "8000")),
            log_level=os.environ.get("NCMCP_LOG_LEVEL", "info"),
        )
