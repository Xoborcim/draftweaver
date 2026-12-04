"""Users, registration by invitation, login, session rotation with replay detection, devices and passwords.

Lifecycle and parameters: docs/selfhosted/11-m3-design.md §3–§4. Every function takes the caller's identity from an
authenticated ``Principal`` (never from request parameters) and scopes its queries by that user's id.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import re
import unicodedata

from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError

from riftlab.server.auth import (AuthError, aware, conflict, invalid_credentials, invalid_request, invalid_token,
                                 not_found)
from riftlab.server.auth import audit
from riftlab.server.auth.passwords import Hasher, check_password
from riftlab.server.auth.ratelimit import RateLimited, RateLimiter
from riftlab.server.auth.tokens import Digester, new_token, public_id, well_formed
from riftlab.server.db import schema, utcnow

USERNAME = re.compile(r"^[a-z0-9_.-]{3,32}$")
PLATFORMS = ("windows", "macos", "linux", "other")
MAX_DEVICES = 20
SEEN_INTERVAL = timedelta(seconds=60)


def normalize_username(value):
    return value.strip().lower() if isinstance(value, str) else ""


def check_username(username):
    if not USERNAME.match(username):
        raise invalid_request("Usernames are 3 to 32 characters: lower-case letters, digits, '_', '.', '-'.")


def clean_label(value, *, field, maximum=48, required=True):
    value = unicodedata.normalize("NFC", value or "").strip()
    if not value and not required:
        return None
    if not 1 <= len(value) <= maximum or any(unicodedata.category(char).startswith("C") for char in value):
        raise invalid_request(f"{field} must be 1 to {maximum} printable characters.")
    return value


REFRESH_REASONS = ("session_expired", "session_revoked", "device_revoked", "password_changed", "refresh_replay",
                   "account_suspended")


def _ended(reason):
    """``invalid_token`` with a reason for the holder of the refresh token (see ``refresh``)."""
    assert reason in REFRESH_REASONS
    return AuthError(401, "invalid_token", "The token is invalid or expired.", reason=reason)


def rate_limited(error: RateLimited):
    return AuthError(429, "rate_limited", "Too many attempts. Try again later.", retry_after=error.retry_after)


@dataclass(frozen=True)
class Principal:
    user_id: int
    user_ref: str
    username: str
    display_name: str
    session_id: int
    family_id: str
    device_id: int
    device_ref: str
    must_change_password: bool


@dataclass(frozen=True)
class Client:
    """Who is calling, as far as rate limits and audit need to know. ``address`` never reaches storage in clear."""
    address: str
    ref: str


class AuthService:
    def __init__(self, database, digester: Digester, hasher: Hasher, limiter: RateLimiter, *, access_ttl=900,
                 refresh_ttl_days=30, family_ttl_days=90):
        self.database, self.digester, self.hasher, self.limiter = database, digester, hasher, limiter
        self.access_ttl = timedelta(seconds=access_ttl)
        self.refresh_ttl = timedelta(days=refresh_ttl_days)
        self.family_ttl = timedelta(days=family_ttl_days)

    def client(self, address):
        return Client(address or "unknown", self.digester.client_ref(address))

    # ------------------------------------------------------------------------------------------ token issue
    def _issue(self, connection, user_id, device_id, family_id=None, family_expires=None):
        now = utcnow()
        access, refresh = new_token("access"), new_token("refresh")
        family_id = family_id or public_id()
        family_expires = family_expires or now + self.family_ttl
        connection.execute(insert(schema.auth_sessions).values(
            user_id=user_id, device_id=device_id, family_id=family_id,
            access_hash=self.digester.digest("access", access), refresh_hash=self.digester.digest("refresh", refresh),
            access_expires_at=now + self.access_ttl, refresh_expires_at=min(now + self.refresh_ttl, family_expires),
            family_expires_at=family_expires, created_at=now, last_seen_at=now))
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer",
                "expires_in": int(self.access_ttl.total_seconds()),
                "refresh_expires_in": int((min(now + self.refresh_ttl, family_expires) - now).total_seconds())}

    def _device(self, connection, user_id, device, device_ref=None):
        d = schema.auth_devices
        now = utcnow()
        if device_ref:
            row = connection.execute(select(d.c.id, d.c.public_id).where(
                d.c.public_id == device_ref, d.c.user_id == user_id, d.c.revoked_at.is_(None))).first()
            if row is not None:
                connection.execute(update(d).where(d.c.id == row.id).values(last_seen_at=now))
                return row.id, row.public_id
        active = connection.execute(select(func.count()).select_from(d).where(
            d.c.user_id == user_id, d.c.revoked_at.is_(None))).scalar()
        if active >= MAX_DEVICES:
            raise conflict(f"At most {MAX_DEVICES} devices can be signed in. Revoke one first.")
        ref = public_id()
        device_id = connection.execute(insert(d).values(
            public_id=ref, user_id=user_id, label=device["label"], platform=device["platform"], created_at=now,
            last_seen_at=now).returning(d.c.id)).scalar()
        return device_id, ref

    @staticmethod
    def device_info(device):
        device = device or {}
        platform = (device.get("platform") or "other").lower()
        if platform not in PLATFORMS:
            raise invalid_request("Unknown device platform.")
        return {"label": clean_label(device.get("label") or "Unnamed device", field="Device label"), "platform": platform}

    # ------------------------------------------------------------------------------------------ login
    def login(self, username, password, device, client: Client, *, device_ref=None):
        username = normalize_username(username)
        device = self.device_info(device)
        user_key = self.digester.digest("login-user", username)
        try:
            with self.database.transaction() as connection:
                self.limiter.hit(connection, "login_client", client.ref)
                self.limiter.check(connection, "login_user_min", user_key)
                self.limiter.check(connection, "login_user_hour", user_key)
        except RateLimited as error:
            with self.database.transaction() as connection:
                audit.record(connection, "login.rate_limited", "denied", client_ref=client.ref,
                             details={"bucket": error.bucket})
            raise rate_limited(error) from None
        u = schema.auth_users
        with self.database.read() as connection:
            user = connection.execute(select(u.c.id, u.c.public_id, u.c.password_hash, u.c.status)
                                      .where(u.c.username == username)).first() if USERNAME.match(username) else None
        valid = self.hasher.verify(user.password_hash if user is not None and user.status == "active" else None,
                                   password if isinstance(password, str) else "")
        if not valid:
            with self.database.transaction() as connection:
                for bucket in ("login_user_min", "login_user_hour"):
                    try:
                        self.limiter.hit(connection, bucket, user_key)
                    except RateLimited:
                        pass
                audit.record(connection, "login.failed", "failure", actor=user.id if user is not None else None,
                             client_ref=client.ref,
                             details=None if user is not None else {"username_ref": self.digester.username_ref(username)})
            raise invalid_credentials()
        rehash = self.hasher.hash(password) if self.hasher.needs_rehash(user.password_hash) else None
        with self.database.transaction() as connection:
            if rehash:
                connection.execute(update(u).where(u.c.id == user.id).values(password_hash=rehash))
            device_id, ref = self._device(connection, user.id, device, device_ref)
            tokens = self._issue(connection, user.id, device_id)
            audit.record(connection, "login.succeeded", actor=user.id, target_kind="device", target_ref=ref,
                         client_ref=client.ref)
        return {**tokens, "device_id": ref, "user_id": user.public_id}

    # ------------------------------------------------------------------------------------------ registration
    def register(self, invitation, username, display_name, password, device, client: Client):
        try:
            with self.database.transaction() as connection:
                self.limiter.hit(connection, "register_client", client.ref)
        except RateLimited as error:
            raise rate_limited(error) from None
        username = normalize_username(username)
        check_username(username)
        display_name = clean_label(display_name, field="Display name")
        check_password(password, username)
        device = self.device_info(device)
        rejected = AuthError(400, "invalid_invitation", "The invitation is invalid, expired or already used.")
        if not well_formed("invitation", invitation):
            self._reject_invitation(client, "malformed")
            raise rejected
        digest = self.digester.digest("invitation", invitation)
        inv = schema.auth_invitations
        with self.database.read() as connection:  # cheap validity check before spending a hash
            row = connection.execute(select(inv.c.id).where(inv.c.token_hash == digest, inv.c.redeemed_at.is_(None),
                                                            inv.c.revoked_at.is_(None), inv.c.expires_at > utcnow())).first()
        if row is None:
            self._reject_invitation(client, "unusable")
            raise rejected
        password_hash = self.hasher.hash(password)
        g, m, u = schema.auth_groups, schema.auth_memberships, schema.auth_users
        try:
            with self.database.transaction() as connection:
                now = utcnow()
                invite = connection.execute(select(inv).where(inv.c.token_hash == digest)).mappings().first()
                group = connection.execute(select(g).where(g.c.id == invite["group_id"]).with_for_update()).mappings().first()
                if group["status"] != "active":
                    raise rejected
                members = connection.execute(select(func.count()).select_from(m).where(
                    m.c.group_id == group["id"], m.c.status != "removed")).scalar()
                if members >= int(group["settings"].get("max_members", 12)):
                    raise AuthError(409, "group_full", "This group has reached its member limit.")
                user_ref = public_id()
                user_id = connection.execute(insert(u).values(
                    public_id=user_ref, username=username, display_name=display_name, password_hash=password_hash,
                    must_change_password=False, status="active", created_via="invitation", password_changed_at=now,
                    created_at=now, updated_at=now).returning(u.c.id)).scalar()
                # Single use: exactly one concurrent redemption can flip redeemed_at.
                used = connection.execute(update(inv).where(
                    inv.c.id == invite["id"], inv.c.redeemed_at.is_(None), inv.c.revoked_at.is_(None),
                    inv.c.expires_at > now).values(redeemed_at=now, redeemed_by=user_id)).rowcount
                if used != 1:
                    raise rejected
                connection.execute(insert(m).values(group_id=group["id"], user_id=user_id, role="member",
                                                    status="active", invited_by=invite["created_by"], created_at=now,
                                                    updated_at=now))
                device_id, device_ref = self._device(connection, user_id, device)
                tokens = self._issue(connection, user_id, device_id)
                audit.record(connection, "invitation.redeemed", actor=user_id, group=group["id"],
                             target_kind="invitation", target_ref=invite["public_id"], client_ref=client.ref)
                audit.record(connection, "register.succeeded", actor=user_id, group=group["id"], target_kind="user",
                             target_ref=user_ref, client_ref=client.ref)
        except IntegrityError:
            raise AuthError(409, "username_unavailable", "That username is not available.") from None
        except AuthError as error:
            if error is rejected:
                self._reject_invitation(client, "race")
            raise
        return {**tokens, "device_id": device_ref, "user_id": user_ref}

    def _reject_invitation(self, client, reason):
        with self.database.transaction() as connection:
            audit.record(connection, "invitation.rejected", "failure", client_ref=client.ref, details={"reason": reason})

    # ------------------------------------------------------------------------------------------ sessions
    def authenticate(self, access_token):
        if not well_formed("access", access_token):
            raise invalid_token()
        s, d, u = schema.auth_sessions, schema.auth_devices, schema.auth_users
        now = utcnow()
        with self.database.read() as connection:
            row = connection.execute(
                select(s.c.id, s.c.family_id, s.c.access_expires_at, s.c.family_expires_at, s.c.last_seen_at,
                       d.c.id.label("device_id"), d.c.public_id.label("device_ref"), u.c.id.label("user_id"),
                       u.c.public_id, u.c.username, u.c.display_name, u.c.must_change_password)
                .select_from(s.join(d, d.c.id == s.c.device_id).join(u, u.c.id == s.c.user_id))
                .where(s.c.access_hash == self.digester.digest("access", access_token), s.c.revoked_at.is_(None),
                       s.c.rotated_at.is_(None), d.c.revoked_at.is_(None), u.c.status == "active")).first()
        if row is None or aware(row.access_expires_at) <= now or aware(row.family_expires_at) <= now:
            raise invalid_token()
        if now - aware(row.last_seen_at) >= SEEN_INTERVAL:
            with self.database.transaction() as connection:
                connection.execute(update(s).where(s.c.id == row.id).values(last_seen_at=now))
                connection.execute(update(d).where(d.c.id == row.device_id).values(last_seen_at=now))
        return Principal(row.user_id, row.public_id, row.username, row.display_name, row.id, row.family_id,
                         row.device_id, row.device_ref, bool(row.must_change_password))

    def refresh(self, refresh_token, client: Client):
        try:
            with self.database.transaction() as connection:
                self.limiter.hit(connection, "refresh_client", client.ref)
        except RateLimited as error:
            raise rate_limited(error) from None
        if not well_formed("refresh", refresh_token):
            raise invalid_token()
        s, d, u = schema.auth_sessions, schema.auth_devices, schema.auth_users
        replayed = None
        with self.database.transaction() as connection:
            now = utcnow()
            row = connection.execute(
                select(s, d.c.revoked_at.label("device_revoked"), u.c.status.label("user_status"))
                .select_from(s.join(d, d.c.id == s.c.device_id).join(u, u.c.id == s.c.user_id))
                .where(s.c.refresh_hash == self.digester.digest("refresh", refresh_token))).mappings().first()
            # A reason goes only to a caller that presented this exact refresh token (it held the session), so the
            # desktop can explain what happened. Unknown tokens get the generic answer.
            if row is None:
                raise invalid_token()
            if row["user_status"] != "active":
                raise _ended("account_suspended")
            if row["device_revoked"] is not None:
                raise _ended("device_revoked")
            if row["revoked_at"] is not None:
                raise _ended({"password_changed": "password_changed", "refresh_replay": "refresh_replay",
                              "operator_reset": "password_changed"}.get(row["revoke_reason"], "session_revoked"))
            if row["rotated_at"] is not None:
                replayed = row
            elif aware(row["refresh_expires_at"]) <= now or aware(row["family_expires_at"]) <= now:
                raise _ended("session_expired")
            else:
                claimed = connection.execute(update(s).where(s.c.id == row["id"], s.c.rotated_at.is_(None),
                                                             s.c.revoked_at.is_(None)).values(rotated_at=now)).rowcount
                if claimed != 1:
                    replayed = row
                else:
                    tokens = self._issue(connection, row["user_id"], row["device_id"], row["family_id"],
                                         aware(row["family_expires_at"]))
                    connection.execute(update(d).where(d.c.id == row["device_id"]).values(last_seen_at=now))
                    return tokens
        # Replay of a rotated refresh token: someone else holds this chain. End it for everyone.
        with self.database.transaction() as connection:
            connection.execute(update(s).where(s.c.family_id == replayed["family_id"], s.c.revoked_at.is_(None))
                               .values(revoked_at=utcnow(), revoke_reason="refresh_replay"))
            audit.record(connection, "session.refresh_replay", "denied", actor=replayed["user_id"],
                         target_kind="session", target_ref=replayed["family_id"], client_ref=client.ref)
        raise _ended("refresh_replay")

    def logout(self, principal: Principal, client: Client):
        s = schema.auth_sessions
        with self.database.transaction() as connection:
            connection.execute(update(s).where(s.c.family_id == principal.family_id, s.c.user_id == principal.user_id,
                                               s.c.revoked_at.is_(None)).values(revoked_at=utcnow(), revoke_reason="logout"))
            audit.record(connection, "logout", actor=principal.user_id, target_kind="device",
                         target_ref=principal.device_ref, client_ref=client.ref)

    # ------------------------------------------------------------------------------------------ profile
    def me(self, principal: Principal):
        u = schema.auth_users
        with self.database.read() as connection:
            user = connection.execute(select(u.c.public_id, u.c.username, u.c.display_name, u.c.created_at,
                                             u.c.password_changed_at).where(u.c.id == principal.user_id)).mappings().one()
        return {"id": user["public_id"], "username": user["username"], "display_name": user["display_name"],
                "created_at": aware(user["created_at"]).isoformat(),
                "password_changed_at": aware(user["password_changed_at"]).isoformat(),
                "password_change_required": principal.must_change_password, "device_id": principal.device_ref}

    def update_profile(self, principal: Principal, display_name):
        display_name = clean_label(display_name, field="Display name")
        u = schema.auth_users
        with self.database.transaction() as connection:
            connection.execute(update(u).where(u.c.id == principal.user_id)
                               .values(display_name=display_name, updated_at=utcnow()))
        return self.me(principal)

    def change_password(self, principal: Principal, current, new, client: Client):
        """Requires the current password; revokes every session of the user, including this one."""
        user_key = self.digester.digest("login-user", principal.username)
        try:
            with self.database.transaction() as connection:
                self.limiter.check(connection, "login_user_min", user_key)
        except RateLimited as error:
            raise rate_limited(error) from None
        u = schema.auth_users
        with self.database.read() as connection:
            encoded = connection.execute(select(u.c.password_hash).where(u.c.id == principal.user_id)).scalar()
        if not self.hasher.verify(encoded, current if isinstance(current, str) else ""):
            with self.database.transaction() as connection:
                try:
                    self.limiter.hit(connection, "login_user_min", user_key)
                except RateLimited:
                    pass
                audit.record(connection, "password.change_failed", "failure", actor=principal.user_id,
                             client_ref=client.ref)
            raise invalid_credentials()
        check_password(new, principal.username)
        if new == current:
            raise invalid_request("The new password must differ from the current one.")
        encoded = self.hasher.hash(new)
        with self.database.transaction() as connection:
            now = utcnow()
            connection.execute(update(u).where(u.c.id == principal.user_id).values(
                password_hash=encoded, password_changed_at=now, must_change_password=False, updated_at=now))
            revoked = self._revoke_sessions(connection, principal.user_id, "password_changed")
            audit.record(connection, "password.changed", actor=principal.user_id, client_ref=client.ref,
                         details={"sessions_revoked": revoked})
        return {"sessions_revoked": revoked}

    @staticmethod
    def _revoke_sessions(connection, user_id, reason, *, except_family=None):
        s = schema.auth_sessions
        condition = [s.c.user_id == user_id, s.c.revoked_at.is_(None)]
        if except_family:
            condition.append(s.c.family_id != except_family)
        return connection.execute(update(s).where(*condition).values(revoked_at=utcnow(), revoke_reason=reason)).rowcount

    # ------------------------------------------------------------------------------------------ devices
    def devices(self, principal: Principal):
        d = schema.auth_devices
        with self.database.read() as connection:
            rows = connection.execute(select(d).where(d.c.user_id == principal.user_id)
                                      .order_by(d.c.last_seen_at.desc())).mappings().all()
        return [{"id": row["public_id"], "label": row["label"], "platform": row["platform"],
                 "created_at": aware(row["created_at"]).isoformat(),
                 "last_seen_at": aware(row["last_seen_at"]).isoformat(),
                 "revoked_at": aware(row["revoked_at"]).isoformat() if row["revoked_at"] else None,
                 "current": row["id"] == principal.device_id} for row in rows]

    def revoke_device(self, principal: Principal, device_ref, client: Client):
        d, s = schema.auth_devices, schema.auth_sessions
        with self.database.transaction() as connection:
            now = utcnow()
            device_id = connection.execute(select(d.c.id).where(d.c.public_id == device_ref,
                                                                d.c.user_id == principal.user_id)).scalar()
            if device_id is None:
                raise not_found()
            connection.execute(update(d).where(d.c.id == device_id, d.c.revoked_at.is_(None))
                               .values(revoked_at=now, revoke_reason="user"))
            connection.execute(update(s).where(s.c.device_id == device_id, s.c.revoked_at.is_(None))
                               .values(revoked_at=now, revoke_reason="device_revoked"))
            audit.record(connection, "device.revoked", actor=principal.user_id, target_kind="device",
                         target_ref=device_ref, client_ref=client.ref)

    def revoke_all(self, principal: Principal, client: Client, *, keep_current=False):
        d, s = schema.auth_devices, schema.auth_sessions
        with self.database.transaction() as connection:
            now = utcnow()
            devices = [d.c.user_id == principal.user_id, d.c.revoked_at.is_(None)]
            if keep_current:
                devices.append(d.c.id != principal.device_id)
            count = connection.execute(update(d).where(*devices).values(revoked_at=now, revoke_reason="revoke_all")).rowcount
            sessions = [s.c.user_id == principal.user_id, s.c.revoked_at.is_(None)]
            if keep_current:
                sessions.append(s.c.device_id != principal.device_id)
            connection.execute(update(s).where(*sessions).values(revoked_at=now, revoke_reason="revoke_all"))
            audit.record(connection, "devices.revoked_all", actor=principal.user_id, client_ref=client.ref,
                         details={"devices": count, "kept_current": keep_current})
        return {"devices_revoked": count}

