# Phase 0 spike — DAV bearer-token verification

Proves the assumption the whole architecture rests on: **a Nextcloud OAuth2 access
token can be used as `Authorization: Bearer <token>` against the DAV, Notes, and
Search endpoints** — not just the OCS APIs. If this fails, we stop and pick a
fallback (see the plan) rather than proceeding.

Throwaway script, pure Python stdlib — no venv or `pip install` needed.

## Steps

1. **Register an OAuth 2.0 client in Nextcloud.**
   Admin settings → Security → *OAuth 2.0 clients* → **Add client**
   - Name: anything (e.g. `MCP spike`)
   - Redirection URI: `http://127.0.0.1:8765/callback` — **exactly this**, Nextcloud
     matches it verbatim with no wildcards.

   Nextcloud shows the **Client Identifier** and **Secret** once. Keep them handy.

2. **Configure `.env`** (in the repo root, not here):
   ```
   cp .env.example .env
   ```
   Fill in `NEXTCLOUD_BASE_URL`, `NEXTCLOUD_OAUTH_CLIENT_ID`,
   `NEXTCLOUD_OAUTH_CLIENT_SECRET`. `.env` is gitignored — don't paste the secret
   into chat.

3. **Run it:**
   ```
   python3 spikes/verify-bearer-dav.py
   ```
   A browser opens (or copy the printed URL). Log in to your Nextcloud and approve.
   The script catches the callback, exchanges the code, and probes each endpoint.

## Output

A pass/fail table: endpoint, HTTP status, which auth mode worked (`bearer` /
`basic-only` / `neither`), whether it's a gating or informational check, and notes.
Plus the access-token lifetime and refresh-rotation behavior.

- **Exit 0** — every gating endpoint passed with a **Bearer** token → proceed.
- **Exit 1** — a gating endpoint failed with Bearer. If it only worked with
  `basic-only`, that points at the classic Apache `Authorization`-header-stripping
  issue (you're on nginx, so unlikely) — the note flags it. Either way: stop and
  review before writing app code.

The `addressbooks` probe is **informational** (Contacts is deferred) — it proves
DAV bearer across all three roots so re-adding Contacts later needs no re-check.
