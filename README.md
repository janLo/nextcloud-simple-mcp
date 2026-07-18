# ncmcp — self-hosted Nextcloud MCP server

A self-hosted remote [MCP](https://modelcontextprotocol.io) server that exposes your
Nextcloud (Files, Calendar, Notes, and server-side search) as tools for a Claude.ai
custom connector. It runs beside your Nextcloud, behind your reverse proxy, and
authenticates users against your own Nextcloud via an OAuth façade — no app passwords in
config, revocation via Nextcloud's Security settings.

> **Status:** early build. Phase 0 (verifying Nextcloud OAuth tokens work against the DAV
> APIs) has passed. Milestones M1–M5 are in progress. See the project plan for scope.

## Auth model — read this

Authenticating through your Nextcloud OAuth grants this server **full access to your
Nextcloud account**. Nextcloud does not enforce OAuth scopes on its own APIs, so this is
**not** least-privilege access. The value of the design is UX and lifecycle: you log in on
your own Nextcloud, nothing is pasted into config files, and you can revoke access at any
time from Nextcloud → Settings → Security → Devices & sessions.

## Development

```sh
uv sync --extra dev      # create venv, install deps
uv run pytest            # run tests
uv run ncmcp             # run the server (defaults to 0.0.0.0:8000)
```

## Deployment

```sh
docker compose up -d     # builds and runs; binds 127.0.0.1:8000 only
curl http://127.0.0.1:8000/health
```

The container is intentionally reachable only on loopback — put your TLS-terminating
reverse proxy (nginx) in front of it on a dedicated subdomain. Proxy config and the full
setup runbook land in milestone M5.
