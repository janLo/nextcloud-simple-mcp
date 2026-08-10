"""Public link shares, via Nextcloud's OCS Files Sharing API. Same
Bearer + `OCS-APIRequest` pattern as search.py, against
`/ocs/v2.php/apps/files_sharing/api/v1/shares`.

Unlike `/ocs/v1.php`, the `v2.php` endpoints used here mirror
`ocs.meta.statuscode` into the real HTTP status, so `raise_for_status()`
does catch failures — but on its own it throws away *why*, which only
lives in `ocs.meta.message`. That message is exactly what a caller needs
for the failures this API actually returns: 403 when the admin enforces a
password or caps the maximum expiry below what was requested, 404 when
link sharing is disabled server-wide or the path doesn't exist. `_ocs_get`/
`_ocs_post`/`_ocs_delete` below extract that message before raising rather
than letting `raise_for_status()` swallow it.

Creation defaults to `permissions=1` (read/download only) — `publicUpload`
is Nextcloud's older, now-deprecated way to ask for write access and is
never sent here; `permissions` is the API's own authoritative field.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx

from .context import NextcloudUserContext

SHARES_PATH = "/ocs/v2.php/apps/files_sharing/api/v1/shares"
SHARE_TYPE_PUBLIC_LINK = 3
PERMISSION_READ = 1


class ShareError(RuntimeError):
    pass


class ShareNotFound(ShareError):
    pass


def _headers(ctx: NextcloudUserContext) -> dict:
    return {"OCS-APIRequest": "true", "Accept": "application/json", "Authorization": f"Bearer {ctx.access_token}"}


def _ocs_message(resp: httpx.Response) -> str | None:
    try:
        return resp.json()["ocs"]["meta"].get("message") or None
    except (ValueError, KeyError, TypeError):
        return None


def _raise_for_ocs_status(resp: httpx.Response) -> None:
    if resp.is_success:
        return
    message = _ocs_message(resp)
    if message:
        raise ShareError(f"Nextcloud rejected the share request ({resp.status_code}): {message}")
    resp.raise_for_status()


def _share_summary(data: dict) -> dict:
    return {
        "id": data["id"],
        "path": data.get("path"),
        "url": data.get("url"),
        "token": data.get("token"),
        "expiration": data.get("expiration"),
        "has_password": bool(data.get("password") or data.get("share_with")),
        "share_type": data.get("share_type"),
        "label": data.get("label") or None,
    }


async def create_link_share(
    ctx: NextcloudUserContext,
    path: str,
    password: str | None = None,
    expire_days: int | None = 7,
    label: str | None = None,
) -> dict:
    form: dict = {
        "path": path,
        "shareType": SHARE_TYPE_PUBLIC_LINK,
        "permissions": PERMISSION_READ,
    }
    if expire_days:
        expire_date = (datetime.now() + timedelta(days=expire_days)).strftime("%Y-%m-%d")
        form["expireDate"] = expire_date
    if password:
        form["password"] = password
    if label:
        form["label"] = label

    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            f"{ctx.base_url}{SHARES_PATH}", headers=_headers(ctx),
            params={"format": "json"}, data=form,
        )
    _raise_for_ocs_status(resp)
    return _share_summary(resp.json()["ocs"]["data"])


async def list_shares(ctx: NextcloudUserContext, path: str | None = None) -> list[dict]:
    params: dict = {"format": "json"}
    if path:
        params["path"] = path
        params["reshares"] = "false"

    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(f"{ctx.base_url}{SHARES_PATH}", headers=_headers(ctx), params=params)
    _raise_for_ocs_status(resp)
    return [_share_summary(s) for s in resp.json()["ocs"]["data"]]


async def delete_share(ctx: NextcloudUserContext, share_id: int | str) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.delete(
            f"{ctx.base_url}{SHARES_PATH}/{share_id}", headers=_headers(ctx), params={"format": "json"},
        )
    if resp.status_code == 404:
        raise ShareNotFound(share_id)
    _raise_for_ocs_status(resp)
