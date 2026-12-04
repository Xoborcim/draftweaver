"""Password policy and Argon2id hashing with bounded concurrency.

Parameters (RFC 9106, argon2-cffi): Argon2id, time_cost=3, memory_cost=64 MiB, parallelism=1, 16-byte salt, 32-byte
hash. They are encoded in each hash, so raising them later rehashes users at their next successful login. Each
computation holds 64 MiB; ``concurrency`` (default 2) bounds memory and CPU on the 2-core homelab, and a caller that
cannot get a slot within ``wait_seconds`` is told the server is busy instead of queueing without bound.
"""

from __future__ import annotations

import threading
import unicodedata

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from riftlab.server.auth import busy, invalid_request

PARAMETERS = {"time_cost": 3, "memory_cost": 65536, "parallelism": 1, "hash_len": 32, "salt_len": 16, "type": Type.ID}
MIN_LENGTH, MAX_LENGTH = 12, 128
COMMON = {"password1234", "123456789012", "qwertyuiop12", "letmein12345", "iloveyou1234", "passwordpassword",
          "leagueoflegends", "riftlab12345", "summonersrift", "administrator", "welcome12345", "changeme1234"}


def check_password(password, username=""):
    """Raise ``invalid_request`` when the password does not meet the policy. Never echoes the password."""
    if not isinstance(password, str) or not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise invalid_request(f"Passwords must be {MIN_LENGTH} to {MAX_LENGTH} characters.")
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in password):
        raise invalid_request("Passwords cannot contain control characters.")
    folded = password.casefold()
    if folded in COMMON or len(set(folded)) < 5:
        raise invalid_request("This password is too common or too simple.")
    if username and username.casefold() in folded:
        raise invalid_request("Passwords cannot contain the username.")


class Hasher:
    def __init__(self, concurrency=2, wait_seconds=5.0, parameters=None):
        self._hasher = PasswordHasher(**(parameters or PARAMETERS))
        self._slots = threading.BoundedSemaphore(concurrency)
        self._wait = wait_seconds
        self._dummy = None
        self.concurrency = concurrency

    def _run(self, function, *args):
        if not self._slots.acquire(timeout=self._wait):
            raise busy()
        try:
            return function(*args)
        finally:
            self._slots.release()

    def hash(self, password):
        return self._run(self._hasher.hash, password)

    def verify(self, encoded, password):
        """True when the password matches. ``encoded=None`` (unknown user) costs the same and returns False."""
        if encoded is None:
            if self._dummy is None:
                self._dummy = self._hasher.hash("riftlab-dummy-password-for-unknown-users")
            encoded, password = self._dummy, password + "\x00never"
        try:
            return self._run(self._hasher.verify, encoded, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, encoded):
        return self._hasher.check_needs_rehash(encoded)
