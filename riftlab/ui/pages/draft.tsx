import React, { useEffect, useMemo, useState } from "react";
import { ChampIcon, RoleIcon, champLabel } from "../assets";
import { Empty, Panel, Row, cls, int } from "../core";
import { useCrumbs } from "../router";
// The recovered Draftweaver engine, vendored byte-for-byte (see draft/PROVENANCE.md).
// @ts-ignore: plain ES module without types
import { aggregate, recommend, recommendBans, rolePickMinimum, validateDataset } from "../../draft/engine.js";

/* Draft Buddy (v1.0 K): manual draft planning only. The user enters picks and bans by hand; nothing is read from
   the League client. Recommendations come from the bundled 25,000-match snapshot (one patch, anonymous matches),
   checked against its recorded SHA-256 in the main process before use. */

const ROLES = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"] as const;
const ROLE_NAMES: Record<string, string> = { TOP: "Top", JUNGLE: "Jungle", MIDDLE: "Mid", BOTTOM: "Bot", UTILITY: "Support" };
const TIERS = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"];
const WEIGHTS: [string, string][] = [["balanced", "Balanced"], ["lane", "Lane matchup"], ["team", "Team synergy"], ["blind", "Safe blind pick"]];
type Side = "blue" | "red";
type Board = { blue: Record<string, string>; red: Record<string, string>; bans: string[] };
const EMPTY: Board = { blue: {}, red: {}, bans: [] };

let cached: Promise<Row> | null = null;
function loadDataset(): Promise<Row> {
  cached ??= window.riftlab.draftDataset().then(result => {
    if (!result.ok) throw new Error(result.error);
    return validateDataset(JSON.parse(result.json));
  });
  cached.catch(() => { cached = null; });
  return cached;
}

/** Age in whole days of the newest match in the snapshot. */
export function snapshotAge(matches: Row[], now = Date.now()) {
  const newest = matches.reduce((max, m) => Math.max(max, m.timestamp), 0);
  return { newest, days: Math.floor((now - newest) / 86_400_000) };
}

export function DraftPage() {
  useCrumbs([{ label: "Draft Buddy" }], []);
  const [dataset, setDataset] = useState<Row | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { loadDataset().then(setDataset, e => setError(String(e?.message ?? e))); }, []);
  if (error) return <div className="page"><Empty title="Draft Buddy is unavailable">{error}</Empty></div>;
  if (!dataset) return <div className="page"><p className="fine" data-testid="draft-loading">Loading and verifying the draft dataset…</p></div>;
  return <DraftPlanner dataset={dataset} />;
}

function DraftPlanner({ dataset }: { dataset: Row }) {
  const [side, setSide] = useState<Side>("blue");
  const [role, setRole] = useState<string>("MIDDLE");
  const [weights, setWeights] = useState("balanced");
  const [queue, setQueue] = useState("");
  const [cohort, setCohort] = useState("all");
  const [board, setBoard] = useState<Board>(EMPTY);
  const [minRate, setMinRate] = useState(0.5);
  const meta = dataset.meta, patch = dataset.matches[0]?.patch;
  const age = useMemo(() => snapshotAge(dataset.matches), [dataset]);
  const agg = useMemo(() => aggregate(dataset, { queue: queue || undefined, cohort }), [dataset, queue, cohort]);
  const champions = useMemo(() => [...agg.picks.keys()].sort((a: string, b: string) => champLabel(a).localeCompare(champLabel(b))), [agg]);
  const taken = new Set([...Object.values(board.blue), ...Object.values(board.red), ...board.bans].filter(Boolean));
  // A champion must appear in this role in at least minRate% of the selected matches (the original Draftweaver
  // default, 0.5%), so rare off-role picks with a lucky handful of games do not top the list.
  const minGames = draftMinimum(agg.total, minRate);
  const picks = useMemo(() => recommend(agg, { role, side, weights, minGames, blue: board.blue, red: board.red, bans: board.bans }).slice(0, 12),
    [agg, role, side, weights, minGames, board]);
  const bans = useMemo(() => recommendBans(agg, { side, minGames, blue: board.blue, red: board.red, bans: board.bans }).slice(0, 6),
    [agg, side, minGames, board]);
  const setPick = (team: Side, r: string, value: string) => setBoard(b => ({ ...b, [team]: { ...b[team], [r]: value } }));
  const setBan = (i: number, value: string) => setBoard(b => { const next = [...b.bans]; next[i] = value; return { ...b, bans: next.filter((x, j) => x || j < next.length - 1) }; });

  return <div className="page draft-page" data-testid="draft-page">
    <div className="review-banner draft-notice" role="note" data-testid="draft-notice">
      <strong>Historical data · patch {patch}</strong>
      <span>{int(dataset.matches.length)} anonymous ranked matches ({(meta.requestedRegions ?? []).map((r: string) => r.toUpperCase().replace(/\d+$/, "")).join(", ")}),
        newest {age.days} days old. Champion changes since patch {patch} are not reflected; use these figures as a starting point, not as current balance.</span>
    </div>
    <div className="review-banner" role="note" data-testid="draft-live-gate">
      <strong>Manual planning</strong>
      <span>You enter picks and bans yourself. Reading champion select from the League client is turned off until Riot's policy on live draft recommendations is confirmed.</span>
    </div>

    <Panel title="Settings">
      <div className="filters draft-filters">
        <label>Your side <select value={side} onChange={e => setSide(e.target.value as Side)}><option value="blue">Blue</option><option value="red">Red</option></select></label>
        <label>Your role <select value={role} onChange={e => setRole(e.target.value)} data-testid="draft-role">{ROLES.map(r => <option key={r} value={r}>{ROLE_NAMES[r]}</option>)}</select></label>
        <label>Priority <select value={weights} onChange={e => setWeights(e.target.value)}>{WEIGHTS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <label>Queue <select value={queue} onChange={e => setQueue(e.target.value)}><option value="">Solo and flex</option><option value="solo">Ranked solo/duo</option><option value="flex">Ranked flex</option></select></label>
        <label title="Matches were sampled from players on this ladder tier; the other nine players' ranks are unknown.">Sampled ladder tier <select value={cohort} onChange={e => setCohort(e.target.value)}>
          <option value="all">All tiers</option>{TIERS.map(t => <option key={t} value={t}>{t[0] + t.slice(1).toLowerCase()}</option>)}</select></label>
        <label title="How often a champion must have been played in this role to be suggested.">Minimum sample <select value={minRate} onChange={e => setMinRate(Number(e.target.value))}>
          {[0.25, 0.5, 1, 2].map(r => <option key={r} value={r}>{r}% of matches</option>)}</select></label>
        <span className="fine">{int(agg.total)} matches in this selection · at least {int(minGames)} games per suggestion</span>
        <button className="ghost small" onClick={() => setBoard(EMPTY)}>Clear draft</button>
      </div>
    </Panel>

    <datalist id="draft-champions">{champions.filter((c: string) => !taken.has(c)).map((c: string) => <option key={c} value={c}>{champLabel(c)}</option>)}</datalist>
    <div className="draft-board">
      {(["blue", "red"] as Side[]).map(team => <Panel key={team} title={`${team === "blue" ? "Blue" : "Red"} side${team === side ? " (you)" : ""}`} className={cls("draft-team", team)}>
        {ROLES.map(r => <div key={r} className={cls("draft-slot", team === side && r === role && "mine")}>
          <RoleIcon role={r} />
          {board[team][r] ? <ChampIcon name={board[team][r]} size={24} link={false} /> : <span className="asset fallback" style={{ width: 24, height: 24 }} />}
          <ChampionInput value={board[team][r] ?? ""} onChange={v => setPick(team, r, v)} champions={champions} testid={`draft-${team}-${r}`} />
        </div>)}
      </Panel>)}
      <Panel title="Bans" className="draft-bans">
        {Array.from({ length: Math.min(10, board.bans.length + 1) }, (_, i) =>
          <ChampionInput key={i} value={board.bans[i] ?? ""} onChange={v => setBan(i, v)} champions={champions} testid={`draft-ban-${i}`} />)}
      </Panel>
    </div>

    <div className="grid-main"><div className="col">
      <Panel title={`Suggested ${ROLE_NAMES[role]} picks`} info="Score = smoothed win rate in this role, plus matchup and synergy effects with the champions already entered, plus a small popularity tie-breaker. It is a ranking aid, not a predicted win probability.">
        {picks.length === 0 ? <p className="fine">No champion has at least {minGames} games in this role and selection.</p> :
          <table className="data dense" data-testid="draft-picks"><thead><tr><th>Champion</th><th>Score</th><th>Win rate (95%)</th><th>Games</th><th>Matchup</th><th>Synergy</th><th>Blind pick</th></tr></thead>
            <tbody>{picks.map((p: Row) => <tr key={p.champion}>
              <td><button className="link" onClick={() => !taken.has(p.champion) && setPick(side, role, p.champion)} title="Put in your slot">
                <ChampIcon name={p.champion} size={22} link={false} /> {champLabel(p.champion)}</button></td>
              <td>{p.score.toFixed(1)}</td>
              <td>{p.winRate.toFixed(1)}% <small className="fine">({p.interval[0].toFixed(0)}–{p.interval[1].toFixed(0)})</small></td>
              <td>{int(p.games)}</td>
              <td className={signClass(p.counter)}>{signed(p.counter)}{p.counterPairs.length ? <small className="fine"> vs {p.counterPairs.length}</small> : null}</td>
              <td className={signClass(p.synergy)}>{signed(p.synergy)}{p.synergyPairs.length ? <small className="fine"> with {p.synergyPairs.length}</small> : null}</td>
              <td>{blindText(p.blind)}</td>
            </tr>)}</tbody></table>}
      </Panel>
    </div><div className="col side">
      <Panel title="Suggested bans" info="Champions the enemy side could still pick that are strong in this selection or good against the champions your side has entered.">
        <ul className="plain" data-testid="draft-bans-suggested">{bans.map((b: Row) => <li key={b.champion}>
          <button className="link" onClick={() => !taken.has(b.champion) && setBan(board.bans.length, b.champion)}><ChampIcon name={b.champion} size={20} link={false} /> {champLabel(b.champion)}</button>
          <small className="fine"> {ROLE_NAMES[b.role]} · {b.winRate.toFixed(1)}% in {int(b.games)} games</small></li>)}</ul>
      </Panel>
      <Panel title="About these numbers">
        <p className="fine">Source: {meta.source}. Collected {new Date(meta.generatedAt).toLocaleDateString()} for patch {patch}; match identities were removed at collection. Win rates are shrunk toward 50% so small samples do not dominate; matchup and synergy effects compare a pairing with what the two champions' own win rates would predict.</p>
      </Panel>
    </div></div>
  </div>;
}

function ChampionInput({ value, onChange, champions, testid }: { value: string; onChange(v: string): void; champions: string[]; testid: string }) {
  const [text, setText] = useState(value ? champLabel(value) : "");
  useEffect(() => { setText(value ? champLabel(value) : ""); }, [value]);
  const commit = (input: string) => {
    const t = input.trim().toLowerCase();
    if (!t) { onChange(""); return; }
    const match = champions.find(c => c.toLowerCase() === t || champLabel(c).toLowerCase() === t);
    if (match) onChange(match); else setText(value ? champLabel(value) : "");
  };
  return <input className="draft-input" list="draft-champions" value={text} placeholder="Champion" data-testid={testid}
    onChange={e => { setText(e.target.value); if (champions.includes(e.target.value)) onChange(e.target.value); }}
    onBlur={e => commit(e.target.value)} onKeyDown={e => { if (e.key === "Enter") commit((e.target as HTMLInputElement).value); }} />;
}

/** Smallest per-role game count for a suggestion: the engine's rate rule, never below 30 games. */
export function draftMinimum(total: number, rate: number) { return Math.max(30, rolePickMinimum(total, rate)); }

const signed = (v: number) => (v > 0 ? "+" : "") + v.toFixed(1);
const signClass = (v: number) => v > 0.5 ? "ok-text" : v < -0.5 ? "miss-text" : "";
function blindText(blind: Row | null) {
  if (!blind) return "—";
  if (blind.status === "revealed") return "Opponent known";
  if (blind.status === "sparse") return <span className="fine">Too few matchups</span>;
  return <span title={blind.threats?.map((t: Row) => champLabel(t.champion)).join(", ")}>{blind.penalty < 0.75 ? "Safe" : blind.penalty < 2 ? "Some risk" : "Risky"}</span>;
}
