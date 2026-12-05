import React from "react";
import { ChampIcon, RoleIcon, champLabel } from "./assets";
import { Panel, Row, cls, pct, useData } from "./core";

/* Team contribution (v1.0 F): component percentiles for all ten players of one match, from /matches/{id}/contribution.
   The composite column appears only when the method's validation passed on this account's stored matches. */

const ORDER = ["combat", "conversion", "laning", "survival", "objectives", "vision"];

export function ContributionPanel({ view }: { view: Row }) {
  const id = view.match?.match_id;
  const state = useData<Row>(id ? "/matches/" + encodeURIComponent(id) + "/contribution" : null);
  const c = state.data;
  if (!c) return null;
  if (!c.available) return <Panel title="Team contribution"><p className="fine">{c.reason}</p></Panel>;
  const byId = new Map<number, Row>(view.participants.map((p: Row) => [p.participant_id, p]));
  const self = view.participants.find((p: Row) => p.is_self);
  const teams = [self?.team_id ?? 100, self?.team_id === 200 ? 100 : 200];
  const failed = (c.validation?.checks ?? []).filter((x: Row) => !x.ok).map((x: Row) => x.check.replace(/_/g, " "));
  const targets: Row = c.opponent_adjustment?.targets ?? {};
  const usable = (k: string) => !!targets[k]?.usable;
  return <Panel title="Team contribution" info={c.note} className="contribution-panel">
    <p className="fine" data-testid="contribution-basis">Compared with players in the same role and result across {c.reference_matches} other stored matches.
      {c.composite_enabled ? " The overall figure is a weighted mean of the available components; it passed this method's validation checks on your matches."
        : ` The overall figure is hidden because validation did not pass on your matches (${failed.join(", ") || "not enough data"}); the components are shown on their own.`}</p>
    <div className="table-scroll"><table className="data dense contribution" data-testid="contribution-table">
      <thead><tr><th>Player</th>{ORDER.map(k => <th key={k} title={c.explain[k]}>{c.labels[k]}</th>)}<th title="Share of the team's gold (acquisition is shown, not scored).">Gold share</th>
        <th title="Gold and CS difference to the lane opponent at 10:00. An arrow shows the value adjusted for the champion matchup and jungle involvement, only where that model passed a held-out test on your matches.">Lane @10</th>
        {c.composite_enabled && <th title={`Weights: ${ORDER.map(k => `${c.labels[k]} ${Math.round(c.weights[k] * 100)}%`).join(", ")}. Missing components are left out and the rest re-weighted.`}>Overall</th>}</tr></thead>
      {teams.map(team => <tbody key={team} className={cls(team === self?.team_id ? "own" : "enemy")}>
        {c.players.filter((p: Row) => p.team_id === team).map((p: Row) => {
          const who = byId.get(p.participant_id) ?? {};
          return <tr key={p.participant_id} className={cls(who.is_self && "self")}>
            <td><RoleIcon role={p.role} label={false} /> <ChampIcon id={who.champion_id} name={who.champion_name} size={20} link={false} /> {who.is_self ? "You" : champLabel(who.champion_name)}</td>
            {ORDER.map(k => <td key={k}>{p.components[k] ? <Score value={p.components[k].score} provisional={p.components[k].provisional} n={p.components[k].cohort_n} /> : <span className="fine" title="Not measurable in this match">—</span>}</td>)}
            <td>{pct(p.gold_share, 0)}</td>
            <td>{p.lane?.gold_diff_10 == null && p.lane?.cs_diff_10 == null ? <span className="fine">—</span> : <span title={p.lane.jungle_for_10 != null ? `Jungle takedowns in lane before 10:00: ${p.lane.jungle_for_10} for, ${p.lane.jungle_against_10} against` : undefined}>
              {([["gold_diff_10", "g"], ["cs_diff_10", " CS"]] as [string, string][]).filter(([k]) => p.lane[k] != null).map(([k, unit], i) => <span key={k}>{i ? " · " : ""}{signedInt(p.lane[k])}{unit}
                {usable(k) && p.lane.adjusted?.[k] != null ? <small className="fine"> → {signedInt(p.lane.adjusted[k])}</small> : null}</span>)}</span>}</td>
            {c.composite_enabled && <td>{p.composite == null ? <span className="fine" title={`Coverage ${Math.round(p.coverage * 100)}%: too few components`}>—</span>
              : <Score value={p.composite} provisional={p.provisional} />}</td>}
          </tr>;
        })}
      </tbody>)}
    </table></div>
    <p className="fine" data-testid="adjustment-basis">{Object.entries(targets).map(([k, t]: [string, any]) => `${k === "gold_diff_10" ? "Gold" : "CS"} @10: ${t.usable
      ? `adjusted (held-out R² ${t.r2_model.toFixed(2)} vs ${t.r2_baseline.toFixed(2)} for the role average, ${t.test_rows} later games)`
      : `raw (${t.reason})`}.`).join(" ")}</p>
    <p className="fine">Percentiles: 50 is typical for the role and result. "~" marks a small comparison group. Not a skill rating, rank or prediction.</p>
  </Panel>;
}

function Score({ value, provisional, n }: { value: number; provisional?: boolean; n?: number }) {
  return <span className={cls("pctl", !provisional && value >= 70 ? "ok-text" : !provisional && value <= 30 ? "miss-text" : "")} title={n ? `Compared with ${n} rows` : undefined}>
    {provisional ? "~" : ""}{Math.round(value)}</span>;
}

const signedInt = (v: number) => (v > 0 ? "+" : "") + Math.round(v);
