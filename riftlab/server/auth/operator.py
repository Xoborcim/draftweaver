"""Local operator operations (``riftlab-server auth …`` in the tools container, over SSH on the homelab).

None of these are reachable through the HTTP API. They need no API secret: passwords are Argon2id-only, and nothing
here issues tokens. Every action writes an audit event with no actor (the operator) and ``details.via = "cli"``.
"""

from __future__ import annotations

import secrets
import string

from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError

from riftlab.server.auth import AuthError, audit
from riftlab.server.auth.groups import DEFAULT_SETTINGS, REGIONS, _platform
from riftlab.server.auth.passwords import Hasher, check_password
from riftlab.server.auth.service import check_username, clean_label, normalize_username
from riftlab.server.auth.tokens import public_id
from riftlab.server.db import schema, utcnow

BOOTSTRAP_KEY = "auth_bootstrap"


class OperatorError(RuntimeError):
    def __init__(self, message, exit_code=2):
        super().__init__(message)
        self.exit_code = exit_code


def generate_password(length=24):
    alphabet = string.ascii_letters + string.digits + "-_.!"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        try:
            check_password(value)
            return value
        except AuthError:
            continue


def _validated_password(password, username):
    try:
        check_password(password, username)
    except AuthError as error:
        raise OperatorError(error.message) from None


def _create_group(connection, name):
    now, ref = utcnow(), public_id()
    group_id = connection.execute(insert(schema.auth_groups).values(
        public_id=ref, name=name, settings=dict(DEFAULT_SETTINGS), status="active", created_at=now,
        updated_at=now).returning(schema.auth_groups.c.id)).scalar()
    return group_id, ref


def bootstrap(database, *, group_name, username, display_name=None, password=None, hasher=None):
    """Create the first group and its admin once. Idempotent for the same group and username; refuses replacement.

    Returns ``(result, generated_password_or_None)``."""
    username = normalize_username(username)
    try:
        check_username(username)
        group_name = clean_label(group_name, field="Group name")
        display_name = clean_label(display_name or username, field="Display name")
    except AuthError as error:
        raise OperatorError(error.message) from None
    st = schema.server_settings
    with database.read() as connection:
        marker = connection.execute(select(st.c.value).where(st.c.key == BOOTSTRAP_KEY)).scalar()
    if marker is not None:
        if marker.get("username") == username and marker.get("group_name") == group_name:
            return {"status": "already_bootstrapped", "group": marker["group"], "username": username}, None
        raise OperatorError("Refusing: the server was already bootstrapped with a different administrator or group. "
                            "Use the group admin API, or 'auth recover-admin' / 'auth reset-password' explicitly.", 3)
    generated = None
    if password is None:
        password = generated = generate_password()
    _validated_password(password, username)
    encoded = (hasher or Hasher(1)).hash(password)
    try:
        with database.transaction() as connection:
            now = utcnow()
            user_ref = public_id()
            user_id = connection.execute(insert(schema.auth_users).values(
                public_id=user_ref, username=username, display_name=display_name, password_hash=encoded,
                must_change_password=generated is not None, status="active", created_via="bootstrap",
                password_changed_at=now, created_at=now, updated_at=now).returning(schema.auth_users.c.id)).scalar()
            group_id, group_ref = _create_group(connection, group_name)
            connection.execute(insert(schema.auth_memberships).values(group_id=group_id, user_id=user_id, role="admin",
                                                                      status="active", created_at=now, updated_at=now))
            # The marker's primary key makes a concurrent second bootstrap fail and roll back entirely.
            connection.execute(insert(st).values(key=BOOTSTRAP_KEY, value={
                "username": username, "group_name": group_name, "group": group_ref, "at": now.isoformat()}))
            audit.record(connection, "bootstrap.completed", group=group_id, target_kind="user", target_ref=user_ref,
                         details={"via": "cli"})
            audit.record(connection, "group.created", group=group_id, target_kind="group", target_ref=group_ref,
                         details={"via": "cli"})
    except IntegrityError:
        raise OperatorError("Refusing: bootstrap raced with another bootstrap, or the username already exists.", 3) from None
    return {"status": "bootstrapped", "group": group_ref, "username": username,
            "password_change_required": generated is not None}, generated


def create_group(database, *, name, admin_username):
    """Additional isolated group with an existing user as its admin."""
    name = clean_label(name, field="Group name")
    with database.transaction() as connection:
        user = _user(connection, admin_username)
        group_id, ref = _create_group(connection, name)
        now = utcnow()
        connection.execute(insert(schema.auth_memberships).values(group_id=group_id, user_id=user.id, role="admin",
                                                                  status="active", created_at=now, updated_at=now))
        audit.record(connection, "group.created", group=group_id, target_kind="group", target_ref=ref,
                     details={"via": "cli"})
    return {"group": ref, "name": name, "admin": user.username}


def _user(connection, username):
    u = schema.auth_users
    row = connection.execute(select(u.c.id, u.c.public_id, u.c.username, u.c.status)
                             .where(u.c.username == normalize_username(username))).first()
    if row is None:
        raise OperatorError("No such user.")
    return row


def _group(connection, group_ref):
    g = schema.auth_groups
    row = connection.execute(select(g.c.id, g.c.public_id, g.c.name).where(g.c.public_id == group_ref)).first()
    if row is None:
        raise OperatorError("No such group.")
    return row


def reset_password(database, *, username, password=None, hasher=None):
    """Operator-authorized reset: new password, must change at next login, every session revoked."""
    generated = None
    if password is None:
        password = generated = generate_password()
    _validated_password(password, normalize_username(username))
    encoded = (hasher or Hasher(1)).hash(password)
    u, s = schema.auth_users, schema.auth_sessions
    with database.transaction() as connection:
        user = _user(connection, username)
        now = utcnow()
        connection.execute(update(u).where(u.c.id == user.id).values(
            password_hash=encoded, must_change_password=True, password_changed_at=now, updated_at=now))
        revoked = connection.execute(update(s).where(s.c.user_id == user.id, s.c.revoked_at.is_(None))
                                     .values(revoked_at=now, revoke_reason="operator_reset")).rowcount
        audit.record(connection, "password.reset_by_operator", target_kind="user", target_ref=user.public_id,
                     details={"via": "cli", "sessions_revoked": revoked})
    return {"username": user.username, "sessions_revoked": revoked, "password_change_required": True}, generated


def set_user_status(database, *, username, status):
    if status not in ("active", "disabled"):
        raise OperatorError("Status must be active or disabled.")
    u, s = schema.auth_users, schema.auth_sessions
    with database.transaction() as connection:
        user = _user(connection, username)
        now = utcnow()
        connection.execute(update(u).where(u.c.id == user.id).values(status=status, updated_at=now))
        revoked = 0
        if status == "disabled":
            revoked = connection.execute(update(s).where(s.c.user_id == user.id, s.c.revoked_at.is_(None))
                                         .values(revoked_at=now, revoke_reason="user_disabled")).rowcount
        audit.record(connection, "user." + ("disabled" if status == "disabled" else "enabled"), target_kind="user",
                     target_ref=user.public_id, details={"via": "cli", "sessions_revoked": revoked})
    return {"username": user.username, "status": status, "sessions_revoked": revoked}


def recover_admin(database, *, group_ref, username):
    """Documented recovery when a group has no usable admin: make an existing (or former) member an active admin."""
    m = schema.auth_memberships
    with database.transaction() as connection:
        group, user = _group(connection, group_ref), _user(connection, username)
        if user.status != "active":
            raise OperatorError("The user is disabled; enable them first ('auth set-user-status').")
        now = utcnow()
        changed = connection.execute(update(m).where(m.c.group_id == group.id, m.c.user_id == user.id)
                                     .values(role="admin", status="active", updated_at=now)).rowcount
        if not changed:
            raise OperatorError("The user has never been a member of this group; invite them first.")
        audit.record(connection, "admin.recovered", group=group.id, target_kind="user", target_ref=user.public_id,
                     details={"via": "cli"})
    return {"group": group.public_id, "admin": user.username}


def attach_account(database, *, group_ref, riot_id=None, puuid=None, region="americas", platform="NA1",
                   synthetic=False):
    """Make an archive account visible to a group (tracked). Reads the local archive only; never contacts Riot.

    ``synthetic=True`` registers a staging account that has no archive rows (no PUUID lookup at all)."""
    if region not in REGIONS:
        raise OperatorError("Unknown routing region.")
    platform = _platform(platform)
    acc, a = schema.accounts, schema.league_accounts
    with database.transaction() as connection:
        group = _group(connection, group_ref)
        if synthetic:
            if not riot_id or "#" not in riot_id or not (puuid or "").startswith("SYNTHETIC"):
                raise OperatorError("Synthetic accounts need a name#tag Riot ID and a SYNTHETIC… identifier.")
            archive = {"puuid": puuid, "riot_id": riot_id, "region": region, "platform": platform}
            source = "synthetic"
        else:
            query = select(acc.c.puuid, acc.c.riot_id, acc.c.region, acc.c.platform).where(acc.c.region == region)
            rows = [row for row in connection.execute(query).mappings()
                    if (puuid and row["puuid"] == puuid) or (riot_id and row["riot_id"].casefold() == riot_id.casefold())]
            if len(rows) != 1:
                raise OperatorError("No unique archive account matches (give --puuid when Riot IDs are ambiguous).")
            archive, source = dict(rows[0]), "archive"
        now = utcnow()
        row = connection.execute(select(a.c.id, a.c.public_id).where(a.c.puuid == archive["puuid"],
                                                                     a.c.region == archive["region"])).first()
        if row is None:
            ref = public_id()
            account_id = connection.execute(insert(a).values(
                public_id=ref, puuid=archive["puuid"], region=archive["region"], platform=archive["platform"],
                riot_id=archive["riot_id"], source=source, created_at=now, updated_at=now).returning(a.c.id)).scalar()
            audit.record(connection, "account.attached", group=group.id, target_kind="account", target_ref=ref,
                         details={"via": "cli", "source": source})
        else:
            account_id, ref = row.id, row.public_id
            connection.execute(update(a).where(a.c.id == account_id).values(riot_id=archive["riot_id"], updated_at=now))
        _seen_name(connection, account_id, archive["riot_id"], now)
        _track(connection, group.id, account_id, ref, now)
    return {"group": group.public_id, "account": ref, "riot_id": archive["riot_id"], "source": source}


def approve_request(database, *, group_ref, account_ref, puuid=None, synthetic=False):
    """Resolve a group admin's Riot ID request against the local archive and start tracking it."""
    a, ga = schema.league_accounts, schema.group_league_accounts
    with database.read() as connection:
        group = _group(connection, group_ref)
        request = connection.execute(select(a.c.id, a.c.riot_id, a.c.region, a.c.platform)
                                     .select_from(ga.join(a, a.c.id == ga.c.account_id))
                                     .where(ga.c.group_id == group.id, a.c.public_id == account_ref,
                                            ga.c.status == "requested")).first()
    if request is None:
        raise OperatorError("No pending request with that id in this group.")
    result = attach_account(database, group_ref=group_ref, riot_id=request.riot_id, puuid=puuid, region=request.region,
                            platform=request.platform, synthetic=synthetic)
    with database.transaction() as connection:  # the placeholder request row is closed, the real account tracked
        connection.execute(update(ga).where(ga.c.group_id == group.id, ga.c.account_id == request.id)
                           .values(status="removed", updated_at=utcnow()))
        target = connection.execute(select(a.c.id).where(a.c.public_id == result["account"])).scalar()
        move_links(connection, group.id, request.id, target)
    return result


def move_links(connection, group_id, placeholder_id, target_id):
    """Members' claims on a resolved request follow it to the tracked account (a duplicate claim is ended)."""
    links = schema.league_account_links
    if placeholder_id == target_id:
        return
    held = {row.user_id for row in connection.execute(select(links.c.user_id).where(
        links.c.account_id == target_id, links.c.status != "ended"))}
    for row in connection.execute(select(links.c.id, links.c.user_id).where(
            links.c.account_id == placeholder_id, links.c.group_id == group_id, links.c.status != "ended")).all():
        if row.user_id in held:
            connection.execute(update(links).where(links.c.id == row.id).values(
                status="ended", is_main=False, ended_at=utcnow(), end_reason="merged"))
        else:
            connection.execute(update(links).where(links.c.id == row.id).values(account_id=target_id))
            held.add(row.user_id)


def _seen_name(connection, account_id, riot_id, now):
    n = schema.league_account_names
    updated = connection.execute(update(n).where(n.c.account_id == account_id, n.c.riot_id == riot_id)
                                 .values(last_seen_at=now)).rowcount
    if not updated:
        connection.execute(insert(n).values(account_id=account_id, riot_id=riot_id, first_seen_at=now, last_seen_at=now))


def _track(connection, group_id, account_id, ref, now):
    ga = schema.group_league_accounts
    updated = connection.execute(update(ga).where(ga.c.group_id == group_id, ga.c.account_id == account_id)
                                 .values(status="tracked", tracked_at=now, updated_at=now)).rowcount
    if not updated:
        connection.execute(insert(ga).values(group_id=group_id, account_id=account_id, status="tracked", withheld=False,
                                             tracked_at=now, created_at=now, updated_at=now))
    audit.record(connection, "account.tracked", group=group_id, target_kind="account", target_ref=ref,
                 details={"via": "cli"})


def refresh_names(database):
    """Record Riot ID renames seen in the archive (after imports). Local data only."""
    a, acc = schema.league_accounts, schema.accounts
    changed = 0
    with database.transaction() as connection:
        now = utcnow()
        for row in connection.execute(select(a.c.id, a.c.riot_id, acc.c.riot_id.label("archive_riot_id"))
                                      .select_from(a.join(acc, (acc.c.puuid == a.c.puuid) & (acc.c.region == a.c.region)))
                                      ).all():
            if row.archive_riot_id != row.riot_id:
                connection.execute(update(a).where(a.c.id == row.id).values(riot_id=row.archive_riot_id, updated_at=now))
                changed += 1
            _seen_name(connection, row.id, row.archive_riot_id, now)
    return {"renamed": changed}


def prune(database, *, audit_days=audit.RETENTION_DAYS, session_days=30):
    from datetime import timedelta
    from riftlab.server.auth.ratelimit import RateLimiter
    s = schema.auth_sessions
    cutoff = utcnow() - timedelta(days=session_days)
    with database.transaction() as connection:
        sessions = connection.execute(s.delete().where(
            (s.c.revoked_at < cutoff) | ((s.c.revoked_at.is_(None)) & (s.c.refresh_expires_at < cutoff)))).rowcount
        events = audit.prune(connection, audit_days)
        windows = RateLimiter(database).prune(connection)
    return {"sessions_deleted": sessions, "audit_events_deleted": events, "rate_windows_deleted": windows}


def users(database):
    u, m, g = schema.auth_users, schema.auth_memberships, schema.auth_groups
    with database.read() as connection:
        rows = connection.execute(select(u.c.username, u.c.status, u.c.must_change_password, g.c.public_id, g.c.name,
                                         m.c.role, m.c.status.label("membership"))
                                  .select_from(u.outerjoin(m, m.c.user_id == u.c.id).outerjoin(g, g.c.id == m.c.group_id))
                                  .order_by(u.c.username)).mappings().all()
        count = connection.execute(select(func.count()).select_from(u)).scalar()
    return {"users": count, "memberships": [dict(row) for row in rows]}


def recent_audit(database, *, limit=50):
    """Operator view of recent events (includes client references, never addresses or secrets)."""
    a = schema.auth_audit_events
    with database.read() as connection:
        return [dict(row) for row in connection.execute(select(a).order_by(a.c.id.desc()).limit(min(limit, 1000)))
                .mappings()]
