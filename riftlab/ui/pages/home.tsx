import React, { useEffect, useState } from "react";
import { ChampIcon, ChampName, ProfileIcon, RoleIcon, champLabel } from "../assets";
import { LineChart } from "../charts";
import {
  Async, DataTable, Empty, Form, Info, Missing, Panel, Row, ROLES, Sample, Segmented, Stat, Tabs, clock, cls, dateText, filterQuery, nice,
  num, pct, post, queueName, useData, useToast, useWorkspace, GlobalFilters, ago, signed,
} from "../core";
import { DeathMap } from "../map";
import { Link, routes, useCrumbs, useRouter } from "../router";
import { MatchRow } from "./matches";
import { chooseExport } from "./labs";
import { EfficiencyPanel, InsightsPanel } from "../insights";
import { RoleProfiles } from "../roles";

/* --------------------------------------------------------------------------------------------- overview */

export function OverviewPage({ filters }: { filters: GlobalFilters }) {
  const { go } = useRouter();
  const analytics = useData<Row>("/analytics" + filterQuery(filters), { keep: true });
  const recent = useData<Row>("/matches?limit=6");
  const sessions = useData<Row>("/sessions?ranked=true");
  const settings = useData<Row>("/settings");
  const workspace = useWorkspace();
  useCrumbs([{ label: "Overview" }], []);
  const latest = recent.data?.matches?.[0];
  return <div className="page overview">
    <header className="home-hero">
      <ProfileIcon id={latest?.profile_icon} version={latest?.game_version} size={56} />
      <div><h1>{settings.data?.riot_id ?? "Draftweaver"}</h1><p>{(settings.data?.roles ?? []).join(" · ")} · focus {(settings.data?.champions ?? []).map(champLabel).join(", ")}</p></div>
      <div className="home-form"><span>Recent ranked form</span>{sessions.data ? <Form games={sessions.data.form} onOpen={id => go(routes.match(id))} /> : <small>Loading…</small>}</div>
    </header>
    <Async state={analytics} label="Reading archived matches…">{a => !a.summary.games ? <Empty title="No eligible matches match the global filters" /> : <>
      <div className="stat-grid">
        <Stat label="Games" value={a.summary.games} sub={`${a.summary.wins}W ${a.summary.games - a.summary.wins}L`} />
        <Stat label="Win rate" term="Win rate interval" value={pct(a.summary.win_rate.value)} sub={`${pct(a.summary.win_rate.low, 0)} – ${pct(a.summary.win_rate.high, 0)}`} />
        <Stat label="CS / min" term="CS/min" value={num(a.summary.cs_min.value)} sub={"lane only " + num(a.summary.lane_cs_min.value)} />
        <Stat label="Deaths / game" value={num(a.summary.deaths.value)} sub={`median first death ${clock(a.first_death.median_ms)}`} />
        <Stat label="Deathless to 10:00" term="Early deaths" value={pct(a.summary.deathless_10.value, 0)} sub={`n=${a.summary.deathless_10.n}`} />
        <Stat label="Champions" value={a.summary.unique_champions} sub="played in scope" />
      </div>
      <div className="grid-main"><div className="col">
        <Panel title="Recent matches" actions={<Link to="/matches">Match history →</Link>}>
          <Async state={recent} label="Loading matches…">{r => <div className="match-list compact">{r.matches.map((m: Row) => <MatchRow key={m.match_id} match={m} mode="compact" />)}</div>}</Async>
        </Panel>
        <Panel title="Recent windows" info="Latest dated eligible games in the global filter scope.">
          <DataTable rows={a.rolling} columns={[{ key: "w", label: "Window", render: (r: Row) => "Last " + r.window },
            { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" }, { key: "wr", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent /> },
            { key: "cs", label: "CS/min", render: (r: Row) => <Sample value={r.cs_min} /> }, { key: "d", label: "Deaths", render: (r: Row) => <Sample value={r.deaths} /> },
            { key: "e", label: "Deathless 10m", render: (r: Row) => <Sample value={r.deathless_10} percent digits={0} /> }]} />
        </Panel>
      </div><div className="col side">
        <InsightsPanel compact />
        <EfficiencyPanel />
        <Panel title="Top champions" actions={<Link to="/champions">All →</Link>}>
          <div className="champ-list">{a.champions.slice(0, 6).map((c: Row) => <Link key={c.champion + c.role + c.queue} to={routes.champion(c.champion, "?role=" + c.role)} className="champ-row">
            <ChampIcon name={c.champion} size={30} link={false} /><span><b>{champLabel(c.champion)}</b><small><RoleIcon role={c.role} size={11} /> {queueName(c.queue, true)}</small></span>
            <span className="right"><b>{pct(c.win_rate.value, 0)}</b><small>{c.games} games</small></span></Link>)}</div>
        </Panel>
        <Panel title="Deathless first 10 minutes" info="Outcomes split by whether you died before 10:00. Descriptive, not causal.">
          {Object.entries(a.deathless_comparison).map(([key, r]: [string, any]) => <div key={key} className="record-line"><span>{nice(key)}</span><b>{pct(r.win_rate.value, 0)}</b><small>{r.wins}W {r.games - r.wins}L</small></div>)}
        </Panel>
        {workspace.favorites.length > 0 && <Panel title="Favorites"><div className="champ-list">{workspace.favorites.map(f => <Link key={f.kind + f.key} className="champ-row"
          to={f.kind === "champion" ? routes.champion(f.key) : routes.player(f.key)}>{f.kind === "champion" ? <ChampIcon name={f.key} size={24} link={false} /> : <span className="avatar-sm">{(f.label ?? "?").slice(0, 2)}</span>}
          <span><b>{f.kind === "champion" ? champLabel(f.key) : f.label ?? "Player"}</b></span></Link>)}</div></Panel>}
      </div></div></>}</Async>
  </div>;
}

/* ---------------------------------------------------------------------------------------------- analytics */

export function AnalyticsPage({ filters, section }: { filters: GlobalFilters; section: string }) {
  const { go, setParams } = useRouter();
  const res = useData<Row>("/analytics" + filterQuery(filters), { keep: true });
  const titles: Row = { career: "Career", roles: "Roles", laning: "Laning", economy: "Economy", deaths: "Death analysis" };
  useCrumbs([{ label: "Analytics", to: "/analytics/career" }, { label: titles[section] ?? "Career" }], [section]);
  return <div className="page">
    <Tabs value={section as any} onChange={v => go("/analytics/" + v)} tabs={[["career", "Career"], ["roles", "Roles"], ["laning", "Laning"], ["economy", "Economy"], ["deaths", "Death analysis"]]} />
    {section === "roles" ? <div className="tab-body"><RoleProfiles /></div> :
    <div className="tab-body"><Async state={res} label="Computing analytics…">{a => !a.summary.games ? <Empty title="No eligible matches in this scope" /> : <>
      {section === "career" && <div className="grid2">
        <Panel title="Season performance" info="Seasons inferred from game versions; 2025–2026 use Riot's published patch boundaries.">
          <DataTable rows={a.seasons} columns={[{ key: "s", label: "Season", render: (r: Row) => r.season }, { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" },
            { key: "w", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent /> }, { key: "c", label: "CS/min", render: (r: Row) => <Sample value={r.cs_min} /> },
            { key: "d", label: "Deaths", render: (r: Row) => <Sample value={r.deaths} /> }]} /></Panel>
        <Panel title="Role performance"><DataTable rows={a.roles} onRow={(r: Row) => go(routes.matches({ role: r.role, queue: r.queue }))} columns={[
          { key: "q", label: "Queue", render: (r: Row) => queueName(r.queue, true) }, { key: "r", label: "Role", render: (r: Row) => <RoleIcon role={r.role} /> },
          { key: "g", label: "Games", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" }, { key: "w", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent />, sort: (r: Row) => r.win_rate.value }]} /></Panel>
        <Panel title="Sessions" actions={<Link to="/activity">Activity →</Link>} info="Sessions split after a 90-minute gap.">
          <DataTable rows={a.sessions.slice(0, 15)} columns={[{ key: "d", label: "Date", render: (r: Row) => dateText(r.started_at) }, { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" },
            { key: "w", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent digits={0} /> }, { key: "x", label: "Deaths", render: (r: Row) => <Sample value={r.deaths} /> }]} /></Panel>
        {a.comparison?.champion && <Panel title="Comparable champion cohort" info="Matched games on alternative champions in the same queue, role and period.">
          <p>{champLabel(a.comparison.champion)}: {a.comparison.shared_n} matched games, {a.comparison.baseline_n} controls, difference <Sample value={a.comparison.win_rate_difference} percent /></p></Panel>}
      </div>}
      {section === "laning" && <><Panel title="Laning checkpoints" info="Latest snapshot at or before each minute (75 s window). Differences use a unique opposing assigned position.">
        <DataTable rows={a.checkpoints} columns={[{ key: "m", label: "Minute", render: (r: Row) => r.minute + ":00" }, { key: "n", label: "Reached", render: (r: Row) => r.games_reached, align: "right" },
          { key: "cs", label: "Total CS", render: (r: Row) => <Sample value={r.cs} /> }, { key: "lcs", label: "Lane CS", render: (r: Row) => <Sample value={r.lane_cs} /> },
          { key: "csd", label: "CS diff", render: (r: Row) => <Sample value={r.cs_difference} /> }, { key: "gd", label: "Gold diff", render: (r: Row) => <Sample value={r.gold_difference} digits={0} /> },
          { key: "xd", label: "XP diff", render: (r: Row) => <Sample value={r.xp_difference} digits={0} /> }, { key: "tg", label: "Team gold", render: (r: Row) => <Sample value={r.team_gold_difference} digits={0} /> }]} /></Panel>
        <Panel title="Average CS and gold difference by checkpoint"><LineChart height={200} format={v => num(v, 0)} series={[
          { name: "CS", color: "#5fc9b4", points: a.checkpoints.map((r: Row) => ({ t: r.minute * 60000, v: r.cs.value })) },
          { name: "Gold diff ÷ 10", color: "#e5c07b", points: a.checkpoints.map((r: Row) => ({ t: r.minute * 60000, v: r.gold_difference.value == null ? null : r.gold_difference.value / 10 })) }]} /></Panel></>}
      {section === "economy" && <div className="grid2"><Panel title="Farming by phase" info="Changes between recorded snapshots at phase boundaries, divided by elapsed minutes.">
        <DataTable rows={a.phases} columns={[{ key: "p", label: "Phase", render: (r: Row) => nice(r.phase) }, { key: "c", label: "Total CS/min", render: (r: Row) => <Sample value={r.total_cs_per_minute} /> },
          { key: "l", label: "Lane CS/min", render: (r: Row) => <Sample value={r.lane_cs_per_minute} /> }, { key: "g", label: "Gold/min", render: (r: Row) => <Sample value={r.gold_per_minute} digits={0} /> }]} /></Panel>
        <Panel title="Gold lead conversion" info="Observed win rates when ahead or behind at each minute. Descriptive only.">
          <DataTable rows={a.leads} columns={[{ key: "m", label: "Minute", render: (r: Row) => r.minute }, { key: "b", label: "Basis", render: (r: Row) => r.basis === "gold_difference" ? "Lane opponent" : "Team" },
            { key: "a", label: "Ahead", render: (r: Row) => <Sample value={r.ahead_win_rate} percent digits={0} /> }, { key: "be", label: "Behind", render: (r: Row) => <Sample value={r.behind_win_rate} percent digits={0} /> },
            { key: "o", label: "Observed", render: (r: Row) => r.observed, align: "right" }]} /></Panel></div>}
      {section === "deaths" && <div className="grid-main"><div className="col"><Panel title="Summoner’s Rift death map"><DeathMap points={a.heatmap.points} /></Panel></div>
        <div className="col side"><Panel title="Death timing and exposure" info="Deaths per 10 minutes of exposure in games whose recorded deaths reconcile with match totals.">
          <p className="fine">Median first death {clock(a.first_death.median_ms)} (n={a.first_death.n}). {a.first_death.verified_deaths} verified deaths in {a.first_death.games_with_timeline} games with timelines.</p>
          <DataTable rows={a.phases} columns={[{ key: "p", label: "Phase", render: (r: Row) => nice(r.phase) }, { key: "d", label: "Deaths", render: (r: Row) => r.deaths, align: "right" },
            { key: "m", label: "Minutes", render: (r: Row) => num(r.minutes_exposed, 0), align: "right" },
            { key: "r", label: "Per 10 min", render: (r: Row) => <Sample value={{ value: r.deaths_per_10, n: r.games, low: r.interval_low, high: r.interval_high }} digits={2} /> }]} /></Panel></div></div>}
    </>}</Async></div>}
  </div>;
}

/* ------------------------------------------------------------------------------------------------ training */

const TARGET_KEYS = ["cs_5", "cs_10", "cs_15", "cs_20", "cs_25", "cs_30", "cs_per_minute", "deaths_per_game", "deathless_before_10_rate", "mid_deaths_per_10"];

export function TrainingPage() {
  const data = useData<Row>("/training");
  const toast = useToast();
  const [role, setRole] = useState("BOTTOM"), [name, setName] = useState("Laning consistency"), [length, setLength] = useState("8");
  const [notes, setNotes] = useState(""), [noteKind, setNoteKind] = useState("replay"), [matchId, setMatchId] = useState("");
  const [targets, setTargets] = useState<Row>({});
  const version = data.data?.goal_versions.find((v: Row) => v.role === role);
  useEffect(() => setTargets(version?.goals ?? {}), [version?.id]);
  useCrumbs([{ label: "Training" }], []);
  const edit = async (path: string, body: Row) => { try { await post(path, body); toast("Saved."); data.refresh(); } catch (e) { toast((e as Error).message); } };
  return <Async state={data} label="Reading training progress…">{d => { const block = d.blocks.find((b: Row) => b.role === role && !b.closed_ms);
    return <div className="page">
      <div className="toolbar"><Segmented label="Role" value={role} onChange={setRole} options={Object.keys(ROLES).map(k => [k, ROLES[k]]) as any} /></div>
      <div className="grid-main"><div className="col">
        <InsightsPanel role={role} training={d} onSaved={data.refresh} />
        <Panel title={block ? block.name : "Training block"} info="Evaluation is provisional until the block is complete and a goal has at least three observations."
          actions={block && <Link to={routes.matches({ block_id: block.id })}>Block matches →</Link>}>
          {block ? <><div className="block-progress"><div className="progress"><i style={{ width: Math.min(100, (block.progress?.completed_games ?? 0) / block.target_games * 100) + "%" }} /></div>
            <span>{block.progress?.completed_games ?? 0} / {block.target_games} games · {queueName(block.queue, true)} · started {dateText(block.start_ms)}</span></div>
            <DataTable rows={block.progress?.metrics ?? []} columns={[{ key: "g", label: "Goal", render: (r: Row) => nice(r.goal) },
              { key: "t", label: "Target", render: (r: Row) => (r.direction === "below" ? "≤ " : "≥ ") + num(r.target, 2) },
              { key: "o", label: "Observed", render: (r: Row) => <Sample value={r} digits={2} /> },
              { key: "e", label: "Evaluation", render: (r: Row) => r.passed == null ? <span className="badge soft">Pending</span> : r.passed ? <span className="badge green">Met</span> : <span className="badge red">Below target</span> }]} />
            <div className="block-games">{(block.progress?.matches ?? []).map((m: Row) => <Link key={m.match_id} to={routes.match(m.match_id, "coaching")} className="session-game" title={`${champLabel(m.champion)} · ${m.deaths} deaths`}>
              <ChampIcon name={m.champion} size={30} link={false} /></Link>)}</div></>
            : <Empty title="No active block for this role" />}
          <div className="inline-form"><input value={name} onChange={e => setName(e.target.value)} aria-label="Block name" />
            <input type="number" min="5" max="10" value={length} onChange={e => setLength(e.target.value)} aria-label="Games" style={{ width: 70 }} />
            <button onClick={() => edit("/training/block", { role, name, games: +length })}>Start new block</button></div>
        </Panel>
        {block && <Panel title="Block notes">
          <div className="inline-form"><select value={noteKind} onChange={e => setNoteKind(e.target.value)}><option value="replay">Replay note</option><option value="feedback">Feedback</option></select>
            <input value={matchId} onChange={e => setMatchId(e.target.value)} placeholder="Match ID (optional)" /></div>
          <textarea value={notes} onChange={e => setNotes(e.target.value)} placeholder="Replay observation or feedback" rows={3} />
          <button disabled={!notes.trim()} onClick={() => edit("/training/note", { block_id: block.id, text: notes, match_id: matchId || null, kind: noteKind }).then(() => setNotes(""))}>Save note</button>
          <ul className="notes">{block.notes.map((n: Row) => <li key={n.id}><span className="time muted">{nice(n.kind)}</span><p>{n.body} {n.match_id && <Link to={routes.match(n.match_id)}>· match</Link>}</p><small>{dateText(n.created_ms)}</small></li>)}</ul>
        </Panel>}
      </div><div className="col side">
        <Panel title="Goal version" info="Saving a new version preserves the active block's targets; the next block adopts it.">
          <div className="targets">{TARGET_KEYS.map(k => <label key={k} className="field">{nice(k)}
            <input type="number" min="0" step="any" placeholder="Unset" value={targets[k] ?? ""} onChange={e => { const next = { ...targets }; if (e.target.value === "") delete next[k]; else next[k] = e.target.valueAsNumber; setTargets(next); }} /></label>)}</div>
          <button onClick={() => edit("/training/goals", { role, targets })}>Save goal version</button></Panel>
        <Panel title="History"><DataTable rows={d.blocks} dense columns={[{ key: "b", label: "Block", render: (b: Row) => b.name }, { key: "r", label: "Role", render: (b: Row) => <RoleIcon role={b.role} label={false} /> },
          { key: "s", label: "Started", render: (b: Row) => dateText(b.start_ms) }, { key: "p", label: "Progress", render: (b: Row) => `${b.progress?.completed_games ?? 0}/${b.target_games}` }]} /></Panel>
      </div></div></div>; }}</Async>;
}

/* ------------------------------------------------------------------------------------------------- overlay */

export function OverlayPage() {
  const preferences = useData<Row>("/training");
  let saved: Row = {};
  try { saved = JSON.parse(localStorage.getItem("overlay-preview") || "{}"); } catch { /* ignore */ }
  const [role, setRole] = useState(saved.role ?? "BOTTOM"), [opacity, setOpacity] = useState(saved.opacity ?? .86),
    [scale, setScale] = useState(saved.scale ?? 1), [position, setPosition] = useState(saved.position ?? "Top right"), [layout, setLayout] = useState(saved.layout ?? "Training");
  useEffect(() => { try { localStorage.setItem("overlay-preview", JSON.stringify({ role, opacity, scale, position, layout })); } catch { /* ignore */ } }, [role, opacity, scale, position, layout]);
  useCrumbs([{ label: "Overlay settings" }], []);
  const goals = preferences.data?.goal_versions.find((v: Row) => v.role === role)?.goals ?? {};
  return <div className="page"><div className="toolbar">
    <Segmented label="Role" value={role} onChange={setRole} options={Object.keys(ROLES).map(k => [k, ROLES[k]]) as any} />
    <Segmented label="Layout" value={layout} onChange={setLayout} options={[["Minimal", "Minimal"], ["Training", "Training"], ["Expanded", "Expanded"]]} />
    <select value={position} onChange={e => setPosition(e.target.value)} aria-label="Position">{["Top right", "Top left", "Bottom right", "Bottom left"].map(k => <option key={k}>{k}</option>)}</select>
    <label className="slider">Opacity <input type="range" min=".2" max="1" step=".02" value={opacity} onChange={e => setOpacity(+e.target.value)} /></label>
    <label className="slider">Scale <input type="range" min=".65" max="1.65" step=".05" value={scale} onChange={e => setScale(+e.target.value)} /></label></div>
    <Panel title="Simulated overlay preview" info="The live overlay is not implemented yet. All values here are simulated."><div className="simulation">
      <span className="demo">Simulated match</span><section className={"preview " + position.toLowerCase().replace(" ", "-")} style={{ opacity, transform: "scale(" + scale + ")" }}>
        <div><b>08:24</b><span>54 CS</span><span>6.4 CS/min</span><span>1 death</span></div>
        {layout !== "Minimal" && <p>{ROLES[role]} · CS target at 10 minutes {goals.cs_10 ?? "unset"}</p>}
        {layout === "Expanded" && <p>CS/min target {goals.cs_per_minute ?? "unset"} · death target {goals.deaths_per_game ?? "unset"}</p>}</section></div></Panel></div>;
}

/* --------------------------------------------------------------------------------------------------- sync */

export function SyncPage({ sync }: { sync: Row | undefined }) {
  const coverage = useData<Row>("/coverage");
  const derived = useData<Row>("/derived/status");
  const toast = useToast();
  const [retry, setRetry] = useState(false), [anonymize, setAnonymize] = useState(false);
  useCrumbs([{ label: "Data synchronization" }], []);
  const busy = ["running", "cancelling"].includes(sync?.state);
  const action = (path: string, body?: Row) => post(path, body).then(() => toast("Request sent.")).catch(e => toast(e.message));
  return <div className="page"><div className="grid-main"><div className="col">
    <Panel title="Background synchronization" info="Sync runs in the background with Riot rate limits. Completed writes are saved; pausing stops between requests.">
      <div className={cls("sync-state", sync?.state)}><i /><b>{nice(sync?.state ?? "unknown")}</b><span>{sync?.message ?? "Checking…"}</span></div>
      <div className="row-actions"><button disabled={busy} onClick={() => action("/sync", { mode: "recent", retry })}>Sync recent ranked</button>
        <button disabled={busy} onClick={() => action("/sync", { mode: "history", retry })}>Start or resume backfill</button>
        <button className="ghost" disabled={!busy} onClick={() => action("/sync/cancel")}>Pause</button>
        <label className="check"><input type="checkbox" checked={retry} onChange={e => setRetry(e.target.checked)} /> Retry gaps</label></div>
      {sync?.state === "credentials" && <button onClick={() => window.riftlab.credential().then(ok => toast(ok ? "Key saved. Retry when ready." : "No key change.")).catch(e => toast(e.message))}>Replace key</button>}
      <p className="fine">Views refresh automatically when a sync completes or pauses.</p>
    </Panel>
    <Panel title="Archive coverage"><Async state={coverage} label="Reading coverage…">{c => <>
      <div className="stat-grid three"><Stat label="Discovered matches" value={c.discovered ?? "—"} /><Stat label="Oldest" value={dateText(c.oldest_match)} /><Stat label="Newest" value={dateText(c.newest_match)} /></div>
      <DataTable rows={Object.entries(c.resources ?? {}).map(([name, r]: [string, any]) => ({ name, ...r }))} columns={[{ key: "n", label: "Resource", render: (r: Row) => nice(r.name) },
        ...["stored", "pending", "unavailable", "invalid"].map(k => ({ key: k, label: nice(k), render: (r: Row) => r[k], align: "right" as const }))]} />
      <div className="row-actions"><label className="check"><input type="checkbox" checked={anonymize} onChange={e => setAnonymize(e.target.checked)} /> Anonymize</label>
        <button className="ghost" onClick={() => chooseExport("/exports", { timeline_csv: true, anonymize }, toast)}>Export archive statistics</button></div></>}</Async></Panel>
  </div><div className="col side">
    <Panel title="Match summaries" info="Draftweaver keeps a summary of each stored match in its local data folder and rebuilds it automatically when match data changes.">
      <Async state={derived}>{d => <p>{d.building ? `Building… ${d.pending} pending` : `Up to date · ${d.built} built this session`}{d.updated_at ? " · " + ago(d.updated_at * 1000) : ""}</p>}</Async>
      <button className="ghost" onClick={derived.refresh}>Check again</button></Panel>
  </div></div></div>;
}

/* ------------------------------------------------------------------------------------------------ settings */

export function SettingsPage() {
  const data = useData<Row>("/settings?scope=local");  // local preferences and archive, in both modes
  const assets = useData<Row>("/assets/status");
  const workspace = useWorkspace();
  const toast = useToast();
  useCrumbs([{ label: "Settings" }], []);
  const density = workspace.preferences.density ?? "comfortable";
  return <div className="page"><div className="grid2">
    <Panel title="Archive"><p className="path">{data.data?.database ?? "Locating archive…"}</p>
      <button onClick={() => window.riftlab.selectArchive().catch(e => toast(e.message))}>Open another match archive</button></Panel>
    <Panel title="Account"><p>{data.data?.riot_id ?? "Unavailable"} · {(data.data?.roles ?? []).join(" / ")}</p><p className="fine">Champion focus {(data.data?.champions ?? []).join(", ")}</p></Panel>
    <Panel title="Riot API key"><p className="fine">Windows Credential Manager stores the key. Only the Python collection process reads it; the interface and the Data Dragon asset service never see it.</p>
      <button onClick={() => window.riftlab.credential().then(saved => toast(saved ? "Key saved." : "No key change.")).catch(e => toast(e.message))}>Set or replace Riot key</button></Panel>
    <Panel title="Interface">
      <label className="field">Density <Segmented value={density} onChange={v => workspace.setPreference("density", v)} options={[["comfortable", "Comfortable"], ["compact", "Compact"]]} /></label>
      <label className="field">Match list <Segmented value={workspace.preferences.history_mode ?? "expanded"} onChange={v => workspace.setPreference("history_mode", v)} options={[["expanded", "Expanded"], ["compact", "Compact"]]} /></label>
      <p className="fine">Press <kbd>?</kbd> anywhere to see keyboard shortcuts.</p></Panel>
    <Panel title="Data Dragon assets" info="Official static assets from Riot's Data Dragon CDN, cached locally for offline use.">
      <Async state={assets}>{s => <><p>{s.cached_files} cached files · {num(s.cached_bytes / 1048576, 1)} MB · latest release {s.latest ?? "unknown (offline)"}</p>
        <p className="path">{s.cache_directory}</p><p className="fine attribution">{s.attribution}</p></>}</Async></Panel>
  </div></div>;
}
