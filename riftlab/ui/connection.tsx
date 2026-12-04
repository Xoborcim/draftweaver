/** Connection widgets for the shell: status badge, data-source indicator, last refresh, group and account selectors,
 * and the offline / signed-out banner. All connection state comes from the main process (no tokens ever reach the
 * renderer); actions go through the narrow connection-action IPC. */

import React, { useEffect, useState } from "react";
import { type Connection, ago, cls, connectionAction, dateTime } from "./core";
import { Link } from "./router";

export const statusText = (c: Connection | null) => {
  if (!c || c.mode === "unset") return "Not set up";
  if (c.mode === "standalone") return "Standalone";
  return ({ online: "Connected", connecting: "Connecting…", offline: "Server offline", signed_out: "Signed out", idle: "Idle" } as Record<string, string>)[c.status] ?? c.status;
};

/** Ticks once in a while so "x min ago" and the stale label stay truthful without any data request. */
export function useNow(ms = 30000) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(timer); }, [ms]);
  return now;
}

const STALE_MS = 10 * 60 * 1000;

/** Topbar badge: where the data comes from, whether it is current, and when it was last refreshed. */
export function ConnectionBadge({ connection }: { connection: Connection | null }) {
  const now = useNow();
  const c = connection;
  const mode = c?.mode ?? "unset";
  const state = mode === "connected" ? c!.status : mode;
  const stale = mode === "connected" && c!.status !== "online" && c!.lastRefresh != null;
  const old = mode === "connected" && c!.lastRefresh != null && now - c!.lastRefresh > STALE_MS;
  const source = mode === "connected" ? (c!.selection ? `Server · ${c!.selection.riotId}` : "Server") : mode === "standalone" ? "Local archive" : "Not set up";
  const title = mode === "connected"
    ? `Data source: ${c!.server?.origin ?? "server"}${c!.server?.insecureLoopback ? " (loopback, unencrypted — tunnel or development only)" : ""}\n`
      + `Last refresh: ${c!.lastRefresh ? dateTime(c!.lastRefresh) : "never"}`
    : mode === "standalone" ? "Data source: the SQLite archive on this PC" : "Choose standalone or connected mode";
  return <Link to="/connect" className={cls("conn-badge", "conn-" + state, stale && "stale")} title={title} data-testid="connection-badge" data-state={state} data-source={mode === "connected" ? "server" : mode === "standalone" ? "local" : "unset"}>
    <i aria-hidden="true" /><span className="conn-status">{statusText(c)}</span>
    <span className="conn-source">{source}</span>
    {mode === "connected" && <span className={cls("conn-refresh", (stale || old) && "stale")} data-testid="last-refresh">
      {c!.lastRefresh ? (stale ? "Stale · " : "") + "updated " + ago(c!.lastRefresh) : "not loaded yet"}</span>}
  </Link>;
}

/** Banner under the topbar while connected but not online: says plainly that nothing shown is current. */
export function ConnectionBanner({ connection }: { connection: Connection | null }) {
  const now = useNow(1000);
  const c = connection;
  if (!c || c.mode !== "connected") return null;
  const notice = c.notice;
  if (c.status === "online" && !notice && !c.user?.password_change_required) return null;
  if (c.status === "online" && c.user?.password_change_required) {
    return <div className="conn-banner warn" role="status" data-testid="connection-banner" data-kind="password_change_required">
      <strong>Password change required.</strong> Your administrator requires a new password before you can see group data.
      <Link to="/account" className="button small">Change password</Link></div>;
  }
  if (c.status === "online" && notice) {
    return <div className="conn-banner warn" role="status" data-testid="connection-banner" data-kind={notice.kind}>
      <strong>{notice.title}.</strong> {notice.detail}</div>;
  }
  if (c.status === "connecting") return <div className="conn-banner info" role="status" data-testid="connection-banner" data-kind="connecting">Connecting to {c.server?.origin}…</div>;
  if (c.status === "signed_out") {
    return <div className="conn-banner warn" role="status" data-testid="connection-banner" data-kind={notice?.kind ?? "signed_out"}>
      <strong>{notice?.title ?? "Signed out"}.</strong> {notice?.detail ?? "Sign in to see your group's data."}
      <Link to="/connect" className="button small">Sign in</Link>
      {c.localArchive && <button className="ghost small" onClick={() => connectionAction("standalone")}>Use standalone archive</button>}</div>;
  }
  const error = c.lastError;
  const wait = c.reconnect ? Math.max(0, Math.ceil((c.reconnect.at - now) / 1000)) : null;
  return <div className="conn-banner offline" role="status" data-testid="connection-banner" data-kind={error?.kind ?? "offline"}>
    <strong>{error?.title ?? "Server offline"}.</strong> {error?.detail}
    {c.lastRefresh ? <> Nothing on screen is current; the last successful refresh was {ago(c.lastRefresh)}.</> : null}
    {wait != null ? <span className="fine"> Retrying in {wait}s (attempt {c.reconnect!.attempt} of {c.reconnect!.of}).</span>
      : <span className="fine"> Automatic retries stopped.</span>}
    <button className="small" onClick={() => connectionAction("reconnect")} data-testid="banner-reconnect">Reconnect now</button>
    {c.localArchive && <button className="ghost small" onClick={() => connectionAction("standalone")} data-testid="banner-standalone">Use standalone archive</button>}
  </div>;
}

/** Sidebar footer in connected mode: group and viewed-account selectors (only accounts the server authorizes). */
export function ContextSelectors({ connection, collapsed }: { connection: Connection; collapsed: boolean }) {
  const [busy, setBusy] = useState(false);
  const c = connection;
  const tracked = c.accounts.filter(a => a.status === "tracked");
  const run = (work: Promise<unknown>) => { setBusy(true); work.catch(() => undefined).finally(() => setBusy(false)); };
  if (collapsed) return <Link to="/account" className="account" title={c.selection?.riotId ?? "Account"}><div className="avatar">{(c.selection?.riotId ?? c.user?.display_name ?? "RL").slice(0, 2)}</div></Link>;
  return <div className="context-select" data-testid="context-selectors">
    <Link to="/account" className="who"><div className="avatar">{(c.user?.display_name ?? "?").slice(0, 2)}</div>
      <div><strong data-testid="user-name">{c.user?.display_name ?? "Not signed in"}</strong><small>{c.user ? `@${c.user.username}${c.role ? " · " + c.role : ""}` : statusText(c)}</small></div></Link>
    {c.groups.length > 1 && <label className="field"><span>Group</span>
      <select data-testid="group-select" disabled={busy} value={c.selection?.group ?? c.groups[0]?.id ?? ""} onChange={e => run(connectionAction("select", { group: e.target.value }))}>
        {c.groups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}</select></label>}
    {c.groups.length === 1 && <small className="fine" data-testid="group-name">Group: {c.groups[0].name}</small>}
    {c.user && <label className="field"><span>Viewing</span>
      <select data-testid="account-select" disabled={busy || !tracked.length} value={c.selection?.account ?? ""}
        onChange={e => run(connectionAction("select", { group: c.selection?.group ?? c.groups[0]?.id, account: e.target.value }))}>
        {!tracked.length && <option value="">No tracked accounts</option>}
        {tracked.map(a => <option key={a.id} value={a.id}>{a.riot_id}</option>)}</select></label>}
  </div>;
}
