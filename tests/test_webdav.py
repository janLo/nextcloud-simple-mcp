import httpx
import pytest
from webdav4.client import Client as Webdav4Client

from ncmcp.nextcloud import webdav
from ncmcp.nextcloud.context import NextcloudUserContext

CTX = NextcloudUserContext(
    base_url="https://cloud.example.com", username="jan", access_token="tok123"
)

STAT_RESPONSE = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
  <d:response>
    <d:href>/remote.php/dav/files/jan/Documents/report.pdf</d:href>
    <d:propstat>
      <d:prop>
        <d:getcontenttype>application/pdf</d:getcontenttype>
        <d:getcontentlength>54321</d:getcontentlength>
        <d:getetag>&quot;abc123&quot;</d:getetag>
        <oc:fileid>456</oc:fileid>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>
"""

SEARCH_RESPONSE = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
  <d:response>
    <d:href>/remote.php/dav/files/jan/Documents/report.pdf</d:href>
    <d:propstat>
      <d:prop>
        <d:displayname>report.pdf</d:displayname>
        <d:getcontenttype>application/pdf</d:getcontenttype>
        <d:getlastmodified>Mon, 03 Aug 2026 10:15:00 GMT</d:getlastmodified>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>
"""

SEARCH_EMPTY_RESPONSE = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" />
"""


def _patch_raw_httpx(monkeypatch, handler):
    class _Client(httpx.Client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(webdav.httpx, "Client", _Client)


def _patch_webdav4(monkeypatch, handler):
    class _Client(Webdav4Client):
        def __init__(self, base_url, **kwargs):
            kwargs["http_client"] = httpx.Client(transport=httpx.MockTransport(handler))
            super().__init__(base_url, **kwargs)

    monkeypatch.setattr(webdav, "Client", _Client)


# -- stat() ------------------------------------------------------------------- #


def test_stat_returns_content_type_size_etag_and_fileid(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PROPFIND"
        assert request.url.path == "/remote.php/dav/files/jan/Documents/report.pdf"
        assert request.headers["Authorization"] == "Bearer tok123"
        assert request.headers["Depth"] == "0"
        assert b"oc:fileid" in request.content
        return httpx.Response(207, text=STAT_RESPONSE)

    _patch_raw_httpx(monkeypatch, handler)
    result = webdav.stat(CTX, "Documents/report.pdf")
    assert result == {
        "content_type": "application/pdf",
        "content_length": 54321,
        "etag": '"abc123"',
        "fileid": 456,
    }


def test_stat_not_found_raises_file_not_found(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    _patch_raw_httpx(monkeypatch, handler)
    with pytest.raises(FileNotFoundError):
        webdav.stat(CTX, "missing.pdf")


# -- resolve_fileids() ---------------------------------------------------------- #


def test_resolve_fileids_returns_path_mime_modified_for_found_fileid(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "SEARCH"
        assert request.url.path == "/remote.php/dav/"
        assert b"<d:literal>456</d:literal>" in request.content
        assert b"/files/jan" in request.content
        return httpx.Response(207, text=SEARCH_RESPONSE)

    _patch_raw_httpx(monkeypatch, handler)
    result = webdav.resolve_fileids(CTX, [456])
    assert result == {
        456: {
            "path": "Documents/report.pdf",
            "mime": "application/pdf",
            "modified": "2026-08-03T10:15:00+00:00",
        }
    }


def test_resolve_fileids_omits_missing_fileids(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(207, text=SEARCH_EMPTY_RESPONSE)

    _patch_raw_httpx(monkeypatch, handler)
    result = webdav.resolve_fileids(CTX, [999])
    assert result == {}


def test_resolve_fileids_handles_partial_results(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if b"<d:literal>456</d:literal>" in request.content:
            return httpx.Response(207, text=SEARCH_RESPONSE)
        return httpx.Response(207, text=SEARCH_EMPTY_RESPONSE)

    _patch_raw_httpx(monkeypatch, handler)
    result = webdav.resolve_fileids(CTX, [456, 999])
    assert result.keys() == {456}
    assert result[456]["path"] == "Documents/report.pdf"


# -- read_bytes() --------------------------------------------------------------- #


FILE_PROPFIND_RESPONSE = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:">
  <d:response>
    <d:href>/remote.php/dav/files/jan/Documents/report.pdf</d:href>
    <d:propstat>
      <d:prop><d:resourcetype/></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>
"""


def test_read_bytes_returns_raw_bytes(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PROPFIND":
            return httpx.Response(207, text=FILE_PROPFIND_RESPONSE)
        return httpx.Response(200, content=b"\x25\x50\x44\x46 binary pdf bytes")

    _patch_webdav4(monkeypatch, handler)
    result = webdav.read_bytes(CTX, "Documents/report.pdf")
    assert result == b"\x25\x50\x44\x46 binary pdf bytes"


def test_read_bytes_not_found_raises_file_not_found(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    _patch_webdav4(monkeypatch, handler)
    with pytest.raises(FileNotFoundError):
        webdav.read_bytes(CTX, "missing.pdf")
