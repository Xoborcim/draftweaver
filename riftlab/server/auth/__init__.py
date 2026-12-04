"""M3 identity, sessions, groups and authorization. Design: docs/selfhosted/11-m3-design.md."""

from datetime import timezone


class AuthError(Exception):
    """A client-facing failure with a stable code. Messages are generic and never echo secrets or input."""

    def __init__(self, status, code, message, *, retry_after=None, reason=None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after
        self.reason = reason  # optional machine-readable detail for the token holder (refresh failures only)


def not_found():
    return AuthError(404, "not_found", "Not found.")


def forbidden():
    return AuthError(403, "forbidden", "You do not have permission for this action.")


def invalid_credentials():
    return AuthError(401, "invalid_credentials", "Invalid username or password.")


def invalid_token():
    return AuthError(401, "invalid_token", "The token is invalid or expired.")


def invalid_request(message="The request is invalid."):
    return AuthError(400, "invalid_request", message)


def conflict(message):
    return AuthError(409, "conflict", message)


def busy():
    return AuthError(503, "busy", "The server is busy. Try again shortly.", retry_after=5)


def aware(value):
    """Datetimes from SQLite come back naive; every stored time is UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
