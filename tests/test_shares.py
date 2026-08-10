import httpx
import pytest

from ncmcp.nextcloud import shares
from ncmcp.nextcloud.context import NextcloudUserContext

CTX = NextcloudUserContext(
    base_url="https://cloud.example.com", username="jan", access_token="tok123"
)


def _patch(monkeypatch, handler):
    class _Client(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(shares.httpx, "AsyncClient", _Client)


def _ocs_ok(data) -> httpx.Response:
    return httpx.Response(200, json={"ocs": {"meta": {"status": "ok", "statuscode": 200, "message": "OK"}, "data": data}})


def _ocs_error(status: int, message: str) -> httpx.Response:
    return httpx.Response(
        status, json={"ocs": {"meta": {"status": "failure", "statuscode": status, "message": message}, "data": []}},
    )


SHARE_DATA = {
    "id": "42", "path": "/Documents/Invoice.pdf", "url": "https://cloud.example.com/s/abc123",
    "token": "abc123", "expiration": "2026-08-17 00:00:00", "password": None, "share_type": 3,
    "label": None,
}


# -- create_link_share -------------------------------------------------------- #


async def test_create_link_share_posts_expected_fields(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["auth"] = request.headers["Authorization"]
        captured["ocs"] = request.headers["OCS-APIRequest"]
        captured["body"] = dict(httpx.QueryParams(request.content.decode()))
        return _ocs_ok(SHARE_DATA)

    _patch(monkeypatch, handler)
    result = await shares.create_link_share(CTX, "Documents/Invoice.pdf", expire_days=7)

    assert captured["path"] == "/ocs/v2.php/apps/files_sharing/api/v1/shares"
    assert captured["auth"] == "Bearer tok123"
    assert captured["ocs"] == "true"
    assert captured["body"]["path"] == "Documents/Invoice.pdf"
    assert captured["body"]["shareType"] == "3"
    assert captured["body"]["permissions"] == "1"
    assert "expireDate" in captured["body"]
    assert "publicUpload" not in captured["body"]

    assert result == {
        "id": "42", "path": "/Documents/Invoice.pdf", "url": "https://cloud.example.com/s/abc123",
        "token": "abc123", "expiration": "2026-08-17 00:00:00", "has_password": False,
        "share_type": 3, "label": None,
    }


async def test_create_link_share_zero_expire_days_omits_expire_date(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = dict(httpx.QueryParams(request.content.decode()))
        return _ocs_ok(SHARE_DATA)

    _patch(monkeypatch, handler)
    await shares.create_link_share(CTX, "Documents/Invoice.pdf", expire_days=0)
    assert "expireDate" not in captured["body"]


async def test_create_link_share_sends_password_and_label(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = dict(httpx.QueryParams(request.content.decode()))
        return _ocs_ok(SHARE_DATA)

    _patch(monkeypatch, handler)
    await shares.create_link_share(CTX, "f.pdf", password="s3cret", label="for Bob")
    assert captured["body"]["password"] == "s3cret"
    assert captured["body"]["label"] == "for Bob"


async def test_create_link_share_reports_password_protection(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return _ocs_ok({**SHARE_DATA, "password": "hashedvalue"})

    _patch(monkeypatch, handler)
    result = await shares.create_link_share(CTX, "f.pdf", password="s3cret")
    assert result["has_password"] is True


async def test_create_link_share_surfaces_ocs_error_message(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return _ocs_error(403, "Passwords are enforced for link and mail shares")

    _patch(monkeypatch, handler)
    with pytest.raises(shares.ShareError, match="Passwords are enforced for link and mail shares"):
        await shares.create_link_share(CTX, "f.pdf")


async def test_create_link_share_unparseable_error_body_still_raises(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="<html>upstream error</html>")

    _patch(monkeypatch, handler)
    with pytest.raises(httpx.HTTPStatusError):
        await shares.create_link_share(CTX, "f.pdf")


# -- list_shares --------------------------------------------------------------- #


async def test_list_shares_all(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["params"] = dict(request.url.params)
        return _ocs_ok([SHARE_DATA])

    _patch(monkeypatch, handler)
    result = await shares.list_shares(CTX)
    assert "path" not in captured["params"]
    assert result[0]["id"] == "42"


async def test_list_shares_scoped_to_path(monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["params"] = dict(request.url.params)
        return _ocs_ok([SHARE_DATA])

    _patch(monkeypatch, handler)
    await shares.list_shares(CTX, "Documents/Invoice.pdf")
    assert captured["params"]["path"] == "Documents/Invoice.pdf"
    assert captured["params"]["reshares"] == "false"


# -- delete_share ---------------------------------------------------------------- #


async def test_delete_share_success(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == "/ocs/v2.php/apps/files_sharing/api/v1/shares/42"
        return _ocs_ok([])

    _patch(monkeypatch, handler)
    await shares.delete_share(CTX, "42")


async def test_delete_share_not_found(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return _ocs_error(404, "Wrong share ID, share doesn't exist")

    _patch(monkeypatch, handler)
    with pytest.raises(shares.ShareNotFound):
        await shares.delete_share(CTX, "999")
