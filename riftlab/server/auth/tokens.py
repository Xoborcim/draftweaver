"""Opaque tokens and their HMAC digests.

Tokens are 256-bit random values with a type prefix (``rla_`` access, ``rlr_`` refresh, ``rli_`` invitation). The
database stores only ``HMAC-SHA-256(token_pepper, kind:token)``. The pepper is an API secret file that is neither in
the database nor in its backups, so a leaked database or recovery point does not yield usable tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

PREFIXES = {"access": "rla_", "refresh": "rlr_", "invitation": "rli_"}
TOKEN = re.compile(r"^rl[ari]_[A-Za-z0-9_-]{43}$")


def new_token(kind):
    return PREFIXES[kind] + secrets.token_urlsafe(32)


def well_formed(kind, value):
    return isinstance(value, str) and value.startswith(PREFIXES[kind]) and bool(TOKEN.match(value))


def public_id():
    """128-bit random identifier for anything the API names (users, groups, devices, invitations, accounts)."""
    return secrets.token_urlsafe(16)


class Digester:
    def __init__(self, pepper: str):
        if not pepper or len(pepper) < 32:
            raise ValueError("token pepper must be at least 32 characters")
        self._key = pepper.encode()

    def digest(self, kind, value):
        return hmac.new(self._key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()

    def client_ref(self, address):
        """Short, non-reversible reference to a client address for audit correlation (never the address)."""
        return self.digest("client", address or "unknown")[:12]

    def username_ref(self, username):
        return self.digest("username", username)[:12]
