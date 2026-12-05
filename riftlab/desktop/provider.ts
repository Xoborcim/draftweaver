/** Data providers behind the renderer's request contract.
 *
 * The renderer asks for data by the paths it always used (``/analytics?queue=420``, ``/matches/NA1_1`` …). That path
 * set is the shared, provider-neutral data contract and the response shapes are the shared typed models: both
 * providers return exactly what the standalone desktop returns, and the analytics are computed by the same Python
 * functions in both cases (locally by the desktop backend, remotely by the server's desktop views).
 *
 * * Local provider: the existing loopback Python backend and SQLite archive (standalone mode).
 * * Remote provider: the authenticated server API for the selected group and League account (connected mode).
 *
 * Private desktop data (workspace bookmarks, notes, favourites and preferences, training, live collection, overlay,
 * Data Dragon assets) always stays with the local backend, in both modes. A remote failure is reported as such:
 * the remote provider never answers with local analytics instead. */

import { RemoteError } from "./diagnostics.ts";

export type Source = "local" | "server" | "private";
export type Selection = { group: string; account: string; riotId: string; region?: string };
export type Request = { method: string; path: string; body?: unknown };
export type Context = {
  local(method: string, path: string, body?: unknown): Promise<any>;
  remote(method: string, path: string, body?: unknown): Promise<any>;
  selection: Selection | null;
};

/** Always served by the local backend: private to this PC, never sent to the server. */
const PRIVATE = /^\/(?:workspace|training|live|assets|health)(?:[/?]|$)/;
/** Standalone-only features: they need the local archive or the local Riot key. */
const STANDALONE_ONLY: [RegExp, string][] = [
  [/^\/players(?:[/?]|$)/, "Player profiles and the players index are built from your local archive."],
  [/^\/history(?:[/?]|$)/, "The raw roster view reads your local archive."],
  [/^\/duo\/(?:discover|export)$/, "Teammate indexing and exports use your local archive."],
  [/^\/team\/export$/, "Team exports use your local archive."],
  [/^\/exports$/, "Archive exports use your local archive."],
  [/^\/team\/[^/?]+\/(?:roles|rank)$/, "Role preferences and rank refreshes change your local archive (and use your Riot key)."],
  [/^\/sync(?:\/cancel)?$/, "Collection runs on the server in connected mode; this PC never calls the Riot API then."],
  [/^\/derived\/status$/, "Derivation status belongs to the local archive."],
];

export function sourceOf(request: Request, connected: boolean): Source {
  if (PRIVATE.test(request.path) || request.path === "/settings?scope=local") return "private";
  if (!connected) return "local";
  if (request.method === "GET" && request.path === "/sync") return "private";  // local job state (idle when connected)
  if (request.path.startsWith("/settings")) return "server";
  return "server";
}

export function unavailable(message: string) {
  return new RemoteError("unavailable", message);
}

const params = (path: string) => new URL("http://x" + path).searchParams;
const pick = (search: URLSearchParams, keys: string[], extra: Record<string, string | undefined> = {}) => {
  const out = new URLSearchParams();
  for (const key of keys) { const value = search.get(key); if (value !== null && value !== "") out.set(key, value); }
  for (const [key, value] of Object.entries(extra)) if (value !== undefined && value !== "") out.set(key, value);
  const text = out.toString();
  return text ? "?" + text : "";
};
const FILTERS = ["queue", "role", "champion", "patch", "since_ms", "until_ms"];

/** Route one renderer request in connected mode. Returns the standalone-shaped payload. */
export async function remoteProvider(request: Request, context: Context): Promise<any> {
  const { method, path } = request;
  for (const [pattern, why] of STANDALONE_ONLY) if (pattern.test(path.split("?")[0])) throw unavailable(why);
  const selection = context.selection;
  if (!selection) throw new RemoteError("not_found", "No tracked League account is selected. Group administrators add accounts under Administration › Tracked accounts.");
  const base = `/v1/groups/${encodeURIComponent(selection.group)}/accounts/${encodeURIComponent(selection.account)}`;
  const views = base + "/views";
  const [route] = path.split("?");
  const search = params(path);
  const data = async (target: string, body?: unknown, verb = "GET") => (await context.remote(verb, target, body)).data;

  if (method === "GET" && route === "/settings") {
    const local = await context.local("GET", "/settings").catch(() => ({}));
    return { riot_id: selection.riotId, database: "server", found: true, source: "server",
      roles: local.roles ?? [], champions: local.champions ?? [] };
  }
  if (method === "GET" && route === "/coverage") {
    const status = await data(views + "/status");
    return { account: selection.riotId, resolved: true, source: "server", discovered: status.matches, queues: status.queues,
      oldest_match: status.oldest_ms ? new Date(status.oldest_ms).toISOString().slice(0, 10) : null,
      newest_match: status.newest_ms ? new Date(status.newest_ms).toISOString().slice(0, 10) : null };
  }
  if (method === "GET" && route === "/analytics") return data(views + "/analytics" + pick(search, FILTERS));
  if (method === "GET" && route === "/matches") {
    if (search.get("block_id")) throw unavailable("Training blocks are private to this PC; filter by block in standalone mode.");
    const workspace = await context.local("GET", "/workspace").catch(() => ({ bookmarks: [] }));
    const marks = new Set<string>((workspace.bookmarks ?? []).map((row: any) => row.match_id));
    let ids: string | undefined;
    if (search.get("bookmarked") === "true") {
      if (!marks.size) return { total: 0, offset: 0, limit: Number(search.get("limit") ?? 50), matches: [],
        summary: { games: 0, wins: 0, win_rate: null }, facets: { champions: [], patches: [], queues: [], blocks: [] } };
      ids = [...marks].slice(0, 200).join(",");
    }
    const page = await data(views + "/explorer" + pick(search, [...FILTERS, "result", "teammate", "teammate_champion",
      "opponent_champion", "q", "offset", "limit"], { ids }));
    for (const row of page.matches ?? []) row.bookmarked = marks.has(row.match_id);
    return page;
  }
  const matchRoute = route.match(/^\/matches\/([^/]+)$/);
  if (method === "GET" && matchRoute) {
    const view = await data(views + "/matches/" + encodeURIComponent(decodeURIComponent(matchRoute[1])));
    const workspace = await context.local("GET", "/workspace").catch(() => ({ bookmarks: [], favorites: [] }));
    view.bookmarked = (workspace.bookmarks ?? []).some((row: any) => row.match_id === view.match?.match_id || row.match_id === decodeURIComponent(matchRoute[1]));
    return view;
  }
  const contributionRoute = route.match(/^\/matches\/([^/]+)\/contribution$/);
  if (method === "GET" && contributionRoute) return data(views + "/matches/" + encodeURIComponent(decodeURIComponent(contributionRoute[1])) + "/contribution");
  const champion = route.match(/^\/champions\/([^/]+)$/);
  if (method === "GET" && champion) {
    const result = await data(views + "/champions/" + encodeURIComponent(decodeURIComponent(champion[1])) + pick(search, FILTERS));
    const workspace = await context.local("GET", "/workspace").catch(() => ({ favorites: [] }));
    const name = decodeURIComponent(champion[1]).toLowerCase();
    result.favorite = (workspace.favorites ?? []).some((row: any) => row.kind === "champion" && String(row.key).toLowerCase() === name);
    return result;
  }
  if (method === "GET" && route === "/records") return data(views + "/records" + pick(search, ["role", "queue"]));
  if (method === "GET" && route === "/insights") return data(views + "/insights" + pick(search, ["role", "queue"]));
  if (method === "GET" && route === "/sessions") return data(views + "/sessions" + pick(search, ["ranked"]));
  if (method === "GET" && route === "/activity") return data(views + "/activity");
  if (method === "GET" && route === "/roles") return data(views + "/roles");
  if (method === "GET" && route === "/search") {
    const result = await data(views + "/search" + pick(search, ["q"]));
    return { ...result, players: [] };
  }
  if (method === "GET" && route === "/duo") {
    const recent = search.get("recent") !== "false";
    return data(base + "/duo" + pick(search, ["queue", "min_games"], { days: recent ? "90" : undefined }));
  }
  if (method === "GET" && route === "/team") return (await data(base + "/team")).members;
  if (method === "GET" && route === "/team/groups") return (await data(base + "/team" + pick(search, ["queue", "days"]))).groups;
  if (method === "GET" && route === "/team/pairs") return data(views + "/team/pairs" + pick(search, ["left", "right", "queue", "days"]));
  if (method === "POST" && route === "/team/explore") return data(views + "/team/explore", request.body, "POST");
  if (method === "POST" && route === "/team") throw unavailable("Tracked accounts are managed by your group administrator in connected mode.");
  const member = route.match(/^\/team\/([^/]+)$/);
  if (method === "GET" && member) {
    return data(views + "/team/members/" + encodeURIComponent(decodeURIComponent(member[1])) + pick(search, ["queue", "days", "mode", "cohort"]));
  }
  throw unavailable("This view is not available from the server.");
}
