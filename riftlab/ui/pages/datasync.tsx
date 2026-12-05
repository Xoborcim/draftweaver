import React, { useEffect, useState } from "react";
import { DataTable, Empty, Panel, Row, ago, cls, int, nice, useConnection, useToast, remote } from "../core";
import { useCrumbs, useRouter } from "../router";
import { Diagnostic, RemoteBlock, useAction, useRemote, when } from "./connect";

/* Connected-mode Data Sync (M5). Collection runs on the server's worker; this PC only asks for refreshes of accounts the
   server lets the signed-in user see and shows the server's own state. Every number on this page is a count the server
   reported: there are no estimated percentages or completion times. */

const STATE_TEXT: Row = {
  never: "Not synchronized yet", idle: "Up to date", queued: "Queued", running: "Synchronizing", waiting: "Waiting for Riot",
  retrying: "Retrying after a failure", failed: "Failed", disabled: "Disabled for this account",
};
const STATE_TONE: Row = { idle: "green", running: "blue", queued: "soft", waiting: "gold", retrying: "gold", failed: "red", never: "soft", disabled: "soft" };
const KIND_TEXT: Row = {
  refresh: "Refresh", recent: "Refresh", periodic: "Periodic refresh", post_game: "Completed game", backfill: "Backfill",
  timelines: "Missing timelines", analytics: "Analytics update",
};
const REQUEST_TEXT: Row = {
  queued: "Queued", running: "Running", waiting_for_riot: "Waiting for Riot", retrying: "Retrying", done: "Done", failed: "Failed", cancelled: "Cancelled",
};
const MODE_TEXT: Row = {
  disabled: "Automatic collection is off on this server. Matches already on the server stay available.",
  mock: "This server collects from a simulated Riot service (staging). No real Riot requests are made.",
  live: "This server collects from Riot with its own key. This PC never calls Riot in connected mode.",
};

export function DataSyncPage() {
  const c = useConnection();
  useCrumbs([{ label: "Data sync" }], []);
  const group = c?.selection?.group, account = c?.selection?.account;
  if (!group || !account) return <div className="page"><Empty title={c?.group && !c.accounts.some(a => a.status === "tracked") ? "No tracked League account yet" : "Choose an account"}>
    {c?.group && !c.accounts.some(a => a.status === "tracked")
      ? c.role === "admin" ? <>This group does not track any League account yet. Add the first one under <a href="#/admin" data-testid="sync-go-admin">Administration › Tracked accounts</a>.</>
        : <>This group does not track any League account yet. Your group administrator adds them.</>
      : "Select a group and account at the top to see its synchronization."}</Empty></div>;
  const base = `/v1/groups/${encodeURIComponent(group)}/accounts/${encodeURIComponent(account)}/sync`;
  return <div className="page" data-testid="data-sync-page"><div className="grid-main"><div className="col">
    <AccountSync key={base} base={base} />
    <MyRequests />
  </div><div className="col">
    <PostGamePrefs />
    {c?.role === "admin" && <AdminSync key={base} base={base} group={group} />}
  </div></div></div>;
}

/** Poll while something is in flight; slow down when idle. */
function usePolled(path: string) {
  const state = useRemote<Row>(path);
  const busy = !!state.data && (state.data.active || (state.data.pending_jobs ?? []).length > 0);
  useEffect(() => {
    const id = setTimeout(state.reload, busy ? 3000 : 20000);
    return () => clearTimeout(id);
  }, [state.data, busy]);
  return state;
}

function AccountSync({ base }: { base: string }) {
  const status = usePolled(base);
  const toast = useToast();
  const { busy, error, run } = useAction();
  const refresh = () => run(async () => {
    const result = await remote("POST", base + "/refresh");
    toast(result.joined_existing ? "A refresh was already queued; you will see the same result." : "Refresh requested.");
    status.reload();
  });
  return <RemoteBlock state={status} label="Loading synchronization…">{s => <>
    <Panel title="Synchronization" info="The server checks Riot for new matches, stores each match once, and updates analytics for every group member in it."
      actions={s.permissions?.refresh && <button data-testid="sync-refresh" disabled={busy || s.collection === "disabled"} onClick={refresh}>Refresh now</button>}>
      <p className="fine" data-testid="sync-mode" data-mode={s.collection}>{MODE_TEXT[s.collection] ?? s.collection}</p>
      <div className={cls("sync-state", s.state)} data-testid="sync-state" data-state={s.state}><i />
        <b><span className={cls("badge", STATE_TONE[s.state] ?? "soft")}>{STATE_TEXT[s.state] ?? nice(s.state)}</span></b>
        <span>{s.riot_id}</span></div>
      {!s.enabled && <p className="fine">An administrator has turned synchronization off for this account in this group.</p>}
      {!s.permissions?.refresh && s.enabled && <p className="fine">Only the account's verified owner or a group administrator can request a refresh here.</p>}
      <dl className="facts" data-testid="sync-facts">
        <dt>Last successful refresh</dt><dd>{s.last_success_at ? <span title={when(s.last_success_at)}>{ago(Date.parse(s.last_success_at))}</span> : "—"}</dd>
        <dt>Last attempt</dt><dd>{when(s.last_attempt_at)}</dd>
        <dt>Latest match</dt><dd>{s.latest_match ? <><code>{s.latest_match.match_id}</code> · {when(s.latest_match.started_at)}</> : "—"}</dd>
        <dt>New in last refresh</dt><dd>{s.new_matches_last_run ?? "—"}</dd>
      </dl>
      {s.active && <p data-testid="sync-active">Running now: <strong>{KIND_TEXT[s.active.kind] ?? s.active.kind}</strong> since {when(s.active.since)}
        {s.active.progress && <> · listed {int(s.active.progress.matches_listed)} of up to {int(s.active.progress.target)} matches, {int(s.active.progress.imported)} imported</>}</p>}
      {s.error && <div className="failure state-error" role="alert" data-testid="sync-error" data-kind={s.error.kind}><strong>Last error</strong><p>{s.error.message}</p><p className="fine">{when(s.error.at)}</p></div>}
      {s.retry && <p className="fine" data-testid="sync-retry">Automatic retry {s.retry.count ? `#${s.retry.count}` : ""}{s.retry.next_at ? ` · next attempt after ${when(s.retry.next_at)}` : ""}</p>}
      <Diagnostic diagnosis={error} />
    </Panel>
    <Panel title="Coverage on the server" info="Counts of what the server has stored for this account. Riot publishes match details and timelines some time after a game ends; those are counted as not yet available, not as failures.">
      {!s.coverage ? <Empty title="No coverage yet">The server has not stored any matches for this account.</Empty> : <dl className="facts" data-testid="sync-coverage">
        <dt>Matches known</dt><dd>{int(s.coverage.discovered)}</dd>
        <dt>Match details stored</dt><dd>{int(s.coverage.details.stored)}{s.coverage.details.pending ? ` · ${int(s.coverage.details.pending)} waiting` : ""}{s.coverage.details.unavailable ? ` · ${int(s.coverage.details.unavailable)} not yet available` : ""}</dd>
        <dt>Timelines stored</dt><dd data-testid="sync-timelines">{s.timelines ? <>{int(s.timelines.stored)} of {int(s.timelines.of_matches_with_details)} matches with details
          {s.timelines.not_yet_available ? ` · ${int(s.timelines.not_yet_available)} not yet available` : ""}{s.timelines.invalid ? ` · ${int(s.timelines.invalid)} rejected` : ""}</> : "—"}</dd>
        <dt>Oldest match</dt><dd>{when(s.coverage.oldest_match_at)}</dd>
        <dt>Newest match</dt><dd>{when(s.coverage.newest_match_at)}</dd>
        <dt>History backfill</dt><dd data-testid="sync-backfill">{nice(s.backfill.state)}{s.backfill.target ? ` · listed ${int(s.backfill.matches_listed)} of up to ${int(s.backfill.target)}, ${int(s.backfill.imported)} imported` : ""}</dd>
      </dl>}
    </Panel>
    <Panel title="Pending work">
      <DataTable dense rows={s.pending_jobs ?? []} empty="Nothing queued for this account." columns={[
        { key: "kind", label: "Job", render: r => KIND_TEXT[r.kind] ?? r.kind },
        { key: "state", label: "State", render: r => <span className={cls("badge", r.state === "running" ? "blue" : "soft")}>{r.state}</span> },
        { key: "next", label: "Not before", render: r => r.not_before ? when(r.not_before) : "—" },
      ]} />
    </Panel>
  </>}</RemoteBlock>;
}

function MyRequests() {
  const list = useRemote<Row>("/v1/sync/requests?limit=20");
  const { go } = useRouter();
  const { busy, error, run } = useAction();
  useEffect(() => { const id = setTimeout(list.reload, 5000); return () => clearTimeout(id); }, [list.data]);
  const cancel = (id: string) => run(async () => { await remote("POST", `/v1/sync/requests/${encodeURIComponent(id)}/cancel`); list.reload(); });
  return <Panel title="My requests" info="Refreshes, backfills and completed-game checks you asked for. Identical requests from several people share one job.">
    <RemoteBlock state={list}>{data => <DataTable dense rows={data.requests ?? []} empty="You have not requested a synchronization." columns={[
      { key: "kind", label: "Request", render: r => KIND_TEXT[r.kind] ?? r.kind },
      { key: "state", label: "State", render: r => <span className={cls("badge", r.state === "done" ? "green" : r.state === "failed" ? "red" : "soft")} data-testid="request-state">{REQUEST_TEXT[r.state] ?? r.state}</span> },
      { key: "detail", label: "Result", render: r => requestDetail(r, go) },
      { key: "created", label: "Requested", render: r => when(r.created_at), sort: r => r.created_at },
      { key: "actions", label: "", render: r => ["queued", "running", "waiting_for_riot", "retrying"].includes(r.state) &&
        <button className="ghost small" disabled={busy} onClick={() => cancel(r.id)}>Cancel</button> },
    ]} />}</RemoteBlock>
    <Diagnostic diagnosis={error} />
  </Panel>;
}

function requestDetail(r: Row, go: (to: string) => void): React.ReactNode {
  if (r.state === "failed") return r.error?.message ?? "Failed.";
  if (r.state === "waiting_for_riot" && r.checks) return `Riot has not published the match yet (check ${r.checks.done} of ${r.checks.max})`;
  if (r.state !== "done" || !r.result) return r.next_check_at ? `next check after ${when(r.next_check_at)}` : "—";
  const res = r.result;
  if (r.kind === "post_game") return res.match_id ? <button className="link" onClick={() => go("/review/" + encodeURIComponent(res.match_id))}>Open review</button>
    : res.status === "not_yet_available" ? "Riot did not publish the match in time; the next refresh will pick it up." : nice(res.status ?? "done");
  const parts = [res.new_matches != null && `${res.new_matches} new`, res.details_stored != null && `${res.details_stored} details`,
    res.timelines_stored != null && `${res.timelines_stored} timelines`, res.imported != null && `${res.imported} imported`].filter(Boolean);
  return parts.join(" · ") || "Done";
}

/** Post-game notifications are a preference of this PC (kept by the desktop app), never of the server. */
function PostGamePrefs() {
  const [state, setState] = useState<Row | null>(null);
  useEffect(() => { window.riftlab.postGame().then(setState).catch(() => setState(null)); }, []);
  const change = (patch: Row) => window.riftlab.postGame(patch).then(setState);
  if (!state) return null;
  const prefs = state.prefs ?? {};
  return <Panel title="After a game" info="When the League client on this PC reports a finished game for a verified account of yours, Draftweaver asks the server to import it. Only the account, start time and duration are sent.">
    <label className="check"><input type="checkbox" data-testid="postgame-enabled" checked={!!prefs.enabled} onChange={e => change({ enabled: e.target.checked })} /> Import my games automatically when they end</label>
    <label className="check"><input type="checkbox" data-testid="postgame-notify" disabled={!prefs.enabled} checked={!!prefs.notify} onChange={e => change({ notify: e.target.checked })} /> Notify me when the review is ready</label>
    <label className="check"><input type="checkbox" data-testid="postgame-autoopen" disabled={!prefs.enabled} checked={!!prefs.autoOpen} onChange={e => change({ autoOpen: e.target.checked })} /> Open the review automatically</label>
    <p className="fine">Notifications never appear while a game is running. Training goals and live data stay on this PC.</p>
    {(state.pending ?? 0) > 0 && <p className="fine" data-testid="postgame-pending">{state.pending} finished game(s) being checked.</p>}
  </Panel>;
}

/* ---------------------------------------------------------------------------------------------- administrators */

function AdminSync({ base, group }: { base: string; group: string }) {
  const settings = useRemote<Row>(base + "/settings");
  const overview = useRemote<Row>(`/v1/groups/${encodeURIComponent(group)}/sync/overview`);
  const toast = useToast();
  const { busy, error, run } = useAction();
  const [matches, setMatches] = useState(100);
  const save = (patch: Row) => run(async () => { await remote("PATCH", base + "/settings", patch); settings.reload(); toast("Synchronization settings saved."); });
  const backfill = () => run(async () => {
    const r = await remote("POST", base + "/backfill", { matches });
    toast(r.joined_existing ? "A backfill is already queued for this account." : `Backfill of up to ${r.target} matches queued.`); overview.reload();
  });
  return <section className="admin-sync" data-testid="admin-sync" aria-label="Administrator controls">
    <Panel title="Group settings for this account" info="Administrator controls. Members never see these.">
      <RemoteBlock state={settings}>{s => <>
        <label className="check"><input type="checkbox" data-testid="admin-enabled" disabled={busy} checked={!!s.enabled} onChange={e => save({ enabled: e.target.checked })} /> Synchronization enabled</label>
        <label className="check"><input type="checkbox" disabled={busy} checked={!!s.periodic} onChange={e => save({ periodic: e.target.checked })} /> Periodic refresh</label>
        <label className="check"><input type="checkbox" disabled={busy} checked={!!s.members_may_refresh} onChange={e => save({ members_may_refresh: e.target.checked })} /> Members may request refreshes</label>
        <div className="form-row"><label>History backfill (matches, at most {s.backfill_cap})
          <input type="number" min={1} max={Math.min(s.backfill_max_matches ?? 0, s.backfill_cap ?? 0)} value={matches} onChange={e => setMatches(Number(e.target.value))} /></label>
          <button data-testid="admin-backfill" disabled={busy || !s.enabled || !s.backfill_max_matches} onClick={backfill}>Start backfill</button></div>
        <p className="fine">Backfill runs at the lowest priority and pauses for completed games and refreshes. Group limit: {s.backfill_max_matches} matches.</p>
      </>}</RemoteBlock>
      <Diagnostic diagnosis={error} />
    </Panel>
    <Panel title="Server queue and Riot budget">
      <RemoteBlock state={overview}>{o => <>
        <p className="fine">Worker last seen {when(o.worker_last_seen_at)} · oldest queued job {when(o.oldest_queued_at)} · {o.resources_waiting_for_riot} resources waiting for Riot</p>
        <DataTable dense rows={o.queue ?? []} empty="Queue is empty." columns={[
          { key: "kind", label: "Job", render: r => r.kind }, { key: "state", label: "State", render: r => r.state }, { key: "count", label: "Count", render: r => r.count, align: "right" },
        ]} />
        <DataTable dense rows={budgetRows(o.rate_budget)} empty="No requests made yet." columns={[
          { key: "scope", label: "Limit", render: r => r.scope },
          { key: "used", label: "Used", render: r => r.period ? `${r.used} / ${r.capacity} per ${r.period}s (${r.source})` : "—", align: "right" },
          { key: "reserved", label: "Kept for urgent work", render: r => r.reserved ?? "—", align: "right" },
          { key: "cool", label: "Cooldown", render: r => r.cooldown ? `${r.cooldown}s · ${nice(r.reason ?? "")}` : "—" },
        ]} />
        <DataTable dense rows={o.accounts ?? []} empty="No tracked accounts." columns={[
          { key: "riot_id", label: "Account", render: r => r.riot_id, sort: r => r.riot_id },
          { key: "state", label: "State", render: r => STATE_TEXT[r.state] ?? r.state },
          { key: "last", label: "Last success", render: r => when(r.last_success_at) },
          { key: "backfill", label: "Backfill", render: r => nice(r.backfill) },
        ]} />
      </>}</RemoteBlock>
    </Panel>
  </section>;
}

function budgetRows(budget: Row[] | undefined): Row[] {
  if (!budget) return [];
  const rows: Row[] = Array.isArray(budget) ? budget : [];
  return rows.map(w => ({ scope: [w.routing, w.scope].filter(Boolean).join(" · "), used: w.used ?? 0, capacity: w.capacity ?? "?",
    period: w.period_seconds, source: w.source, reserved: w.reserved_for_urgent, cooldown: w.cooldown_seconds, reason: w.cooldown_reason }));
}

