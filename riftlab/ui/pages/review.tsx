import React from "react";
import { ChampIcon, champLabel } from "../assets";
import { Panel, Row, cls, kilo, num, pct, useData } from "../core";
import { useRouter } from "../router";
import { MatchPage, goalTarget, goalValue, useMatchGoals } from "./match";

/** Post-game review: a concise summary of the game that just finished, then the full Match Explorer below it.
 *  Every line comes from the stored match, its timeline, the player's own history (benchmarks) and the local training
 *  goals of this PC. Without a timeline, timeline-based observations are omitted and the page says so. */
export function ReviewPage({ id }: { id: string }) {
  const { go } = useRouter();
  const data = useData<Row>("/matches/" + encodeURIComponent(id));
  const view = data.data;
  return <div className="review-page" data-testid="review-page" data-timeline={view ? String(!!view.timeline?.available) : "loading"}>
    <div className="review-banner" role="note">
      <strong>Post-game review</strong>
      {view && !view.timeline?.available && <span data-testid="review-no-timeline">{Date.now() - (view.match.started_ms ?? 0) < 2 * 86_400_000
        ? "Riot has not published this match's timeline yet. Laning, deaths and economy over time appear once it arrives; the next refresh fetches it automatically."
        : "No timeline is stored for this match, so laning, deaths and economy over time are not available."}</span>}
      <button className="ghost small" onClick={() => go("/sync")}>Data sync</button>
    </div>
    {view && <Summary view={view} />}
    <MatchPage id={id} />
  </div>;
}

function Summary({ view }: { view: Row }) {
  const self = view.participants.find((p: Row) => p.is_self);
  const coaching = view.coaching;
  const goals = useMatchGoals(view);
  const insights = useData<Row>(self?.role ? "/insights?role=" + self.role : null);
  if (!self || !view.match.eligible) return null;
  const notable = (coaching?.benchmarks ?? []).filter((b: Row) => b.percentile != null && b.n >= 8)
    .map((b: Row) => ({ ...b, good: b.higher_is_better ? b.percentile : 1 - b.percentile }));
  const best = notable.filter((b: Row) => b.good >= .75).sort((a: Row, b: Row) => b.good - a.good).slice(0, 2);
  const worst = notable.filter((b: Row) => b.good <= .25).sort((a: Row, b: Row) => a.good - b.good).slice(0, 2);
  const missed = goals.goals.filter((g: Row) => g.passed === false);
  const recurring = (insights.data?.weaknesses ?? []) as Row[];
  // Priorities: missed goals first (the player chose them), then recurring patterns this game repeated; at most three.
  const priorities: string[] = [
    ...missed.map((g: Row) => `${g.label}: ${goalValue(g)} this game, target ${goalTarget(g)}.`),
    ...recurring.filter(w => repeated(w.pattern, view)).map(w => `${w.label} happened again (${w.interval.count} of your last ${w.games} games).`),
  ].slice(0, 3);
  const team = view.participants.filter((p: Row) => p.team_id === self.team_id);
  return <div className="grid-main review-summary" data-testid="review-summary"><div className="col">
    <Panel title={`${self.won ? "Victory" : "Defeat"} · ${champLabel(self.champion_name)}`}>
      <p>{self.kills}/{self.deaths}/{self.assists} · {num(self.cs_min)} CS/min · {pct(self.kill_participation, 0)} kill participation · {pct(self.damage_share, 0)} of team damage</p>
      {best.length > 0 && <p className="ok-text">Above your usual: {best.map((b: Row) => `${b.label} (better than ${Math.round(b.good * 100)}% of ${b.n} comparable games)`).join("; ")}.</p>}
      {worst.length > 0 && <p className="miss-text">Below your usual: {worst.map((b: Row) => `${b.label} (lower than ${Math.round((1 - b.good) * 100)}% of ${b.n} comparable games)`).join("; ")}.</p>}
      {(coaching?.hypotheses ?? []).slice(0, 2).map((h: string, i: number) => <p key={i} className="fine">{h}</p>)}
      <h3>Next game</h3>
      {priorities.length ? <ol className="priorities" data-testid="review-priorities">{priorities.map((p, i) => <li key={i}>{p}</li>)}</ol>
        : <p className="fine">No missed goal and no recurring pattern repeated in this game.</p>}
    </Panel>
  </div><div className="col side">
    <Panel title="Training goals (this PC)">
      {goals.goals.length ? <ul className="goal-list">{goals.goals.map((g: Row) => <li key={g.goal} className={g.passed == null ? "na" : g.passed ? "ok" : "miss"}>
        <i>{g.passed == null ? "–" : g.passed ? "✓" : "✕"}</i><span>{g.label}</span><b>{goalValue(g)}</b><small>target {goalTarget(g)}</small></li>)}</ul>
        : <p className="fine">No goals set for this role. Set some on the Training page.</p>}
    </Panel>
    <Panel title="Your team" info="Each player's share of the team's kills (participation), damage and gold. Shares describe this game only.">
      <table className="data dense"><thead><tr><th></th><th>KP</th><th>Damage</th><th>Gold</th></tr></thead><tbody>
        {team.map((p: Row) => <tr key={p.participant_id} className={cls(p.is_self && "self")}>
          <td><ChampIcon id={p.champion_id} name={p.champion_name} size={20} link={false} /> {p.is_self ? "You" : champLabel(p.champion_name)}</td>
          <td>{pct(p.kill_participation, 0)}</td><td>{pct(p.damage_share, 0)}</td><td>{kilo(p.gold)} ({pct(p.gold_share, 0)})</td></tr>)}
      </tbody></table>
    </Panel>
  </div></div>;
}

/** Whether this game shows the recurring pattern again (same definitions as riftlab/insights.py). */
function repeated(pattern: string, view: Row): boolean {
  const f = view.summary?.facts ?? {};
  switch (pattern) {
    case "early_deaths": return (f.early_deaths ?? 0) > 0;
    case "lane_cs_deficit": return f.cs_diff_at_10 != null && f.cs_diff_at_10 <= -10;
    case "lane_gold_deficit": return f.gold_diff_at_10 != null && f.gold_diff_at_10 <= -500;
    case "midgame_deaths": return !!f.mid_minutes && f.mid_deaths != null && f.mid_deaths * 10 / f.mid_minutes >= 3;
    case "lead_not_converted": return (f.gold_diff_at_10 ?? 0) > 500 && view.summary?.won === false;
    case "midgame_cs_decline": {
      const cs = f.cs_at ?? {};
      return cs["15"] > 0 && cs["25"] != null && ((cs["25"] - cs["15"]) / 10) / (cs["15"] / 15) < .75;
    }
    default: return false;
  }
}
