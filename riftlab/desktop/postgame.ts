/** Post-game synchronization logic for the main process (connected mode). Pure functions; tested in Node.
 *
 * Identity: the account that just played is the one the local League client reported for the finished live session
 * (``riot_id`` recorded from the Live Client Data API's active player), never the account selected in the UI. It is
 * mapped to one of the signed-in user's own **verified** account links (GET /v1/me/accounts); anything else is
 * skipped. The request names only that account, the group, the wall-clock start, the duration and the queue: no live
 * telemetry, no LCU credentials, no Riot ID, no other local client data. The server verifies ownership again and
 * reconciles the match by PUUID, start time and duration once Match-V5 publishes it. */

type Row = Record<string, any>;

export const FINISHED = new Set(["awaiting_result", "reconciled", "complete", "completed", "linked"]);
export const ACTIVE = new Set(["connecting", "active", "ending", "disconnected"]);
export const MAX_AGE_MS = 6 * 3600_000;

export type PostGamePrefs = { enabled: boolean; notify: boolean; autoOpen: boolean };
export const DEFAULT_PREFS: PostGamePrefs = { enabled: true, notify: true, autoOpen: false };

export function cleanPrefs(value: unknown): PostGamePrefs {
  const row = (value && typeof value === "object" ? value : {}) as Row;
  return { enabled: row.enabled !== false, notify: row.notify !== false, autoOpen: row.autoOpen === true };
}

const fold = (value: unknown) => typeof value === "string" ? value.normalize("NFKC").trim().toLocaleLowerCase("en") : "";

/** Finished, real (not practice, not simulated unless allowed), recent sessions not reported yet. */
export function finishedSessions(sessions: Row[], reported: Set<string>, now: number, { allowSimulated = false } = {}) {
  return sessions.filter(s => s && typeof s.id === "string" && FINISHED.has(s.state) && !reported.has(s.id)
    && !s.practice && (allowSimulated || !s.simulated) && Number.isFinite(s.start_wall_ms)
    && now - s.start_wall_ms <= MAX_AGE_MS && typeof s.riot_id === "string" && s.riot_id.includes("#"));
}

/** The caller's own verified account for the Riot ID the League client reported, or null. */
export function mapAccount(riotId: string, links: Row[]): { group: string; account: string } | null {
  const matches = links.filter(l => l && l.status === "verified" && fold(l.riot_id) === fold(riotId));
  if (matches.length === 0) return null;
  const preferred = matches.find(l => l.main) ?? matches[0];
  return { group: preferred.group, account: preferred.account };
}

export function postGameBody(session: Row, target: { group: string; account: string }) {
  const body: Row = { group: target.group, account: target.account, game_start_ms: Math.round(session.start_wall_ms) };
  const duration = Math.round(Number(session.end_game_time));
  if (Number.isFinite(duration) && duration >= 60 && duration <= 7200) body.duration_s = duration;
  return body;
}

/** True while the League client reports a game in progress: never pop a window or steal focus then. */
export const gameActive = (liveState: Row | null | undefined) => {
  const session = liveState?.session;
  return Boolean(session && ACTIVE.has(session.state));
};

export type Outcome = { kind: "ready"; matchId: string; group: string; account: string } | { kind: "waiting" }
  | { kind: "unavailable" } | { kind: "failed"; message: string };

export function outcomeOf(request: Row, target: { group: string; account: string }): Outcome {
  if (request.state === "done") {
    const result = request.result ?? {};
    return result.status === "verified" && typeof result.match_id === "string"
      ? { kind: "ready", matchId: result.match_id, ...target } : { kind: "unavailable" };
  }
  if (request.state === "failed" || request.state === "cancelled") return { kind: "failed", message: request.error?.message ?? "Synchronization failed." };
  return { kind: "waiting" };
}

export type WatcherDeps = {
  local: (path: string) => Promise<any>;                         // the local backend (live sessions, live state)
  api: (method: string, path: string, body?: unknown) => Promise<any>;  // the signed-in server session
  connection: () => Row | null;                                  // ConnectionManager.state()
  prefs: () => PostGamePrefs;
  reported: { has(id: string): boolean; add(id: string): void }; // persisted locally: never report a game twice
  notify: (event: PostGameEvent) => void;                        // desktop notification / in-app banner
  now?: () => number;
  allowSimulated?: boolean;
};
export type PostGameEvent = { kind: "submitted" | "ready" | "unavailable" | "failed" | "skipped"; session: string;
  matchId?: string; group?: string; account?: string; message?: string; deferred?: boolean };

/** One step per poll: report newly finished games, then follow pending requests until the match is verified.
 *  Notifications for a verified match wait while another game is active (``deferred``), so nothing interrupts play. */
export class PostGameWatcher {
  pending = new Map<string, { request: string; target: { group: string; account: string }; since: number }>();
  held: PostGameEvent[] = [];
  private deps: WatcherDeps;
  constructor(deps: WatcherDeps) { this.deps = deps; }

  async tick() {
    const state = this.deps.connection();
    const prefs = this.deps.prefs();
    if (!prefs.enabled || state?.mode !== "connected" || state?.status !== "online") return;
    const now = (this.deps.now ?? Date.now)();
    const sessions: Row[] = await this.deps.local("/live/sessions").catch(() => []);
    const live = await this.deps.local("/live/state").catch(() => null);
    for (const session of finishedSessions(Array.isArray(sessions) ? sessions : [], this.reportedSet(), now,
      { allowSimulated: this.deps.allowSimulated })) {
      this.deps.reported.add(session.id);
      const target = mapAccount(session.riot_id, state.claims ?? []);
      if (!target) { this.deps.notify({ kind: "skipped", session: session.id, message: "The account that played is not one of your verified accounts on this server." }); continue; }
      try {
        const response = await this.deps.api("POST", "/v1/sync/post-game", postGameBody(session, target));
        this.pending.set(session.id, { request: response.request, target, since: now });
        this.deps.notify({ kind: "submitted", session: session.id, ...target });
      } catch (error: any) {
        this.deps.notify({ kind: "failed", session: session.id, message: error?.message ?? "The server refused the request." });
      }
    }
    for (const [session, entry] of [...this.pending]) {
      let request: Row;
      try { request = await this.deps.api("GET", `/v1/sync/requests/${entry.request}`); } catch { continue; }
      const outcome = outcomeOf(request, entry.target);
      if (outcome.kind === "waiting") continue;
      this.pending.delete(session);
      const event: PostGameEvent = outcome.kind === "ready" ? { kind: "ready", session, matchId: outcome.matchId, group: outcome.group, account: outcome.account }
        : outcome.kind === "failed" ? { kind: "failed", session, message: outcome.message } : { kind: "unavailable", session };
      this.held.push(event);
    }
    const busy = gameActive(live);
    const release = busy ? this.held.filter(e => e.kind !== "ready") : this.held;
    this.held = busy ? this.held.filter(e => e.kind === "ready") : [];
    for (const event of release) this.deps.notify(event);
    for (const event of this.held) event.deferred = true;
  }

  private reportedSet() {
    const reported = this.deps.reported;
    return { has: (id: string) => reported.has(id) } as Set<string>;
  }
}
