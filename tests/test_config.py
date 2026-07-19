from dataclasses import replace

from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings

from ncmcp.config import Config


def _base_config(**overrides) -> Config:
    cfg = Config(
        host="0.0.0.0",
        port=8000,
        log_level="info",
        public_base_url="http://127.0.0.1:8000",
        nextcloud_base_url="https://cloud.example.invalid",
        nextcloud_client_id="cid",
        nextcloud_client_secret="csecret",
        encryption_key="key",
        refresh_token_ttl_days=90,
        data_dir=None,  # not used by these properties
    )
    return replace(cfg, **overrides)


def test_transport_allowed_hosts_includes_loopback_for_local_default():
    cfg = _base_config()
    hosts = cfg.transport_allowed_hosts
    assert "127.0.0.1:*" in hosts
    assert "localhost:*" in hosts
    assert "[::1]:*" in hosts


def test_transport_allowed_hosts_includes_public_deployment_host():
    cfg = _base_config(public_base_url="https://mcp.example.com")
    hosts = cfg.transport_allowed_hosts
    assert "mcp.example.com" in hosts
    assert "mcp.example.com:*" in hosts
    # loopback still allowed too, for local testing scripts against a deployed config
    assert "127.0.0.1:*" in hosts


def test_transport_allowed_origins_includes_public_deployment_origin():
    cfg = _base_config(public_base_url="https://mcp.example.com")
    origins = cfg.transport_allowed_origins
    assert "https://mcp.example.com" in origins
    assert "https://mcp.example.com:*" in origins
    assert "http://127.0.0.1:*" in origins


def test_transport_security_accepts_configured_hosts_rejects_others():
    """Exercises the real SDK validation logic (not just our own list-building)
    to prove the derived allow-lists actually admit legitimate traffic and
    reject a spoofed Host/Origin — the concrete DNS-rebinding scenario this
    setting exists to stop. A curl-based smoke test can't distinguish this
    from a 401 raised earlier by auth middleware; this isolates the
    mechanism directly."""
    cfg = _base_config(public_base_url="https://mcp.example.com")
    mw = TransportSecurityMiddleware(
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=cfg.transport_allowed_hosts,
            allowed_origins=cfg.transport_allowed_origins,
        )
    )
    assert mw._validate_host("mcp.example.com") is True
    assert mw._validate_host("127.0.0.1:8000") is True
    assert mw._validate_host("evil.example.com") is False
    assert mw._validate_origin("https://mcp.example.com") is True
    assert mw._validate_origin("http://127.0.0.1:8000") is True
    assert mw._validate_origin("https://evil.example.com") is False
