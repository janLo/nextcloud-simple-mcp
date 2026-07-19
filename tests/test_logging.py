import logging

from starlette.testclient import TestClient

from ncmcp.logging_config import SafeAccessLogMiddleware
from ncmcp.server import app


def test_access_log_never_includes_query_string(caplog):
    """Brief §7: secrets must never be logged. /nextcloud/callback and
    /authorize carry sensitive data (Nextcloud's one-time code, PKCE) in the
    query string on GET — the access log must record path only."""
    with caplog.at_level(logging.INFO, logger="ncmcp.access"):
        client = TestClient(app)
        client.get("/.well-known/oauth-authorization-server?some=irrelevant&query=params")

    assert caplog.records, "expected an access log line"
    for record in caplog.records:
        message = record.getMessage()
        assert "some=irrelevant" not in message
        assert "query=params" not in message
        assert "?" not in message
    assert any("/.well-known/oauth-authorization-server" in r.getMessage() for r in caplog.records)


def test_healthy_health_check_produces_no_log_line(caplog):
    """The compose healthcheck hits /health every 30s — a successful check
    is noise, not signal, and would drown out real traffic in the logs."""
    with caplog.at_level(logging.INFO, logger="ncmcp.access"):
        client = TestClient(app)
        resp = client.get("/health")

    assert resp.status_code == 200
    assert caplog.records == []


def _fake_asgi_app(status_code: int):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": status_code, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    return app


async def test_failing_health_check_is_still_logged(caplog):
    """A failing healthcheck is exactly when you'd want a log line — only
    successful (2xx) /health checks are suppressed. Exercises the middleware
    directly against a controlled fake app rather than relying on the real
    /health route being forceable into a failure state."""
    middleware = SafeAccessLogMiddleware(_fake_asgi_app(503))
    scope = {"type": "http", "method": "GET", "path": "/health"}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    with caplog.at_level(logging.INFO, logger="ncmcp.access"):
        await middleware(scope, receive, send)

    assert any("/health" in r.getMessage() and "503" in r.getMessage() for r in caplog.records)
