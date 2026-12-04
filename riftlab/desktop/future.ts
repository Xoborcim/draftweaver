/** Interfaces reserved for later milestones. Declarations only: nothing here is implemented, called or exposed over
 * IPC, and the server offers none of these endpoints in API revision 2. They exist so the provider and connection
 * layers have an agreed place for each feature; each will need its own design, authorization review and tests.
 *
 * Constraints carried forward:
 * * The recovered 25,000-match population dataset is read-only. Population analytics may only read it; nothing may
 *   rebuild, overwrite or recollect it.
 * * RCS stays retrospective and experimental: it describes past games and is never presented as a rating, a rank or
 *   an MMR estimate.
 * * Live client data, LCU credentials and overlay telemetry stay on this PC; no feature below may upload them. */

import type { Selection } from "./provider.ts";

/** Server features a future compat response may advertise (absent today: revision 2 advertises none). */
export type ServerFeature = "match_sync" | "population" | "draft" | "rcs" | "coaching" | "group_review";

/** Server-side match synchronisation status for the selected account (collection runs only on the server). */
export interface MatchSyncProvider {
  status(selection: Selection, signal?: AbortSignal): Promise<{ state: "idle" | "queued" | "running" | "disabled"; updatedAt: string | null }>;
  /** Asks the server to queue a refresh; never calls the Riot API from this PC. */
  request(selection: Selection): Promise<{ queued: boolean; retryAfter?: number }>;
}

/** Read-only comparisons against the recovered population dataset. */
export interface PopulationAnalyticsProvider {
  benchmarks(selection: Selection, query: { role?: string; champion?: string; queue?: number }, signal?: AbortSignal): Promise<unknown>;
}

/** Draft recommendations from archived evidence (no premade inference from shared appearances; no MMR estimates). */
export interface DraftRecommendationProvider {
  recommend(selection: Selection, draft: { allies: string[]; enemies: string[]; role: string; queue: number }, signal?: AbortSignal): Promise<unknown>;
}

/** Retrospective, experimental RCS for finished games only. */
export interface RetrospectiveRcsProvider {
  match(selection: Selection, matchId: string, signal?: AbortSignal): Promise<{ experimental: true; retrospective: true; values: unknown }>;
}

/** Shared coaching notes for a group; private local notes and training data are never uploaded implicitly. */
export interface CoachingProvider {
  threads(selection: Selection, signal?: AbortSignal): Promise<unknown[]>;
}

/** Group review sessions over finished matches. */
export interface GroupReviewProvider {
  sessions(group: string, signal?: AbortSignal): Promise<unknown[]>;
}
