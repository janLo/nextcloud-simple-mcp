"""Files, via `webdav4` against `/remote.php/dav/files/<user>/` with a Bearer
token (proven working in Phase 0). Plain sync functions — `webdav4` wraps a
sync `httpx.Client`, so callers must offload these to a thread (see
`server.py`'s `@mcp.tool()` wrappers using `anyio.to_thread.run_sync`) rather
than calling them directly from an async tool function, which would block
the event loop for every other in-flight request.

`stat()` and `resolve_fileids()` bypass `webdav4` entirely and speak raw
PROPFIND/SEARCH over `httpx` instead. This isn't a style choice: `webdav4`'s
`DAVProperties` parser hardcodes the `DAV:` XML namespace for every property
it knows how to read (see its `MAPPING_PROPS`/`prop()`), so it has no way to
retrieve Nextcloud's custom `oc:fileid` property, and it doesn't implement
the `SEARCH` method at all. Both are needed to resolve a search hit's
`resourceUrl` (`/f/<fileid>`) back to a path `read_file` can use — the fix
for the brief's Bug 2.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import httpx
from webdav4.client import Client, ResourceNotFound

from .context import NextcloudUserContext

DAV_NS = "DAV:"
OC_NS = "http://owncloud.org/ns"

_STAT_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    "<d:prop>"
    "<d:getcontenttype/><d:getcontentlength/><d:getetag/><oc:fileid/>"
    "</d:prop>"
    "</d:propfind>"
).encode()


def _client(ctx: NextcloudUserContext) -> Client:
    root = f"{ctx.base_url}/remote.php/dav/files/{ctx.username}/"
    return Client(root, headers={"Authorization": f"Bearer {ctx.access_token}"})


def _dav_files_root(ctx: NextcloudUserContext) -> str:
    return f"{ctx.base_url}/remote.php/dav/files/{ctx.username}/"


def _raw_headers(ctx: NextcloudUserContext) -> dict:
    return {"Authorization": f"Bearer {ctx.access_token}", "Content-Type": "text/xml"}


def _relative_path(href: str, ctx: NextcloudUserContext) -> str:
    # Matches webdav4's own relative-path convention (no leading slash, "/"
    # for the root) so paths returned here are drop-in compatible with every
    # other function in this module that already returns/accepts them.
    prefix = f"/remote.php/dav/files/{ctx.username}/"
    if href.startswith(prefix):
        rel = href[len(prefix):]
        return rel or "/"
    return href


def _entry(e: dict) -> dict:
    return {
        "path": e["name"],
        "type": e.get("type") or ("directory" if e.get("collection") else "file"),
        "size": e.get("content_length"),
        "modified": e["modified"].isoformat() if e.get("modified") else None,
    }


def list_files(ctx: NextcloudUserContext, path: str = "/") -> list[dict]:
    client = _client(ctx)
    try:
        entries = client.ls(path, detail=True)
    except ResourceNotFound:
        raise FileNotFoundError(path) from None
    return [_entry(e) for e in entries if isinstance(e, dict)]


def read_file(ctx: NextcloudUserContext, path: str) -> str:
    client = _client(ctx)
    try:
        with client.open(path, mode="rb") as f:
            data = f.read()
    except ResourceNotFound:
        raise FileNotFoundError(path) from None
    return data.decode("utf-8", errors="replace")


def write_file(ctx: NextcloudUserContext, path: str, content: str) -> None:
    client = _client(ctx)
    client.upload_fileobj(io.BytesIO(content.encode("utf-8")), path, overwrite=True)


def delete_file(ctx: NextcloudUserContext, path: str) -> None:
    client = _client(ctx)
    try:
        client.remove(path)
    except ResourceNotFound:
        raise FileNotFoundError(path) from None


def create_folder(ctx: NextcloudUserContext, path: str) -> None:
    client = _client(ctx)
    client.mkdir(path)


def move_file(ctx: NextcloudUserContext, source: str, destination: str) -> None:
    client = _client(ctx)
    try:
        client.move(source, destination)
    except ResourceNotFound:
        raise FileNotFoundError(source) from None


def copy_file(ctx: NextcloudUserContext, source: str, destination: str) -> None:
    client = _client(ctx)
    try:
        client.copy(source, destination)
    except ResourceNotFound:
        raise FileNotFoundError(source) from None


def read_bytes(ctx: NextcloudUserContext, path: str) -> bytes:
    client = _client(ctx)
    try:
        with client.open(path, mode="rb") as f:
            return f.read()
    except ResourceNotFound:
        raise FileNotFoundError(path) from None


def stat(ctx: NextcloudUserContext, path: str) -> dict:
    """Content type, size, etag and Nextcloud fileid for `path` — the
    identity extract.py/documents.py need to decide how to read a file and
    to key the extraction cache, none of which `webdav4`'s `info()` can
    provide (see module docstring)."""
    url = _dav_files_root(ctx) + path.lstrip("/")
    with httpx.Client(timeout=20) as client:
        resp = client.request(
            "PROPFIND", url, headers={**_raw_headers(ctx), "Depth": "0"},
            content=_STAT_PROPFIND_BODY,
        )
    if resp.status_code == 404:
        raise FileNotFoundError(path)
    resp.raise_for_status()
    return _parse_stat_response(resp.text)


def _parse_stat_response(xml_text: str) -> dict:
    root = ET.fromstring(xml_text)
    response = root.find(f"{{{DAV_NS}}}response")
    prop = response.find(f".//{{{DAV_NS}}}prop")

    def _text(tag: str, ns: str = DAV_NS) -> str | None:
        el = prop.find(f"{{{ns}}}{tag}")
        return el.text if el is not None else None

    content_length = _text("getcontentlength")
    fileid = _text("fileid", OC_NS)
    return {
        "content_type": _text("getcontenttype"),
        "content_length": int(content_length) if content_length else None,
        "etag": _text("getetag"),
        "fileid": int(fileid) if fileid else None,
    }


def _search_request_body(username: str, fileid: int) -> bytes:
    # Built with ElementTree (not string interpolation) so the username,
    # which comes from the authenticated token's subject rather than a
    # trusted constant, can't inject markup into the request body.
    ET.register_namespace("d", DAV_NS)
    ET.register_namespace("oc", OC_NS)
    root = ET.Element(f"{{{DAV_NS}}}searchrequest")
    basicsearch = ET.SubElement(root, f"{{{DAV_NS}}}basicsearch")
    select = ET.SubElement(basicsearch, f"{{{DAV_NS}}}select")
    select_prop = ET.SubElement(select, f"{{{DAV_NS}}}prop")
    # displayname/getcontenttype/getlastmodified selected in the same
    # request that resolves the path, so search.py's Bug-2 fix (path +
    # mime + mtime per hit) costs one DAV round-trip per hit, not two.
    ET.SubElement(select_prop, f"{{{DAV_NS}}}displayname")
    ET.SubElement(select_prop, f"{{{DAV_NS}}}getcontenttype")
    ET.SubElement(select_prop, f"{{{DAV_NS}}}getlastmodified")
    from_el = ET.SubElement(basicsearch, f"{{{DAV_NS}}}from")
    scope = ET.SubElement(from_el, f"{{{DAV_NS}}}scope")
    href = ET.SubElement(scope, f"{{{DAV_NS}}}href")
    href.text = f"/files/{username}"
    depth = ET.SubElement(scope, f"{{{DAV_NS}}}depth")
    depth.text = "infinity"
    where = ET.SubElement(basicsearch, f"{{{DAV_NS}}}where")
    eq = ET.SubElement(where, f"{{{DAV_NS}}}eq")
    eq_prop = ET.SubElement(eq, f"{{{DAV_NS}}}prop")
    ET.SubElement(eq_prop, f"{{{OC_NS}}}fileid")
    literal = ET.SubElement(eq, f"{{{DAV_NS}}}literal")
    literal.text = str(fileid)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(root)


def resolve_fileids(ctx: NextcloudUserContext, fileids: list[int]) -> dict[int, dict]:
    """Resolves each Nextcloud fileid to `{path, mime, modified}` via DAV
    `SEARCH`, scoped to this user's own file tree — so Nextcloud's own
    per-user ACL gates every result. One request per fileid: the Nextcloud
    docs example
    (https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/search.html)
    shows a single equality filter, not a documented multi-ID batch
    grammar, so this favors correctness over an unverified round-trip
    optimization. Fileids this user has no access to (or that don't exist)
    are simply absent from the result — not an error, since a search hit
    may reference a file outside this user's WebDAV root."""
    resolved: dict[int, dict] = {}
    search_url = f"{ctx.base_url}/remote.php/dav/"
    with httpx.Client(timeout=20) as client:
        for fileid in fileids:
            resp = client.request(
                "SEARCH", search_url, headers=_raw_headers(ctx),
                content=_search_request_body(ctx.username, fileid),
            )
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            entry = _parse_search_response(resp.text, ctx)
            if entry is not None:
                resolved[fileid] = entry
    return resolved


def _parse_search_response(xml_text: str, ctx: NextcloudUserContext) -> dict | None:
    root = ET.fromstring(xml_text)
    response = root.find(f"{{{DAV_NS}}}response")
    if response is None:
        return None
    href_el = response.find(f"{{{DAV_NS}}}href")
    if href_el is None or not href_el.text:
        return None
    prop = response.find(f".//{{{DAV_NS}}}prop")

    def _text(tag: str) -> str | None:
        el = prop.find(f"{{{DAV_NS}}}{tag}") if prop is not None else None
        return el.text if el is not None else None

    modified = _text("getlastmodified")
    return {
        "path": _relative_path(href_el.text, ctx),
        "mime": _text("getcontenttype"),
        "modified": parsedate_to_datetime(modified).isoformat() if modified else None,
    }
