"""Files, via `webdav4` against `/remote.php/dav/files/<user>/` with a Bearer
token (proven working in Phase 0). Plain sync functions — `webdav4` wraps a
sync `httpx.Client`, so callers must offload these to a thread (see
`server.py`'s `@mcp.tool()` wrappers using `anyio.to_thread.run_sync`) rather
than calling them directly from an async tool function, which would block
the event loop for every other in-flight request.
"""

from __future__ import annotations

import io

from webdav4.client import Client, ResourceNotFound

from .context import NextcloudUserContext


def _client(ctx: NextcloudUserContext) -> Client:
    root = f"{ctx.base_url}/remote.php/dav/files/{ctx.username}/"
    return Client(root, headers={"Authorization": f"Bearer {ctx.access_token}"})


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
