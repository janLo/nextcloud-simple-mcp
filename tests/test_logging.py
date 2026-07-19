import logging

from starlette.testclient import TestClient

from ncmcp.server import app


def test_access_log_never_includes_query_string(caplog):
    """Brief §7: secrets must never be logged. /nextcloud/callback and
    /authorize carry sensitive data (Nextcloud's one-time code, PKCE) in the
    query string on GET — the access log must record path only."""
    with caplog.at_level(logging.INFO, logger="ncmcp.access"):
        client = TestClient(app)
        client.get("/health?some=irrelevant&query=params")

    assert caplog.records, "expected an access log line"
    for record in caplog.records:
        message = record.getMessage()
        assert "some=irrelevant" not in message
        assert "query=params" not in message
        assert "?" not in message
    assert any("/health" in r.getMessage() for r in caplog.records)
