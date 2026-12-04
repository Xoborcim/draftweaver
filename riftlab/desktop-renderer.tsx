import React, { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ChampIcon, champLabel } from "./ui/assets";
import {
  type Connection, ConnectionContext, DataVersion, EMPTY_FILTERS, GlobalFilters, Loading, Row, ROLES, Toast, ToastContext, WorkspaceContext, api, cls, dateText, invalidate,
  queueName, useData, useDebounced, useWorkspaceState,
} from "./ui/core";
import { ConnectionBadge, ConnectionBanner, ContextSelectors } from "./ui/connection";
import { Link, RouterProvider, routes, useRouter } from "./ui/router";
import "./ui/styles.css";

const MatchesPage = lazy(() => import("./ui/pages/matches").then(m => ({ default: m.MatchesPage })));
const MatchPage = lazy(() => import("./ui/pages/match").then(m => ({ default: m.MatchPage })));
const ChampionPage = lazy(() => import("./ui/pages/profiles").then(m => ({ default: m.ChampionPage })));
const PlayerPage = lazy(() => import("./ui/pages/profiles").then(m => ({ default: m.PlayerPage })));
const Misc = { Champions: lazy(() => import("./ui/pages/misc").then(m => ({ default: m.ChampionsPage }))),
  Players: lazy(() => import("./ui/pages/misc").then(m => ({ default: m.PlayersPage }))),
  Records: lazy(() => import("./ui/pages/misc").then(m => ({ default: m.RecordsPage }))),
  Activity: lazy(() => import("./ui/pages/misc").then(m => ({ default: m.ActivityPage }))),
  Bookmarks: lazy(() => import("./ui/pages/misc").then(m => ({ default: m.BookmarksPage }))),
  Compare: lazy(() => import("./ui/pages/misc").then(m => ({ default: m.ComparePage }))) };
const Live = { Page: lazy(() => import("./ui/pages/live").then(m => ({ default: m.LivePage }))),
  Report: lazy(() => import("./ui/pages/live").then(m => ({ default: m.LiveReportPage }))) };
const Labs = { Duo: lazy(() => import("./ui/pages/labs").then(m => ({ default: m.DuoPage }))), Team: lazy(() => import("./ui/pages/labs").then(m => ({ default: m.TeamPage }))) };
const Home = { Overview: lazy(() => import("./ui/pages/home").then(m => ({ default: m.OverviewPage }))),
  Analytics: lazy(() => import("./ui/pages/home").then(m => ({ default: m.AnalyticsPage }))),
  Training: lazy(() => import("./ui/pages/home").then(m => ({ default: m.TrainingPage }))),
  Overlay: lazy(() => import("./ui/pages/home").then(m => ({ default: m.OverlayPage }))),
  Sync: lazy(() => import("./ui/pages/home").then(m => ({ default: m.SyncPage }))),
  Settings: lazy(() => import("./ui/pages/home").then(m => ({ default: m.SettingsPage }))) };

const Connect = { Page: lazy(() => import("./ui/pages/connect").then(m => ({ default: m.ConnectPage }))),
  Account: lazy(() => import("./ui/pages/connect").then(m => ({ default: m.AccountPage }))),
  Admin: lazy(() => import("./ui/pages/connect").then(m => ({ default: m.AdminPage }))),
  DataSync: lazy(() => import("./ui/pages/datasync").then(m => ({ default: m.DataSyncPage }))) };
const CommunityPages = { List: lazy(() => import("./ui/pages/community").then(m => ({ default: m.CommunityPage }))),
  Member: lazy(() => import("./ui/pages/community").then(m => ({ default: m.MemberPage }))) };
const DraftPage = lazy(() => import("./ui/pages/draft").then(m => ({ default: m.DraftPage })));
const ReviewPage = lazy(() => import("./ui/pages/review").then(m => ({ default: m.ReviewPage })));

const ICON: Row = {
  connection: "M5 12a7 7 0 0114 0M8.5 12a3.5 3.5 0 017 0M12 12v8M8 20h8", account: "M12 12a4 4 0 100-8 4 4 0 000 8zM4 21v-1a7 7 0 0114 0v1",
  admin: "M12 3l8 4v6c0 4-3.5 7-8 8-4.5-1-8-4-8-8V7zM9 12l2 2 4-4",
  draft: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM15 15l4 4M19 15l-4 4",
  community: "M8 11a4 4 0 100-8 4 4 0 000 8zM2 21v-1a6 6 0 0112 0v1M17 11a3 3 0 100-6M22 21v-1a5 5 0 00-4-4.9M12 21h10",
  overview: "M3 11l9-7 9 7v9a1 1 0 01-1 1h-5v-6H9v6H4a1 1 0 01-1-1z", matches: "M4 6h16M4 12h16M4 18h16",
  analytics: "M4 19V9M10 19V5M16 19v-7M22 19H2", champions: "M12 3l3 6 6 .8-4.5 4.3 1 6.2L12 17l-5.5 3.3 1-6.2L3 9.8 9 9z",
  players: "M8 11a4 4 0 100-8 4 4 0 000 8zM2 21v-1a6 6 0 0112 0v1M17 11a3 3 0 100-6M22 21v-1a5 5 0 00-4-4.9",
  duo: "M7 12a4 4 0 100-8 4 4 0 000 8zm10 0a4 4 0 100-8 4 4 0 000 8zM3 21a5 5 0 0110 0m-2 0a5 5 0 0110 0",
  team: "M12 3l8 4v6c0 4-3.5 7-8 8-4.5-1-8-4-8-8V7z", training: "M12 21a9 9 0 100-18 9 9 0 000 18zm0-5a4 4 0 100-8 4 4 0 000 8zm0-3a1 1 0 100-2",
  records: "M8 21h8M12 17v4M6 4h12v4a6 6 0 01-12 0zM6 6H3a3 3 0 003 4M18 6h3a3 3 0 01-3 4", activity: "M3 5h18v16H3zM3 9h18M8 3v4M16 3v4",
  bookmarks: "M6 3h12v18l-6-4-6 4z", compare: "M8 3v18M16 3v18M3 8h5M16 16h5", overlay: "M3 5h18v12H3zM8 21h8",
  live: "M12 12m-2.5 0a2.5 2.5 0 105 0 2.5 2.5 0 10-5 0M7.8 7.8a6 6 0 000 8.4M16.2 7.8a6 6 0 010 8.4M5 5a10 10 0 000 14M19 5a10 10 0 010 14",
  sync: "M20 12a8 8 0 01-14 5.3M4 12A8 8 0 0118 6.7M18 3v4h-4M6 21v-4h4", settings: "M12 15a3 3 0 100-6 3 3 0 000 6zM19.4 15a1.6 1.6 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.6 1.6 0 00-2.7 1.1V21a2 2 0 01-4 0v-.1a1.6 1.6 0 00-2.7-1.1l-.1.1a2 2 0 11-2.8-2.8l.1-.1A1.6 1.6 0 003 15.4H3a2 2 0 010-4h.1a1.6 1.6 0 001.1-2.7l-.1-.1a2 2 0 112.8-2.8l.1.1A1.6 1.6 0 009.7 4.6V4a2 2 0 014 0v.1a1.6 1.6 0 002.7 1.1l.1-.1a2 2 0 112.8 2.8l-.1.1a1.6 1.6 0 001.1 2.7H21a2 2 0 010 4h-.1a1.6 1.6 0 00-1.5 1.3z",
};
const NAV: { section?: string; items: [string, string, string][] }[] = [
  { items: [["overview", "Overview", "/overview"], ["matches", "Match history", "/matches"], ["analytics", "Analytics", "/analytics/career"],
    ["champions", "Champions", "/champions"], ["players", "Players", "/players"]] },
  { section: "Group", items: [["community", "Community", "/community"]] },
  { section: "Labs", items: [["draft", "Draft Buddy", "/draft"], ["duo", "Duo Lab", "/duo"], ["team", "Team Lab", "/team"], ["training", "Training", "/training"]] },
  { section: "Library", items: [["records", "Personal records", "/records"], ["activity", "Activity", "/activity"], ["bookmarks", "Bookmarks", "/bookmarks"], ["compare", "Compare", "/compare"]] },
  { section: "System", items: [["live", "Live & overlay", "/live"], ["sync", "Data sync", "/sync"], ["settings", "Settings", "/settings"]] },
  { section: "Server", items: [["connection", "Connection", "/connect"], ["account", "Account", "/account"], ["admin", "Administration", "/admin"]] },
];
const FLAT = NAV.flatMap(group => group.items);
const Icon = ({ name, size = 18 }: { name: string; size?: number }) => <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true"
  fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={ICON[name]} /></svg>;

function Sidebar({ collapsed, toggle, settings }: { collapsed: boolean; toggle(): void; settings?: Row }) {
  const { location } = useRouter();
  const connection = React.useContext(ConnectionContext);
  const isConnected = connection?.mode === "connected";
  const visible = (to: string) => to !== "/admin" || (isConnected && connection?.role === "admin");
  const active = (to: string) => location.path === to || location.path.startsWith(to.split("/").slice(0, 2).join("/") + "/") || (to === "/matches" && location.path.startsWith("/match/"))
    || (to === "/champions" && location.path.startsWith("/champion/")) || (to === "/players" && location.path.startsWith("/player/"));
  return <aside className={cls("sidebar", collapsed && "collapsed")}>
    <div className="brand"><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 2l9 5v10l-9 5-9-5V7z" fill="none" stroke="currentColor" strokeWidth="1.8" /><path d="M12 7l4.5 2.5v5L12 17l-4.5-2.5v-5z" fill="currentColor" opacity=".55" /></svg>
      {!collapsed && <span>Draftweaver</span>}<button className="collapse" onClick={toggle} title={(collapsed ? "Expand" : "Collapse") + " sidebar (Ctrl+B)"} aria-label="Toggle sidebar">{collapsed ? "»" : "«"}</button></div>
    <nav>{NAV.map((group, index) => <div key={index} className="nav-group">{group.section && !collapsed && <span className="nav-section">{group.section}</span>}
      {group.items.filter(([, , to]) => visible(to)).map(([icon, label, to]) => <Link key={to} to={to} className={cls("nav-item", active(to) && "active")} title={collapsed ? label : undefined}>
        <Icon name={icon} /><span>{label}</span></Link>)}</div>)}</nav>
    {isConnected && connection ? <ContextSelectors connection={connection} collapsed={collapsed} /> :
    <div className="account" title={settings?.database}><div className="avatar">{settings?.riot_id?.slice(0, 2) ?? "RL"}</div>
      {!collapsed && <div><strong>{settings?.riot_id ?? "Draftweaver"}</strong><small>{settings?.found ? "Local archive connected" : "Archive unavailable"}</small></div>}</div>}
  </aside>;
}

function SyncPill({ sync }: { sync?: Row }) {
  if (!sync) return null;
  const running = ["running", "cancelling"].includes(sync.state);
  return <Link to="/sync" className={cls("sync-pill", sync.state)} title={sync.message}><i />{running ? "Syncing…" : sync.state === "completed" ? "Synced" : sync.state === "idle" ? "Idle" : sync.state}</Link>;
}

function FilterBar({ filters, setFilters }: { filters: GlobalFilters; setFilters(f: GlobalFilters): void }) {
  const [champion, setChampion] = useState(filters.champion), [patch, setPatch] = useState(filters.patch);
  useEffect(() => { setChampion(filters.champion); setPatch(filters.patch); }, [filters.champion, filters.patch]);
  const debouncedChampion = useDebounced(champion, 450), debouncedPatch = useDebounced(patch, 450);
  useEffect(() => { if (debouncedChampion !== filters.champion || debouncedPatch !== filters.patch) setFilters({ ...filters, champion: debouncedChampion, patch: debouncedPatch }); }, [debouncedChampion, debouncedPatch]);
  const dirty = JSON.stringify(filters) !== JSON.stringify(EMPTY_FILTERS);
  return <div className="global-filters" aria-label="Global filters">
    <span className="gf-label" title="These filters persist between sessions and apply to Overview, Analytics and Champions.">Global filters</span>
    <select aria-label="Queue" value={filters.queue} onChange={e => setFilters({ ...filters, queue: e.target.value })}><option value="">All queues</option>
      {[420, 440, 400, 490, 450].map(q => <option key={q} value={q}>{queueName(q)}</option>)}</select>
    <select aria-label="Role" value={filters.role} onChange={e => setFilters({ ...filters, role: e.target.value })}><option value="">All roles</option>
      {Object.keys(ROLES).map(k => <option key={k} value={k}>{ROLES[k]}</option>)}</select>
    <input aria-label="Champion" value={champion} onChange={e => setChampion(e.target.value)} placeholder="Champion" />
    <input aria-label="Patch" value={patch} onChange={e => setPatch(e.target.value)} placeholder="Patch" style={{ width: 80 }} />
    <label className="date">From <input type="date" value={filters.from} onChange={e => setFilters({ ...filters, from: e.target.value })} /></label>
    <label className="date">To <input type="date" value={filters.to} onChange={e => setFilters({ ...filters, to: e.target.value })} /></label>
    {dirty && <button className="ghost small" onClick={() => setFilters(EMPTY_FILTERS)}>Reset</button>}
  </div>;
}

function Palette({ close }: { close(): void }) {
  const { go } = useRouter();
  const [text, setText] = useState(""), [index, setIndex] = useState(0);
  const debounced = useDebounced(text.trim(), 180);
  const results = useData<Row>(debounced ? "/search?q=" + encodeURIComponent(debounced) : null, { keep: true });
  const pages = FLAT.filter(([, label]) => !text || label.toLowerCase().includes(text.toLowerCase())).slice(0, text ? 4 : 8);
  const items: { key: string; label: React.ReactNode; sub?: string; to: string; icon?: React.ReactNode }[] = [
    ...pages.map(([icon, label, to]) => ({ key: "p" + to, label, sub: "Page", to, icon: <Icon name={icon} /> })),
    ...(debounced && results.data ? [
      ...results.data.champions.map((c: Row) => ({ key: "c" + c.champion_name, label: champLabel(c.champion_name), sub: c.games ? c.games + " games" : "Champion", to: routes.champion(c.champion_name), icon: <ChampIcon name={c.champion_name} size={22} link={false} /> })),
      ...results.data.players.map((p: Row) => ({ key: "u" + p.player_key, label: p.riot_id ?? "Player", sub: `${p.games} shared · ${p.with_games} together`, to: routes.player(p.player_key), icon: <span className="avatar-sm">{(p.riot_id ?? "?").slice(0, 2)}</span> })),
      ...results.data.matches.map((m: Row) => ({ key: "m" + m.match_id, label: `${champLabel(m.champion_name)} ${m.kills}/${m.deaths}/${m.assists}`, sub: `${m.won ? "Win" : "Loss"} · ${dateText(m.started_ms)} · ${m.match_id}`, to: routes.match(m.match_id), icon: <ChampIcon id={m.champion_id} name={m.champion_name} version={m.game_version} size={22} link={false} /> })),
    ] : []),
  ];
  useEffect(() => setIndex(0), [debounced, text.length === 0]);
  const choose = (to: string) => { close(); go(to); };
  return <div className="palette-backdrop" onMouseDown={close}><div className="palette" role="dialog" aria-label="Search" onMouseDown={e => e.stopPropagation()}>
    <input autoFocus value={text} onChange={e => setText(e.target.value)} placeholder="Search champions, players, matches or pages…"
      onKeyDown={e => { if (e.key === "Escape") close(); if (e.key === "ArrowDown") { e.preventDefault(); setIndex(i => Math.min(items.length - 1, i + 1)); }
        if (e.key === "ArrowUp") { e.preventDefault(); setIndex(i => Math.max(0, i - 1)); } if (e.key === "Enter" && items[index]) choose(items[index].to); }} />
    <div className="palette-list">{items.map((item, i) => <button key={item.key} className={cls("palette-item", i === index && "on")} onMouseEnter={() => setIndex(i)} onClick={() => choose(item.to)}>
      {item.icon}<span>{item.label}</span><small>{item.sub}</small></button>)}
      {debounced && results.busy && <div className="palette-empty">Searching…</div>}
      {debounced && !results.busy && items.length === 0 && <div className="palette-empty">No results for “{debounced}”.</div>}</div>
    <div className="palette-foot"><kbd>↑</kbd><kbd>↓</kbd> navigate · <kbd>Enter</kbd> open · <kbd>Esc</kbd> close</div>
  </div></div>;
}

const SHORTCUTS = [["Ctrl K or /", "Global search"], ["Alt ← / Alt →", "Back / forward (mouse buttons 4 and 5 also work)"], ["Ctrl B", "Collapse sidebar"],
  ["G then O / M / A / C / P / D / T / R", "Overview, Matches, Analytics, Champions, Players, Duo, Team, Records"],
  ["1 – 7", "Switch match tabs"], ["[ and ]", "Newer / older match"], ["?", "This help"]];

function Shell() {
  const router = useRouter();
  const { location, go, back, forward, canBack, canForward, crumbs } = router;
  const workspace = (React.useContext(WorkspaceContext));
  const settings = useData<Row>("/settings");
  const [palette, setPalette] = useState(false), [help, setHelp] = useState(false);
  const collapsed = !!workspace.preferences.sidebar_collapsed;
  const filters: GlobalFilters = { ...EMPTY_FILTERS, ...(workspace.preferences.global_filters ?? {}) };
  const setFilters = (value: GlobalFilters) => workspace.setPreference("global_filters", value);
  const sync = (React.useContext(SyncContext));
  const connection = React.useContext(ConnectionContext);
  const isConnected = connection?.mode === "connected";
  useEffect(() => {
    let leader = false, timer: any;
    const keys = (event: KeyboardEvent) => {
      const typing = (event.target as HTMLElement)?.closest("input,textarea,select");
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPalette(true); return; }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "b") { event.preventDefault(); workspace.setPreference("sidebar_collapsed", !collapsed); return; }
      if (event.altKey && event.key === "ArrowLeft") { event.preventDefault(); back(); return; }
      if (event.altKey && event.key === "ArrowRight") { event.preventDefault(); forward(); return; }
      if (typing || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "/") { event.preventDefault(); setPalette(true); }
      else if (event.key === "?") setHelp(h => !h);
      else if (event.key === "Escape") { setHelp(false); setPalette(false); }
      else if (leader) {
        const target: Row = { b: "/draft", u: "/community", l: "/live", o: "/overview", m: "/matches", a: "/analytics/career", c: "/champions", p: "/players", d: "/duo", t: "/team", r: "/records", s: "/sync" };
        if (target[event.key.toLowerCase()]) go(target[event.key.toLowerCase()]);
        leader = false;
      } else if (event.key.toLowerCase() === "g") { leader = true; clearTimeout(timer); timer = setTimeout(() => leader = false, 1200); }
    };
    const mouse = (event: MouseEvent) => { if (event.button === 3) { event.preventDefault(); back(); } if (event.button === 4) { event.preventDefault(); forward(); } };
    window.addEventListener("keydown", keys);
    window.addEventListener("mouseup", mouse);
    return () => { window.removeEventListener("keydown", keys); window.removeEventListener("mouseup", mouse); };
  }, [collapsed, back, forward, go]);
  useEffect(() => window.riftlab.onNavigate?.(to => { if (/^\/review\/[A-Za-z0-9_]+$/.test(to)) go(to); }), [go]);
  const path = location.path;
  const section = FLAT.find(([, , to]) => path === to || path.startsWith(to.split("/").slice(0, 2).join("/") + "/"));
  const showFilters = path === "/overview" || path.startsWith("/analytics") || path === "/champions";
  const page = (() => {
    const [, first, second] = path.split("/");
    if (connection?.mode === "unset" && first !== "connect" && first !== "settings") return <Connect.Page />;  // first launch
    const id = second ? decodeURIComponent(second) : "";
    switch (first) {
      case "overview": return <Home.Overview filters={filters} />;
      case "matches": return <MatchesPage />;
      case "match": return <MatchPage key={id} id={id} />;
      case "analytics": return <Home.Analytics filters={filters} section={second || "career"} />;
      case "champions": return <Misc.Champions filters={filters} />;
      case "champion": return <ChampionPage key={id} name={id} />;
      case "players": return <Misc.Players />;
      case "player": return <PlayerPage key={id} playerKey={id} />;
      case "duo": return <Labs.Duo />;
      case "team": return <Labs.Team />;
      case "training": return <Home.Training />;
      case "records": return <Misc.Records />;
      case "activity": return <Misc.Activity />;
      case "bookmarks": return <Misc.Bookmarks />;
      case "compare": return <Misc.Compare />;
      case "overlay": return <Live.Page />;
      case "live": return second === "session" ? <Live.Report key={path} id={decodeURIComponent(path.split("/")[3] ?? "")} /> : <Live.Page />;
      case "sync": return isConnected ? <Connect.DataSync /> : <Home.Sync sync={sync} />;
      case "review": return <ReviewPage key={id} id={id} />;
      case "draft": return <DraftPage />;
      case "community": return <CommunityPages.List />;
      case "member": return <CommunityPages.Member key={id} id={id} />;
      case "connect": return <Connect.Page />;
      case "account": return <Connect.Account />;
      case "admin": return <Connect.Admin />;
      case "settings": return <Home.Settings />;
      default: return <div className="empty"><strong>Page not found</strong><button onClick={() => go("/overview")}>Go to overview</button></div>;
    }
  })();
  return <div className={cls("shell", collapsed && "nav-collapsed", workspace.preferences.density === "compact" && "density-compact")}>
    <Sidebar collapsed={collapsed} toggle={() => workspace.setPreference("sidebar_collapsed", !collapsed)} settings={settings.data} />
    <div className="main">
      <header className="topbar">
        <div className="history-nav"><button className="ghost icon" disabled={!canBack} onClick={back} title="Back (Alt+←)" aria-label="Back">‹</button>
          <button className="ghost icon" disabled={!canForward} onClick={forward} title="Forward (Alt+→)" aria-label="Forward">›</button></div>
        <nav className="crumbs" aria-label="Breadcrumb">{crumbs.length ? crumbs.map((crumb, i) => <React.Fragment key={i}>{i > 0 && <span className="sep">/</span>}
          {crumb.to && i < crumbs.length - 1 ? <Link to={crumb.to}>{crumb.label}</Link> : <span className="current">{crumb.label}</span>}</React.Fragment>)
          : <span className="current">{section?.[1] ?? "Draftweaver"}</span>}</nav>
        <button className="search-trigger" onClick={() => setPalette(true)}><svg viewBox="0 0 20 20" width="15" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M13 13l4 4" stroke="currentColor" strokeWidth="1.6" /></svg>
          Search<kbd>Ctrl K</kbd></button>
        <ConnectionBadge connection={connection} />
        {!isConnected && <SyncPill sync={sync} />}
        <button className="ghost icon" onClick={() => setHelp(true)} title="Keyboard shortcuts (?)" aria-label="Keyboard shortcuts">?</button>
      </header>
      <ConnectionBanner connection={connection} />
      {showFilters && <FilterBar filters={filters} setFilters={setFilters} />}
      <main id="content"><Suspense fallback={<Loading label="Loading view…" />}>{page}</Suspense></main>
    </div>
    {palette && <Palette close={() => setPalette(false)} />}
    {help && <div className="palette-backdrop" onMouseDown={() => setHelp(false)}><div className="palette help" role="dialog" aria-label="Keyboard shortcuts" onMouseDown={e => e.stopPropagation()}>
      <h2>Keyboard shortcuts</h2><dl>{SHORTCUTS.map(([k, v]) => <React.Fragment key={k}><dt><kbd>{k}</kbd></dt><dd>{v}</dd></React.Fragment>)}</dl>
      <button onClick={() => setHelp(false)}>Close</button></div></div>}
  </div>;
}

const SyncContext = React.createContext<Row | undefined>(undefined);

function App() {
  const workspace = useWorkspaceState();
  const [version, setVersion] = useState(0);
  const [sync, setSync] = useState<Row>();
  const [toast, setToast] = useState<string | null>(null);
  const generation = useRef<number | null>(null);
  const scroller = useRef<HTMLElement | null>(null);
  const [connection, setConnection] = useState<Connection | null>(null);
  const identity = useRef<number | null>(null);
  useEffect(() => {
    let live = true;
    const apply = (state: Connection | null) => {
      if (!live || !state) return;
      // A new generation means another server, user, group, account or mode: drop everything loaded so far so no
      // data of the previous context can be shown under the new one.
      if (identity.current !== null && identity.current !== state.generation) { invalidate("/"); setVersion(v => v + 1); }
      identity.current = state.generation;
      setConnection(state);
    };
    const unsubscribe = window.riftlab.onConnection(apply);
    // A completed game was imported by the server: refresh views. The desktop shows its own notification (or nothing,
    // per the post-game preferences); this toast is only for when the window is already in front.
    const unsubscribePostGame = window.riftlab.onPostGame?.(event => {
      if (event?.kind !== "ready") return;
      invalidate("/"); setVersion(v => v + 1);
      setToast("Your last game is ready to review.");
    }) ?? (() => undefined);
    window.riftlab.connection().then(apply).catch(() => undefined);
    return () => { live = false; unsubscribe(); unsubscribePostGame(); };
  }, []);
  useEffect(() => { scroller.current = document.getElementById("content"); });
  useEffect(() => {
    let live = true, timer: any;
    const poll = async () => {
      try {
        const state = await api("/sync");
        if (!live) return;
        setSync(state);
        if (generation.current != null && state.generation !== generation.current) {
          invalidate("/"); setVersion(v => v + 1); setToast("Synchronization finished — views refreshed with new matches.");
        }
        generation.current = state.generation ?? 0;
        timer = setTimeout(poll, ["running", "cancelling"].includes(state.state) ? 2500 : 12000);
      } catch { if (live) timer = setTimeout(poll, 15000); }
    };
    poll();
    return () => { live = false; clearTimeout(timer); };
  }, []);
  return <ToastContext.Provider value={setToast}><ConnectionContext.Provider value={connection}><WorkspaceContext.Provider value={workspace}><DataVersion.Provider value={version}>
    <SyncContext.Provider value={sync}>
      <RouterProvider scroller={{ get current() { return document.getElementById("content"); } } as any}><Shell /></RouterProvider>
      {toast && <Toast message={toast} onClose={() => setToast(null)} />}
    </SyncContext.Provider></DataVersion.Provider></WorkspaceContext.Provider></ConnectionContext.Provider></ToastContext.Provider>;
}

createRoot(document.getElementById("root")!).render(<App />);
