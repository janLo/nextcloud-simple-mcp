"""Nextcloud's canonical login-gated file link — one definition shared by
search.py, documents.py and tools.py so the URL shape lives in exactly one
place. Not a share of any kind: it grants nobody access they don't already
have, since Nextcloud itself enforces login + the file's normal ACLs when
the link is opened.
"""

from __future__ import annotations

from .context import NextcloudUserContext


def file_link(ctx: NextcloudUserContext, fileid: int | None) -> str | None:
    return f"{ctx.base_url}/index.php/f/{fileid}" if fileid is not None else None
