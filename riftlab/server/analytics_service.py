"""Server-side personal analytics: persistent derived caches with explicit invalidation.

Two caches, both regenerable from source data at any time and never imported from a desktop:

* **Per-match summaries** (``derived_match_summaries``, ``derived_player_rows``, ``derived_player_accounts``): the
  desktop ``DerivedCache`` logic on server tables. Each row records the SHA-256 fingerprints of the raw detail and
  timeline it came from plus ``DERIVATION_VERSION``; a refresh derives only new or changed matches (incremental), in
  bounded batches, checks for cancellation between batches and resumes naturally after an interruption because
  finished matches already carry the expected fingerprint.
* **Analytics results** (``derived_analytics_cache``): results of the unchanged desktop functions (career, rolling,
  role, champion, checkpoints, phases, deaths, matchups, records, sessions, Duo Lab, Team Lab), keyed by owner,
  kind and parameters and valid only for the owner's current **generation**. Imports and teammate changes bump the
  generation (explicit invalidation); stale entries are never served and are purged lazily.

Metric definitions, filters, uncertainty treatment and sample inclusion are exactly the desktop's, because the
desktop functions themselves run against the server database through ``riftlab.server.compat``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import secrets

from sqlalchemy import delete, func, select

from riftlab.config import Settings
from riftlab.derived import DERIVATION_VERSION, owner_fingerprints, summarize_view
from riftlab.match_detail import match_detail, player_key
from riftlab.server.compat import server_archive
from riftlab.server.db import schema, utcnow

SALT_KEY = "player_key_salt"
CACHE_VERSION = 1  # bump when a cached result's shape or computation changes


def owner_settings(riot_id, region="americas", platform="NA1"):
    """Explicit owner identity for server-side analytics (no desktop defaults, no local paths)."""
    return Settings(riot_id=riot_id, region=region, platform=platform, database=Path("server-archive"))


def salt(database):
    """Per-server random salt for player keys. PUUIDs never leave the server; clients only see salted keys."""
    with database.transaction() as connection:
        value = connection.execute(select(schema.server_settings.c.value)
                                   .where(schema.server_settings.c.key == SALT_KEY)).scalar()
        if value is None:
            value = secrets.token_hex(16)
            database.insert_ignore(connection, schema.server_settings, [{"key": SALT_KEY, "value": value}])
            value = connection.execute(select(schema.server_settings.c.value)
                                       .where(schema.server_settings.c.key == SALT_KEY)).scalar()
    return value


def generation(database, settings):
    with database.read() as connection:
        account = server_archive(connection, settings).account()
        if account is None:
            return None, None
        st = schema.owner_state
        value = connection.execute(select(st.c.generation).where(st.c.owner_puuid == account["puuid"],
                                                                 st.c.region == account["region"])).scalar()
    return (account["puuid"], account["region"]), value or 0


def invalidate(database, settings):
    """Explicit invalidation: bump the owner's generation so every cached result for the owner becomes stale."""
    from riftlab.server.archive_import import bump_generation
    owner, _ = generation(database, settings)
    return bump_generation(database, owner) if owner else None


class ServerDerivedCache:
    def __init__(self, database):
        self.database = database
        self.salt = salt(database)

    def _tracked(self, connection, owner):
        t = schema.team_members
        rows = connection.execute(select(t.c.member_puuid, t.c.member_id).where(t.c.owner_puuid == owner[0],
                                                                                t.c.owner_region == owner[1]))
        return {player_key(self.salt, puuid): member for puuid, member in rows}

    def refresh(self, settings, *, batch=25, limit=None, cancel=lambda: False):
        """Derive new or changed match summaries. Returns counts, including how many remain pending."""
        with self.database.read() as connection:
            archive = server_archive(connection, settings)
            account, expected = owner_fingerprints(archive)
            if account is None:
                return {"owner_key": None, "built": 0, "pending": 0}
            owner = (account["puuid"], account["region"])
            key = player_key(self.salt, owner[0])
            ds = schema.derived_summaries
            cached = dict(connection.execute(select(ds.c.match_id, ds.c.fingerprint).where(ds.c.owner_key == key)).all())
            tracked = self._tracked(connection, owner)
        stale = sorted(match_id for match_id, fingerprint in expected.items() if cached.get(match_id) != fingerprint)
        removed = sorted(set(cached) - set(expected))
        todo = stale[:limit] if limit else stale
        built = 0
        for start in range(0, len(todo), batch):
            if cancel():
                break
            with self.database.read() as connection:
                archive = server_archive(connection, settings)
                views = {match_id: match_detail(archive, match_id, salt=self.salt, tracked=tracked)
                         for match_id in todo[start:start + batch]}
                accounts = {match_id: dict(connection.execute(
                    select(schema.participants.c.participant_id, schema.participants.c.puuid)
                    .where(schema.participants.c.match_id == match_id)).all()) for match_id in views}
            with self.database.transaction() as connection:
                for match_id, view in views.items():
                    if view is not None:
                        self._store(connection, key, match_id, expected[match_id], view, accounts[match_id])
                        built += 1
        if removed and not cancel():
            with self.database.transaction() as connection:
                for table in (schema.derived_summaries, schema.derived_player_rows):
                    connection.execute(delete(table).where(table.c.owner_key == key, table.c.match_id.in_(removed)))
        return {"owner_key": key, "built": built, "pending": len(stale) - built, "removed": len(removed),
                "unchanged": len(expected) - len(stale), "derivation_version": DERIVATION_VERSION}

    def _store(self, connection, owner, match_id, fingerprint, view, puuids):
        summary = summarize_view(view)
        ds, pr = schema.derived_summaries, schema.derived_player_rows
        connection.execute(delete(ds).where(ds.c.owner_key == owner, ds.c.match_id == match_id))
        connection.execute(ds.insert().values(owner_key=owner, match_id=match_id, fingerprint=fingerprint,
                                              started_ms=summary["started_ms"], body=summary))
        connection.execute(delete(pr).where(pr.c.owner_key == owner, pr.c.match_id == match_id))
        own = next((player for player in view["participants"] if player["is_self"]), None)
        rows, accounts = [], []
        for player in view["participants"]:
            if player["is_self"] or not player["player_key"] or own is None:
                continue
            rows.append({"owner_key": owner, "player_key": player["player_key"], "match_id": match_id,
                         "participant_id": player["participant_id"], "riot_id": player["riot_id"],
                         "champion_id": player["champion_id"], "champion_name": player["champion_name"],
                         "role": player["role"], "same_team": int(player["team_id"] == own["team_id"]),
                         "won": None if player["won"] is None else int(player["won"]), "kills": player["kills"],
                         "deaths": player["deaths"], "assists": player["assists"], "cs": player["cs"],
                         "started_ms": summary["started_ms"], "queue_id": summary["queue_id"]})
            if puuids.get(player["participant_id"]):
                accounts.append({"player_key": player["player_key"], "puuid": puuids[player["participant_id"]]})
        if rows:
            connection.execute(pr.insert(), rows)
        if accounts:
            self.database.insert_ignore(connection, schema.derived_player_accounts, accounts)

    # ------------------------------------------------------------------------------------------ reads
    def summaries(self, owner_key, *, offset=0, limit=None):
        ds = schema.derived_summaries
        query = (select(ds.c.body).where(ds.c.owner_key == owner_key)
                 .order_by(ds.c.started_ms.desc().nulls_last() if self.database.dialect == "postgresql"
                           else ds.c.started_ms.desc(), ds.c.match_id.desc()).offset(offset))
        if limit is not None:
            query = query.limit(limit)
        with self.database.read() as connection:
            return [row[0] for row in connection.execute(query)]

    def appearances(self, owner_key):
        pr = schema.derived_player_rows
        with self.database.read() as connection:
            return dict(connection.execute(select(pr.c.player_key, func.count()).where(
                pr.c.owner_key == owner_key, pr.c.same_team == 1).group_by(pr.c.player_key)).all())

    def player_rows(self, owner_key, key):
        pr = schema.derived_player_rows
        with self.database.read() as connection:
            return [dict(row) for row in connection.execute(select(*[c for c in pr.c if c.name != "owner_key"])
                    .where(pr.c.owner_key == owner_key, pr.c.player_key == key)
                    .order_by(pr.c.started_ms.desc(), pr.c.match_id)).mappings()]


# ----------------------------------------------------------------------------------------- analytics results
def _compute(kind, archive, params):
    from riftlab.analytics import Filters, analytics, match_history
    if kind == "analytics":
        return analytics(archive, Filters(**params))
    if kind == "history":
        return match_history(archive, Filters(**params))
    if kind == "duo":
        from riftlab.duo import DuoFilters, analyze
        return analyze(archive, DuoFilters(**params))
    if kind == "team_groups":
        from riftlab.team import group_analysis
        return group_analysis(archive, params.get("queue", 440), params.get("days"))
    if kind == "team_profile":
        from riftlab.team import profile
        return profile(archive, params["member_id"], queue=params.get("queue", 420), days=params.get("days"),
                       mode=params.get("mode", "all"), with_ids=tuple(params.get("with_ids", ("self",))))
    raise ValueError(f"Unknown analytics kind {kind!r}.")


KINDS = ("analytics", "history", "duo", "team_groups", "team_profile")


def params_hash(kind, params):
    return hashlib.sha256(json.dumps([kind, params], sort_keys=True, default=str).encode()).hexdigest()


def cached(database, settings, kind, params=None, *, salt_value=None):
    """Return ``(result, hit)``. Computes and stores on a miss; never serves a result from an older generation."""
    params = params or {}
    owner, current = generation(database, settings)
    if owner is None:
        return None, False
    key = player_key(salt_value or salt(database), owner[0])
    digest = params_hash(kind, params)
    ac = schema.analytics_cache
    with database.read() as connection:
        row = connection.execute(select(ac.c.body, ac.c.generation, ac.c.derivation_version).where(
            ac.c.owner_key == key, ac.c.kind == kind, ac.c.params_hash == digest)).first()
    if row is not None and row.generation == current and row.derivation_version == CACHE_VERSION:
        return row.body, True
    with database.read() as connection:
        result = json.loads(json.dumps(_compute(kind, server_archive(connection, settings), params), default=str))
    with database.transaction() as connection:
        database.upsert(connection, ac, {"owner_key": key, "kind": kind, "params_hash": digest, "generation": current,
                                         "derivation_version": CACHE_VERSION, "body": result, "created_at": utcnow()},
                        keys=("owner_key", "kind", "params_hash"))
        connection.execute(delete(ac).where(ac.c.owner_key == key, ac.c.generation < current))  # purge stale
    return result, False
