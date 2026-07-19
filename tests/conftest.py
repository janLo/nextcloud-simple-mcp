"""Set required env vars before any test imports ncmcp.server, which builds
real config/Store/FastMCP objects at module import time. Runs before test
module collection since pytest always imports conftest.py first."""

import os
import tempfile

from cryptography.fernet import Fernet

_tmpdir = tempfile.mkdtemp(prefix="ncmcp-test-")
os.environ.setdefault("NCMCP_DATA_DIR", _tmpdir)
os.environ.setdefault("NEXTCLOUD_BASE_URL", "https://cloud.example.invalid")
os.environ.setdefault("NEXTCLOUD_OAUTH_CLIENT_ID", "test-client-id")
os.environ.setdefault("NEXTCLOUD_OAUTH_CLIENT_SECRET", "test-client-secret")
os.environ.setdefault("NCMCP_ENCRYPTION_KEY", Fernet.generate_key().decode())
