"""Read-only archive adapter: run the desktop analytics modules unchanged against the server database.

The desktop modules (``analytics``, ``regression``, ``match_detail``, ``profiles``, ``duo``, ``team``, ``derived``)
read the archive through ``db.execute(sql, params)`` with SQLite SQL. Rewriting every module at once would risk silent
changes to metric definitions, so the server instead provides ``ArchiveSession``: a connection-like object that
accepts **only an explicit registry of known statements**. Each registered statement is re-implemented as a
SQLAlchemy Core query (a repository method) with the same columns, filters and ordering. There is no SQL
translation: an unregistered statement raises ``UnsupportedStatement``, and ``tests/test_server_m2.py`` fails if a
ported module gains a statement that is not registered.

SQLite semantics reproduced explicitly, because PostgreSQL differs by default:

* ``ORDER BY … DESC`` puts NULLs last in SQLite (first in PostgreSQL) -> ``nulls_last()``; ascending -> ``nulls_first()``.
* Text ordering is byte order in SQLite -> ``COLLATE "C"`` on PostgreSQL.
* ``riot_id`` uses ``COLLATE NOCASE`` (ASCII-only case folding) -> compared in Python with the same ASCII folding.
* Statements without ``ORDER BY`` that SQLite answers in primary-key order get that order explicitly.
* ``sqlite_master`` probes for optional desktop tables answer "present" (the server schema always has them).

Writes are not supported: the server writes through its own explicit repository functions (import, teammates,
derived caches).
"""

from __future__ import annotations

from sqlalchemy import and_, func, literal, or_, select

from riftlab.server.db import schema as s

_ASCII_FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class UnsupportedStatement(RuntimeError):
    pass


def normalize(sql):
    return " ".join(sql.split())


def nocase(value):
    return value.translate(_ASCII_FOLD) if isinstance(value, str) else value


class Row(tuple):
    """Behaves like ``sqlite3.Row``: index and name access, ``keys()``, iteration over values, ``dict(row)``."""

    def __new__(cls, keys, values):
        row = super().__new__(cls, values)
        row._keys = keys
        row._index = {key: position for position, key in enumerate(keys)}
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            return tuple.__getitem__(self, self._index[key])
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._keys)


class Cursor:
    def __init__(self, keys, rows):
        self._rows = [Row(keys, tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)) for row in rows]
        self.rowcount = -1

    def __iter__(self):
        return iter(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


def _text(column, dialect):
    return column.collate("C") if dialect == "postgresql" else column


def _desc(column, dialect, *, text=False):
    column = _text(column, dialect) if text else column
    return column.desc().nulls_last() if dialect == "postgresql" else column.desc()


def _asc(column, dialect, *, text=False):
    column = _text(column, dialect) if text else column
    return column.asc().nulls_first() if dialect == "postgresql" else column.asc()


def _rows(connection, query):
    result = connection.execute(query)
    return list(result.keys()), result.all()


m, p, d, r, a = s.matches, s.participants, s.discoveries, s.resources, s.raw_responses
MATCH_COLUMNS = [m.c[name] for name in ("match_id", "queue_id", "map_id", "mode", "game_version", "patch", "started_ms",
                                        "creation_ms", "start_source", "duration_seconds", "duration_source",
                                        "early_surrender")]


def _owner_matches(extra_columns, dialect, owner, *, stored_detail=True):
    joins = d.join(m, m.c.match_id == d.c.match_id).join(p, and_(p.c.match_id == m.c.match_id, p.c.puuid == d.c.puuid))
    if stored_detail:
        joins = joins.join(r, and_(r.c.match_id == d.c.match_id, r.c.kind == "detail", r.c.status == "stored"))
    return (select(*MATCH_COLUMNS, *extra_columns).select_from(joins)
            .where(d.c.puuid == owner[0], d.c.region == owner[1]))


# --------------------------------------------------------------------------------------------- statement handlers
def account(conn, dialect, riot_id, region, platform):
    acc = s.accounts
    rows = conn.execute(select(acc.c.puuid, acc.c.region, acc.c.platform, acc.c.riot_id, acc.c.resolved_at)
                        .where(acc.c.region == region, acc.c.platform == platform)).all()
    wanted = nocase(riot_id)
    rows = sorted((row for row in rows if nocase(row.riot_id) == wanted), key=lambda row: -row.resolved_at)[:1]
    return ["puuid", "region", "platform", "riot_id"], [tuple(row[:4]) for row in rows]


def raw_body(conn, dialect, match_id, kind):
    query = (select(a.c.body_gzip).select_from(r.join(a, and_(a.c.match_id == r.c.match_id, a.c.kind == r.c.kind,
                                                              a.c.sha256 == r.c.sha256)))
             .where(r.c.match_id == match_id, r.c.kind == kind, r.c.status == "stored"))
    return _rows(conn, query)


def resource_stamps(conn, dialect, match_id):
    rows = conn.execute(select(r.c.kind, r.c.status, r.c.sha256).where(r.c.match_id == match_id)
                        .order_by(_asc(r.c.kind, dialect, text=True))).all()
    return ["stamp"], [(f"{kind}:{status}:{sha or ''}",) for kind, status, sha in rows]


def owner_games(conn, dialect, puuid, region):
    extra = [p.c.participant_id, p.c.team_id, p.c.champion_id, p.c.champion_name, p.c.team_position,
             p.c.individual_position, p.c.won, p.c.kills, p.c.deaths, p.c.assists, p.c.lane_cs, p.c.jungle_cs,
             p.c.gold_earned, p.c.damage_to_champions, p.c.placement]
    query = _owner_matches(extra, dialect, (puuid, region)).order_by(
        _desc(m.c.started_ms, dialect), _desc(m.c.match_id, dialect, text=True))
    return _rows(conn, query)


def duo_games(conn, dialect, puuid, region):
    extra = [p.c.participant_id, p.c.team_id, p.c.team_position, p.c.champion_name, p.c.won, p.c.kills, p.c.deaths,
             p.c.assists, p.c.lane_cs, p.c.jungle_cs, p.c.damage_to_champions]
    query = _owner_matches(extra, dialect, (puuid, region)).order_by(
        _desc(m.c.started_ms, dialect), _desc(m.c.match_id, dialect, text=True))
    return _rows(conn, query)


def member_history(conn, dialect, puuid, region):
    columns = [m.c.match_id, m.c.queue_id, m.c.started_ms, m.c.duration_seconds, m.c.game_version, m.c.early_surrender,
               m.c.map_id, p.c.champion_name, p.c.champion_id, p.c.team_position.label("role"), p.c.won, p.c.kills,
               p.c.deaths, p.c.assists, p.c.lane_cs, p.c.jungle_cs]
    joins = d.join(m, m.c.match_id == d.c.match_id).join(p, and_(p.c.match_id == m.c.match_id, p.c.puuid == d.c.puuid))
    query = (select(*columns).select_from(joins).where(d.c.puuid == puuid, d.c.region == region)
             .order_by(_desc(m.c.started_ms, dialect), _asc(m.c.match_id, dialect, text=True)))
    return _rows(conn, query)


def match_row(conn, dialect, match_id):
    return _rows(conn, select(*MATCH_COLUMNS).where(m.c.match_id == match_id))


def owns_match(conn, dialect, match_id, puuid):
    return _rows(conn, select(literal(1)).where(p.c.match_id == match_id, p.c.puuid == puuid).limit(1))


def discovered(conn, dialect, puuid, region, match_id):
    return _rows(conn, select(literal(1)).where(d.c.puuid == puuid, d.c.region == region, d.c.match_id == match_id))


def table_present(conn, dialect, *_):
    return ["1"], [(1,)]


def participant_columns(*names):
    def handler(conn, dialect, match_id):
        return _rows(conn, select(*[p.c[name] for name in names]).where(p.c.match_id == match_id)
                     .order_by(p.c.participant_id))
    return handler


def frames(conn, dialect, match_id):
    f = s.timeline_frames
    return _rows(conn, select(*f.c).where(f.c.match_id == match_id).order_by(f.c.frame_index, f.c.participant_id))


def queue_counts(conn, dialect, puuid, region):
    query = (select(m.c.queue_id, func.count()).select_from(m.join(d, d.c.match_id == m.c.match_id))
             .where(d.c.puuid == puuid, d.c.region == region).group_by(m.c.queue_id).order_by(m.c.queue_id))
    return _rows(conn, query)


def resource_counts(conn, dialect, puuid, region):
    query = (select(r.c.kind, r.c.status, func.count()).select_from(r.join(d, d.c.match_id == r.c.match_id))
             .where(d.c.puuid == puuid, d.c.region == region).group_by(r.c.kind, r.c.status))
    return _rows(conn, query)


def owner_dates(conn, dialect, puuid, region):
    query = (select(func.min(m.c.started_ms), func.max(m.c.started_ms)).select_from(m.join(d, d.c.match_id == m.c.match_id))
             .where(d.c.puuid == puuid, d.c.region == region))
    return _rows(conn, query)


def scan_states(conn, dialect, puuid, region):
    sc = s.scans
    query = (select(sc.c.scope, sc.c.offset, sc.c.end_time, sc.c.state).where(sc.c.puuid == puuid, sc.c.region == region)
             .order_by(_asc(sc.c.scope, dialect, text=True)))  # desktop: insertion order (rowid); see module notes
    return _rows(conn, query)


def fingerprints(conn, dialect, puuid, region):
    rd, rt = r.alias("rd"), r.alias("rt")
    joins = (d.join(rd, and_(rd.c.match_id == d.c.match_id, rd.c.kind == "detail", rd.c.status == "stored"))
             .join(p, and_(p.c.match_id == d.c.match_id, p.c.puuid == d.c.puuid))
             .outerjoin(rt, and_(rt.c.match_id == d.c.match_id, rt.c.kind == "timeline", rt.c.status == "stored")))
    query = (select(d.c.match_id, rd.c.sha256.label("detail"), rt.c.sha256.label("timeline")).select_from(joins)
             .where(d.c.puuid == puuid, d.c.region == region).order_by(_asc(d.c.match_id, dialect, text=True)))
    return _rows(conn, query)


def queue_matches(conn, dialect, queue, cutoff, cutoff_again):
    query = (select(m.c.match_id, m.c.started_ms)
             .select_from(m.join(r, and_(r.c.match_id == m.c.match_id, r.c.kind == "detail", r.c.status == "stored")))
             .where(m.c.queue_id == queue, or_(m.c.started_ms >= cutoff, literal(cutoff_again) == 0))
             .order_by(_asc(m.c.match_id, dialect, text=True)))
    return _rows(conn, query)


def team_owner_prefs(conn, dialect, puuid, region):
    t = s.team_owner_preferences
    return _rows(conn, select(t.c.role_locks, t.c.excluded_roles, t.c.preferred_roles)
                 .where(t.c.owner_puuid == puuid, t.c.owner_region == region))


def team_members(conn, dialect, puuid, region):
    t, acc = s.team_members, s.accounts
    query = (select(*t.c, acc.c.riot_id, acc.c.platform)
             .select_from(t.join(acc, and_(acc.c.puuid == t.c.member_puuid, acc.c.region == t.c.member_region)))
             .where(t.c.owner_puuid == puuid, t.c.owner_region == region)
             .order_by(_asc(t.c.member_id, dialect, text=True)))
    return _rows(conn, query)


def rank_history(conn, dialect, member_id):
    o = s.rank_observations
    return _rows(conn, select(o.c.queue_id, o.c.tier, o.c.division, o.c.observed_at_ms).where(o.c.member_id == member_id)
                 .order_by(_desc(o.c.observed_at_ms, dialect), o.c.queue_id))


def _visible(t, pref):
    return and_(func.coalesce(pref.c.hidden, 0) == 0, func.coalesce(pref.c.excluded, 0) == 0)


def partner_catalog(conn, dialect, puuid, region):
    t, ap, pref, al = s.teammate_accounts, s.teammate_appearances, s.teammate_preferences, s.teammate_aliases
    alias = (select(al.c.riot_id).where(al.c.partner_id == t.c.partner_id)
             .order_by(_desc(al.c.last_seen_ms, dialect), _asc(al.c.riot_id, dialect, text=True)).limit(1)
             .scalar_subquery())
    query = (select(t.c.partner_id, func.count(ap.c.match_id).label("appearances"),
                    func.max(m.c.started_ms).label("last_seen_ms"),
                    func.coalesce(pref.c.confirmed, 0).label("confirmed"), func.coalesce(pref.c.friend, 0).label("friend"),
                    func.coalesce(pref.c.favorite, 0).label("favorite"), pref.c.communication, pref.c.teamwork,
                    pref.c.enjoyment, alias.label("riot_id"))
             .select_from(t.join(ap, ap.c.partner_id == t.c.partner_id).join(m, m.c.match_id == ap.c.match_id)
                          .outerjoin(pref, pref.c.partner_id == t.c.partner_id))
             .where(t.c.owner_puuid == puuid, t.c.region == region, _visible(t, pref))
             .group_by(t.c.partner_id, pref.c.confirmed, pref.c.friend, pref.c.favorite, pref.c.communication,
                       pref.c.teamwork, pref.c.enjoyment)
             .order_by(_asc(t.c.partner_id, dialect, text=True)))
    return _rows(conn, query)


def partner_appearances(conn, dialect, puuid, region):
    t, ap, pref = s.teammate_accounts, s.teammate_appearances, s.teammate_preferences
    query = (select(ap.c.partner_id, ap.c.match_id, p.c.participant_id, p.c.team_position, p.c.champion_name)
             .select_from(ap.join(t, t.c.partner_id == ap.c.partner_id)
                          .join(p, and_(p.c.match_id == ap.c.match_id, p.c.participant_id == ap.c.participant_id))
                          .outerjoin(pref, pref.c.partner_id == t.c.partner_id))
             .where(t.c.owner_puuid == puuid, t.c.region == region, _visible(t, pref))
             .order_by(_asc(ap.c.partner_id, dialect, text=True), _asc(ap.c.match_id, dialect, text=True)))
    return _rows(conn, query)


def partner_matches(conn, dialect, puuid, region, partner_id):
    t = s.teammate_accounts
    query = (select(p.c.match_id).select_from(t.join(p, p.c.puuid == t.c.teammate_puuid))
             .where(t.c.owner_puuid == puuid, t.c.region == region, t.c.partner_id == partner_id))
    return _rows(conn, query)


REGISTRY = {normalize(sql): handler for sql, handler in {
    # riftlab/archive.py
    "SELECT puuid,region,platform,riot_id FROM accounts WHERE riot_id=? AND region=? AND platform=? "
    "ORDER BY resolved_at DESC LIMIT 1": account,
    "SELECT m.queue_id,count(*) FROM matches m JOIN discoveries d USING(match_id) "
    "WHERE d.puuid=? AND d.region=? GROUP BY m.queue_id": queue_counts,
    "SELECT r.kind,r.status,count(*) FROM resources r JOIN discoveries d USING(match_id) "
    "WHERE d.puuid=? AND d.region=? GROUP BY r.kind,r.status": resource_counts,
    "SELECT min(m.started_ms),max(m.started_ms) FROM matches m JOIN discoveries d USING(match_id) "
    "WHERE d.puuid=? AND d.region=?": owner_dates,
    "SELECT scope,offset,end_time,state FROM scans WHERE puuid=? AND region=? ORDER BY rowid": scan_states,
    # riftlab/exports.py
    "SELECT a.body_gzip FROM resources r JOIN raw_responses a USING(match_id,kind,sha256) "
    "WHERE r.match_id=? AND r.kind=? AND r.status='stored'": raw_body,
    "SELECT m.*, p.participant_id, p.team_id, p.champion_id, p.champion_name, p.team_position, "
    "p.individual_position, p.won, p.kills, p.deaths, p.assists, p.lane_cs, p.jungle_cs, "
    "p.gold_earned, p.damage_to_champions, p.placement "
    "FROM discoveries d JOIN resources r ON r.match_id=d.match_id AND r.kind='detail' AND r.status='stored' "
    "JOIN matches m ON m.match_id=d.match_id "
    "JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid "
    "WHERE d.puuid=? AND d.region=? ORDER BY m.started_ms DESC, m.match_id DESC": owner_games,
    # riftlab/analytics.py
    "SELECT kind || ':' || status || ':' || coalesce(sha256, '') FROM resources WHERE match_id=? ORDER BY kind":
        resource_stamps,
    "SELECT participant_id,team_id,team_position,champion_name FROM participants WHERE match_id=?":
        participant_columns("participant_id", "team_id", "team_position", "champion_name"),
    "SELECT * FROM timeline_frames WHERE match_id=? ORDER BY frame_index": frames,
    "SELECT 1 FROM discoveries WHERE puuid=? AND region=? AND match_id=?": discovered,
    # riftlab/match_detail.py
    "SELECT 1 FROM participants WHERE match_id=? AND puuid=?": owns_match,
    "SELECT * FROM matches WHERE match_id=?": match_row,
    # riftlab/profiles.py
    "SELECT m.match_id, m.queue_id, m.started_ms, m.duration_seconds, m.game_version, m.early_surrender, m.map_id, "
    "p.champion_name, p.champion_id, p.team_position AS role, p.won, p.kills, p.deaths, p.assists, "
    "p.lane_cs, p.jungle_cs FROM discoveries d JOIN matches m USING(match_id) "
    "JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid WHERE d.puuid=? AND d.region=? "
    "ORDER BY m.started_ms DESC": member_history,
    # riftlab/derived.py
    "SELECT d.match_id, rd.sha256 AS detail, rt.sha256 AS timeline FROM discoveries d "
    "JOIN resources rd ON rd.match_id=d.match_id AND rd.kind='detail' AND rd.status='stored' "
    "JOIN participants p ON p.match_id=d.match_id AND p.puuid=d.puuid "
    "LEFT JOIN resources rt ON rt.match_id=d.match_id AND rt.kind='timeline' AND rt.status='stored' "
    "WHERE d.puuid=? AND d.region=?": fingerprints,
    "SELECT participant_id, puuid FROM participants WHERE match_id=?": participant_columns("participant_id", "puuid"),
    "SELECT 1 FROM sqlite_master WHERE name='team_members'": table_present,
    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_members'": table_present,
    "SELECT 1 FROM sqlite_master WHERE name='teammate_accounts'": table_present,
    # riftlab/duo_observations.py
    "SELECT m.*,p.participant_id,p.team_id,p.team_position,p.champion_name,p.won,p.kills,p.deaths,p.assists,"
    "p.lane_cs,p.jungle_cs,p.damage_to_champions "
    "FROM discoveries d JOIN matches m USING(match_id) JOIN participants p ON p.match_id=m.match_id AND p.puuid=d.puuid "
    "JOIN resources r ON r.match_id=m.match_id AND r.kind='detail' AND r.status='stored' "
    "WHERE d.puuid=? AND d.region=? ORDER BY m.started_ms DESC,m.match_id DESC": duo_games,
    "SELECT participant_id,team_id,team_position,kills FROM participants WHERE match_id=?":
        participant_columns("participant_id", "team_id", "team_position", "kills"),
    # riftlab/duo_store.py
    """SELECT t.partner_id, count(a.match_id) AS appearances, max(m.started_ms) AS last_seen_ms,
               coalesce(p.confirmed,0) AS confirmed, coalesce(p.friend,0) AS friend, coalesce(p.favorite,0) AS favorite,
               p.communication,p.teamwork,p.enjoyment,
               (SELECT alias.riot_id FROM teammate_aliases alias WHERE alias.partner_id=t.partner_id
                ORDER BY alias.last_seen_ms DESC, alias.riot_id LIMIT 1) AS riot_id
        FROM teammate_accounts t JOIN teammate_appearances a USING(partner_id) JOIN matches m USING(match_id)
        LEFT JOIN teammate_preferences p USING(partner_id)
        WHERE t.owner_puuid=? AND t.region=? AND coalesce(p.hidden,0)=0 AND coalesce(p.excluded,0)=0
        GROUP BY t.partner_id""": partner_catalog,
    "SELECT a.partner_id,a.match_id,p.participant_id,p.team_position,p.champion_name "
    "FROM teammate_appearances a JOIN teammate_accounts t USING(partner_id) "
    "JOIN participants p ON p.match_id=a.match_id AND p.participant_id=a.participant_id "
    "LEFT JOIN teammate_preferences f ON f.partner_id=t.partner_id "
    "WHERE t.owner_puuid=? AND t.region=? AND coalesce(f.hidden,0)=0 AND coalesce(f.excluded,0)=0": partner_appearances,
    "SELECT p.match_id FROM teammate_accounts t JOIN participants p ON p.puuid=t.teammate_puuid "
    "WHERE t.owner_puuid=? AND t.region=? AND t.partner_id=?": partner_matches,
    # riftlab/team.py
    "SELECT role_locks,excluded_roles,preferred_roles FROM team_owner_preferences "
    "WHERE owner_puuid=? AND owner_region=?": team_owner_prefs,
    "SELECT t.*,a.riot_id,a.platform FROM team_members t JOIN accounts a "
    "ON a.puuid=t.member_puuid AND a.region=t.member_region WHERE owner_puuid=? AND owner_region=?": team_members,
    "SELECT queue_id,tier,division,observed_at_ms FROM official_rank_observations "
    "WHERE member_id=? ORDER BY observed_at_ms DESC": rank_history,
    "SELECT m.match_id,m.started_ms FROM matches m JOIN resources r USING(match_id) WHERE m.queue_id=? "
    "AND r.kind='detail' AND r.status='stored' AND (m.started_ms>=? OR ?=0)": queue_matches,
}.items()}


class ArchiveSession:
    """Connection-like, read-only view of the server archive for the desktop modules."""

    def __init__(self, connection):
        self.connection = connection
        self.dialect = connection.dialect.name
        self.executed = {}

    def execute(self, sql, params=()):
        key = normalize(sql)
        handler = REGISTRY.get(key)
        if handler is None:
            raise UnsupportedStatement(f"Statement not ported to the server archive: {key[:160]}")
        self.executed[key] = self.executed.get(key, 0) + 1
        keys, rows = handler(self.connection, self.dialect, *params)
        return Cursor(keys, rows)

    def executemany(self, sql, rows):
        raise UnsupportedStatement("The server archive adapter is read-only.")

    def __enter__(self):
        raise UnsupportedStatement("The server archive adapter is read-only; use the server repository functions.")

    def __exit__(self, *args):
        return False


def server_archive(connection, settings):
    """A desktop ``Archive`` whose reads go to the server database. Write methods raise ``UnsupportedStatement``."""
    from riftlab.archive import Archive
    return Archive(ArchiveSession(connection), settings)
