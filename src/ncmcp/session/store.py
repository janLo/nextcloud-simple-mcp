"""SQLite-backed storage for the OAuth façade, plus the document extraction
cache added for document reading.

Holds: DCR-registered downstream (Claude) clients, short-lived pending state
while we bounce through Nextcloud's own login, and our own minted
authorization codes / access tokens / refresh tokens — each carrying the
associated Nextcloud tokens + username needed to act as that user later.
Also holds extracted document text, keyed by (base_url, fileid, etag) — see
the "document extraction cache" section below for why it lives here rather
than a separate store.

The Nextcloud tokens (`nc_access_token`/`nc_refresh_token` — full account
access) and each DCR client's `client_secret` are encrypted at rest via
`TokenCipher` (brief §7). Our own opaque façade tokens stay in plaintext
since they're also the lookup keys (see encryption.py's docstring for why).
The file lives in the named docker volume (not baked into the image) and is
created with 0600 permissions.

Synchronous sqlite3 wrapped in `asyncio.to_thread` per call — the
OAuthAuthorizationServerProvider protocol is async, and this is a low-volume
personal/few-user server where a thread-per-call is more than fast enough;
a bespoke async sqlite layer would be complexity this project doesn't need.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .encryption import TokenCipher


def _row_to_dict(cursor: sqlite3.Cursor, row: tuple) -> dict[str, Any]:
    return {desc[0]: value for desc, value in zip(cursor.description, row, strict=True)}


class Store:
    def __init__(self, path: Path, cipher: TokenCipher):
        self._path = path
        self._cipher = cipher
        path.parent.mkdir(parents=True, exist_ok=True)
        is_new = not path.exists()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._lock = asyncio.Lock()
        self._init_schema()
        if is_new:
            os.chmod(path, 0o600)

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id TEXT PRIMARY KEY,
                data      TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_authorizations (
                nc_state    TEXT PRIMARY KEY,
                client_id   TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                redirect_uri_explicit INTEGER NOT NULL,
                code_challenge TEXT NOT NULL,
                scopes      TEXT,
                claude_state TEXT,
                resource    TEXT,
                created_at  INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_codes (
                code        TEXT PRIMARY KEY,
                client_id   TEXT NOT NULL,
                scopes      TEXT,
                expires_at  REAL NOT NULL,
                code_challenge TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                redirect_uri_explicit INTEGER NOT NULL,
                resource    TEXT,
                subject     TEXT NOT NULL,
                nc_access_token  TEXT NOT NULL,
                nc_refresh_token TEXT NOT NULL,
                nc_token_expires_at REAL NOT NULL,
                created_at  INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS access_tokens (
                token       TEXT PRIMARY KEY,
                client_id   TEXT NOT NULL,
                scopes      TEXT,
                expires_at  INTEGER,
                resource    TEXT,
                subject     TEXT NOT NULL,
                nc_access_token  TEXT NOT NULL,
                nc_refresh_token TEXT NOT NULL,
                nc_token_expires_at REAL NOT NULL,
                created_at  INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS refresh_tokens (
                token       TEXT PRIMARY KEY,
                client_id   TEXT NOT NULL,
                scopes      TEXT,
                expires_at  INTEGER,
                subject     TEXT NOT NULL,
                access_token TEXT NOT NULL,
                nc_access_token  TEXT NOT NULL,
                nc_refresh_token TEXT NOT NULL,
                nc_token_expires_at REAL NOT NULL,
                created_at  INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS extract_cache (
                base_url    TEXT NOT NULL,
                fileid      INTEGER NOT NULL,
                etag        TEXT NOT NULL,
                result_json TEXT NOT NULL,
                size_bytes  INTEGER NOT NULL,
                created_at  REAL NOT NULL,
                accessed_at REAL NOT NULL,
                PRIMARY KEY (base_url, fileid, etag)
            );
            """
        )
        self._conn.commit()

    async def _run(self, fn, *args):
        async with self._lock:
            return await asyncio.to_thread(fn, *args)

    # -- clients ---------------------------------------------------------- #

    def _get_client(self, client_id: str) -> dict[str, Any] | None:
        cur = self._conn.execute("SELECT data FROM oauth_clients WHERE client_id = ?", (client_id,))
        row = cur.fetchone()
        if row is None:
            return None
        data = json.loads(row[0])
        if data.get("client_secret"):
            data["client_secret"] = self._cipher.decrypt(data["client_secret"])
        return data

    async def get_client(self, client_id: str) -> dict[str, Any] | None:
        return await self._run(self._get_client, client_id)

    def _save_client(self, client_id: str, data: dict[str, Any]) -> None:
        to_store = dict(data)
        if to_store.get("client_secret"):
            to_store["client_secret"] = self._cipher.encrypt(to_store["client_secret"])
        self._conn.execute(
            "INSERT OR REPLACE INTO oauth_clients (client_id, data, created_at) VALUES (?, ?, ?)",
            (client_id, json.dumps(to_store), int(time.time())),
        )
        self._conn.commit()

    async def save_client(self, client_id: str, data: dict[str, Any]) -> None:
        await self._run(self._save_client, client_id, data)

    # -- pending (upstream Nextcloud) authorization state ------------------ #

    def _save_pending(self, nc_state: str, fields: dict[str, Any]) -> None:
        self._conn.execute(
            """INSERT INTO pending_authorizations
               (nc_state, client_id, redirect_uri, redirect_uri_explicit, code_challenge,
                scopes, claude_state, resource, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                nc_state,
                fields["client_id"],
                fields["redirect_uri"],
                int(fields["redirect_uri_explicit"]),
                fields["code_challenge"],
                json.dumps(fields.get("scopes")),
                fields.get("claude_state"),
                fields.get("resource"),
                int(time.time()),
            ),
        )
        self._conn.commit()

    async def save_pending_authorization(self, nc_state: str, **fields: Any) -> None:
        await self._run(self._save_pending, nc_state, fields)

    def _pop_pending(self, nc_state: str) -> dict[str, Any] | None:
        cur = self._conn.execute("SELECT * FROM pending_authorizations WHERE nc_state = ?", (nc_state,))
        row = cur.fetchone()
        if row is None:
            return None
        data = _row_to_dict(cur, row)
        self._conn.execute("DELETE FROM pending_authorizations WHERE nc_state = ?", (nc_state,))
        self._conn.commit()
        data["scopes"] = json.loads(data["scopes"]) if data["scopes"] else None
        data["redirect_uri_explicit"] = bool(data["redirect_uri_explicit"])
        return data

    async def pop_pending_authorization(self, nc_state: str) -> dict[str, Any] | None:
        """Single-use: deletes the row so a Nextcloud callback can't be replayed."""
        return await self._run(self._pop_pending, nc_state)

    # -- our own authorization codes ---------------------------------------- #

    def _save_auth_code(self, code: str, fields: dict[str, Any]) -> None:
        self._conn.execute(
            """INSERT INTO auth_codes
               (code, client_id, scopes, expires_at, code_challenge, redirect_uri,
                redirect_uri_explicit, resource, subject, nc_access_token,
                nc_refresh_token, nc_token_expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                code,
                fields["client_id"],
                json.dumps(fields.get("scopes")),
                fields["expires_at"],
                fields["code_challenge"],
                fields["redirect_uri"],
                int(fields["redirect_uri_explicit"]),
                fields.get("resource"),
                fields["subject"],
                self._cipher.encrypt(fields["nc_access_token"]),
                self._cipher.encrypt(fields["nc_refresh_token"]),
                fields["nc_token_expires_at"],
                int(time.time()),
            ),
        )
        self._conn.commit()

    async def save_auth_code(self, code: str, **fields: Any) -> None:
        await self._run(self._save_auth_code, code, fields)

    def _get_auth_code(self, code: str) -> dict[str, Any] | None:
        cur = self._conn.execute("SELECT * FROM auth_codes WHERE code = ?", (code,))
        row = cur.fetchone()
        if row is None:
            return None
        data = _row_to_dict(cur, row)
        data["scopes"] = json.loads(data["scopes"]) if data["scopes"] else []
        data["redirect_uri_explicit"] = bool(data["redirect_uri_explicit"])
        data["nc_access_token"] = self._cipher.decrypt(data["nc_access_token"])
        data["nc_refresh_token"] = self._cipher.decrypt(data["nc_refresh_token"])
        return data

    async def get_auth_code(self, code: str) -> dict[str, Any] | None:
        return await self._run(self._get_auth_code, code)

    def _delete_auth_code(self, code: str) -> None:
        self._conn.execute("DELETE FROM auth_codes WHERE code = ?", (code,))
        self._conn.commit()

    async def delete_auth_code(self, code: str) -> None:
        """Consume the code so it can't be replayed (RFC 6749 §10.5)."""
        await self._run(self._delete_auth_code, code)

    # -- our own access tokens ---------------------------------------------- #

    def _save_access_token(self, token: str, fields: dict[str, Any]) -> None:
        self._conn.execute(
            """INSERT OR REPLACE INTO access_tokens
               (token, client_id, scopes, expires_at, resource, subject,
                nc_access_token, nc_refresh_token, nc_token_expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                token,
                fields["client_id"],
                json.dumps(fields.get("scopes")),
                fields.get("expires_at"),
                fields.get("resource"),
                fields["subject"],
                self._cipher.encrypt(fields["nc_access_token"]),
                self._cipher.encrypt(fields["nc_refresh_token"]),
                fields["nc_token_expires_at"],
                int(time.time()),
            ),
        )
        self._conn.commit()

    async def save_access_token(self, token: str, **fields: Any) -> None:
        await self._run(self._save_access_token, token, fields)

    def _get_access_token(self, token: str) -> dict[str, Any] | None:
        cur = self._conn.execute("SELECT * FROM access_tokens WHERE token = ?", (token,))
        row = cur.fetchone()
        if row is None:
            return None
        data = _row_to_dict(cur, row)
        data["scopes"] = json.loads(data["scopes"]) if data["scopes"] else []
        data["nc_access_token"] = self._cipher.decrypt(data["nc_access_token"])
        data["nc_refresh_token"] = self._cipher.decrypt(data["nc_refresh_token"])
        return data

    async def get_access_token(self, token: str) -> dict[str, Any] | None:
        return await self._run(self._get_access_token, token)

    def _delete_access_token(self, token: str) -> None:
        self._conn.execute("DELETE FROM access_tokens WHERE token = ?", (token,))
        self._conn.commit()

    async def delete_access_token(self, token: str) -> None:
        await self._run(self._delete_access_token, token)

    # -- our own refresh tokens ----------------------------------------------- #

    def _save_refresh_token(self, token: str, fields: dict[str, Any]) -> None:
        self._conn.execute(
            """INSERT OR REPLACE INTO refresh_tokens
               (token, client_id, scopes, expires_at, subject, access_token,
                nc_access_token, nc_refresh_token, nc_token_expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                token,
                fields["client_id"],
                json.dumps(fields.get("scopes")),
                fields.get("expires_at"),
                fields["subject"],
                fields["access_token"],
                self._cipher.encrypt(fields["nc_access_token"]),
                self._cipher.encrypt(fields["nc_refresh_token"]),
                fields["nc_token_expires_at"],
                int(time.time()),
            ),
        )
        self._conn.commit()

    async def save_refresh_token(self, token: str, **fields: Any) -> None:
        await self._run(self._save_refresh_token, token, fields)

    def _get_refresh_token(self, token: str) -> dict[str, Any] | None:
        cur = self._conn.execute("SELECT * FROM refresh_tokens WHERE token = ?", (token,))
        row = cur.fetchone()
        if row is None:
            return None
        data = _row_to_dict(cur, row)
        data["scopes"] = json.loads(data["scopes"]) if data["scopes"] else []
        data["nc_access_token"] = self._cipher.decrypt(data["nc_access_token"])
        data["nc_refresh_token"] = self._cipher.decrypt(data["nc_refresh_token"])
        return data

    async def get_refresh_token(self, token: str) -> dict[str, Any] | None:
        return await self._run(self._get_refresh_token, token)

    def _delete_refresh_token(self, token: str) -> None:
        self._conn.execute("DELETE FROM refresh_tokens WHERE token = ?", (token,))
        self._conn.commit()

    async def delete_refresh_token(self, token: str) -> None:
        """Consume the token so it can't be reused — single-use rotation."""
        await self._run(self._delete_refresh_token, token)

    # -- document extraction cache -------------------------------------------- #
    # Keyed on (base_url, fileid, etag) rather than the brief's literal
    # (fileid, etag): NextcloudUserContext.base_url is per-request, not a
    # fixed constant, and Nextcloud's fileid numbering is only unique within
    # one instance — the extra column is free defense-in-depth against
    # cross-instance collisions at zero extra cost, since base_url is
    # already on hand at every call site. Not encrypted like the OAuth
    # tables above: extracted document text isn't credential-grade, and the
    # real access-control invariant is structural, not cryptographic — a
    # cache row is only ever written or read using a fileid/etag that was
    # itself just resolved via webdav.stat() under the request's own
    # authenticated ctx, so Nextcloud's per-user ACL already gated it.

    def _get_extract_cache(self, base_url: str, fileid: int, etag: str) -> dict[str, Any] | None:
        cur = self._conn.execute(
            "SELECT result_json FROM extract_cache WHERE base_url = ? AND fileid = ? AND etag = ?",
            (base_url, fileid, etag),
        )
        row = cur.fetchone()
        if row is None:
            return None
        self._conn.execute(
            "UPDATE extract_cache SET accessed_at = ? WHERE base_url = ? AND fileid = ? AND etag = ?",
            (time.time(), base_url, fileid, etag),
        )
        self._conn.commit()
        return json.loads(row[0])

    async def get_extract_cache(self, base_url: str, fileid: int, etag: str) -> dict[str, Any] | None:
        return await self._run(self._get_extract_cache, base_url, fileid, etag)

    def _save_extract_cache(self, base_url: str, fileid: int, etag: str, result: dict[str, Any]) -> None:
        result_json = json.dumps(result)
        # Sub-second float precision (not int(time.time())) — cache writes
        # can land in the same wall-clock second under test or light real
        # traffic, and accessed_at needs a stable ORDER BY for LRU eviction.
        now = time.time()
        self._conn.execute(
            """INSERT OR REPLACE INTO extract_cache
               (base_url, fileid, etag, result_json, size_bytes, created_at, accessed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (base_url, fileid, etag, result_json, len(result_json), now, now),
        )
        self._conn.commit()

    async def save_extract_cache(
        self, base_url: str, fileid: int, etag: str, result: dict[str, Any]
    ) -> None:
        await self._run(self._save_extract_cache, base_url, fileid, etag, result)

    def _cleanup_extract_cache(self, now: float, ttl_seconds: float, size_cap_bytes: int) -> None:
        self._conn.execute(
            "DELETE FROM extract_cache WHERE accessed_at < ?", (now - ttl_seconds,)
        )
        total = self._conn.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) FROM extract_cache"
        ).fetchone()[0]
        if total > size_cap_bytes:
            # Evict least-recently-accessed rows first until back under cap.
            rows = self._conn.execute(
                "SELECT base_url, fileid, etag, size_bytes FROM extract_cache ORDER BY accessed_at ASC"
            ).fetchall()
            for base_url, fileid, etag, size in rows:
                if total <= size_cap_bytes:
                    break
                self._conn.execute(
                    "DELETE FROM extract_cache WHERE base_url = ? AND fileid = ? AND etag = ?",
                    (base_url, fileid, etag),
                )
                total -= size
        self._conn.commit()

    async def cleanup_extract_cache(self, ttl_seconds: float, size_cap_bytes: int) -> None:
        """Opportunistic, not a background scheduler — called from
        documents.py right after each cache write, matching this store's
        existing cleanup_expired philosophy without touching the OAuth-flow
        call site that triggers that one."""
        await self._run(self._cleanup_extract_cache, time.time(), ttl_seconds, size_cap_bytes)

    # -- hygiene: opportunistic cleanup of stale rows ------------------------ #

    def _cleanup_expired(self, now: float, pending_max_age: float, client_max_age: float) -> None:
        self._conn.execute("DELETE FROM auth_codes WHERE expires_at < ?", (now,))
        self._conn.execute(
            "DELETE FROM access_tokens WHERE expires_at IS NOT NULL AND expires_at < ?", (now,)
        )
        self._conn.execute(
            "DELETE FROM refresh_tokens WHERE expires_at IS NOT NULL AND expires_at < ?", (now,)
        )
        # Pending authorizations have no expires_at of their own — they're
        # meant to be consumed within minutes by the Nextcloud callback.
        self._conn.execute(
            "DELETE FROM pending_authorizations WHERE created_at < ?", (now - pending_max_age,)
        )
        # DCR registers a fresh client per new connection (e.g. every Claude
        # reconnect, every local test run) — old ones accumulate forever
        # otherwise. Only delete clients that are both old AND have no
        # active tokens (runs after the token DELETEs above, so a client
        # whose last token just expired in this same pass is eligible too).
        self._conn.execute(
            """DELETE FROM oauth_clients WHERE created_at < ?
               AND client_id NOT IN (SELECT client_id FROM access_tokens)
               AND client_id NOT IN (SELECT client_id FROM refresh_tokens)""",
            (now - client_max_age,),
        )
        self._conn.commit()

    async def cleanup_expired(
        self, pending_max_age: float, client_max_age: float = 30 * 86400
    ) -> None:
        """Delete rows past their expiry so the store doesn't grow
        unboundedly over a long-running server's lifetime. Called
        opportunistically from hot paths (authorize/mint) rather than on a
        background schedule — simpler, and sufficient at this server's
        traffic volume."""
        await self._run(self._cleanup_expired, time.time(), pending_max_age, client_max_age)
