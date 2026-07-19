"""Fernet-based encryption at rest for Nextcloud tokens and DCR client
secrets stored in the SQLite token store (brief §7: "Nextcloud client secret
and any user tokens: encrypted at rest").

Our own opaque façade tokens (the ones handed to Claude, used as SQLite
primary/lookup keys) are NOT encrypted — Fernet ciphertext isn't
deterministic, so an encrypted value can't be used as a lookup key against
incoming plaintext tokens. They're short-lived (1h access, single-use
rotating refresh) and scoped only to this server. What's encrypted is the
actual Nextcloud credential payload attached to those keys — the real
`nc_access_token`/`nc_refresh_token` (full account access) and each DCR
client's `client_secret`.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class DecryptionError(Exception):
    pass


class TokenCipher:
    def __init__(self, key: str):
        try:
            self._fernet = Fernet(key.encode())
        except Exception as exc:
            raise ValueError(
                "NCMCP_ENCRYPTION_KEY is not a valid Fernet key. Generate one with: "
                'python3 -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            ) from exc

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken as exc:
            # Wrong/rotated key, or corrupted data — never silently return
            # ciphertext or an empty credential; fail loudly.
            raise DecryptionError("failed to decrypt stored token — wrong encryption key?") from exc
