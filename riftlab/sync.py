from riftlab.riot import RiotError


RECENT_QUEUES = {"solo": (420,), "420": (420,), "flex": (440,), "440": (440,),
                 "ranked": (420, 440), "all": (None,)}
RECENT_LIMIT = 50


class Collector:
    def __init__(self, archive, riot, *, check_cancel=lambda: None):
        self.archive, self.riot = archive, riot
        self.check_cancel = check_cancel

    def resolve(self):
        account = self.riot.account(self.archive.settings.riot_id)
        self.archive.remember_account(account)
        return account.puuid

    def puuid(self):
        account = self.archive.account()
        return account["puuid"] if account else self.resolve()

    def discover(self, puuid, *, scope="history", end_time=None, restart=False, max_pages=None):
        scan = self.archive.scan(puuid, scope, end_time, restart=restart)
        state, offset, pages = scan["state"], scan["offset"], 0
        while state == "running" and (max_pages is None or pages < max_pages):
            self.check_cancel()
            ids = self.riot.ids(puuid, offset=offset, end_time=scan["end_time"])
            state, offset = self.archive.checkpoint(puuid, scope, offset, ids)
            pages += 1
        if state == "stalled":
            raise RiotError(f"Riot repeated a full ID page during {scope}. Cursor saved at offset {offset}.")
        return state

    def _fetch(self, puuid, ids, retry_gaps=False, *, kinds=("detail", "timeline"), progress=None):
        for index, match_id in enumerate(ids, start=1):
            for kind in self.archive.work(match_id, retry_gaps):
                if kind not in kinds:
                    continue
                self.check_cancel()
                raw = self.riot.detail(match_id) if kind == "detail" else self.riot.timeline(match_id)
                self.archive.save(puuid, match_id, kind, raw)
            if progress is not None and (index % 10 == 0 or index == len(ids)):
                progress(f"Checked {index} of {len(ids)} matches in this batch.")

    def _recent_queue(self, puuid, queue, *, retry_gaps, needs_date):
        ids = {}
        seen = set()
        visited = set()
        offset = 0
        while len(ids) < RECENT_LIMIT:
            self.check_cancel()
            page = self.riot.ids(puuid, offset=offset, count=RECENT_LIMIT - len(ids), queue=queue)
            if not page:
                break
            fingerprint = tuple(sorted(page))
            if fingerprint in visited:
                raise RiotError("Riot repeated a recent ID page. Already discovered IDs are saved.")
            visited.add(fingerprint)
            new = list(dict.fromkeys(match_id for match_id in page if match_id not in seen))
            seen.update(new)
            self.archive.enqueue(puuid, new)
            if queue is None:
                ids.update(dict.fromkeys(new))
            else:
                self._fetch(puuid, new, retry_gaps=retry_gaps, kinds=("detail",))
                for match_id in new:
                    detail = self.archive.db.execute(
                        "SELECT m.queue_id,m.started_ms FROM matches m JOIN resources r USING(match_id) "
                        "WHERE m.match_id=? AND r.kind='detail' AND r.status='stored'", (match_id,),
                    ).fetchone()
                    if detail and detail["queue_id"] == queue and (not needs_date or detail["started_ms"] is not None):
                        ids[match_id] = detail["started_ms"]
            offset += len(page)
        return ids

    def recent(self, puuid, *, retry_gaps=False, queue="ranked", progress=None):
        queues = RECENT_QUEUES[queue]
        combined = len(queues) > 1
        ids = {}
        for queue_id in queues:
            if progress is not None:
                progress(f"Checking recent match IDs for queue {queue_id if queue_id is not None else 'all'}.")
            ids.update(self._recent_queue(puuid, queue_id, retry_gaps=retry_gaps, needs_date=combined))
        ordered = sorted(ids, key=lambda match_id: (ids[match_id], match_id), reverse=True) if combined else list(ids)
        selected = tuple(ordered[:RECENT_LIMIT])
        # The filtered queues already checked the details, including gaps.
        kinds = ("detail", "timeline") if queue == "all" else ("timeline",)
        self._fetch(puuid, selected, retry_gaps=retry_gaps, kinds=kinds, progress=progress)
        return selected

    def backfill(self, puuid, *, retry_gaps=False, restart=False, progress=lambda _: None, max_matches=None):
        ranked = self.recent(puuid, retry_gaps=retry_gaps, progress=progress)
        progress(f"Ranked priority batch checked: {len(ranked)} match IDs.")
        prior = self.archive.scan(puuid, "history")
        has_pending = bool(self.archive.pending_matches(puuid, False))
        rescan = restart or prior["state"] == "exhausted" and not has_pending
        self.discover(puuid, restart=rescan)
        # Catch recent arrivals that may have shifted the offsets of an interrupted scan.
        if not rescan and prior["offset"] and prior["state"] != "exhausted":
            self.archive.enqueue(puuid, self.riot.ids(puuid))
        ranked_ids = set(ranked)
        pending = [match_id for match_id in self.archive.pending_matches(puuid, retry_gaps) if match_id not in ranked_ids]
        if max_matches is not None:
            self._fetch(puuid, pending[:max_matches], retry_gaps=retry_gaps, progress=progress)
            progress(f"Historical queue checked: {min(len(pending), max_matches)} match IDs.")
            return
        self._fetch(puuid, pending, retry_gaps=retry_gaps, progress=progress)
        progress(f"Historical queue checked: {len(pending)} match IDs.")
        oldest, _ = self.archive.timestamps(puuid)
        while oldest:
            end_time = oldest//1000 + 1
            scope = f"older:{end_time}"
            self.discover(puuid, scope=scope, end_time=end_time, restart=restart)
            pending = self.archive.pending_matches(puuid)
            self._fetch(puuid, pending, progress=progress)
            next_oldest, _ = self.archive.timestamps(puuid)
            if next_oldest is None or next_oldest >= oldest:
                break
            oldest = next_oldest
