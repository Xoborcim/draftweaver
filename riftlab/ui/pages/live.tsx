import React, { useEffect, useState } from "react";
import { ChampIcon, RoleIcon, champLabel } from "../assets";
import { LineChart } from "../charts";
import {
  Async, DataTable, Empty, Info, Missing, Panel, Row, ROLES, Segmented, Stat, Tabs, clock as msClock, cls, dateTime, num, post, useData, useToast,
  invalidate,
} from "../core";
import { OVERLAY_CSS, OverlayLayout, OverlayView, SIMULATED } from "../overlay-view";
import { Link, routes, useCrumbs, useRouter } from "../router";

/** Live values use game-clock seconds; the shared formatter takes milliseconds. */
const clock = (seconds?: number | null) => seconds == null ? "—" : msClock(seconds * 1000);

const STATE_TEXT: Row = {
  idle: "Idle", connecting: "Connecting", active: "Active game", disconnected: "Temporarily disconnected", ending: "Game ending",
  awaiting_result: "Awaiting official result", reconciled: "Reconciled", incomplete: "Incomplete", disabled: "Disabled",
  ignored: "Not recording this game", error: "Collector error",
};
const REASON_TEXT: Row = {
  identity_mismatch: "The local player was not your configured account, so nothing was recorded.",
  unsupported_mode: "This game mode is not supported.", spectator_or_loading: "Spectator mode or loading screen.",
  practice_tool: "Practice Tool session — there is no official match to reconcile.", remake: "Remake — milestones are void.",
  connection_lost: "The game stopped responding before its end was observed.", app_restart: "Draftweaver restarted during the game.",
  official_match_not_yet_available: "Riot has not published the match yet. Draftweaver retries automatically.",
  credentials_expired: "The Riot API key expired. Collection still works; replace the key to fetch the official match.",
  no_api_key: "No Riot API key is saved. Live data is kept; add a key to reconcile.", offline: "Offline — will retry.",
  ambiguous_match: "More than one archived match fits. Not linked to avoid a wrong association.",
  replaced_by_new_game: "A new game started before this one's end was observed.",
};
const PRECISION_TEXT: Row = {
  unverified: "Precision unverified — decisions use a 10-CS range",
  unit_observed: "Single-CS readings observed this game",
  coarse_observed: "Readings consistent with steps of 10 (unverified)",
  consistent_with_single_cs: "Consistent with single-CS reporting across 3+ real games",
  consistent_with_steps_of_10: "Consistent with steps of 10 across 3+ real games",
};
const reasonText = (reason?: string | null) => reason ? REASON_TEXT[reason] ?? (reason.startsWith("identity_uncertain") ? "The official match did not match this session (" + reason.split(": ")[1] + "). Not linked." : reason) : null;

export function LivePage() {
  const { location, setParams } = useRouter();
  const tab = location.params.get("tab") ?? "status";
  useCrumbs([{ label: "Live" }], []);
  return <div className="page">
    <Tabs value={tab as any} onChange={value => setParams({ tab: value })} tabs={[["status", "Status & gates"], ["diagnostics", "Diagnostics"], ["overlay", "Overlay"], ["sessions", "Sessions"], ["policy", "Compliance"]]} />
    <div className="tab-body">
      {tab === "status" && <LiveStatus />}
      {tab === "diagnostics" && <Diagnostics />}
      {tab === "overlay" && <OverlaySettings />}
      {tab === "sessions" && <Sessions />}
      {tab === "policy" && <Policy />}
    </div>
  </div>;
}

function useLiveState(interval = 2000) {
  const state = useData<Row>("/live/state");
  useEffect(() => { const id = setInterval(() => { invalidate("/live/state"); state.refresh(); }, interval); return () => clearInterval(id); }, [interval]);
  return state;
}

function Gate({ name, label, text, value, onChange, disabled }: { name: string; label: string; text: string; value: boolean; onChange(v: boolean): void; disabled?: boolean }) {
  return <label className={cls("gate", value && "on", disabled && "disabled")}><input type="checkbox" checked={value} disabled={disabled} onChange={e => onChange(e.target.checked)} />
    <span><b>{label}</b><small>{text}</small></span><code>{name}</code></label>;
}

function LiveStatus() {
  const state = useLiveState();
  const toast = useToast();
  const save = (changes: Row) => post("/live/settings", changes).then(() => { invalidate("/live"); state.refresh(); }).catch(e => toast(e.message));
  return <Async state={state} label="Reading live collector…">{s => {
    const settings = s.settings, session = s.session;
    return <div className="grid-main"><div className="col">
      <Panel title="Collector" info="Reads only Riot's documented local Live Client Data API on 127.0.0.1:2999 while a game runs. No game memory, injection or inputs.">
        <div className={cls("sync-state", s.status.service)}><i /><b>{STATE_TEXT[s.status.service] ?? s.status.service}</b><span>{s.status.message}</span></div>
        <div className="stat-grid three"><Stat label="Collector thread" value={s.running ? "Running" : "Stopped"} />
          <Stat label="Last request latency" value={s.status.latency_ms == null ? "—" : num(s.status.latency_ms, 1) + " ms"} />
          <Stat label="Database writes" value={s.metrics.store_writes} sub={`${s.metrics.ticks} polls · avg ${s.metrics.tick_ms_avg ?? "—"} ms`} /></div>
      </Panel>
      {session ? <Panel title="Current game" actions={<Link to={"/live/session/" + session.id}>Session record →</Link>}>
        <div className="live-now"><ChampIcon name={session.champion} size={44} />
          <div><b>{champLabel(session.champion)}</b> <RoleIcon role={session.role} /><small>{session.mode}{session.practice ? " · Practice Tool" : ""} · {clock(session.game_time)}</small></div>
          <Stat label="CS" value={session.cs ?? "—"} sub={PRECISION_TEXT[session.cs_precision] ?? undefined} />
          <Stat label="CS/min" value={num(session.cs_per_min, 2)} /><Stat label="K/D/A" value={`${session.kills ?? "—"}/${session.deaths ?? "—"}/${session.assists ?? "—"}`} /></div>
        <ul className="goal-list">{session.milestones.map((m: Row) => <li key={m.key} className={m.state === "achieved" ? "ok" : m.state === "missed" ? "miss" : "na"}>
          <i>{m.state === "achieved" ? "✓" : m.state === "missed" ? "✕" : m.state === "uncertain" ? "?" : "○"}</i><span>{m.label}</span><b>{m.state}</b><small>{m.kind}</small></li>)}</ul>
      </Panel> : <Panel title="Current game"><Empty title="No game in progress">{settings.collector_enabled ? "Draftweaver checks for a game every 5–15 seconds." : "Turn on the collector to record games."}</Empty></Panel>}
    </div><div className="col side">
      <Panel title="Feature gates" info="Everything is off by default. Real-time display features stay off until you confirm they suit Riot's policies for your registered product.">
        <Gate name="collector_enabled" label="Live collector" text={s.gates.collector_enabled} value={settings.collector_enabled} onChange={v => save({ collector_enabled: v })} />
        <Gate name="post_game_only" label="Post-game-only mode" text="Record silently and show everything after the game. Overrides the real-time gates." value={settings.post_game_only} onChange={v => save({ post_game_only: v })} />
        <Gate name="realtime_overlay" label="Real-time overlay values" text={s.gates.realtime_overlay} value={settings.realtime_overlay} disabled={settings.post_game_only} onChange={v => save({ realtime_overlay: v })} />
        <Gate name="realtime_milestones" label="Real-time milestones" text={s.gates.realtime_milestones} value={settings.realtime_milestones} disabled={settings.post_game_only} onChange={v => save({ realtime_milestones: v })} />
        <Link to="/live?tab=policy">Read the compliance notes →</Link>
      </Panel>
      <Panel title="Role for milestones" info="Used when the game does not report an assigned position (blind pick, Practice Tool). Ranked games report the position.">
        <Segmented value={settings.default_role} onChange={v => save({ default_role: v })} options={[["", "None"], ...Object.keys(ROLES).map(k => [k, ROLES[k]])] as any} />
        <p className="fine">Targets come from the role's active training block, else its saved goal version, else a built-in preset (Bot: ADC farming targets; Support: deathless 10:00 and 6 or fewer deaths only). Edit them in <Link to="/training">Training</Link>.</p>
      </Panel>
    </div></div>;
  }}</Async>;
}

function Diagnostics() {
  const data = useData<Row>("/live/diagnostics");
  const toast = useToast();
  useEffect(() => { const id = setInterval(() => { invalidate("/live/diagnostics"); data.refresh(); }, 2000); return () => clearInterval(id); }, []);
  const exportLog = async () => {
    try {
      const directory = await window.riftlab.exportDirectory();
      if (!directory) return;
      const result = await post("/live/diagnostics/export", { directory });
      toast("Sanitized diagnostics saved: " + result.path);
    } catch (e) { toast((e as Error).message); }
  };
  const ago = (ms?: number | null) => ms == null ? "never" : Math.max(0, Math.round((Date.now() - ms) / 1000)) + " s ago";
  return <Async state={data} label="Reading diagnostics…">{d => {
    const api = d.api, session = d.session, obs = d.observation, prec = d.precision, samp = d.sampling, rec = d.reconciliation;
    const rows: [string, React.ReactNode][] = [
      ["API connection", <><b>{STATE_TEXT[api.status] ?? api.status}</b> <small>{api.source} · {api.message}</small></>],
      ["Last successful poll", `${ago(api.last_ok_ms)} · latency ${api.latency_ms == null ? "—" : num(api.latency_ms, 1) + " ms"}`],
      ["Consecutive failed polls", `${api.consecutive_failures}${api.last_error ? " · last error: " + api.last_error + " (" + ago(api.last_error_ms) + ")" : ""}`],
      ["Connection interruptions", `${api.interruptions} this run · ${session?.interruptions ?? 0} in the current or latest session · ${api.clock_resets} game-clock resets · ${api.schema_errors} schema errors`],
      ["Session state", session ? <><b>{STATE_TEXT[session.state] ?? session.state}</b> <small>{reasonText(session.reason) ?? ""}</small></> : "No session"],
      ["Detected personal account", d.account.matched ? <><b>{d.account.configured}</b> <small>matches the configured account</small></> : <small>No active game · configured {d.account.configured}</small>],
      ["Champion", session?.champion ? champLabel(session.champion) : "—"],
      ["Game mode", session ? `${session.game_mode ?? "—"} · map ${session.map_number ?? "—"}${session.practice ? " · Practice Tool" : ""}${session.simulated ? " · simulator" : ""}` : "—"],
      ["Game time", clock(obs?.game_time ?? session?.game_time)],
      ["Latest raw CS observation", obs ? `${obs.cs_raw ?? "missing"} at ${clock(obs.game_time)}` : "—"],
      ["CS reporting precision", <><b>{PRECISION_TEXT[prec.session.status] ?? prec.session.status}</b>
        <small> · {prec.session.increases ?? "—"} increases seen{prec.recent_readings?.length ? " · recent readings " + prec.recent_readings.join(", ") : ""}</small><br />
        <small>Across real games: {PRECISION_TEXT[prec.overall] ?? "Unverified"} ({Object.entries(prec.real_sessions_with_evidence).map(([k, v]) => `${k} ${v}`).join(", ") || "no real-game evidence yet"})</small></>],
      ["Kills / deaths / assists", obs ? `${obs.kills ?? "—"} / ${obs.deaths ?? "—"} / ${obs.assists ?? "—"}` : "—"],
      ["Sampling frequency", samp.median_wall_interval_s == null ? "—" : `every ${samp.median_wall_interval_s} s wall · ${samp.median_game_interval_s} s game time (max gap ${samp.max_game_interval_s} s) · ${samp.samples_this_session} samples`],
      ["Missing fields", Object.keys(d.missing_fields).length ? Object.entries(d.missing_fields).map(([k, v]) => `${k} ×${v}`).join(", ") : "None observed"],
      ["Milestone state", d.milestones.length ? d.milestones.map((m: Row) => `${m.label}: ${m.state}`).join(" · ") : "No milestones"],
      ["Reconciliation", rec ? `${STATE_TEXT[rec.state] ?? rec.state}${rec.reason ? " · " + (reasonText(rec.reason) ?? rec.reason) : ""} · ${rec.attempts} attempts${rec.next_attempt_ms && rec.state === "awaiting_result" ? " · next " + dateTime(rec.next_attempt_ms) : ""}${rec.linked ? " · linked" : ""}` : "No finished session"],
    ];
    return <div className="grid-main"><div className="col">
      <Panel title="Live diagnostics" info="Refreshes every 2 seconds. Shows only your own data." actions={<button className="ghost" onClick={exportLog}>Export sanitized log</button>}>
        <table className="data diag"><tbody>{rows.map(([label, value]) => <tr key={label}><th>{label}</th><td>{value}</td></tr>)}</tbody></table>
      </Panel>
    </div><div className="col side">
      <Panel title="Gates" info="Diagnostics never change gates.">
        <ul className="plain">{Object.entries(d.gates).map(([k, v]) => <li key={k}><code>{k}</code>: <b>{String(v)}</b></li>)}</ul>
        <p className="fine">Collector thread {d.thread.running ? "running" : "stopped"} · {d.thread.ticks} polls · avg {d.thread.tick_ms_avg ?? "—"} ms · {d.thread.store_writes} writes</p></Panel>
      <Panel title="Recent lifecycle log" info="Sanitized: states, reasons and counts only.">
        {d.log.length ? <ul className="plain log">{[...d.log].reverse().map((e: Row, i: number) => <li key={i}><small>{new Date(e.wall_ms).toLocaleTimeString()}</small> <b>{e.kind}</b> {e.detail}</li>)}</ul>
          : <p className="fine">No events yet.</p>}</Panel>
      <Panel title="Export"><p className="fine">The export contains lifecycle state, timings, your own samples and milestones, and events with player names replaced by “self” or “other”. It contains no API key, PUUID or Riot ID.</p></Panel>
    </div></div>;
  }}</Async>;
}

const CORNERS: [string, number, number][] = [["Top left", 0.015, 0.08], ["Top right", 0.985, 0.08], ["Bottom left", 0.015, 0.8], ["Bottom right", 0.985, 0.8], ["Left middle", 0.015, 0.45], ["Right middle", 0.985, 0.45]];

function OverlaySettings() {
  const state = useData<Row>("/live/state");
  const toast = useToast();
  const [draft, setDraft] = useState<Row | null>(null);
  const [displays, setDisplays] = useState<Row[]>([]);
  const [preview, setPreview] = useState(false);
  const [status, setStatus] = useState<Row | null>(null);
  const [layoutName, setLayoutName] = useState("");
  useEffect(() => { if (state.data && !draft) setDraft(state.data.settings.overlay); }, [state.data]);
  useEffect(() => { window.riftlab.displays().then(setDisplays).catch(() => setDisplays([])); }, []);
  useEffect(() => { const id = setInterval(() => window.riftlab.overlayStatus().then(setStatus).catch(() => undefined), 1500); return () => clearInterval(id); }, []);
  useEffect(() => () => { window.riftlab.overlayPreview(false).catch(() => undefined); }, []);
  if (!draft) return <Async state={state}>{() => null}</Async>;
  const save = (changes: Row) => {
    const next = { ...draft, ...changes };
    setDraft(next);
    post("/live/settings", { overlay: changes }).catch(e => toast(e.message));
  };
  const display = displays.find(d => String(d.id) === String(draft.anchor?.display)) ?? displays.find(d => d.primary);
  return <div className="grid-main"><div className="col">
    <Panel title="Overlay window" info="A separate transparent always-on-top window. It is not attached to the game. Use Windows borderless (windowed fullscreen) mode; exclusive fullscreen is not supported.">
      <div className="form-grid">
        <label className="field">Overlay <Segmented value={draft.enabled ? "on" : "off"} onChange={v => save({ enabled: v === "on" })} options={[["off", "Disabled"], ["on", "Enabled"]]} /></label>
        <label className="field">Layout <Segmented value={draft.layout} onChange={v => save({ layout: v })} options={[["minimal", "Minimal"], ["training", "Training"], ["expanded", "Expanded"], ["milestones", "Milestone only"]]} /></label>
        <label className="slider">Opacity <output>{Math.round(draft.opacity * 100)}%</output><input type="range" min={0.2} max={1} step={0.05} value={draft.opacity} onChange={e => save({ opacity: +e.target.value })} /></label>
        <label className="slider">Scale <output>{num(draft.scale, 2)}×</output><input type="range" min={0.6} max={2} step={0.05} value={draft.scale} onChange={e => save({ scale: +e.target.value })} /></label>
        <label className="check"><input type="checkbox" checked={draft.locked} onChange={e => save({ locked: e.target.checked })} /> Lock position <Info>Unlock to drag the overlay with the mouse; the new position is saved when you release it.</Info></label>
        <label className="check"><input type="checkbox" checked={draft.click_through} onChange={e => save({ click_through: e.target.checked })} /> Click-through when locked</label>
        <label className="check"><input type="checkbox" checked={draft.auto_hide} onChange={e => save({ auto_hide: e.target.checked })} /> Hide outside active games</label>
        <label className="field">Visibility hotkey <input defaultValue={draft.hotkey} onBlur={e => e.target.value !== draft.hotkey && save({ hotkey: e.target.value })} placeholder="CommandOrControl+Shift+O" /></label>
      </div>
      <h3>Position</h3>
      <div className="form-grid">
        <label className="field">Display <select value={display ? String(display.id) : ""} onChange={e => save({ anchor: { display: Number(e.target.value), x: draft.anchor?.x ?? 0.985, y: draft.anchor?.y ?? 0.08 } })}>
          {displays.map(d => <option key={d.id} value={String(d.id)}>{d.label}{d.primary ? " (primary)" : ""} · {d.workArea.width}×{d.workArea.height} @ {Math.round(d.scaleFactor * 100)}%</option>)}</select></label>
        <div className="row-actions">{CORNERS.map(([label, x, y]) => <button key={label} className="ghost small" onClick={() => save({ anchor: { display: display?.id ?? 0, x, y } })}>{label}</button>)}</div>
      </div>
      <h3>Saved layouts</h3>
      <div className="row-actions">{Object.entries(draft.saved_layouts ?? {}).map(([name, layout]: [string, any]) => <span key={name} className="chip on">
        <button className="ghost small" onClick={() => save({ ...layout })}>{name}</button>
        <button className="ghost small" aria-label={"Delete " + name} onClick={() => { const next = { ...draft.saved_layouts }; delete next[name]; save({ saved_layouts: next }); }}>×</button></span>)}
        <input value={layoutName} onChange={e => setLayoutName(e.target.value)} placeholder="Layout name" style={{ width: 140 }} />
        <button className="ghost small" disabled={!layoutName.trim()} onClick={() => { const { saved_layouts, enabled, hotkey, ...rest } = draft;
          save({ saved_layouts: { ...(saved_layouts ?? {}), [layoutName.trim()]: rest } }); setLayoutName(""); }}>Save current</button></div>
    </Panel>
    <Panel title="Preview" info="The in-app preview and the preview window use simulated values, labeled as such. They never read a game.">
      <style>{OVERLAY_CSS}</style>
      <div className="overlay-stage"><div style={{ transform: `scale(${draft.scale})`, transformOrigin: "top right", opacity: draft.opacity, position: "absolute",
        right: 12, top: 12 }}><OverlayView session={SIMULATED} layout={draft.layout as OverlayLayout} preview notification={draft.layout === "milestones" ? { label: "25 CS by 5:00" } : null}
          championIcon={<ChampIcon name="Jhin" size={28} link={false} />} /></div><span className="demo">Simulated game screen</span></div>
      <div className="row-actions"><button onClick={() => window.riftlab.overlayPreview(!preview).then(setPreview)}>{preview ? "Close preview window" : "Show preview window on screen"}</button>
        {status && <small className="fine">Window: {status.exists ? (status.visible ? "visible" : "hidden") : "not created"}{status.bounds ? ` at ${status.bounds.x},${status.bounds.y} (${status.bounds.width}×${status.bounds.height})` : ""}
          · click-through {status.clickThrough ? "on" : "off"} · always on top {status.alwaysOnTop ? "yes" : "no"} · hotkey {status.hotkey || "—"}{status.hotkey && !status.hotkeyRegistered ? " (unavailable — choose another)" : ""}</small>}</div>
    </Panel>
  </div><div className="col side">
    <Panel title="What each layout shows">
      <dl className="layout-help"><dt>Minimal</dt><dd>CS, CS per minute and deaths.</dd><dt>Training</dt><dd>Next predetermined milestones with progress.</dd>
        <dt>Expanded</dt><dd>Adds champion, game time, level and K/D/A.</dd><dt>Milestone only</dt><dd>Nothing until a milestone is achieved, then a five-second note.</dd></dl>
      <p className="fine">Values are your own, already visible in the game client. Milestones require the real-time milestone gate. No sounds; one short fade.</p>
    </Panel>
  </div></div>;
}

function Sessions() {
  const data = useData<Row[]>("/live/sessions");
  const { go } = useRouter();
  return <Panel title="Recorded sessions" info="Live sessions are stored separately from the historical archive in live.sqlite3.">
    <Async state={data} label="Reading sessions…">{rows => <DataTable rows={rows} onRow={(r: Row) => go("/live/session/" + r.id)} empty="No live sessions yet." columns={[
      { key: "d", label: "Recorded", render: (r: Row) => dateTime(r.created_ms), sort: (r: Row) => r.created_ms },
      { key: "c", label: "Champion", render: (r: Row) => r.champion ? <span className="champ-cell"><ChampIcon name={r.champion} size={22} link={false} />{champLabel(r.champion)}</span> : <Missing>—</Missing> },
      { key: "m", label: "Mode", render: (r: Row) => (r.game_mode ?? "—") + (r.practice ? " · practice" : "") },
      { key: "r", label: "Result", render: (r: Row) => r.result ?? "—" },
      { key: "s", label: "State", render: (r: Row) => <span className={cls("badge", r.state === "reconciled" ? "green" : r.state === "incomplete" ? "red" : "soft")} title={reasonText(r.reason) ?? undefined}>{STATE_TEXT[r.state] ?? r.state}</span> },
      { key: "x", label: "Official match", render: (r: Row) => r.match_id ? <Link to={routes.match(r.match_id)}>Open →</Link> : <Missing>Not linked</Missing> }]} />}</Async>
  </Panel>;
}

function Policy() {
  return <div className="grid2">
    <Panel title="Implemented compliantly">
      <ul className="facts"><li>Uses only Riot's documented local Live Client Data API (no memory reading, injection, DLLs, automated input or Vanguard interaction).</li>
        <li>Records only the local player's own statistics and events involving them. Other players' scoreboard rows are discarded.</li>
        <li>No enemy cooldowns, hidden information, scouting, predictions, tactical instructions or skill ratings.</li>
        <li>Milestones are your own predetermined training targets; they never tell you what to do in the game.</li>
        <li>The overlay is an independent window; nothing is drawn inside the game process.</li></ul></Panel>
    <Panel title="Your decision before enabling real-time features">
      <p>Riot lists overlays that “provide static data that is available prior to the game” as an approved example, and prohibits products that provide “game-session-specific information that would be previously unknown to the player” or that “dictate player decisions.” Live CS per minute and target comparisons are derived from information already on your screen, but they are not explicitly listed as approved.</p>
      <ul className="facts"><li>Register Draftweaver in the Riot Developer Portal (required for products that serve players) and describe the overlay, then confirm the real-time features are acceptable for your product.</li>
        <li>Until then keep <b>post-game-only mode</b> on: games are recorded and every metric and milestone is shown after the game.</li>
        <li>Policies change. Recheck <a href="https://developer.riotgames.com/docs/lol#game-integrity" onClick={e => e.preventDefault()}>developer.riotgames.com/docs/lol#game-integrity</a> before competitive use.</li></ul></Panel>
  </div>;
}

/* ------------------------------------------------------------------------------------------- report */

const MILESTONE_ICON: Row = { achieved: "✓", missed: "✕", uncertain: "?", void: "–", pending: "○" };

export function LiveReportPage({ id }: { id: string }) {
  const data = useData<Row>("/live/sessions/" + encodeURIComponent(id));
  const toast = useToast();
  const [body, setBody] = useState(""), [time, setTime] = useState("");
  useCrumbs([{ label: "Live", to: "/live?tab=sessions" }, { label: "Post-game report" }], [id]);
  return <Async state={data} label="Building the post-game report…">{r => {
    const s = r.session, f = r.final, h = r.history;
    const end = s.end_game_time;
    const reconcile = () => post("/live/sessions/" + encodeURIComponent(id) + "/reconcile").then(x => { toast("State: " + (STATE_TEXT[x.state] ?? x.state)); invalidate("/live"); data.refresh(); }).catch(e => toast(e.message));
    const addNote = async () => {
      const [m, sec = "0"] = time.split(":"); const t = time.trim() ? +m * 60 + +sec : null;
      try { await post("/live/sessions/" + encodeURIComponent(id) + "/notes", { body, t }); setBody(""); setTime(""); invalidate("/live/sessions/" + id); data.refresh(); } catch (e) { toast((e as Error).message); }
    };
    return <div className="page">
      <header className={cls("player-hero", s.result === "Win" ? "win" : s.result === "Lose" ? "loss" : "")}>
        <ChampIcon name={s.champion} size={64} />
        <div className="hero-title"><span className={cls("hero-result", s.result === "Win" ? "win" : s.result === "Lose" ? "loss" : "remake")}>{s.result === "Win" ? "Victory" : s.result === "Lose" ? "Defeat" : "Result not observed"}</span>
          <h1>{champLabel(s.champion)} <RoleIcon role={s.role} /></h1>
          <p>{s.game_mode}{s.practice ? " · Practice Tool" : ""} · {dateTime(s.start_wall_ms)} · {end != null ? clock(end) : "end not observed"}</p></div>
        <div className="hero-figures"><Stat label="K/D/A" value={`${f.kills ?? "—"}/${f.deaths ?? "—"}/${f.assists ?? "—"}`} />
          <Stat label="CS" value={f.cs ?? "—"} sub={f.cs_granularity > 1 ? "live precision unverified" : "single-CS readings observed"} />
          <Stat label="CS/min" term="CS/min" value={num(f.cs_per_min, 2)} sub="live game clock" />
          <Stat label="Time dead" value={f.time_dead_s == null ? "—" : clock(f.time_dead_s)} sub="approximate, 1 s samples" /></div>
        <div className="hero-actions"><span className={cls("badge", s.state === "reconciled" ? "green" : "soft")}>{STATE_TEXT[s.state] ?? s.state}</span>
          {s.match_id ? <Link to={routes.match(s.match_id)} className="button ghost">Open in Match Explorer →</Link>
            : s.state === "awaiting_result" && <button className="ghost" onClick={reconcile}>Check for official match</button>}</div>
      </header>
      {reasonText(s.reason) && <div className="notice-line">{reasonText(s.reason)}</div>}
      <div className="grid-main"><div className="col">
        <Panel title="Training milestones" info={`Targets: ${s.goals_source ?? "none"}. Decided from live observations; uncertain ones are settled from the official timeline after reconciliation.`}>
          {r.milestones.length ? <ul className="goal-list">{r.milestones.map((m: Row) => <li key={m.key} className={m.state === "achieved" ? "ok" : m.state === "missed" ? "miss" : "na"}>
            <i>{MILESTONE_ICON[m.state]}</i><span>{m.label}</span><b>{m.observed == null ? "—" : num(m.observed, 2)}</b>
            <small>{m.state}{m.decided_by === "official" ? " · official" : m.decided_t != null ? " @ " + clock(m.decided_t) : ""}</small></li>)}</ul>
            : <Missing>No milestones applied (role unknown or unsupported mode).</Missing>}
        </Panel>
        <Panel title="Farming progression" info="Live samples (about one per second, thinned for display).">
          <LineChart height={180} format={v => num(v, 0)} series={[{ name: "CS (live)", color: "#5fc9b4", points: r.series.map((p: Row) => ({ t: p.t * 1000, v: p.cs })) },
            ...(r.reconciliation?.checkpoints?.length ? [{ name: "CS (official)", color: "#e5c07b", dashed: true, points: r.reconciliation.checkpoints.filter((c: Row) => c.official != null).map((c: Row) => ({ t: c.minute * 60000, v: c.official })) }] : [])]} />
          <table className="data"><thead><tr><th>Checkpoint</th><th>Live CS</th><th>Observed at</th><th>Official CS</th></tr></thead><tbody>
            {r.checkpoints.map((c: Row) => <tr key={c.minute}><td>{c.minute}:00</td><td>{c.range ? (c.range[0] === c.range[1] ? c.range[0] : `${c.range[0]}–${c.range[1]}`) : <Missing>no sample within 5 s</Missing>}</td>
              <td>{c.observed_at == null ? "—" : clock(c.observed_at)}</td><td>{r.reconciliation?.checkpoints?.find((x: Row) => x.minute === c.minute)?.official ?? "—"}</td></tr>)}</tbody></table>
          <div className="row-actions">{r.phases.map((p: Row) => <span key={p.phase} className="tag">{p.phase}: {p.cs_per_min == null ? "not observed" : `${num(p.cs_per_min, 2)} CS/min${p.uncertainty ? " ±" + num(p.uncertainty, 2) : ""}`}</span>)}</div>
        </Panel>
        <Panel title="Death-review candidates" info="Each recorded death with its game time. The live data shows when, not why; review the replay to judge it.">
          {r.deaths.length ? <ol className="candidates">{r.deaths.map((d: Row, i: number) => <li key={i}><span className="time">{clock(d.t)}</span>
            <div><b>Death {i + 1}</b> · {d.phase} game{d.approximate ? " · time approximate (no kill event)" : ""}<p>Killed by: {d.killer}{d.assisted ? `, ${d.assisted} assisting` : ""}.</p></div></li>)}</ol>
            : <p className="ok-text">No deaths recorded.</p>}
          {s.match_id && <Link to={routes.match(s.match_id, "coaching")}>Full coaching review in Match Explorer →</Link>}
        </Panel>
        <Panel title="Replay notes">
          <div className="note-form"><input value={time} onChange={e => setTime(e.target.value)} placeholder="mm:ss" className="time-input" aria-label="Game time" />
            <textarea value={body} onChange={e => setBody(e.target.value)} rows={2} placeholder="Note for replay review" />
            <div className="row-actions"><button disabled={!body.trim()} onClick={addNote}>Add note</button></div></div>
          <ul className="notes">{r.notes.map((n: Row) => <li key={n.id}><span className="time">{n.t == null ? "—" : clock(n.t)}</span><p>{n.body}</p><small>{dateTime(n.created_ms)}</small></li>)}</ul>
        </Panel>
      </div><div className="col side">
        {h && <Panel title="Historical comparison" info={`Eligible archived Summoner's Rift games${h.role ? " as " + (ROLES[h.role] ?? h.role) : ""}.`}>
          <table className="data"><thead><tr><th /><th>This game</th><th>{champLabel(s.champion)} avg</th><th>Last 20 avg</th></tr></thead><tbody>
            {[["CS/min", f.cs_per_min, "cs_min"], ["Deaths", f.deaths, "deaths"], ["Kills", f.kills, "kills"]].map(([label, value, key]: any) =>
              <tr key={key}><td>{label}</td><td><b>{num(value, 2)}</b></td><td>{num(h.champion[key].value, 2)} <small>n={h.champion[key].n}</small></td><td>{num(h.recent[key].value, 2)} <small>n={h.recent[key].n}</small></td></tr>)}
          </tbody></table>
          <p className="fine">Personal records in this role: CS/min {num(h.records.cs_min, 2)} · kills {h.records.kills ?? "—"}.</p></Panel>}
        {r.training_block && <Panel title="Training block"><p><b>{r.training_block.name}</b> · {r.training_block.completed_games ?? 0} / {r.training_block.target_games} games</p>
          <p className="fine">{r.training_block.includes_this_match ? "This match counts toward the block." : s.match_id ? "This match is not part of the block (queue, role or date)." : "Counted after reconciliation with the official match."}</p></Panel>}
        {r.reconciliation && <Panel title="Live versus official" info="Final values from the live client compared with the official Match-V5 record.">
          <table className="data"><thead><tr><th /><th>Live</th><th>Official</th></tr></thead><tbody>
            {["kills", "deaths", "assists", "cs"].map(k => <tr key={k}><td>{k}</td><td>{r.reconciliation.live[k] ?? "—"}</td><td>{r.reconciliation.official[k] ?? "—"}</td></tr>)}
            <tr><td>duration</td><td>{clock(r.reconciliation.live.end_game_time)}</td><td>{clock(r.reconciliation.official.duration_s)}</td></tr></tbody></table>
          {r.reconciliation.result_consistent === false && <p className="warn">Live and official results disagree.</p>}</Panel>}
        <Panel title="Recording"><p className="fine">{r.samples_recorded} samples · {r.events_recorded} personal events · session {s.id}</p></Panel>
      </div></div>
    </div>;
  }}</Async>;
}
