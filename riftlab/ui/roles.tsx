import React from "react";
import { ChampIcon, RoleIcon, champLabel } from "./assets";
import { Async, Panel, Row, cls, int, pct, useData } from "./core";

/* Role performance profiles (v1.0 G) from /roles: experience, pool, win rate with interval, metrics with role
   baselines and shrunk estimates, contribution components. Observed performance in stored games, not skill. */

const ROLE_NAMES: Row = { TOP: "Top", JUNGLE: "Jungle", MIDDLE: "Mid", BOTTOM: "Bot", UTILITY: "Support" };
const SHARE = new Set(["kill_participation", "damage_share", "gold_share"]);
const fmt = (key: string, v: number | null | undefined) => v == null ? "—" : SHARE.has(key) ? pct(v, 0) : Math.abs(v) >= 100 ? int(v) : v.toFixed(1);

export function RoleProfiles() {
  const state = useData<Row>("/roles");
  return <Async state={state} label="Building role profiles…">{data => <div data-testid="role-profiles">
    <p className="fine">{data.note}</p>
    <div className="role-strip">{data.roles.map((r: Row) => <a key={r.role} href={"#role-" + r.role} className={cls("role-chip", !r.games && "empty")}>
      <RoleIcon role={r.role} label={false} /> {ROLE_NAMES[r.role]} <small>{r.games} games</small></a>)}</div>
    {data.roles.filter((r: Row) => r.games > 0).sort((a: Row, b: Row) => b.games - a.games).map((r: Row) => <RoleCard key={r.role} role={r} labels={data.labels} min={data.minimum_games} composite={data.composite_enabled} />)}
    {data.roles.every((r: Row) => !r.games) && <p className="fine">No eligible Summoner's Rift games yet.</p>}
  </div>}</Async>;
}

function RoleCard({ role: r, labels, min, composite }: { role: Row; labels: Row; min: number; composite: boolean }) {
  const wr = r.win_rate;
  const comp = r.contribution;
  return <Panel title={<span id={"role-" + r.role}><RoleIcon role={r.role} /> {ROLE_NAMES[r.role]}</span> as any} className="role-card"
    actions={!r.established ? <span className="badge soft" title={`Fewer than ${min} games: read with caution`}>Limited sample</span> : undefined}>
    <div className="stat-grid">
      <div className="stat"><span>Games</span><strong>{int(r.games)}</strong><small>{pct(r.share, 0)} of your games · {r.pool_size} champions</small></div>
      <div className="stat"><span>Win rate</span><strong>{wr ? pct(wr.rate, 0) : "—"}</strong><small>{wr ? `95%: ${pct(wr.low, 0)}–${pct(wr.high, 0)}` : ""}</small></div>
      {composite && comp.composite && <div className="stat"><span>Typical contribution</span><strong>{Math.round(comp.composite.mean)}</strong>
        <small>{comp.composite.spread != null ? `game-to-game spread ±${Math.round(comp.composite.spread)}` : ""} · {comp.composite.n} games</small></div>}
    </div>
    <div className="member-line">{r.champions.map((c: Row) => <span key={c.champion_name} className="chip" title={`${c.wins} wins`}>
      <ChampIcon id={c.champion_id} name={c.champion_name} size={20} link={false} />{champLabel(c.champion_name)} · {c.games}</span>)}</div>
    <table className="data dense"><thead><tr><th>Measure</th><th>Your average</th><th>95% interval</th><th title="Your average pulled toward the role's typical value; small samples move more.">Adjusted</th><th>Typical for role</th><th>Games</th></tr></thead>
      <tbody>{r.metrics.filter((m: Row) => m.n > 0).map((m: Row) => {
        const better = m.higher_is_better, gap = m.shrunk != null && m.baseline != null ? m.shrunk - m.baseline : null;
        const tone = better == null || gap == null || !m.interval ? "" : (better ? m.interval.low > m.baseline : m.interval.high < m.baseline) ? "ok-text"
          : (better ? m.interval.high < m.baseline : m.interval.low > m.baseline) ? "miss-text" : "";
        return <tr key={m.metric}><td>{m.label}</td><td className={tone}>{fmt(m.metric, m.mean)}</td>
          <td className="fine">{m.interval ? `${fmt(m.metric, m.interval.low)} – ${fmt(m.metric, m.interval.high)}` : "—"}</td>
          <td>{fmt(m.metric, m.shrunk)}</td><td className="fine">{fmt(m.metric, m.baseline)}</td><td>{m.n}</td></tr>;
      })}</tbody></table>
    {Object.keys(comp.components).length > 0 && <div className="member-line fine">Contribution components (50 = typical for the role):
      {Object.entries(comp.components as Row).map(([k, c]: [string, any]) => <span key={k} title={`${c.n} games`}> {labels[k]} <b>{Math.round(c.mean)}</b></span>)}</div>}
    <p className="fine">Green or red only when the 95% interval lies entirely above or below the typical value for the role.</p>
  </Panel>;
}
