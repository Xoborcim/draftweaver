import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";

export type Row = Record<string, any>;
type Envelope = { ok: boolean; data?: any; source?: string; at?: number; error?: { kind: string; message: string; retryAfter?: number } };
type Bridge = {
  request(method: string, path: string, data?: unknown): Promise<Envelope>;
  remote(method: string, path: string, data?: unknown): Promise<Envelope>;
  connection(): Promise<Connection | null>;
  connectionAction(action: string, args?: Row): Promise<Envelope>;
  onConnection(listener: (state: Connection) => void): () => void;
  selectArchive(): Promise<boolean>; credential(): Promise<boolean>; exportDirectory(): Promise<string | null>;
  overlayPreview(on: boolean): Promise<boolean>; displays(): Promise<Record<string, any>[]>; overlayStatus(): Promise<Record<string, any>>;
  postGame(change?: Record<string, any>): Promise<Record<string, any>>;
  draftDataset(): Promise<{ ok: true; json: string; sha256: string } | { ok: false; error: string }>;
  onPostGame(listener: (event: Record<string, any>) => void): () => void;
  onNavigate(listener: (path: string) => void): () => void;
};
declare global { interface Window { riftlab: Bridge } }

/** A failed request with a kind the interface can render distinctly (offline, unauthorized, unavailable …). */
export class DataError extends Error {
  kind: string;
  retryAfter?: number;
  constructor(kind: string, message: string, retryAfter?: number) { super(message); this.kind = kind; this.retryAfter = retryAfter; }
}
const unwrap = (envelope: Envelope) => {
  if (envelope?.ok) return envelope.data;
  throw new DataError(envelope?.error?.kind ?? "local", envelope?.error?.message ?? "The request failed.", envelope?.error?.retryAfter);
};
export const api = (path: string) => window.riftlab.request("GET", path).then(unwrap);
export const post = (path: string, body?: unknown) => window.riftlab.request("POST", path, body).then(unwrap);
/** Account and administration calls to the server (main process enforces a narrow allowlist). */
export const remote = (method: string, path: string, body?: unknown) => window.riftlab.remote(method, path, body).then(unwrap);
export const connectionAction = (action: string, args?: Row) => window.riftlab.connectionAction(action, args).then(unwrap);

export type Connection = {
  mode: "unset" | "standalone" | "connected"; status: "idle" | "connecting" | "online" | "offline" | "signed_out"; generation: number;
  server: { origin: string; insecureLoopback: boolean; tailnet: boolean; compat: Row | null } | null;
  user: { id: string; username: string; display_name: string; password_change_required: boolean; device_id: string } | null;
  groups: { id: string; name: string; role: string }[]; group: { id: string; name: string; role: string } | null; role: string | null;
  accounts: { id: string; riot_id: string; region: string; platform: string; ownership: string; status: string }[];
  claims: Row[]; selection: { group: string; account: string; riotId: string; region?: string } | null;
  lastRefresh: number | null; lastError: { kind: string; title: string; detail: string; hint?: string } | null;
  notice: { kind: string; title: string; detail: string; hint?: string } | null;
  reconnect: { attempt: number; at: number; of: number } | null; persistentSession: boolean; localArchive: boolean; testPin: boolean;
};
export const ConnectionContext = createContext<Connection | null>(null);
export const useConnection = () => useContext(ConnectionContext);
export const connected = (c: Connection | null) => c?.mode === "connected";

export const ROLES: Row = { TOP: "Top", JUNGLE: "Jungle", MIDDLE: "Mid", BOTTOM: "Bot", UTILITY: "Support" };
export const ROLE_LONG: Row = { TOP: "Top", JUNGLE: "Jungle", MIDDLE: "Middle", BOTTOM: "Bottom (ADC)", UTILITY: "Support" };
export const QUEUES: Row = {
  420: "Ranked Solo/Duo", 440: "Ranked Flex", 400: "Normal Draft", 430: "Normal Blind", 450: "ARAM", 480: "Swiftplay",
  490: "Quickplay", 700: "Clash", 720: "ARAM Clash", 900: "ARURF", 1700: "Arena", 1710: "Arena", 1740: "Arena",
  1750: "Arena", 1900: "URF", 710: "Clash", 1300: "Nexus Blitz", 2400: "ARAM: Mayhem",
};
export const QUEUE_SHORT: Row = { 420: "Solo/Duo", 440: "Flex", 400: "Draft", 430: "Blind", 450: "ARAM", 480: "Swiftplay", 490: "Quickplay", 700: "Clash" };
export const queueName = (id?: number, short = false) => id == null ? "—" : (short ? QUEUE_SHORT[id] : undefined) || QUEUES[id] || "Queue " + id;

export const num = (value?: number | null, digits = 1) =>
  value == null || Number.isNaN(value) ? "—" : value.toLocaleString(undefined, { maximumFractionDigits: digits });
export const int = (value?: number | null) => num(value, 0);
export const pct = (value?: number | null, digits = 1) => value == null ? "—" : num(100 * value, digits) + "%";
export const signed = (value?: number | null, digits = 0) => value == null ? "—" : (value > 0 ? "+" : "") + num(value, digits);
export const kilo = (value?: number | null) => value == null ? "—" : value >= 1000 ? num(value / 1000, 1) + "k" : String(value);
export const clock = (ms?: number | null) => ms == null ? "—" :
  Math.floor(ms / 60000) + ":" + String(Math.floor(ms / 1000) % 60).padStart(2, "0");
export const duration = (seconds?: number | null) => seconds == null ? "—" : clock(seconds * 1000);
export const dateText = (ms?: number | null | string) => ms == null ? "—" : new Date(ms).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
export const dateTime = (ms?: number | null) => ms == null ? "—" : new Date(ms).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
export const ago = (ms?: number | null) => {
  if (ms == null) return "—";
  const minutes = (Date.now() - ms) / 60000;
  if (minutes < 60) return Math.max(1, Math.round(minutes)) + " min ago";
  if (minutes < 60 * 24) return Math.round(minutes / 60) + " h ago";
  if (minutes < 60 * 24 * 30) return Math.round(minutes / 1440) + " d ago";
  return dateText(ms);
};
export const kda = (k?: number, d?: number, a?: number) => d == null || k == null || a == null ? null : (k + a) / Math.max(d, 1);
export const cls = (...names: (string | false | null | undefined)[]) => names.filter(Boolean).join(" ");
export const nice = (key: string) => key.replaceAll("_", " ").replace(/^./, char => char.toUpperCase());

/* -------------------------------------------------------------------------------------------- data access */

type Entry = { data?: any; error?: string; at: number; version: number; promise?: Promise<any> };
/** When each cached path was last loaded (shown as "last refresh" and used for stale labels). */
export const loadedAt = (path: string) => cache.get(path)?.at;
const cache = new Map<string, Entry>();
const CACHE_LIMIT = 160;

export const DataVersion = createContext(0);

function remember(path: string, entry: Entry) {
  cache.delete(path);
  cache.set(path, entry);
  while (cache.size > CACHE_LIMIT) cache.delete(cache.keys().next().value!);
}

export function invalidate(prefix = "/") {
  for (const key of [...cache.keys()]) if (key.startsWith(prefix)) cache.delete(key);
}

/** Number of data requests in flight, exposed on <body data-pending> so window tests can wait for a settled view. */
let inflight = 0;
const pending = (delta: number) => { inflight += delta; document.body.dataset.pending = String(inflight); };

export function fetchCached(path: string, version: number) {
  const hit = cache.get(path);
  if (hit && hit.version === version && (hit.data !== undefined || hit.promise)) return hit.promise ?? Promise.resolve(hit.data);
  pending(1);
  const promise = api(path).then(data => { pending(-1); remember(path, { data, at: Date.now(), version }); return data; },
    error => { pending(-1); cache.delete(path); throw error; });
  remember(path, { ...(hit ?? { at: 0 }), version, promise });
  return promise;
}

/** Load a GET route. Results are cached per path and data version; responses for superseded paths are dropped. */
export function useData<T = Row>(path: string | null, options: { keep?: boolean } = {}) {
  const version = useContext(DataVersion);
  const [local, bump] = useState(0);
  const initial = path ? cache.get(path) : undefined;
  const [state, setState] = useState<{ data?: T; error?: string; kind?: string; busy: boolean; path?: string | null }>(
    { data: initial?.version === version ? initial.data : undefined, busy: !!path, path });
  const current = useRef(path);
  current.current = path;
  useEffect(() => {
    if (!path) { setState({ busy: false, path }); return; }
    const hit = cache.get(path);
    const fresh = hit && hit.version === version && hit.data !== undefined && !local;
    setState(previous => ({ data: fresh ? hit!.data : options.keep ? previous.data : hit?.data, busy: !fresh, path }));
    if (fresh) return;
    if (local) cache.delete(path);
    let live = true;
    fetchCached(path, version).then(data => { if (live && current.current === path) setState({ data, busy: false, path }); })
      .catch(error => {
        if (!live || current.current !== path) return;
        if (error?.kind === "context_changed" || error?.kind === "cancelled") return;  // a newer context reloads this view
        setState({ error: error.message, kind: error.kind, busy: false, path });
      });
    return () => { live = false; };
  }, [path, version, local]);
  return { ...state, refresh: useCallback(() => bump(value => value + 1), []) };
}

export function useDebounced<T>(value: T, delay = 220) {
  const [current, set] = useState(value);
  useEffect(() => { const id = setTimeout(() => set(value), delay); return () => clearTimeout(id); }, [value, delay]);
  return current;
}

export function query(params: Row) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== "" && value !== false) search.set(key, String(value));
  const text = search.toString();
  return text ? "?" + text : "";
}

/* ------------------------------------------------------------------------------------------ workspace */

export type Workspace = {
  bookmarks: Row[]; favorites: Row[]; preferences: Row;
  toggleBookmark(matchId: string, on: boolean): Promise<void>;
  toggleFavorite(kind: "champion" | "player", key: string, on: boolean, label?: string): Promise<void>;
  setPreference(key: string, value: unknown): void;
  isBookmarked(id: string): boolean; isFavorite(kind: string, key: string): boolean;
};
export const WorkspaceContext = createContext<Workspace>(null as any);
export const useWorkspace = () => useContext(WorkspaceContext);

export function useWorkspaceState(): Workspace {
  const [state, setState] = useState<Row>({ bookmarks: [], favorites: [], preferences: {}, loaded: false });
  useEffect(() => { api("/workspace").then(data => setState({ ...data, loaded: true })).catch(() => setState(s => ({ ...s, loaded: true }))); }, []);
  const timers = useRef<Row>({});
  return useMemo(() => ({
    bookmarks: state.bookmarks, favorites: state.favorites, preferences: state.preferences, loaded: state.loaded,
    async toggleBookmark(matchId, on) {
      const bookmarks = await post("/workspace/bookmarks", { match_id: matchId, on });
      setState(s => ({ ...s, bookmarks }));
      invalidate("/matches");
    },
    async toggleFavorite(kind, key, on, label) {
      const favorites = await post("/workspace/favorites", { kind, key, on, label });
      setState(s => ({ ...s, favorites }));
    },
    setPreference(key, value) {
      setState(s => ({ ...s, preferences: { ...s.preferences, [key]: value } }));
      clearTimeout(timers.current[key]);
      timers.current[key] = setTimeout(() => post("/workspace/preferences", { key, value }).catch(() => undefined), 350);
    },
    isBookmarked: id => state.bookmarks.some((row: Row) => row.match_id === id),
    isFavorite: (kind, key) => state.favorites.some((row: Row) => row.kind === kind && row.key.toLowerCase() === key.toLowerCase()),
  }) as Workspace, [state]);
}

/* ------------------------------------------------------------------------------------------ global filters */

export type GlobalFilters = { queue: string; role: string; champion: string; patch: string; from: string; to: string };
export const EMPTY_FILTERS: GlobalFilters = { queue: "420", role: "", champion: "", patch: "", from: "", to: "" };
export function filterQuery(filters: GlobalFilters, extra: Row = {}) {
  return query({
    queue: filters.queue, role: filters.role, champion: filters.champion, patch: filters.patch,
    since_ms: filters.from ? Date.parse(filters.from) : undefined,
    until_ms: filters.to ? Date.parse(filters.to) + 86_400_000 : undefined, ...extra,
  });
}

/* ------------------------------------------------------------------------------------------- definitions */

export const DEFINITIONS: Row = {
  "KDA": "(Kills + assists) ÷ max(deaths, 1).",
  "CS": "Lane minions plus neutral monsters killed (Match-V5 totalMinionsKilled + neutralMinionsKilled).",
  "CS/min": "Total CS × 60 ÷ game duration in seconds.",
  "Kill participation": "(Kills + assists) ÷ your team's total champion kills.",
  "Damage share": "Your damage to champions ÷ your team's total damage to champions.",
  "Gold share": "Your gold earned ÷ your team's total gold earned.",
  "Vision": "Riot's visionScore for the match.",
  "Adjusted win rate": "Beta-binomial posterior mean with a 10-game prior centered on your record with other champions in the same role and queue. The interval is the 95% credible interval.",
  "Win rate interval": "95% Wilson score interval.",
  "Checkpoint": "The latest recorded timeline snapshot at or before the minute, within 75 seconds. Never extends past the game's duration.",
  "Early deaths": "Deaths recorded in the timeline before 10:00. Only counted when the death timeline reconciles with the match total.",
  "Lane opponent": "The opponent with the same assigned position (teamPosition). Ambiguous when positions are missing or duplicated.",
  "Coverage": "Share of the compatibility components that have enough observations to be measured.",
  "Time dead": "Riot's totalTimeSpentDead for the match.",
  "Percentile": "Share of your comparable games with a lower value; ties count half.",
};

export function Info({ term, children }: { term?: string; children?: React.ReactNode }) {
  const text = children ?? (term ? DEFINITIONS[term] : null);
  if (!text) return null;
  return <span className="info" tabIndex={0} aria-label={typeof text === "string" ? text : undefined}>
    <svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.5" fill="none" stroke="currentColor" strokeWidth="1.3" /><path d="M8 7v4.2M8 4.8v.1" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
    <span className="tip" role="tooltip">{text}</span></span>;
}

export function Term({ name, children }: { name: string; children?: React.ReactNode }) {
  return <span className="term">{children ?? name}<Info term={name} /></span>;
}

/* -------------------------------------------------------------------------------------------- primitives */

export function Panel({ title, actions, children, className, flush, info }: {
  title?: React.ReactNode; actions?: React.ReactNode; children: React.ReactNode; className?: string; flush?: boolean; info?: string;
}) {
  return <section className={cls("panel", flush && "flush", className)}>
    {(title || actions) && <header className="panel-head"><h2>{title}{info && <Info>{info}</Info>}</h2>{actions && <div className="panel-actions">{actions}</div>}</header>}
    {children}</section>;
}

export function Loading({ label = "Loading…", rows = 3 }: { label?: string; rows?: number }) {
  return <div className="loading" role="status" aria-live="polite"><span className="sr">{label}</span>
    {Array.from({ length: rows }, (_, index) => <div key={index} className="skeleton" style={{ width: (92 - index * 13) + "%" }} />)}
    <small>{label}</small></div>;
}

export function Empty({ title = "Nothing to show", children, action }: { title?: string; children?: React.ReactNode; action?: React.ReactNode }) {
  return <div className="empty"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h10M4 17h7" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
    <strong>{title}</strong>{children && <p>{children}</p>}{action}</div>;
}

const STATES: Row = {
  unavailable: ["Not available when connected", "unavailable"], offline: ["Server offline", "offline"], unreachable: ["Server unreachable", "offline"],
  timeout: ["Server timed out", "offline"], dns: ["Server name not found", "offline"], tailscale_disconnected: ["Tailscale disconnected", "offline"],
  tls: ["Invalid server certificate", "offline"], signed_out: ["Signed out", "unauthorized"], session_expired: ["Session expired", "unauthorized"],
  session_revoked: ["Session ended", "unauthorized"], device_revoked: ["Device revoked", "unauthorized"], password_changed: ["Password changed", "unauthorized"],
  account_suspended: ["Account suspended", "unauthorized"], forbidden: ["No permission", "unauthorized"], password_change_required: ["Password change required", "unauthorized"],
  membership_removed: ["No longer a group member", "unauthorized"], not_found: ["Not available for this account", "missing"], no_data: ["No server data yet", "missing"],
  rate_limited: ["Too many requests", "busy"], busy: ["Server busy", "busy"],
};

/** Loading, empty, unauthorized, offline and unavailable states are visibly different (class and wording). */
export function Failure({ error, retry, kind }: { error: string; retry?: () => void; kind?: string }) {
  const conn = useConnection();
  const [title, family] = STATES[kind ?? ""] ?? ["Couldn’t load this view", "error"];
  const go = (path: string) => { location.hash = "#" + path; };
  return <div className={"failure state-" + family} role="alert" data-state={family} data-kind={kind ?? "error"}>
    <strong>{title}</strong><p>{error}</p>
    <div className="row-actions">
      {family === "offline" && <button onClick={() => connectionAction("reconnect").then(() => retry?.()).catch(() => undefined)}>Reconnect</button>}
      {family === "offline" && conn?.localArchive && <button className="ghost" onClick={() => connectionAction("standalone")}>Use standalone archive</button>}
      {family === "unauthorized" && !["forbidden", "membership_removed", "account_suspended"].includes(kind ?? "") && <button onClick={() => go("/connect")}>Sign in</button>}
      {family === "unavailable" && conn?.localArchive && <button className="ghost" onClick={() => connectionAction("standalone")}>Switch to standalone mode</button>}
      {(family === "error" || family === "busy" || family === "missing") && retry && <button onClick={retry}>Try again</button>}
    </div></div>;
}

export function Missing({ children = "Not recorded" }: { children?: React.ReactNode }) {
  return <span className="missing" title="This value is not present in the archived Riot data.">{children}</span>;
}

export function Async<T>({ state, children, label, empty }: {
  state: { data?: T; error?: string; kind?: string; busy: boolean; refresh(): void }; children: (data: T) => React.ReactNode; label?: string; empty?: (data: T) => boolean;
}) {
  if (state.error) return <Failure error={state.error} kind={state.kind} retry={state.refresh} />;
  if (state.data === undefined) return <Loading label={label} />;
  if (empty?.(state.data)) return <Empty />;
  return <>{children(state.data)}</>;
}

export function Tabs<T extends string>({ tabs, value, onChange, small }: { tabs: [T, React.ReactNode][]; value: T; onChange(value: T): void; small?: boolean }) {
  return <div className={cls("tabs", small && "small")} role="tablist">{tabs.map(([key, label]) =>
    <button key={key} role="tab" aria-selected={value === key} className={value === key ? "on" : ""} onClick={() => onChange(key)}>{label}</button>)}</div>;
}

export function Segmented<T extends string>({ options, value, onChange, label }: { options: [T, React.ReactNode][]; value: T; onChange(value: T): void; label?: string }) {
  return <div className="segmented" role="radiogroup" aria-label={label}>{options.map(([key, text]) =>
    <button key={key} role="radio" aria-checked={value === key} className={value === key ? "on" : ""} onClick={() => onChange(key)}>{text}</button>)}</div>;
}

export function Result({ won, remake }: { won?: boolean | null; remake?: boolean }) {
  if (remake) return <span className="result remake">Remake</span>;
  if (won == null) return <span className="result unknown">Unknown</span>;
  return <span className={cls("result", won ? "win" : "loss")}>{won ? "Victory" : "Defeat"}</span>;
}

export function Form({ games, onOpen }: { games: Row[]; onOpen?(id: string): void }) {
  if (!games?.length) return <Missing>No recent results</Missing>;
  return <span className="form" aria-label={"Recent form " + games.map(g => g.won ? "W" : "L").join("")}>
    {games.map(game => <button key={game.match_id} className={game.won ? "w" : "l"} title={(game.won ? "Win" : "Loss") + " · open match"}
      onClick={() => onOpen?.(game.match_id)}>{game.won ? "W" : "L"}</button>)}</span>;
}

export function Sample({ value, percent: asPercent, digits = 1 }: { value?: Row | null; percent?: boolean; digits?: number }) {
  const format = (v?: number | null) => asPercent ? pct(v, digits) : num(v, digits);
  if (!value || value.value == null) return <span className="sample"><Missing>—</Missing> <small>n={value?.n ?? 0}</small></span>;
  const interval = value.low != null && value.high != null ? format(value.low) + " – " + format(value.high) : "Interval needs at least five observations";
  return <span className="sample" title={"95% interval: " + interval}><b>{format(value.value)}</b> <small>n={value.n}</small></span>;
}

export function Bar({ value, max, tone = "accent", label }: { value?: number | null; max: number; tone?: string; label?: string }) {
  const width = value == null || !max ? 0 : Math.max(0, Math.min(1, value / max)) * 100;
  return <span className={"hbar " + tone} title={label}><i style={{ width: width + "%" }} /></span>;
}

export function Stat({ label, value, sub, term, tone }: { label: string; value: React.ReactNode; sub?: React.ReactNode; term?: string; tone?: string }) {
  return <div className={cls("stat", tone)}><span>{label}{term && <Info term={term} />}</span><strong>{value}</strong>{sub != null && <small>{sub}</small>}</div>;
}

export type Column<T> = { key: string; label: React.ReactNode; render(row: T): React.ReactNode; sort?(row: T): number | string | null | undefined; align?: "right" | "center"; width?: number | string; title?: string };

export function DataTable<T extends Row>({ columns, rows, initial, rowClass, onRow, empty = "No matching observations.", dense, max }: {
  columns: Column<T>[]; rows: T[]; initial?: [string, "asc" | "desc"]; rowClass?(row: T): string | undefined; onRow?(row: T): void; empty?: string; dense?: boolean; max?: number;
}) {
  const [sort, setSort] = useState<[string, "asc" | "desc"] | undefined>(initial);
  const sorted = useMemo(() => {
    if (!sort) return rows;
    const column = columns.find(c => c.key === sort[0]);
    if (!column?.sort) return rows;
    const direction = sort[1] === "asc" ? 1 : -1;
    return [...rows].sort((a, b) => {
      const left = column.sort!(a), right = column.sort!(b);
      if (left == null && right == null) return 0;
      if (left == null) return 1;
      if (right == null) return -1;
      return (left < right ? -1 : left > right ? 1 : 0) * direction;
    });
  }, [rows, sort, columns]);
  if (!rows.length) return <Empty title={empty} />;
  const visible = max ? sorted.slice(0, max) : sorted;
  return <div className="table-scroll"><table className={cls("data", dense && "dense")}>
    <thead><tr>{columns.map(column => <th key={column.key} style={{ width: column.width, textAlign: column.align }} title={column.title}
      aria-sort={sort?.[0] === column.key ? (sort[1] === "asc" ? "ascending" : "descending") : undefined}>
      {column.sort ? <button className="th-sort" onClick={() => setSort(previous => previous?.[0] === column.key
        ? [column.key, previous[1] === "desc" ? "asc" : "desc"] : [column.key, "desc"])}>{column.label}
        <i aria-hidden="true">{sort?.[0] === column.key ? (sort[1] === "desc" ? "▾" : "▴") : "↕"}</i></button> : column.label}</th>)}</tr></thead>
    <tbody>{visible.map((row, index) => <tr key={(row.match_id ?? row.key ?? "") + ":" + index} className={cls(rowClass?.(row), onRow && "clickable")}
      onClick={onRow ? () => onRow(row) : undefined}>
      {columns.map(column => <td key={column.key} style={{ textAlign: column.align }}>{column.render(row)}</td>)}</tr>)}</tbody></table></div>;
}

export function Toast({ message, onClose }: { message: string; onClose(): void }) {
  useEffect(() => { const id = setTimeout(onClose, 4200); return () => clearTimeout(id); }, [message]);
  return <div className="toast" role="status">{message}<button className="ghost" onClick={onClose} aria-label="Dismiss">×</button></div>;
}

export const ToastContext = createContext<(message: string) => void>(() => undefined);
export const useToast = () => useContext(ToastContext);
