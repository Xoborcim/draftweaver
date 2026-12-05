// Draft Buddy board state (pure, no React): a champion appears at most once across picks and bans, bans stay compact
// and never exceed ten. Tested in tests/test_draft.mjs.
// @ts-ignore: plain ES module without types
import { rolePickMinimum } from "../draft/engine.js";

export type Side = "blue" | "red";
export type Board = { blue: Record<string, string>; red: Record<string, string>; bans: string[] };
export const EMPTY_BOARD: Board = { blue: {}, red: {}, bans: [] };
export const MAX_BANS = 10;
export const REGION_NAMES: Record<string, string> = { na1: "NA", euw1: "EUW", eun1: "EUNE", kr: "KR", oc1: "OCE", jp1: "JP", br1: "BR" };

export function takenChampions(board: Board, except?: string): Set<string> {
  const all = [...Object.values(board.blue), ...Object.values(board.red), ...board.bans].filter(Boolean);
  const taken = new Set(all);
  if (except) taken.delete(except);
  return taken;
}

/** Set a pick; refused (board unchanged) if the champion is already picked or banned elsewhere. */
export function setPick(board: Board, team: Side, role: string, champion: string): Board {
  const current = board[team][role] ?? "";
  if (champion && champion !== current && takenChampions(board).has(champion)) return board;
  return { ...board, [team]: { ...board[team], [role]: champion } };
}

/** Set or clear ban slot i (i == bans.length appends); compacts empty slots; at most ten; no duplicates. */
export function setBan(board: Board, index: number, champion: string): Board {
  const current = board.bans[index] ?? "";
  if (champion && champion !== current && takenChampions(board).has(champion)) return board;
  if (index >= board.bans.length && (!champion || board.bans.length >= MAX_BANS)) return board;
  const next = [...board.bans];
  next[index] = champion;
  return { ...board, bans: next.filter(Boolean).slice(0, MAX_BANS) };
}

/** Smallest per-role game count for a suggestion: the engine's rate rule, never below 30 games. */
export function draftMinimum(total: number, rate: number): number { return Math.max(30, rolePickMinimum(total, rate)); }

/** Age in whole days of the newest match in the snapshot. */
export function snapshotAge(matches: { timestamp: number }[], now = Date.now()) {
  const newest = matches.reduce((max, m) => Math.max(max, m.timestamp), 0);
  return { newest, days: Math.floor((now - newest) / 86_400_000) };
}

export type LiveDraft = { board: Board; side: Side | null; role: string | null; unassignedEnemies: string[]; unavailable: string[] };

/** Board from the local client's champion select (/live/champ-select, state "active"). Only champions the dataset
    knows go on the board; any other pick or ban (for example a champion newer than the snapshot) is still kept out of
    the suggestions through `unavailable`. Enemy picks without a known role go to `unassignedEnemies`, which the
    engine treats as possible flex picks instead of guessing their lane. */
export function liveDraft(live: Record<string, any>, known: Set<string>, fallbackSide: Side = "blue"): LiveDraft {
  const side: Side | null = live.side === "blue" || live.side === "red" ? live.side : null;
  const mine: Side = side ?? fallbackSide, theirs: Side = mine === "blue" ? "red" : "blue";
  const board: Board = { blue: {}, red: {}, bans: [] };
  const unavailable: string[] = [];
  const seen = new Set<string>();
  const place = (champion: unknown, put: (c: string) => void) => {
    if (typeof champion !== "string" || !champion || seen.has(champion)) return;
    seen.add(champion);
    known.has(champion) ? put(champion) : unavailable.push(champion);
  };
  for (const [role, champion] of Object.entries(live.allies ?? {})) place(champion, c => { board[mine][role] = c; });
  for (const [role, champion] of Object.entries(live.enemies ?? {})) place(champion, c => { board[theirs][role] = c; });
  for (const champion of live.bans ?? []) place(champion, c => { if (board.bans.length < MAX_BANS) board.bans.push(c); });
  for (const champion of live.ally_unassigned ?? []) place(champion, c => { unavailable.push(c); });
  const unassignedEnemies: string[] = [];
  for (const champion of live.enemy_unassigned ?? []) place(champion, c => { unassignedEnemies.push(c); });
  return { board, side, role: typeof live.my_role === "string" ? live.my_role : null, unassignedEnemies, unavailable };
}
