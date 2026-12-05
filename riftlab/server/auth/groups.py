"""Groups, memberships, invitations, League account associations and the ``Access`` authorization object.

Authorization rules (docs/selfhosted/11-m3-design.md §6): membership and role are re-read from the database on every
request, so suspensions, removals and demotions apply immediately to existing tokens. Lookups by public id are always
scoped to the caller's groups inside the query; anything outside that scope is ``not_found`` (indistinguishable from
a non-existent id). Admin-only actions return ``forbidden`` to members and ``not_found`` to non-members.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from riftlab.server.auth import AuthError, aware, conflict, forbidden, invalid_request, not_found
from riftlab.server.auth import audit
from riftlab.server.auth.service import Client, Principal, clean_label
from riftlab.server.auth.tokens import Digester, new_token, public_id
from riftlab.server.db import schema, utcnow

DEFAULT_SETTINGS = {"invitation_ttl_hours": 168, "max_members": 12}
SETTING_BOUNDS = {"invitation_ttl_hours": (1, 720), "max_members": (2, 50)}
ROLES = ("admin", "member")
MEMBER_STATES = ("active", "suspended", "removed")


def _iso(value):
    return aware(value).isoformat() if value is not None else None


@dataclass(frozen=True)
class GroupGrant:
    id: int
    public_id: str
    name: str
    role: str
    settings: dict


@dataclass(frozen=True)
class AccountGrant:
    group: GroupGrant
    id: int
    public_id: str
    puuid: str | None
    region: str
    platform: str
    riot_id: str


class Access:
    """The caller's current permissions, loaded fresh for each request."""

    def __init__(self, principal: Principal, groups: dict):
        self.principal = principal
        self._groups = groups  # public_id -> GroupGrant (active memberships in active groups only)

    @classmethod
    def load(cls, connection, principal: Principal):
        g, m = schema.auth_groups, schema.auth_memberships
        rows = connection.execute(select(g.c.id, g.c.public_id, g.c.name, g.c.settings, m.c.role)
                                  .select_from(m.join(g, g.c.id == m.c.group_id))
                                  .where(m.c.user_id == principal.user_id, m.c.status == "active",
                                         g.c.status == "active")).all()
        return cls(principal, {row.public_id: GroupGrant(row.id, row.public_id, row.name, row.role,
                                                         {**DEFAULT_SETTINGS, **(row.settings or {})}) for row in rows})

    @property
    def groups(self):
        return list(self._groups.values())

    def group(self, group_ref) -> GroupGrant:
        grant = self._groups.get(group_ref) if isinstance(group_ref, str) else None
        if grant is None:
            raise not_found()
        return grant

    def admin(self, group_ref) -> GroupGrant:
        grant = self.group(group_ref)
        if grant.role != "admin":
            raise forbidden()
        return grant

    def account(self, connection, group_ref, account_ref) -> AccountGrant:
        """A League account the caller may see: tracked in one of the caller's groups and not withheld."""
        grant = self.group(group_ref)
        a, ga = schema.league_accounts, schema.group_league_accounts
        row = connection.execute(select(a.c.id, a.c.public_id, a.c.puuid, a.c.region, a.c.platform, a.c.riot_id)
                                 .select_from(ga.join(a, a.c.id == ga.c.account_id))
                                 .where(ga.c.group_id == grant.id, a.c.public_id == account_ref,
                                        ga.c.status == "tracked", ga.c.withheld.is_(False))).first() \
            if isinstance(account_ref, str) else None
        if row is None:
            raise not_found()
        return AccountGrant(grant, row.id, row.public_id, row.puuid, row.region, row.platform, row.riot_id)


class GroupService:
    def __init__(self, database, digester: Digester, *, lookups_active=lambda: False):
        self.database, self.digester = database, digester
        self.lookups_active = lookups_active  # True while Riot collection runs: requested Riot IDs are looked up at once

    def _queue_lookup(self, connection, group_id, account_id):
        """Queue the worker's Riot ID lookup for a requested account (once; a repeat is deduplicated)."""
        if not self.lookups_active():
            return False
        self.database.enqueue(connection, "resolve_account", {"group_id": group_id, "account_id": account_id},
                              priority=2, dedupe_key=f"resolve:{account_id}")
        return True

    def _admin(self, access: Access, group_ref, action) -> GroupGrant:
        """Admin check before any work; a refusal is audited in its own transaction so it is never rolled back."""
        grant = access.group(group_ref)
        if grant.role != "admin":
            with self.database.transaction() as connection:
                audit.record(connection, "access.denied", "denied", actor=access.principal.user_id, group=grant.id,
                             details={"action": action})
            raise forbidden()
        return grant

    def access(self, principal: Principal) -> Access:
        with self.database.read() as connection:
            return Access.load(connection, principal)

    # ------------------------------------------------------------------------------------------ groups
    def my_groups(self, access: Access):
        return [{"id": grant.public_id, "name": grant.name, "role": grant.role} for grant in access.groups]

    def group(self, access: Access, group_ref):
        grant = access.group(group_ref)
        m = schema.auth_memberships
        with self.database.read() as connection:
            members = connection.execute(select(func.count()).select_from(m).where(
                m.c.group_id == grant.id, m.c.status == "active")).scalar()
        return {"id": grant.public_id, "name": grant.name, "role": grant.role, "active_members": members,
                "settings": grant.settings if grant.role == "admin" else None}

    def update_settings(self, access: Access, group_ref, changes, client: Client):
        g = schema.auth_groups
        grant = self._admin(access, group_ref, "group.settings")
        with self.database.transaction() as connection:
            settings, values = dict(grant.settings), {}
            for key, value in (changes or {}).items():
                if key == "name":
                    values["name"] = clean_label(value, field="Group name")
                elif key in SETTING_BOUNDS:
                    low, high = SETTING_BOUNDS[key]
                    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                        raise invalid_request(f"{key} must be an integer from {low} to {high}.")
                    settings[key] = value
                else:
                    raise invalid_request("Unknown group setting.")
            connection.execute(update(g).where(g.c.id == grant.id).values(settings=settings, updated_at=utcnow(), **values))
            audit.record(connection, "group.settings_changed", actor=access.principal.user_id, group=grant.id,
                         client_ref=client.ref, details={"fields": ",".join(sorted(changes or {}))})
        return {"id": grant.public_id, "name": values.get("name", grant.name), "settings": settings}

    # ------------------------------------------------------------------------------------------ members
    def members(self, access: Access, group_ref, *, limit=100, offset=0):
        grant = access.group(group_ref)
        m, u = schema.auth_memberships, schema.auth_users
        statuses = MEMBER_STATES[:2] if grant.role == "admin" else ("active",)
        with self.database.read() as connection:
            rows = connection.execute(select(u.c.public_id, u.c.username, u.c.display_name, m.c.role, m.c.status,
                                             m.c.created_at).select_from(m.join(u, u.c.id == m.c.user_id))
                                      .where(m.c.group_id == grant.id, m.c.status.in_(statuses))
                                      .order_by(u.c.username).limit(limit).offset(offset)).mappings().all()
        return [{"id": row["public_id"], "username": row["username"], "display_name": row["display_name"],
                 "role": row["role"], "status": row["status"], "joined_at": _iso(row["created_at"])} for row in rows]

    def _member(self, connection, grant, user_ref, *, lock=False):
        m, u = schema.auth_memberships, schema.auth_users
        query = (select(m.c.user_id, m.c.role, m.c.status).select_from(m.join(u, u.c.id == m.c.user_id))
                 .where(m.c.group_id == grant.id, u.c.public_id == user_ref, m.c.status != "removed"))
        row = connection.execute(query.with_for_update() if lock else query).first()
        if row is None:
            raise not_found()
        return row

    def _lock_group(self, connection, grant):
        g = schema.auth_groups
        connection.execute(select(g.c.id).where(g.c.id == grant.id).with_for_update())

    def _other_active_admins(self, connection, grant, user_id):
        m = schema.auth_memberships
        return connection.execute(select(func.count()).select_from(m).where(
            m.c.group_id == grant.id, m.c.role == "admin", m.c.status == "active", m.c.user_id != user_id)).scalar()

    def update_member(self, access: Access, group_ref, user_ref, *, role=None, status=None, client: Client):
        if role is not None and role not in ROLES:
            raise invalid_request("Role must be admin or member.")
        if status is not None and status not in ("active", "suspended"):
            raise invalid_request("Status must be active or suspended (use DELETE to remove).")
        m = schema.auth_memberships
        grant = self._admin(access, group_ref, "member.update")
        with self.database.transaction() as connection:
            self._lock_group(connection, grant)
            target = self._member(connection, grant, user_ref, lock=True)
            demoting = target.role == "admin" and target.status == "active" and (role == "member" or status == "suspended")
            if demoting and self._other_active_admins(connection, grant, target.user_id) == 0:
                raise conflict("A group must keep at least one active admin.")
            values = {}
            if role is not None and role != target.role:
                values["role"] = role
            if status is not None and status != target.status:
                values["status"] = status
            if values:
                connection.execute(update(m).where(m.c.group_id == grant.id, m.c.user_id == target.user_id)
                                   .values(updated_at=utcnow(), **values))
                if "role" in values:
                    audit.record(connection, "member.role_changed", actor=access.principal.user_id, group=grant.id,
                                 target_kind="user", target_ref=user_ref, client_ref=client.ref,
                                 details={"from": target.role, "to": role})
                if "status" in values:
                    audit.record(connection, "member.suspended" if status == "suspended" else "member.reinstated",
                                 actor=access.principal.user_id, group=grant.id, target_kind="user",
                                 target_ref=user_ref, client_ref=client.ref)
        return {"id": user_ref, "role": values.get("role", target.role), "status": values.get("status", target.status)}

    def remove_member(self, access: Access, group_ref, user_ref, client: Client):
        """Admins remove others; any member may remove themself (leave). The last active admin cannot go."""
        grant = access.group(group_ref)
        leaving = user_ref == access.principal.user_ref
        m = schema.auth_memberships
        if not leaving:
            self._admin(access, group_ref, "member.remove")
        with self.database.transaction() as connection:
            self._lock_group(connection, grant)
            target = self._member(connection, grant, user_ref, lock=True)
            if target.role == "admin" and target.status == "active" \
                    and self._other_active_admins(connection, grant, target.user_id) == 0:
                raise conflict("A group must keep at least one active admin.")
            connection.execute(update(m).where(m.c.group_id == grant.id, m.c.user_id == target.user_id)
                               .values(status="removed", updated_at=utcnow()))
            self._end_links(connection, target.user_id, grant.id, "membership_removed")
            audit.record(connection, "member.left" if leaving else "member.removed", actor=access.principal.user_id,
                         group=grant.id, target_kind="user", target_ref=user_ref, client_ref=client.ref)

    # ------------------------------------------------------------------------------------------ invitations
    def create_invitation(self, access: Access, group_ref, label, client: Client, *, ttl_hours=None):
        inv = schema.auth_invitations
        grant = self._admin(access, group_ref, "invitation.create")
        with self.database.transaction() as connection:
            hours = ttl_hours or grant.settings["invitation_ttl_hours"]
            low, high = SETTING_BOUNDS["invitation_ttl_hours"]
            if not isinstance(hours, int) or isinstance(hours, bool) or not low <= hours <= high:
                raise invalid_request(f"Invitation lifetime must be {low} to {high} hours.")
            pending = connection.execute(select(func.count()).select_from(inv).where(
                inv.c.group_id == grant.id, inv.c.redeemed_at.is_(None), inv.c.revoked_at.is_(None),
                inv.c.expires_at > utcnow())).scalar()
            if pending >= 20:
                raise conflict("Too many open invitations. Revoke some first.")
            token, ref, now = new_token("invitation"), public_id(), utcnow()
            label = clean_label(label, field="Invitation label", required=False)
            connection.execute(insert(inv).values(
                public_id=ref, group_id=grant.id, token_hash=self.digester.digest("invitation", token), role="member",
                label=label, created_by=access.principal.user_id, created_at=now,
                expires_at=now + timedelta(hours=hours)))
            audit.record(connection, "invitation.created", actor=access.principal.user_id, group=grant.id,
                         target_kind="invitation", target_ref=ref, client_ref=client.ref, details={"hours": hours})
        return {"id": ref, "invitation": token, "role": "member", "label": label,
                "expires_at": (now + timedelta(hours=hours)).isoformat()}

    def invitations(self, access: Access, group_ref, *, limit=50, offset=0):
        inv, u = schema.auth_invitations, schema.auth_users
        grant = self._admin(access, group_ref, "invitation.list")
        with self.database.read() as connection:
            creator, redeemer = u.alias("creator"), u.alias("redeemer")
            rows = connection.execute(
                select(inv.c.public_id, inv.c.label, inv.c.role, inv.c.created_at, inv.c.expires_at,
                       inv.c.redeemed_at, inv.c.revoked_at, creator.c.username.label("created_by"),
                       redeemer.c.username.label("redeemed_by"))
                .select_from(inv.join(creator, creator.c.id == inv.c.created_by)
                             .outerjoin(redeemer, redeemer.c.id == inv.c.redeemed_by))
                .where(inv.c.group_id == grant.id).order_by(inv.c.created_at.desc()).limit(limit).offset(offset)
            ).mappings().all()
        now = utcnow()

        def state(row):
            if row["redeemed_at"]:
                return "redeemed"
            if row["revoked_at"]:
                return "revoked"
            return "expired" if aware(row["expires_at"]) <= now else "pending"
        return [{"id": row["public_id"], "label": row["label"], "role": row["role"], "state": state(row),
                 "created_by": row["created_by"], "redeemed_by": row["redeemed_by"],
                 "created_at": _iso(row["created_at"]), "expires_at": _iso(row["expires_at"]),
                 "redeemed_at": _iso(row["redeemed_at"]), "revoked_at": _iso(row["revoked_at"])} for row in rows]

    def revoke_invitation(self, access: Access, group_ref, invitation_ref, client: Client):
        inv = schema.auth_invitations
        grant = self._admin(access, group_ref, "invitation.revoke")
        with self.database.transaction() as connection:
            row = connection.execute(select(inv.c.id, inv.c.redeemed_at, inv.c.revoked_at).where(
                inv.c.public_id == invitation_ref, inv.c.group_id == grant.id)).first()
            if row is None:
                raise not_found()
            if row.redeemed_at is not None:
                raise conflict("The invitation was already redeemed.")
            connection.execute(update(inv).where(inv.c.id == row.id, inv.c.revoked_at.is_(None))
                               .values(revoked_at=utcnow(), revoked_by=access.principal.user_id))
            audit.record(connection, "invitation.revoked", actor=access.principal.user_id, group=grant.id,
                         target_kind="invitation", target_ref=invitation_ref, client_ref=client.ref)

    # ------------------------------------------------------------------------------------------ tracked accounts
    def accounts(self, access: Access, group_ref):
        grant = access.group(group_ref)
        a, ga, links, u = (schema.league_accounts, schema.group_league_accounts, schema.league_account_links,
                           schema.auth_users)
        admin = grant.role == "admin"
        statuses = ("tracked", "requested") if admin else ("tracked",)
        with self.database.read() as connection:
            rows = connection.execute(select(a.c.id, a.c.public_id, a.c.riot_id, a.c.region, a.c.platform,
                                             ga.c.status, ga.c.withheld)
                                      .select_from(ga.join(a, a.c.id == ga.c.account_id))
                                      .where(ga.c.group_id == grant.id, ga.c.status.in_(statuses))
                                      .order_by(a.c.riot_id)).mappings().all()
            ids = [row["id"] for row in rows]
            owners, claims = {}, {}
            for account_id, username, status, group_id in connection.execute(
                    select(links.c.account_id, u.c.username, links.c.status, links.c.group_id)
                    .select_from(links.join(u, u.c.id == links.c.user_id))
                    .where(links.c.account_id.in_(ids), links.c.status != "ended")) if ids else ():
                if status == "verified":
                    owners[account_id] = username
                if group_id == grant.id:
                    claims[account_id] = claims.get(account_id, 0) + 1
        result = []
        for row in rows:
            if row["withheld"] and not admin:
                continue
            ownership = "verified" if row["id"] in owners else "claimed" if claims.get(row["id"]) else "unclaimed"
            # "verified" here is a group administrator's approval, never proof from Riot (no Riot sign-in exists
            # yet). "verification" says how ownership was established so clients can never present one as the other.
            entry = {"id": row["public_id"], "riot_id": row["riot_id"], "region": row["region"],
                     "platform": row["platform"], "status": row["status"], "ownership": ownership,
                     "verification": "admin_approved" if ownership == "verified" else None,
                     "owner": owners.get(row["id"])}
            if admin:
                entry["withheld"] = bool(row["withheld"])
                entry["claims"] = claims.get(row["id"], 0)
            result.append(entry)
        return result

    def request_account(self, access: Access, group_ref, riot_id, region, platform, client: Client):
        """A group admin asks to track a Riot ID. Holds no data and no PUUID until the worker looks it up (queued at
        once while Riot collection runs; otherwise when the operator runs ``sync resolve-request``)."""
        riot_id = clean_label(riot_id, field="Riot ID", maximum=40)
        if "#" not in riot_id:
            raise invalid_request("Riot IDs have the form name#tag.")
        region, platform = _region(region), _platform(platform)
        a, ga = schema.league_accounts, schema.group_league_accounts
        grant = self._admin(access, group_ref, "account.request")
        with self.database.transaction() as connection:
            now, ref = utcnow(), public_id()
            pending = connection.execute(select(func.count()).select_from(ga).where(
                ga.c.group_id == grant.id, ga.c.status == "requested")).scalar()
            if pending >= 20:
                raise conflict("Too many pending account requests.")
            account_id = connection.execute(insert(a).values(
                public_id=ref, puuid=None, region=region, platform=platform, riot_id=riot_id, source="requested",
                created_at=now, updated_at=now).returning(a.c.id)).scalar()
            connection.execute(insert(ga).values(group_id=grant.id, account_id=account_id, status="requested",
                                                 withheld=False, requested_by=access.principal.user_id,
                                                 created_at=now, updated_at=now))
            audit.record(connection, "account.requested", actor=access.principal.user_id, group=grant.id,
                         target_kind="account", target_ref=ref, client_ref=client.ref)
            lookup = self._queue_lookup(connection, grant.id, account_id)
        return {"id": ref, "riot_id": riot_id, "region": region, "platform": platform, "status": "requested",
                "lookup": "queued" if lookup else "waiting"}

    def untrack_account(self, access: Access, group_ref, account_ref, client: Client):
        a, ga = schema.league_accounts, schema.group_league_accounts
        grant = self._admin(access, group_ref, "account.untrack")
        with self.database.transaction() as connection:
            account_id = connection.execute(select(a.c.id).select_from(ga.join(a, a.c.id == ga.c.account_id)).where(
                ga.c.group_id == grant.id, a.c.public_id == account_ref, ga.c.status != "removed")).scalar()
            if account_id is None:
                raise not_found()
            connection.execute(update(ga).where(ga.c.group_id == grant.id, ga.c.account_id == account_id)
                               .values(status="removed", updated_at=utcnow()))
            links = schema.league_account_links
            connection.execute(update(links).where(links.c.account_id == account_id, links.c.group_id == grant.id,
                                                   links.c.status != "ended")
                               .values(status="ended", is_main=False, ended_at=utcnow(), end_reason="untracked"))
            audit.record(connection, "account.untracked", actor=access.principal.user_id, group=grant.id,
                         target_kind="account", target_ref=account_ref, client_ref=client.ref)

    def claims(self, access: Access, group_ref):
        links, a, u, ga = schema.league_account_links, schema.league_accounts, schema.auth_users, schema.group_league_accounts
        grant = self._admin(access, group_ref, "claim.list")
        with self.database.read() as connection:
            rows = connection.execute(select(links.c.public_id, links.c.status, links.c.created_at, a.c.public_id
                                             .label("account"), a.c.riot_id, u.c.public_id.label("user"), u.c.username,
                                             ga.c.status.label("account_status"))
                                      .select_from(links.join(a, a.c.id == links.c.account_id)
                                                   .join(u, u.c.id == links.c.user_id)
                                                   .outerjoin(ga, (ga.c.group_id == links.c.group_id)
                                                              & (ga.c.account_id == links.c.account_id)))
                                      .where(links.c.group_id == grant.id, links.c.status != "ended")
                                      .order_by(a.c.riot_id, links.c.created_at)).mappings().all()
        return [{"id": row["public_id"], "status": row["status"], "account": row["account"], "riot_id": row["riot_id"],
                 "user": row["user"], "username": row["username"], "account_status": row["account_status"],
                 "created_at": _iso(row["created_at"])} for row in rows]

    def verify_claim(self, access: Access, group_ref, claim_ref, client: Client):
        links = schema.league_account_links
        grant = self._admin(access, group_ref, "account.verify")
        with self.database.transaction() as connection:
            claim = connection.execute(select(links.c.id, links.c.account_id, links.c.status).where(
                links.c.public_id == claim_ref, links.c.group_id == grant.id, links.c.status != "ended")).first()
            if claim is None:
                raise not_found()
            ga = schema.group_league_accounts
            tracked = connection.execute(select(ga.c.status).where(
                ga.c.group_id == grant.id, ga.c.account_id == claim.account_id)).scalar()
            if tracked != "tracked":
                raise conflict("This Riot ID has not been looked up yet; approve the claim once the account is tracked.")
            if claim.status == "verified":
                return {"id": claim_ref, "status": "verified"}
            try:
                with connection.begin_nested():
                    connection.execute(update(links).where(links.c.id == claim.id).values(
                        status="verified", verified_at=utcnow(), verified_by=access.principal.user_id))
            except IntegrityError:
                raise conflict("Another user is already the verified owner of this account. End that link first.") from None
            audit.record(connection, "account.verified", actor=access.principal.user_id, group=grant.id,
                         target_kind="claim", target_ref=claim_ref, client_ref=client.ref)
        return {"id": claim_ref, "status": "verified"}

    def end_claim_as_admin(self, access: Access, group_ref, claim_ref, client: Client):
        links = schema.league_account_links
        grant = self._admin(access, group_ref, "account.claim_end")
        with self.database.transaction() as connection:
            ended = connection.execute(update(links).where(
                links.c.public_id == claim_ref, links.c.group_id == grant.id, links.c.status != "ended")
                .values(status="ended", is_main=False, ended_at=utcnow(), end_reason="admin")).rowcount
            if not ended:
                raise not_found()
            audit.record(connection, "account.claim_ended", actor=access.principal.user_id, group=grant.id,
                         target_kind="claim", target_ref=claim_ref, client_ref=client.ref)

    # ------------------------------------------------------------------------------------------ my accounts
    def my_accounts(self, access: Access):
        links, a, g, ga = schema.league_account_links, schema.league_accounts, schema.auth_groups, schema.group_league_accounts
        with self.database.read() as connection:
            rows = connection.execute(select(links.c.public_id, links.c.status, links.c.is_main, links.c.created_at,
                                             links.c.verified_at, links.c.ended_at, links.c.end_reason,
                                             a.c.public_id.label("account"), a.c.riot_id, a.c.region,
                                             g.c.public_id.label("group"), ga.c.status.label("account_status"))
                                      .select_from(links.join(a, a.c.id == links.c.account_id)
                                                   .join(g, g.c.id == links.c.group_id)
                                                   .outerjoin(ga, (ga.c.group_id == links.c.group_id)
                                                              & (ga.c.account_id == links.c.account_id)))
                                      .where(links.c.user_id == access.principal.user_id)
                                      .order_by(links.c.created_at.desc())).mappings().all()
        return [{"id": row["public_id"], "account": row["account"], "riot_id": row["riot_id"], "region": row["region"],
                 "group": row["group"], "status": row["status"], "main": bool(row["is_main"]),
                 "account_status": row["account_status"],
                 "verification": "admin_approved" if row["status"] == "verified" else None,
                 "created_at": _iso(row["created_at"]), "verified_at": _iso(row["verified_at"]),
                 "ended_at": _iso(row["ended_at"]), "end_reason": row["end_reason"]} for row in rows]

    def claim(self, access: Access, group_ref, account_ref, client: Client):
        """Claiming states ownership; it grants nothing and does not change who can see the account."""
        links = schema.league_account_links
        with self.database.transaction() as connection:
            grant = access.account(connection, group_ref, account_ref)
            existing = connection.execute(select(links.c.public_id, links.c.status).where(
                links.c.account_id == grant.id, links.c.user_id == access.principal.user_id,
                links.c.status != "ended")).first()
            if existing is not None:
                return {"id": existing.public_id, "status": existing.status}
            ref = public_id()
            connection.execute(insert(links).values(public_id=ref, account_id=grant.id, user_id=access.principal.user_id,
                                                    group_id=grant.group.id, status="claimed", is_main=False,
                                                    created_at=utcnow()))
            audit.record(connection, "account.claimed", actor=access.principal.user_id, group=grant.group.id,
                         target_kind="account", target_ref=account_ref, client_ref=client.ref)
        return {"id": ref, "status": "claimed"}

    def link_own_account(self, access: Access, group_ref, riot_id, region, platform, client: Client):
        """A member ties their own League account to themselves by Riot ID, without waiting for an administrator.

        If the group already tracks that Riot ID, this is a normal claim. Otherwise it files the same pending request
        an administrator would (no PUUID, no data) with the member's claim on it. While Riot collection runs, the
        worker's Account-V1 lookup is queued at once (linking again re-queues a stuck one); the account is then
        tracked and the claim follows. Either way the link is
        a claim: an administrator's approval is still what marks it as owned (never Riot verification)."""
        riot_id = clean_label(riot_id, field="Riot ID", maximum=40)
        name, _, tag = riot_id.partition("#")
        if not name.strip() or not tag.strip() or "#" in tag:
            raise invalid_request("Riot IDs have the form name#tag.")
        region, platform = _region(region), _platform(platform)
        a, ga, links = schema.league_accounts, schema.group_league_accounts, schema.league_account_links
        grant = access.group(group_ref)
        me = access.principal.user_id
        with self.database.transaction() as connection:
            now = utcnow()
            rows = connection.execute(select(a.c.id, a.c.public_id, a.c.riot_id, ga.c.status)
                                      .select_from(ga.join(a, a.c.id == ga.c.account_id))
                                      .where(ga.c.group_id == grant.id, ga.c.status.in_(("tracked", "requested")),
                                             a.c.region == region)).all()
            same = [r for r in rows if (r.riot_id or "").casefold() == riot_id.casefold()]
            match = next((r for r in same if r.status == "tracked"), None) or next(iter(same), None)
            if match is None:
                mine = connection.execute(select(func.count()).select_from(ga).where(
                    ga.c.group_id == grant.id, ga.c.status == "requested", ga.c.requested_by == me)).scalar()
                pending = connection.execute(select(func.count()).select_from(ga).where(
                    ga.c.group_id == grant.id, ga.c.status == "requested")).scalar()
                if mine >= 3 or pending >= 20:
                    raise conflict("Too many pending account requests.")
                ref = public_id()
                account_id = connection.execute(insert(a).values(
                    public_id=ref, puuid=None, region=region, platform=platform, riot_id=riot_id, source="requested",
                    created_at=now, updated_at=now).returning(a.c.id)).scalar()
                connection.execute(insert(ga).values(group_id=grant.id, account_id=account_id, status="requested",
                                                     withheld=False, requested_by=me, created_at=now, updated_at=now))
                audit.record(connection, "account.requested", actor=me, group=grant.id, target_kind="account",
                             target_ref=ref, client_ref=client.ref, details={"via": "member_link"})
                status = "requested"
            else:
                account_id, ref, status = match.id, match.public_id, match.status
            if status == "requested":
                self._queue_lookup(connection, grant.id, account_id)
            existing = connection.execute(select(links.c.public_id, links.c.status).where(
                links.c.account_id == account_id, links.c.user_id == me, links.c.status != "ended")).first()
            if existing is not None:
                return {"id": existing.public_id, "status": existing.status, "account": ref, "riot_id": riot_id,
                        "account_status": status}
            link = public_id()
            connection.execute(insert(links).values(public_id=link, account_id=account_id, user_id=me,
                                                    group_id=grant.id, status="claimed", is_main=False, created_at=now))
            audit.record(connection, "account.claimed", actor=me, group=grant.id, target_kind="account",
                         target_ref=ref, client_ref=client.ref, details={"via": "member_link"})
        return {"id": link, "status": "claimed", "account": ref, "riot_id": riot_id, "account_status": status}

    def _own_link(self, connection, access, claim_ref):
        links = schema.league_account_links
        row = connection.execute(select(links.c.id, links.c.account_id, links.c.group_id, links.c.status).where(
            links.c.public_id == claim_ref, links.c.user_id == access.principal.user_id,
            links.c.status != "ended")).first()
        if row is None:
            raise not_found()
        return row

    def end_claim(self, access: Access, claim_ref, client: Client):
        links = schema.league_account_links
        with self.database.transaction() as connection:
            row = self._own_link(connection, access, claim_ref)
            connection.execute(update(links).where(links.c.id == row.id).values(
                status="ended", is_main=False, ended_at=utcnow(), end_reason="user"))
            audit.record(connection, "account.claim_ended", actor=access.principal.user_id, group=row.group_id,
                         target_kind="claim", target_ref=claim_ref, client_ref=client.ref)

    def set_main(self, access: Access, claim_ref, client: Client):
        links = schema.league_account_links
        with self.database.transaction() as connection:
            row = self._own_link(connection, access, claim_ref)
            connection.execute(update(links).where(links.c.user_id == access.principal.user_id, links.c.is_main.is_(True))
                               .values(is_main=False))
            connection.execute(update(links).where(links.c.id == row.id).values(is_main=True))
            audit.record(connection, "account.main_set", actor=access.principal.user_id, group=row.group_id,
                         target_kind="claim", target_ref=claim_ref, client_ref=client.ref)

    def set_sharing(self, access: Access, claim_ref, shared: bool, client: Client):
        """The verified owner may withhold their account from the group the link belongs to (or share it again)."""
        ga = schema.group_league_accounts
        with self.database.transaction() as connection:
            row = self._own_link(connection, access, claim_ref)
            if row.status != "verified":
                raise forbidden()
            connection.execute(update(ga).where(ga.c.group_id == row.group_id, ga.c.account_id == row.account_id)
                               .values(withheld=not shared, updated_at=utcnow()))
            audit.record(connection, "account.shared" if shared else "account.withheld", actor=access.principal.user_id,
                         group=row.group_id, target_kind="claim", target_ref=claim_ref, client_ref=client.ref)
        return {"id": claim_ref, "shared": shared}

    @staticmethod
    def _end_links(connection, user_id, group_id, reason):
        links = schema.league_account_links
        connection.execute(update(links).where(links.c.user_id == user_id, links.c.group_id == group_id,
                                               links.c.status != "ended")
                           .values(status="ended", is_main=False, ended_at=utcnow(), end_reason=reason))

    # ------------------------------------------------------------------------------------------ admin views
    def audit_events(self, access: Access, group_ref, *, limit=50, before=None):
        grant = self._admin(access, group_ref, "audit.read")
        with self.database.read() as connection:
            events = audit.group_events(connection, grant.id, limit=limit, before=before)
        return [{**event, "at": _iso(event["at"])} for event in events]

    def sync_status(self, access: Access, group_ref):
        """Safe sync overview: per tracked account, archived match count and last change. No paths, no jobs payloads."""
        a, ga, st, hb, jobs = (schema.league_accounts, schema.group_league_accounts, schema.owner_state,
                               schema.worker_heartbeat, schema.jobs)
        grant = self._admin(access, group_ref, "sync.read")
        with self.database.read() as connection:
            rows = connection.execute(select(a.c.public_id, a.c.riot_id, st.c.matches, st.c.updated_at)
                                      .select_from(ga.join(a, a.c.id == ga.c.account_id)
                                                   .outerjoin(st, and_(st.c.owner_puuid == a.c.puuid,
                                                                       st.c.region == a.c.region)))
                                      .where(ga.c.group_id == grant.id, ga.c.status == "tracked")
                                      .order_by(a.c.riot_id)).mappings().all()
            beat = connection.execute(select(func.max(hb.c.beat_at))).scalar()
            queued = connection.execute(select(func.count()).select_from(jobs).where(jobs.c.state == "queued")).scalar()
        return {"accounts": [{"id": row["public_id"], "riot_id": row["riot_id"], "archived_matches": row["matches"] or 0,
                              "updated_at": _iso(row["updated_at"])} for row in rows],
                "worker_last_seen_at": _iso(beat), "queued_jobs": queued, "collection": "disabled"}


REGIONS = ("americas", "europe", "asia", "sea")
PLATFORMS = ("BR1", "EUN1", "EUW1", "JP1", "KR", "LA1", "LA2", "ME1", "NA1", "OC1", "PH2", "RU", "SG2", "TH2", "TR1",
             "TW2", "VN2")


def _region(value):
    if value not in REGIONS:
        raise invalid_request("Unknown routing region.")
    return value


def _platform(value):
    value = (value or "").upper()
    if value not in PLATFORMS:
        raise invalid_request("Unknown platform.")
    return value


__all__ = ["Access", "AccountGrant", "GroupGrant", "GroupService", "AuthError"]
