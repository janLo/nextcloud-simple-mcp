#!/usr/bin/env python3
"""Phase 0 spike: prove a Nextcloud OAuth2 access token works as an
`Authorization: Bearer` credential against the DAV / Notes / Search endpoints.

Throwaway verification script. Pure stdlib on purpose — no venv, no pip install.
Runs the authorization_code flow once against your real Nextcloud (you approve in
a browser), then probes each endpoint and prints a pass/fail table.

Usage:
    1. Register an OAuth 2.0 client in Nextcloud (Admin -> Security), redirect URI
       exactly  http://127.0.0.1:8765/callback
    2. Copy .env.example to .env and fill in NEXTCLOUD_BASE_URL, client id/secret.
    3. python3 spikes/verify-bearer-dav.py
       (open the printed URL if a browser doesn't launch, log in, approve.)

Exit code 0 only if every *gating* endpoint passes with a Bearer token.
Secrets and tokens are redacted in all output.
"""

import base64
import http.server
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

# Nextcloud built-in oauth2 app endpoints (documented forms).
AUTHORIZE_PATH = "/apps/oauth2/authorize"
TOKEN_PATH = "/apps/oauth2/api/v1/token"

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 8765


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def load_env(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"Missing {path}. Copy .env.example to .env and fill it in.")
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        env[key.strip()] = val.strip()
    return env


def redact(secret: str) -> str:
    if not secret:
        return "<empty>"
    if len(secret) <= 12:
        return "***"
    return f"{secret[:6]}...{secret[-4:]}"


def request(method: str, url: str, headers: dict, data: bytes | None = None,
            timeout: int = 20):
    """Return (status, body_bytes). Never raises — network errors/timeouts come
    back as status None so one slow endpoint can't crash the whole run."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except OSError as exc:  # URLError, TimeoutError, socket errors all subclass OSError
        return None, f"<network error: {exc}>".encode()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def basic(user: str, token: str) -> dict:
    raw = base64.b64encode(f"{user}:{token}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


PROPFIND_BODY = (
    b'<?xml version="1.0"?>'
    b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'
)


# --------------------------------------------------------------------------- #
# OAuth authorization_code flow (loopback callback catcher)
# --------------------------------------------------------------------------- #
class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    result: dict = {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        params = urllib.parse.parse_qs(parsed.query)
        _CallbackHandler.result = {k: v[0] for k, v in params.items()}
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body><h2>Done. You can close this tab.</h2></body></html>")

    def log_message(self, *args):
        pass  # quiet


def do_authorization_code_flow(base: str, client_id: str, client_secret: str,
                               redirect_uri: str) -> dict:
    state = base64.urlsafe_b64encode(os.urandom(16)).decode().rstrip("=")
    authorize_url = base + AUTHORIZE_PATH + "?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
    })

    print("\nOpen this URL in your browser, log in, and approve access:\n")
    print("  " + authorize_url + "\n")
    try:
        webbrowser.open(authorize_url)
    except Exception:
        pass

    httpd = http.server.HTTPServer((CALLBACK_HOST, CALLBACK_PORT), _CallbackHandler)
    print(f"Waiting for callback on http://{CALLBACK_HOST}:{CALLBACK_PORT}/callback ...")
    while not _CallbackHandler.result:
        httpd.handle_request()
    httpd.server_close()
    result = _CallbackHandler.result

    if "error" in result:
        sys.exit(f"Authorization failed: {result}")
    if result.get("state") != state:
        sys.exit("State mismatch — possible CSRF, aborting.")
    if "code" not in result:
        sys.exit(f"No code in callback: {result}")

    return exchange_code(base, client_id, client_secret, redirect_uri, result["code"])


def exchange_code(base, client_id, client_secret, redirect_uri, code) -> dict:
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode()
    status, raw = request("POST", base + TOKEN_PATH,
                          {"Content-Type": "application/x-www-form-urlencoded"}, body)
    if status != 200:
        sys.exit(f"Token exchange failed ({status}): {raw.decode(errors='replace')}")
    return json.loads(raw)


def refresh(base, client_id, client_secret, refresh_token) -> tuple:
    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode()
    return request("POST", base + TOKEN_PATH,
                   {"Content-Type": "application/x-www-form-urlencoded"}, body)


# --------------------------------------------------------------------------- #
# probes
# --------------------------------------------------------------------------- #
def probe(label, method, url, token, user, gating, extra_headers=None,
          data=None, ok_statuses=(200, 207)):
    """Try Bearer first; if it doesn't cleanly succeed, try Basic(user, token) as
    a diagnostic. Records which mode worked. Bearer success short-circuits, so
    endpoints that accept Bearer never hit the (throttle-prone) Basic path."""
    base_headers = dict(extra_headers or {})

    bstatus, bbody = request(method, url, {**base_headers, **bearer(token)}, data)
    if bstatus in ok_statuses:
        return _row(label, bstatus, "bearer", gating, ok=True, body=bbody)

    # Bearer didn't succeed — diagnostic retry with Basic (username:token).
    xstatus, xbody = request(method, url, {**base_headers, **basic(user, token)}, data)
    both = f"bearer->{bstatus}; basic->{xstatus}"
    if xstatus in ok_statuses:
        return _row(label, xstatus, "basic-only", gating, ok=True, body=xbody, note=both)
    return _row(label, bstatus, "neither", gating, ok=False, body=bbody, note=both)


def _row(label, status, mode, gating, ok, body=b"", note=""):
    return {"label": label, "status": status, "mode": mode, "gating": gating,
            "ok": ok, "body": body, "note": note}


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main():
    repo_root = Path(__file__).resolve().parent.parent
    env = load_env(repo_root / ".env")

    base = env.get("NEXTCLOUD_BASE_URL", "").rstrip("/")
    client_id = env.get("NEXTCLOUD_OAUTH_CLIENT_ID", "")
    client_secret = env.get("NEXTCLOUD_OAUTH_CLIENT_SECRET", "")
    redirect_uri = env.get("SPIKE_REDIRECT_URI", f"http://{CALLBACK_HOST}:{CALLBACK_PORT}/callback")

    if not (base and client_id and client_secret):
        sys.exit("NEXTCLOUD_BASE_URL, NEXTCLOUD_OAUTH_CLIENT_ID, "
                 "NEXTCLOUD_OAUTH_CLIENT_SECRET must all be set in .env")

    print(f"Nextcloud:     {base}")
    print(f"Client ID:     {redact(client_id)}")
    print(f"Client secret: {redact(client_secret)}")

    tokens = do_authorization_code_flow(base, client_id, client_secret, redirect_uri)
    access = tokens["access_token"]
    refresh_token = tokens.get("refresh_token", "")
    expires_in = tokens.get("expires_in")
    print("\nToken exchange OK.")
    print(f"  access_token:  {redact(access)}")
    print(f"  refresh_token: {redact(refresh_token)}")
    print(f"  token_type:    {tokens.get('token_type')}")
    print(f"  expires_in:    {expires_in}s")

    # Control call + learn username for the DAV paths.
    ocs_headers = {"OCS-APIRequest": "true", "Accept": "application/json"}
    status, raw = request("GET", base + "/ocs/v2.php/cloud/user?format=json",
                          {**ocs_headers, **bearer(access)})
    user = None
    if status == 200:
        try:
            user = json.loads(raw)["ocs"]["data"]["id"]
        except Exception:
            pass
    if not user:
        sys.exit(f"Could not read username from OCS control call (status {status}). "
                 f"Body: {raw.decode(errors='replace')[:300]}")
    print(f"\nAuthenticated as Nextcloud user: {user}\n")

    rows = []
    rows.append(_row("OCS control (cloud/user)", status, "bearer", gating=True, ok=True))

    dav = base + "/remote.php/dav"
    rows.append(probe("PROPFIND files", "PROPFIND", f"{dav}/files/{user}/",
                      access, user, gating=True,
                      extra_headers={"Depth": "1", "Content-Type": "application/xml"},
                      data=PROPFIND_BODY))
    rows.append(probe("PROPFIND calendars", "PROPFIND", f"{dav}/calendars/{user}/",
                      access, user, gating=True,
                      extra_headers={"Depth": "1", "Content-Type": "application/xml"},
                      data=PROPFIND_BODY))
    rows.append(probe("PROPFIND addressbooks (info)", "PROPFIND",
                      f"{dav}/addressbooks/users/{user}/",
                      access, user, gating=False,
                      extra_headers={"Depth": "1", "Content-Type": "application/xml"},
                      data=PROPFIND_BODY))
    # Notes/search are informational: the architectural gate is DAV+OCS via Bearer.
    # If Notes only works via Basic(user:token), that's an acceptable design detail
    # (use Basic for Notes calls), not a gate failure.
    rows.append(probe("Notes API (list)", "GET",
                      base + "/index.php/apps/notes/api/v1/notes",
                      access, user, gating=False,
                      extra_headers={"Accept": "application/json"}))

    providers_row = probe("Search providers (list)", "GET",
                          base + "/ocs/v2.php/search/providers?format=json",
                          access, user, gating=False, extra_headers=ocs_headers)
    rows.append(providers_row)

    if providers_row["ok"]:
        provider_ids = []
        try:
            data = json.loads(providers_row["body"])["ocs"]["data"]
            provider_ids = [p.get("id") for p in data]
        except Exception:
            pass
        has_fts = "fulltextsearch" in provider_ids
        note = "" if has_fts else f"fulltextsearch provider NOT listed; providers={provider_ids}"
        if has_fts:
            q = urllib.parse.urlencode({"term": "test", "format": "json"})
            srow = probe("Search (fulltextsearch term)", "GET",
                         base + f"/ocs/v2.php/search/providers/fulltextsearch/search?{q}",
                         access, user, gating=False, extra_headers=ocs_headers)
            n = _count_entries(srow["body"])
            srow["note"] = f"entries returned: {n}"
            rows.append(srow)
        else:
            rows.append(_row("Search (fulltextsearch term)", "-", "-", gating=False,
                             ok=False, note=note))

    # Refresh flow.
    print("\nTesting refresh grant...")
    rstatus, rraw = refresh(base, client_id, client_secret, refresh_token)
    refresh_ok = rstatus == 200
    new_access = None
    if refresh_ok:
        new_tokens = json.loads(rraw)
        new_access = new_tokens.get("access_token")
        new_refresh = new_tokens.get("refresh_token", "")
        print(f"  refresh OK. new access_token: {redact(new_access)}")
        print(f"             new refresh_token: {redact(new_refresh)}")
        # Reuse OLD refresh token -> expect rejection (single-use rotation).
        rstatus2, _ = refresh(base, client_id, client_secret, refresh_token)
        rotated = rstatus2 != 200
        print(f"  reusing OLD refresh token -> status {rstatus2} "
              f"({'rejected (good, single-use)' if rotated else 'STILL ACCEPTED (no rotation!)'})")
        rows.append(_row("Refresh rotation (old token reuse)", rstatus2, "-",
                         gating=False, ok=rotated,
                         note="old refresh rejected" if rotated else "old refresh still valid"))
        # New access token still works against DAV?
        rows.append(probe("PROPFIND files (post-refresh)", "PROPFIND",
                          f"{dav}/files/{user}/", new_access, user, gating=False,
                          extra_headers={"Depth": "0", "Content-Type": "application/xml"},
                          data=PROPFIND_BODY))
    else:
        print(f"  refresh FAILED ({rstatus}): {rraw.decode(errors='replace')[:200]}")
        rows.append(_row("Refresh grant", rstatus, "-", gating=False, ok=False))

    print_table(rows, expires_in)

    # Findings: report the auth mode each informational endpoint needed.
    print("\nFINDINGS (informational endpoints — which auth mode they need):")
    for r in rows:
        if not r["gating"] and r["mode"] not in ("-",):
            verdict = r["mode"] if r["ok"] else "FAILED"
            print(f"  - {r['label']}: {verdict}")

    # Architectural gate: DAV + OCS control must work with a *Bearer* token.
    # That is the assumption the whole façade rests on. Notes-needs-Basic etc. are
    # design details, not gate failures.
    gate_fail = [r for r in rows if r["gating"] and not (r["ok"] and r["mode"] == "bearer")]
    print("\n" + "=" * 60)
    if gate_fail:
        print("RESULT: FAIL — a core DAV/OCS endpoint did not pass with a Bearer token:")
        for r in gate_fail:
            print(f"    {r['label']}: status {r['status']} ({r['note'] or r['mode']})")
        print("Per the plan's decision gate: STOP and review fallback options before")
        print("writing app code.")
        sys.exit(1)
    print("RESULT: PASS — DAV (files, calendars) + OCS work with Bearer tokens.")
    print("The façade architecture is sound. Any Basic-only endpoints above are")
    print("handled by using Basic(username:token) for those specific calls.")
    sys.exit(0)


def _count_entries(body: bytes) -> str:
    try:
        d = json.loads(body)["ocs"]["data"]
        return str(len(d.get("entries", [])))
    except Exception:
        return "?"


def print_table(rows, expires_in):
    print("\n" + "=" * 60)
    print("PASS/FAIL TABLE")
    print("=" * 60)
    w = max(len(r["label"]) for r in rows) + 2
    print(f"{'endpoint':<{w}} {'status':>7}  {'mode':<11} {'gate':<5} result  note")
    print("-" * (w + 45))
    for r in rows:
        mark = "PASS" if r["ok"] else "FAIL"
        gate = "gate" if r["gating"] else "info"
        print(f"{r['label']:<{w}} {str(r['status']):>7}  {r['mode']:<11} "
              f"{gate:<5} {mark:<6}  {r['note']}")
    print("-" * (w + 45))
    print(f"access token lifetime (expires_in): {expires_in}s")


if __name__ == "__main__":
    main()
