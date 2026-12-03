from collections import Counter
import time

from riftlab.riot import RiotError


def recent_snapshot(archive, puuid, ids):
    rows = {}
    for match_id in ids:
        resources = archive.db.execute(
            "SELECT kind,status,sha256 FROM resources WHERE match_id=? ORDER BY kind", (match_id,)
        )
        detail = archive.db.execute("SELECT queue_id FROM matches WHERE match_id=?", (match_id,)).fetchone()
        discovered = archive.db.execute(
            "SELECT count(*) FROM discoveries WHERE puuid=? AND region=? AND match_id=?",
            (puuid, archive.settings.region, match_id),
        ).fetchone()[0]
        counts = [
            archive.db.execute(f"SELECT count(*) FROM {table} WHERE match_id=?", (match_id,)).fetchone()[0]
            for table in ("raw_responses", "matches", "participants", "timeline_frames", "timeline_deaths")
        ]
        rows[match_id] = (tuple(map(tuple, resources)), detail[0] if detail else None, discovered, counts)
    return rows


def validate_live(collector, *, queue="ranked"):
    archive, riot = collector.archive, collector.riot
    riot_id = archive.settings.riot_id
    account = riot.account(riot_id)
    reverse = riot.account_by_puuid(account.puuid)
    saved = archive.account()
    for candidate in (account, reverse):
        identity = f"{candidate.gameName}#{candidate.tagLine}"
        if identity.casefold() != riot_id.casefold() or candidate.puuid != account.puuid:
            raise RiotError("Riot ID and PUUID did not match across account lookups.")
    if saved and saved["puuid"] != account.puuid:
        raise RiotError("The verified Riot PUUID differs from the account already saved in the archive.")
    archive.remember_account(account)
    puuid = account.puuid
    ids = collector.recent(puuid, queue=queue)
    first = recent_snapshot(archive, puuid, ids)
    repeated = collector.recent(puuid, queue=queue)
    second = recent_snapshot(archive, puuid, ids)
    stable = first == second and all(row[2] == 1 for row in second.values())
    queues = Counter(row[1] for row in second.values())
    statuses = Counter((kind, status) for row in second.values() for kind, status, _ in row[0])

    scope = "live-validation"
    collector.discover(puuid, scope=scope, end_time=int(time.time()), restart=True, max_pages=1)
    checkpoint = archive.scan(puuid, scope)
    collector.discover(puuid, scope=scope, max_pages=1)
    resumed = archive.scan(puuid, scope)
    resume_result = "no_nonempty_page_available"
    if checkpoint["offset"] > 0:
        resume_result = "verified" if (
            resumed["offset"] > checkpoint["offset"] or
            resumed["state"] == "exhausted" and resumed["offset"] == checkpoint["offset"]
        ) else "failed"
    validation = archive.validate()
    unique = len(ids) == len(set(ids)) and len(repeated) == len(set(repeated))
    return {
        "valid": validation["valid"] and stable and unique and resume_result != "failed",
        "account_round_trip_verified": True,
        "recent_ranked": {
            "queue_selection": queue, "target": 50, "first_unique_ids": len(set(ids)), "repeat_unique_ids": len(set(repeated)),
            "target_reached": len(ids) == 50, "unique_id_batches": unique,
            "unchanged_after_repeat": stable,
            "queue_counts": {"Solo/Duo (420)": queues[420], "Flex (440)": queues[440],
                             "other_queue": sum(count for queue, count in queues.items() if queue not in (None, 420, 440)),
                             "unknown": queues[None]},
            "resource_statuses": {kind: {state: statuses[kind, state]
                                         for state in ("stored", "unavailable", "invalid", "pending")}
                                  for kind in ("detail", "timeline")},
        },
        "historical_discovery_resume": {
            "result": resume_result, "checkpoint_offset": checkpoint["offset"], "resumed_offset": resumed["offset"],
            "state": resumed["state"],
        },
        "archive_validation": validation,
    }
