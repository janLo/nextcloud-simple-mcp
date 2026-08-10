"""Runtime configuration, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

# Loopback variants always allowed, independent of the deployed public host —
# needed for local dev/testing (scripts/e2e-oauth-flow.py, MCP Inspector
# hitting 127.0.0.1:8000 directly) regardless of NCMCP_PUBLIC_BASE_URL.
_LOOPBACK_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
_LOOPBACK_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]

CLAUDE_REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"
NEXTCLOUD_CALLBACK_PATH = "/nextcloud/callback"


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    log_level: str

    # Public URL this server is reachable at (the issuer / resource server URL
    # Claude discovers). Defaults to localhost for local dev/testing — real
    # deployment sets this to the public https:// subdomain (M5). Nextcloud's
    # oauth2 app itself requires HTTPS or localhost for the *upstream* leg too,
    # but that's enforced by Nextcloud, not us.
    public_base_url: str

    nextcloud_base_url: str
    nextcloud_client_id: str
    nextcloud_client_secret: str

    # Fernet key encrypting Nextcloud tokens + DCR client secrets at rest
    # (brief §7). Required — no silent unencrypted fallback for security-
    # relevant config. Generate with:
    #   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    encryption_key: str

    # How long our own issued refresh tokens live before they must be
    # re-authorized from scratch (a safety net independent of Nextcloud's own
    # — ambiguous, see the plan's M3 findings — refresh token behavior).
    refresh_token_ttl_days: int

    data_dir: Path

    # Redirect URIs DCR is allowed to register for downstream (Claude) clients.
    # Always includes Claude's fixed callback; extra ones (e.g. for local
    # testing scripts) come from NCMCP_DEV_REDIRECT_URIS, comma-separated.
    allowed_redirect_uris: frozenset[str] = field(default_factory=frozenset)

    # Document-reading guardrails (brief §7). Defaults match the hardcoded
    # values nextcloud/documents.py shipped with before these existed, so
    # setting no env vars changes no behavior.
    max_extract_file_size_mb: int = 50
    extract_timeout_seconds: int = 30
    max_render_pages: int = 5
    extract_cache_ttl_days: int = 30
    extract_cache_size_cap_mb: int = 200

    # Public link sharing (create_share_link). Off by default — creating an
    # unauthenticated URL anyone with it can open is the most outward-facing
    # thing this server can do, so it's opt-in rather than on-by-default like
    # the read-only document tools above. list_shares/delete_share are never
    # gated by this: revocation must stay available even with creation off.
    enable_public_shares: bool = False
    share_default_expire_days: int = 7

    @property
    def nextcloud_redirect_uri(self) -> str:
        return self.public_base_url.rstrip("/") + NEXTCLOUD_CALLBACK_PATH

    @property
    def transport_allowed_hosts(self) -> list[str]:
        """Host header allow-list for the MCP transport's DNS-rebinding
        protection (brief M2 finding: FastMCP only auto-enables this when
        host is 127.0.0.1/localhost — ours runs as 0.0.0.0 for Docker port
        mapping, so it must be set explicitly). Always includes the deployed
        public host (bare, and with an explicit port via `:*`) plus loopback
        variants for local dev/testing."""
        public_host = urlsplit(self.public_base_url).hostname
        hosts = list(_LOOPBACK_HOSTS)
        if public_host:
            hosts += [public_host, f"{public_host}:*"]
        return hosts

    @property
    def transport_allowed_origins(self) -> list[str]:
        """Origin allow-list, same reasoning as transport_allowed_hosts.
        Mainly matters for browser-based MCP clients (e.g. Inspector's web
        UI) — server-to-server calls (Claude's backend) typically send no
        Origin header at all, which the SDK already treats as same-origin."""
        parts = urlsplit(self.public_base_url)
        origins = list(_LOOPBACK_ORIGINS)
        if parts.hostname:
            origins += [f"{parts.scheme}://{parts.hostname}", f"{parts.scheme}://{parts.hostname}:*"]
        return origins

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ncmcp.sqlite"

    @classmethod
    def from_env(cls) -> "Config":
        dev_redirects = os.environ.get("NCMCP_DEV_REDIRECT_URIS", "")
        allowed = {CLAUDE_REDIRECT_URI} | {u.strip() for u in dev_redirects.split(",") if u.strip()}

        encryption_key = os.environ.get("NCMCP_ENCRYPTION_KEY", "")
        if not encryption_key:
            raise RuntimeError(
                "NCMCP_ENCRYPTION_KEY is required (encrypts Nextcloud tokens at rest). "
                'Generate one with: python3 -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())" and add it to .env'
            )

        return cls(
            host=os.environ.get("NCMCP_HOST", "0.0.0.0"),
            port=int(os.environ.get("NCMCP_PORT", "8000")),
            log_level=os.environ.get("NCMCP_LOG_LEVEL", "info"),
            public_base_url=os.environ.get("NCMCP_PUBLIC_BASE_URL", "http://127.0.0.1:8000"),
            nextcloud_base_url=os.environ.get("NEXTCLOUD_BASE_URL", "").rstrip("/"),
            nextcloud_client_id=os.environ.get("NEXTCLOUD_OAUTH_CLIENT_ID", ""),
            nextcloud_client_secret=os.environ.get("NEXTCLOUD_OAUTH_CLIENT_SECRET", ""),
            encryption_key=encryption_key,
            refresh_token_ttl_days=int(os.environ.get("NCMCP_REFRESH_TOKEN_TTL_DAYS", "90")),
            data_dir=Path(os.environ.get("NCMCP_DATA_DIR", "./data")),
            allowed_redirect_uris=frozenset(allowed),
            max_extract_file_size_mb=int(os.environ.get("NCMCP_MAX_EXTRACT_FILE_SIZE_MB", "50")),
            extract_timeout_seconds=int(os.environ.get("NCMCP_EXTRACT_TIMEOUT_SECONDS", "30")),
            max_render_pages=int(os.environ.get("NCMCP_MAX_RENDER_PAGES", "5")),
            extract_cache_ttl_days=int(os.environ.get("NCMCP_EXTRACT_CACHE_TTL_DAYS", "30")),
            extract_cache_size_cap_mb=int(
                os.environ.get("NCMCP_EXTRACT_CACHE_SIZE_CAP_MB", "200")
            ),
            enable_public_shares=os.environ.get("NCMCP_ENABLE_PUBLIC_SHARES", "false").lower()
            in ("1", "true", "yes"),
            share_default_expire_days=int(
                os.environ.get("NCMCP_SHARE_DEFAULT_EXPIRE_DAYS", "7")
            ),
        )
