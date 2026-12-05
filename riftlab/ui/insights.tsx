import React from "react";
import { Empty, Panel, Row, cls, num, pct, post, useData, useToast } from "./core";
import { GOAL_LABELS } from "../desktop/goals";

/* Recurring patterns across the player's own games (riftlab/insights.py). Only patterns with enough games and a
   confidence interval above one third are called recurring; changes are labelled real only when their interval
   excludes zero. "Use as goal" saves into the LOCAL training goals of this PC (never the server). */

const CHANGE_TEXT: Row = { improved: "Improved", declined: "Declined", within_normal_variation: "No clear change", insufficient: "Not enough games" };

export function InsightsPanel({ role, training, onSaved, compact }: { role?: string; training?: Row; onSaved?(): void; compact?: boolean }) {
  const data = useData<Row>("/insights" + (role ? "?role=" + role : ""));
  const toast = useToast();
  if (data.error) return null;
  const d = data.data;
  const useGoal = async (goal: Row) => {
    const current = (training?.goal_versions ?? []).find((v: Row) => v.role === role)?.goals ?? {};
    await post("/training/goals", { role, targets: { ...current, [goal.goal]: goal.target } });
    toast(`Goal saved on this PC: ${GOAL_LABELS[goal.goal] ?? goal.goal} ${goal.target}.`);
    onSaved?.();
  };
  return <Panel title="Recurring patterns" info={d?.method}>
    {!d ? <p className="fine">Reading your games…</p> : !d.enough_data ? <Empty title="Not enough games yet">
      Patterns need at least {d.minimum_games} Summoner’s Rift games{role ? " in this role" : ""}; {d.games} so far.</Empty> : <>
      <p className="fine">Your last {d.games} Summoner’s Rift games{role ? " in this role" : ""}.</p>
      {d.weaknesses.length ? <ul className="insight-list" data-testid="weaknesses">{d.weaknesses.map((w: Row) => <li key={w.pattern} className="miss">
        <b>{w.label}</b><span>{w.interval.count} of {w.games} games ({pct(w.interval.rate, 0)}; likely {pct(w.interval.low, 0)}–{pct(w.interval.high, 0)})</span>
        {w.suggested_goal && role && <button className="small" onClick={() => useGoal(w.suggested_goal)}>
          Goal: {GOAL_LABELS[w.suggested_goal.goal] ?? w.suggested_goal.goal} {num(w.suggested_goal.target, 2)} (now {num(w.suggested_goal.current, 2)})</button>}
        {w.suggested_goal && !role && <small>Pick a role to turn this into a goal.</small>}
      </li>)}</ul> : <p className="ok-text">No recurring problem pattern in these games.</p>}
      {d.strengths.length > 0 && <ul className="insight-list">{d.strengths.map((s: Row) => <li key={s.pattern} className="ok">{s.text}</li>)}</ul>}
      {!compact && <table className="data dense"><thead><tr><th>Recent change</th><th>Last {10}</th><th>Before</th><th></th></tr></thead><tbody>
        {d.changes.map((c: Row) => <tr key={c.metric}><td>{c.label}</td><td>{c.recent != null ? num(c.recent, 1) : "—"}</td><td>{c.baseline != null ? num(c.baseline, 1) : "—"}</td>
          <td><span className={cls("badge", c.state === "improved" ? "green" : c.state === "declined" ? "red" : "soft")}>{CHANGE_TEXT[c.state]}</span></td></tr>)}
      </tbody></table>}
    </>}
  </Panel>;
}

/* Resource efficiency (v1.0 A): what your resources turned into, next to the players in your role in the same
   matches. "Above"/"below" only when the 95% interval of your average excludes their average. */
const EFF_STATE: Row = { above: ["Above your role", "green"], below: ["Below your role", "red"], typical: ["Typical for your role", "soft"], insufficient: ["Not enough games", "soft"] };
const SHARE = new Set(["gold_share", "damage_share"]);

export function EfficiencyPanel({ role }: { role?: string }) {
  const data = useData<Row>("/insights" + (role ? "?role=" + role : ""));
  const e = data.data?.efficiency;
  if (data.error || !e || !e.metrics?.length) return null;
  const show = (key: string, v: number | null | undefined) => v == null ? "—" : SHARE.has(key) ? pct(v, 0) : num(v, key === "damage_to_gold_share" ? 2 : 0);
  return <Panel title="Resource efficiency" info={e.note}>
    <p className="fine">Your last {e.games} Summoner’s Rift games{role ? " in this role" : ""}, compared with the players in the same role in those matches.</p>
    <table className="data dense" data-testid="efficiency"><thead><tr><th /><th>You</th><th>Role average</th><th /></tr></thead><tbody>
      {e.metrics.map((m: Row) => <tr key={m.metric}><td>{m.label}</td>
        <td title={m.interval ? `95% interval ${show(m.metric, m.interval.low)} – ${show(m.metric, m.interval.high)} (${m.n} games)` : `${m.n} games`}>{show(m.metric, m.mean)}</td>
        <td title={`${m.baseline_n} player-games`}>{show(m.metric, m.baseline)}</td>
        <td><span className={cls("badge", EFF_STATE[m.state][1])}>{EFF_STATE[m.state][0]}</span></td></tr>)}
    </tbody></table>
  </Panel>;
}
