from datetime import datetime, timezone
import gzip
import hashlib
import json
import time
import zlib

from riftlab.models import detail_from, match_basics, timeline_from


def utc_date(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc).isoformat() if milliseconds is not None else None


def match_row(match_id, info):
    patch, start, source, duration, duration_source, remake = match_basics(info)
    return (match_id, info.queueId, info.mapId, info.gameMode, info.gameVersion, patch, start,
            info.gameCreation or None, source, duration, duration_source, remake)


def participant_rows(match_id, participants):
    return (
        (match_id, p.participantId, p.puuid or None, p.teamId, p.championId, p.championName,
         p.teamPosition or None, p.individualPosition or None, p.win, p.kills, p.deaths, p.assists,
         p.totalMinionsKilled, p.neutralMinionsKilled, p.goldEarned, p.totalDamageDealtToChampions, p.placement)
        for p in participants
    )


def frame_rows(match_id, timeline):
    return (
        (match_id, index, frame.timestamp, p.participantId, p.minionsKilled, p.jungleMinionsKilled,
         p.totalGold, p.xp, p.level, p.position.x if p.position else None, p.position.y if p.position else None)
        for index, frame in enumerate(timeline.info.frames) for p in frame.participantFrames.values()
    )


def death_rows(match_id, deaths):
    return (
        (match_id, index, offset, event.timestamp, event.victimId, event.killerId,
         event.position.x if event.position else None, event.position.y if event.position else None)
        for index, offset, event in deaths
    )


class Archive:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings

    def account(self):
        return self.db.execute(
            "SELECT puuid,region,platform,riot_id FROM accounts WHERE riot_id=? AND region=? AND platform=? "
            "ORDER BY resolved_at DESC LIMIT 1",
            (self.settings.riot_id, self.settings.region, self.settings.platform),
        ).fetchone()

    def remember_account(self, account):
        # Keep the configured lookup alias even if Riot returns different capitalization.
        with self.db:
            self.db.execute(
                "INSERT INTO accounts VALUES (?,?,?,?,?) ON CONFLICT(puuid,region) DO UPDATE SET "
                "riot_id=excluded.riot_id,platform=excluded.platform,resolved_at=excluded.resolved_at",
                (account.puuid, self.settings.region, self.settings.riot_id, self.settings.platform, time.time()),
            )

    def scan(self, puuid, scope, end_time=None, restart=False):
        key = (puuid, self.settings.region, scope)
        with self.db:
            if restart:
                self.db.execute("DELETE FROM scans WHERE puuid=? AND region=? AND scope=?", key)
            self.db.execute("INSERT OR IGNORE INTO scans(puuid,region,scope,end_time) VALUES (?,?,?,?)", (*key, end_time))
        return self.db.execute("SELECT * FROM scans WHERE puuid=? AND region=? AND scope=?", key).fetchone()

    def _enqueue(self, puuid, ids):
        self.db.executemany(
            "INSERT OR IGNORE INTO discoveries(puuid,region,match_id) VALUES (?,?,?)",
            ((puuid, self.settings.region, match_id) for match_id in ids),
        )
        self.db.executemany(
            "INSERT OR IGNORE INTO resources(match_id,kind,status) VALUES (?,?,'pending')",
            ((match_id, kind) for match_id in ids for kind in ("detail", "timeline")),
        )

    def enqueue(self, puuid, ids):
        with self.db:
            self._enqueue(puuid, ids)

    def checkpoint(self, puuid, scope, offset, ids):
        key = (puuid, self.settings.region, scope)
        state = "exhausted"
        with self.db:
            if ids:
                digest = hashlib.sha256(json.dumps(sorted(ids)).encode()).hexdigest()
                inserted = self.db.execute("INSERT OR IGNORE INTO scan_pages VALUES (?,?,?,?)", (*key, digest)).rowcount
                state = "running" if inserted else "stalled"
                if inserted:
                    self._enqueue(puuid, ids)
                    offset += len(ids)
            self.db.execute("UPDATE scans SET offset=?,state=? WHERE puuid=? AND region=? AND scope=?", (offset, state, *key))
        return state, offset

    def pending_matches(self, puuid, retry_gaps=False):
        states = ("pending", "unavailable", "invalid") if retry_gaps else ("pending",)
        placeholders = ",".join("?" for _ in states)
        return [row[0] for row in self.db.execute(
            "SELECT d.match_id FROM discoveries d WHERE d.puuid=? AND d.region=? AND EXISTS "
            f"(SELECT 1 FROM resources r WHERE r.match_id=d.match_id AND r.status IN ({placeholders})) "
            "ORDER BY d.ordinal", (puuid, self.settings.region, *states),
        )]

    def work(self, match_id, retry_gaps):
        return [row["kind"] for row in self.db.execute(
            "SELECT kind,status FROM resources WHERE match_id=? ORDER BY kind", (match_id,),
        ) if row["status"] == "pending" or (retry_gaps and row["status"] != "stored")]

    def save(self, puuid, match_id, kind, raw):
        checked = time.time()
        if raw is None:
            with self.db:
                # A later 404 does not erase validation evidence attached to an earlier response.
                self.db.execute("UPDATE resources SET status='unavailable',sha256=NULL,reason='http_404',checked_at=? "
                                "WHERE match_id=? AND kind=? AND status!='invalid'", (checked, match_id, kind))
            return
        digest = hashlib.sha256(raw).hexdigest()
        parsed, reason = None, None
        try:
            if kind == "detail":
                parsed = detail_from(raw, match_id)
                if sum(player.puuid == puuid for player in parsed.info.participants) != 1:
                    raise ValueError("account membership is missing or ambiguous")
            else:
                parsed = timeline_from(raw, match_id)
                if puuid not in parsed[0].metadata.participants:
                    raise ValueError("account membership is missing")
        except ValueError:
            parsed, reason = None, "invalid_payload_or_identity"
        compressed = gzip.compress(raw, mtime=0)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO raw_responses VALUES (?,?,?,?,?)",
                            (match_id, kind, digest, compressed, checked))
            if parsed is not None:
                if kind == "detail":
                    self._detail(match_id, parsed)
                else:
                    self._timeline(match_id, *parsed)
            self.db.execute("UPDATE resources SET status=?,sha256=?,checked_at=?,reason=? WHERE match_id=? AND kind=?",
                            ("stored" if parsed is not None else "invalid", digest, checked, reason, match_id, kind))

    def _detail(self, match_id, detail):
        info = detail.info
        self.db.execute("INSERT INTO matches(match_id,queue_id,map_id,mode,game_version,patch,started_ms,creation_ms,"
                        "start_source,duration_seconds,duration_source,early_surrender) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        match_row(match_id, info))
        self.db.executemany("INSERT INTO participants VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            participant_rows(match_id, info.participants))

    def _timeline(self, match_id, timeline, deaths):
        self.db.executemany("INSERT INTO timeline_frames VALUES (?,?,?,?,?,?,?,?,?,?,?)", frame_rows(match_id, timeline))
        self.db.executemany("INSERT INTO timeline_deaths VALUES (?,?,?,?,?,?,?,?)", death_rows(match_id, deaths))

    def coverage(self):
        account = self.account()
        totals = {kind: dict.fromkeys(("pending","stored","unavailable","invalid"), 0) for kind in ("detail","timeline")}
        if not account:
            return {"account": self.settings.riot_id, "resolved": False, "discovered": 0, "resources": totals}
        key = account["puuid"], account["region"]
        for kind, status, count in self.db.execute(
            "SELECT r.kind,r.status,count(*) FROM resources r JOIN discoveries d USING(match_id) "
            "WHERE d.puuid=? AND d.region=? GROUP BY r.kind,r.status", key,
        ):
            totals[kind][status] = count
        oldest, newest = self.timestamps(key[0])
        queues = {str(queue): count for queue, count in self.db.execute(
            "SELECT m.queue_id,count(*) FROM matches m JOIN discoveries d USING(match_id) "
            "WHERE d.puuid=? AND d.region=? GROUP BY m.queue_id", key,
        )}
        scans = [dict(row) for row in self.db.execute(
            "SELECT scope,offset,end_time,state FROM scans WHERE puuid=? AND region=? ORDER BY rowid", key
        )]
        return {"account": account["riot_id"], "resolved": True, "platform": account["platform"], "region": key[1],
                "discovered": sum(totals["detail"].values()), "resources": totals, "queues": queues,
                "oldest_match": utc_date(oldest), "newest_match": utc_date(newest), "scans": scans}

    def timestamps(self, puuid):
        return tuple(self.db.execute(
            "SELECT min(m.started_ms),max(m.started_ms) FROM matches m JOIN discoveries d USING(match_id) "
            "WHERE d.puuid=? AND d.region=?", (puuid, self.settings.region),
        ).fetchone())

    def validate(self):
        failures = [str(row[0]) for row in self.db.execute("PRAGMA integrity_check") if row[0] != "ok"]
        failures.extend("Foreign key mismatch in "+row[0] for row in self.db.execute("PRAGMA foreign_key_check"))
        blobs = 0
        for match_id, kind, digest, compressed, current in self.db.execute(
            "SELECT a.match_id,a.kind,a.sha256,a.body_gzip,r.status FROM raw_responses a "
            "LEFT JOIN resources r ON r.match_id=a.match_id AND r.kind=a.kind AND r.sha256=a.sha256"
        ):
            blobs += 1
            try:
                raw = gzip.decompress(compressed)
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError
                if current == "stored" and kind == "detail":
                    model = detail_from(raw, match_id)
                    self._check_rows("matches", match_id, (match_row(match_id, model.info),))
                    self._check_rows("participants", match_id, participant_rows(match_id, model.info.participants))
                elif current == "stored":
                    timeline, deaths = timeline_from(raw, match_id)
                    self._check_rows("timeline_frames", match_id, frame_rows(match_id, timeline))
                    self._check_rows("timeline_deaths", match_id, death_rows(match_id, deaths))
            except (OSError, EOFError, ValueError, zlib.error):
                failures.append(f"Corrupt archive or normalized rows: {match_id} {kind}")
        for match_id, in self.db.execute("SELECT match_id FROM resources WHERE status='stored' AND sha256 IS NULL"):
            failures.append(f"Stored resource missing raw bytes: {match_id}")
        return {"valid": not failures, "raw_versions_checked": blobs, "errors": failures}

    def _check_rows(self, table, match_id, expected):
        rows = self.db.execute(f"SELECT * FROM {table} WHERE match_id=?", (match_id,))
        if set(map(tuple, rows)) != set(expected):
            raise ValueError
