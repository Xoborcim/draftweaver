import React, { FormEvent, useEffect, useMemo, useState } from "react";
import { ChampIcon, ChampName, RoleIcon, champLabel } from "../assets";
import {
  Async, Column, DataTable, Empty, Info, Missing, Panel, Row, ROLES, Sample, Segmented, Stat, Tabs, cls, dateText, nice, num, pct, post,
  signed, useData, useToast, invalidate, connected, useConnection,
} from "../core";

/** Local-archive actions (indexing, exports, Riot lookups, role edits) only exist in standalone mode. */
const LOCAL_ONLY = "Uses your local archive — available in standalone mode.";
import { Link, routes, useCrumbs, useRouter } from "../router";

const SERVER_ROUTES: Row = { NA1: "americas", BR1: "americas", LA1: "americas", LA2: "americas", EUW1: "europe", EUN1: "europe", TR1: "europe",
  RU: "europe", ME1: "europe", KR: "asia", JP1: "asia", OC1: "sea", SG2: "sea", TW2: "sea", VN2: "sea" };
const ROLE_ORDER = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"];

export async function chooseExport(path: string, settings: Row, report: (message: string) => void) {
  try {
    const directory = await window.riftlab.exportDirectory();
    if (!directory) return;
    report("Preparing export…");
    await post(path, { ...settings, directory });
    report("Export saved in " + directory);
  } catch (error) { report((error as Error).message); }
}

function Interval({ value, low, high }: { value?: number | null; low?: number | null; high?: number | null }) {
  if (value == null) return <Missing>—</Missing>;
  const l = Math.max(0, low ?? value), h = Math.min(1, high ?? value);
  return <span className="interval" title={`95% interval ${pct(low, 0)} – ${pct(high, 0)}`}><b>{pct(value, 0)}</b>
    <span className="interval-track"><i className="range" style={{ left: l * 100 + "%", width: (h - l) * 100 + "%" }} /><i className="half" /><i className="point" style={{ left: value * 100 + "%" }} /></span></span>;
}

/* --------------------------------------------------------------------------------------------- duo */

export function DuoPage() {
  const { location, setParams } = useRouter();
  const toast = useToast();
  const queue = location.params.get("queue") ?? "420", recent = location.params.get("period") !== "history";
  const minimum = location.params.get("min") ?? "5", partnerId = location.params.get("partner") ?? "";
  const [anonymize, setAnonymize] = useState(false);
  const res = useData<Row>(`/duo?queue=${queue}&recent=${recent}&min_games=${minimum}`, { keep: true });
  useCrumbs([{ label: "Duo Lab" }], []);
  const selected = res.data?.partners.find((r: Row) => r.partner_id === partnerId);
  const isConnected = connected(useConnection());
  return <div className="page">
    <div className="toolbar">
      <Segmented label="Queue" value={queue} onChange={v => setParams({ queue: v, partner: null })} options={[["420", "Solo/Duo"], ["440", "Flex"]]} />
      <Segmented label="Period" value={recent ? "recent" : "history"} onChange={v => setParams({ period: v === "history" ? "history" : null })} options={[["recent", "Last 90 days"], ["history", "All history"]]} />
      <label className="field">Minimum games <select value={minimum} onChange={e => setParams({ min: e.target.value })}>{[1, 3, 5, 10, 20].map(v => <option key={v}>{v}</option>)}</select></label>
      <span className="grow" />
      {isConnected ? <small className="fine">{LOCAL_ONLY.replace("Uses", "Teammate indexing and exports use")}</small> : <>
      <button className="ghost" onClick={() => { toast("Indexing archived teammates…"); post("/duo/discover").then(() => { toast("Teammate index updated."); invalidate("/duo"); res.refresh(); }).catch(e => toast(e.message)); }}>Refresh teammate index</button>
      <label className="check"><input type="checkbox" checked={anonymize} onChange={e => setAnonymize(e.target.checked)} /> Anonymize</label>
      <button className="ghost" onClick={() => chooseExport("/duo/export", { queue: +queue, recent, min_games: +minimum, anonymize }, toast)}>Export view</button></>}
    </div>
    <Async state={res} label="Analyzing shared matches…">{d => <div className="grid-main">
      <div className="col">
        <Panel title="Observed Compatibility Index" info="A weighted index of five measured components. Compare partners within the same queue and the same coverage group; intervals show sampling uncertainty.">
          <p className="fine">{d.personal_matches} personal matches · {d.eligible_partner_count} partners with at least {minimum} shared games · model {d.model_version}</p>
          <DataTable rows={d.partners} initial={["index", "desc"]} onRow={(r: Row) => setParams({ partner: r.partner_id })}
            rowClass={(r: Row) => r.partner_id === partnerId ? "selected-row" : undefined} empty="No partners reach the minimum in this scope." columns={[
            { key: "p", label: "Partner", render: (r: Row) => <span className="who">{r.player_key ? <Link to={routes.player(r.player_key)} className="name-link">{r.riot_id ?? "Unavailable"}</Link> : r.riot_id ?? "Unavailable"}
              {r.favorite ? <span className="badge gold">★</span> : null}</span>, sort: (r: Row) => r.riot_id },
            { key: "g", label: "Games", render: (r: Row) => <Link to={routes.matches({ teammate: r.player_key, queue })}>{r.results.games}</Link>, sort: (r: Row) => r.results.games, align: "right" },
            { key: "wr", label: "Adjusted win rate", render: (r: Row) => <Interval value={r.results.adjusted_win_rate} low={r.results.credible_low} high={r.results.credible_high} />, sort: (r: Row) => r.results.adjusted_win_rate },
            { key: "diff", label: <span>vs your baseline<Info>Matched difference against your games without this partner (same queue and role, then champion/date tiers).</Info></span>,
              render: (r: Row) => r.results.adjusted_win_rate_difference == null ? <Missing>No matched baseline</Missing>
                : <span className={r.results.adjusted_win_rate_difference > 0 ? "pos" : "neg"}>{signed(100 * r.results.adjusted_win_rate_difference, 1)}pp</span>, sort: (r: Row) => r.results.adjusted_win_rate_difference },
            { key: "index", label: "Index", render: (r: Row) => <span className="index-cell"><b>{num(r.rating.observed_compatibility_index, 0)}</b><small>{num(r.rating.sensitivity_low, 0)}–{num(r.rating.sensitivity_high, 0)}</small></span>, sort: (r: Row) => r.rating.observed_compatibility_index },
            { key: "cov", label: <span>Coverage<Info term="Coverage" /></span>, render: (r: Row) => pct(r.rating.coverage, 0), sort: (r: Row) => r.rating.coverage },
            { key: "rank", label: "Group rank", render: (r: Row) => r.rating.rank_within_coverage_group ?? "—", sort: (r: Row) => r.rating.rank_within_coverage_group }]} />
        </Panel>
        {queue === "440" && <Panel title="Recurring Flex groups" info="Observed groups may overlap. Queue membership (premade) is unavailable from Match-V5.">
          <DataTable rows={d.recurring_flex_groups} columns={[{ key: "m", label: "Observed teammates", render: (r: Row) => r.riot_ids.map((n: string | null) => n || "Identity unavailable").join(", ") },
            { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" }]} /></Panel>}
      </div>
      <div className="col side">{selected ? <PartnerDetail p={selected} queue={queue} /> : <Panel title="Partner detail"><Empty title="Select a partner">Choose a row to see components, champion pairings and shared matches.</Empty></Panel>}</div>
    </div>}</Async>
  </div>;
}

/* With and without this partner (v1.0 I): each metric in shared games vs your matched games without them
   (same queue and role, then champion/patch or date tiers). Resource shares are reported, never scored. */
const LOWER_BETTER = new Set(["deaths_per_game", "deaths_per_10m", "early_deaths", "time_dead_seconds"]);
const NEUTRAL = new Set(["gold_share", "damage_share"]);
const RATE = new Set(["kill_participation", "lead_conversion", "deathless_first_10m", "gold_share", "damage_share"]);
const fmt = (key: string, v: number | null | undefined) => v == null ? "—" : RATE.has(key) ? pct(v, 0) : key === "time_dead_seconds" ? `${Math.round(v)} s` : num(v, Math.abs(v) >= 100 ? 0 : 2);
const diffText = (key: string, v: number) => RATE.has(key) ? signed(100 * v, 1) + "pp" : signed(v, Math.abs(v) >= 100 ? 0 : 2);

function WithWithout({ p }: { p: Row }) {
  const rows = Object.entries(p.impact ?? {}).filter(([, v]: [string, any]) => v.shared_matched_n > 0) as [string, Row][];
  if (!rows.length) return null;
  return <Panel title="With and without this partner" info="Your averages in shared games compared with your matched games without this partner (same queue and role; champion, patch or date when enough games exist). n is the number of shared games with a matched comparison. Small n: read as a hint, not a finding.">
    <table className="data dense" data-testid="duo-with-without"><thead><tr><th>Metric</th><th>With</th><th>Without</th><th>Difference</th><th>n</th></tr></thead>
      <tbody>{rows.map(([key, v]) => {
        const d = v.difference, better = d == null || NEUTRAL.has(key) || d === 0 ? null : (d > 0) !== LOWER_BETTER.has(key);
        return <tr key={key}><td>{nice(key)}</td><td>{fmt(key, v.shared_mean)}</td><td>{fmt(key, v.without_mean)}</td>
          <td className={cls(v.shared_matched_n >= 5 && better === true && "pos", v.shared_matched_n >= 5 && better === false && "neg")}>{d == null ? "—" : diffText(key, d)}</td>
          <td>{v.shared_matched_n}</td></tr>;
      })}</tbody></table>
  </Panel>;
}

function Resources({ p }: { p: Row }) {
  const mine = p.impact ?? {}, theirs = p.coordination ?? {};
  const line = (label: string, key: string) => {
    const own = mine[key], partner = theirs["partner_" + key];
    if (!own?.shared_observed_n && !partner?.n) return null;
    const together = theirs["pair_" + key]?.mean ?? null;  // averaged per game over games where both shares are known
    return <tr key={key}><td>{label}</td><td>{pct(own?.shared_mean, 0)}</td><td>{pct(partner?.mean, 0)}</td><td>{pct(together, 0)}</td><td>{pct(own?.without_mean, 0)}</td></tr>;
  };
  const body = [line("Gold", "gold_share"), line("Champion damage", "damage_share")].filter(Boolean);
  if (!body.length) return null;
  return <Panel title="Resources together" info="Share of your team's gold and champion damage in shared games: yours, your partner's, and the two together, next to your own share in matched games without this partner. Taking resources is not good or bad in itself; this shows how the two of you split them.">
    <table className="data dense" data-testid="duo-resources"><thead><tr><th /><th>You</th><th>Partner</th><th>Together</th><th>You, without them</th></tr></thead>
      <tbody>{body}</tbody></table>
  </Panel>;
}

function PartnerDetail({ p, queue }: { p: Row; queue: string }) {
  const [open, setOpen] = useState<string | null>(null);
  const explanations: Row = {
    shared_results: `Matched adjusted win rate ${pct(p.results.matched_adjusted_win_rate, 1)} vs your baseline ${pct(p.results.personal_baseline, 1)} (n=${p.results.matched_shared_results_n} matched, ${p.results.baseline_n} baseline). Prior: ${nice(p.results.prior_source ?? "")}.`,
    performance_impact: Object.entries(p.impact ?? {}).slice(0, 6).map(([k, v]: [string, any]) => `${nice(k)}: ${num(v.shared_mean, 2)} with vs ${num(v.without_mean, 2)} without (n=${v.shared_matched_n})`).join(" · "),
    coordination: Object.entries(p.coordination ?? {}).slice(0, 6).map(([k, v]: [string, any]) => `${nice(k)} ${num(v.mean, 2)} (n=${v.n})`).join(" · "),
    consistency: `Residual death SD ${num(p.consistency?.shared_residual_sd, 2)} with vs ${num(p.consistency?.baseline_residual_sd, 2)} baseline · high-death frequency ${pct(p.consistency?.high_death_frequency, 0)} (n=${p.consistency?.n}).`,
    role_compatibility: (p.role_pairs ?? []).map((r: Row) => `${ROLES[r.personal_role]}/${ROLES[r.partner_role]} ${r.games} games`).join(" · "),
  };
  const champions = useMemo(() => {
    const mine = [...new Set((p.champion_pairs ?? []).map((c: Row) => c.personal_champion))].slice(0, 6) as string[];
    const theirs = [...new Set((p.champion_pairs ?? []).map((c: Row) => c.partner_champion))].slice(0, 6) as string[];
    return { mine, theirs };
  }, [p]);
  const pair = (a: string, b: string) => p.champion_pairs.find((c: Row) => c.personal_champion === a && c.partner_champion === b);
  return <>
    <Panel title={<>{p.player_key ? <Link to={routes.player(p.player_key)} className="name-link">{p.riot_id}</Link> : p.riot_id}</>} actions={<Link to={routes.matches({ teammate: p.player_key, queue })}>{p.results.games} shared matches →</Link>}>
      <div className="stat-grid three"><Stat label="Record" value={`${p.results.wins}W ${p.results.losses}L`} sub={pct(p.results.raw_win_rate, 0) + " raw"} />
        <Stat label="Adjusted" term="Adjusted win rate" value={pct(p.results.adjusted_win_rate, 0)} sub={`${pct(p.results.credible_low, 0)} – ${pct(p.results.credible_high, 0)}`} />
        <Stat label="Index" value={num(p.rating.observed_compatibility_index, 0)} sub={`sensitivity ${num(p.rating.sensitivity_low, 0)}–${num(p.rating.sensitivity_high, 0)}`} /></div>
      <div className="components">{Object.entries(p.components ?? {}).map(([key, value]: [string, any]) => <div key={key} className="component">
        <button className="component-head" onClick={() => setOpen(open === key ? null : key)} aria-expanded={open === key}>
          <span>{nice(key)}</span><span className="hbar accent"><i style={{ width: (value ?? 0) + "%" }} /></span><b>{value == null ? "n/a" : num(value, 0)}</b><i>{open === key ? "−" : "+"}</i></button>
        {open === key && <p className="fine">{explanations[key] || "No additional observations."}</p>}</div>)}</div>
      <p className="fine">Coverage {pct(p.rating.coverage, 0)} · components with missing evidence are excluded and the index is compared only within its coverage group.</p>
    </Panel>
    <WithWithout p={p} />
    <Resources p={p} />
    <Panel title="Champion pairing matrix" info="Rows: your champion. Columns: partner champion. Cells show games and adjusted win rate. Click a cell to open those matches.">
      {champions.mine.length ? <div className="matrix-scroll"><table className="matrix"><thead><tr><th />{champions.theirs.map(c => <th key={c}><ChampIcon name={c} size={24} /></th>)}</tr></thead>
        <tbody>{champions.mine.map(a => <tr key={a}><th><ChampIcon name={a} size={24} /></th>{champions.theirs.map(b => { const cell = pair(a, b);
          return <td key={b} className={cls(cell && (cell.adjusted_win_rate >= .55 ? "hi" : cell.adjusted_win_rate <= .45 ? "lo" : "mid"))} style={{ ["--w" as any]: cell ? Math.min(1, cell.games / 8) : 0 }}>
            {cell ? <Link to={routes.matches({ champion: a, teammate: p.player_key, teammate_champion: b, queue })} title={`${champLabel(a)} + ${champLabel(b)} · ${cell.wins}W ${cell.losses}L · adjusted ${pct(cell.adjusted_win_rate, 0)}`}>
              <b>{cell.games}</b><small>{pct(cell.adjusted_win_rate, 0)}</small></Link> : null}</td>; })}</tr>)}</tbody></table></div> : <Missing>No champion pairings.</Missing>}
    </Panel>
    <Panel title="Shared matches"><div className="shared-list">{p.history.slice(0, 15).map((h: Row) => <Link key={h.match_id} to={routes.match(h.match_id)} className={cls("shared-row", h.won ? "win" : "loss")}>
      <ChampIcon name={h.personal_champion} size={24} link={false} /><span>+</span><ChampIcon name={h.partner_champion} size={24} link={false} />
      <span>{ROLES[h.personal_role] ?? "—"} / {ROLES[h.partner_role] ?? "—"}</span><small>{dateText(h.started_ms)}</small><b>{h.won ? "W" : "L"}</b></Link>)}</div></Panel>
  </>;
}

/* -------------------------------------------------------------------------------------------- team */

export function TeamPage() {
  const catalog = useData<Row[]>("/team");
  const { location, setParams } = useRouter();
  const toast = useToast();
  const friend = location.params.get("member") ?? "self";
  const queue = location.params.get("queue") ?? "420", days = location.params.get("days") ?? "", mode = location.params.get("mode") ?? "all";
  const [cohort, setCohort] = useState<string[]>([]);
  const [tab, setTab] = useState<"roles" | "groups" | "explorer" | "friends">("roles");
  const people = catalog.data ?? [];
  useEffect(() => { setCohort(friend === "self" ? [] : ["self"]); }, [friend]);
  useCrumbs([{ label: "Team Lab" }], []);
  const q = new URLSearchParams({ queue, mode, cohort: cohort.join(",") });
  if (days) q.set("days", days);
  const profile = useData<Row>(people.length ? "/team/" + encodeURIComponent(friend) + "?" + q : null, { keep: true });
  const name = (id: string) => people.find(p => p.member_id === id)?.riot_id ?? id;
  return <div className="page">
    <div className="toolbar">
      <Segmented label="Queue" value={queue} onChange={v => setParams({ queue: v })} options={[["420", "Solo/Duo"], ["440", "Flex"]]} />
      <select aria-label="Period" value={days} onChange={e => setParams({ days: e.target.value })}><option value="">All time</option><option value="90">Last 90 days</option><option value="30">Last 30 days</option></select>
      <Tabs small value={tab} onChange={setTab} tabs={[["roles", "Role performance"], ["groups", "Groups & pairings"], ["explorer", "Team configurations"], ["friends", "Tracked friends"]]} />
    </div>
    <div className="people-strip">{people.map(p => <button key={p.member_id} className={cls("person", p.member_id === friend && "on")} onClick={() => setParams({ member: p.member_id })}>
      <span className="avatar-sm">{p.riot_id.slice(0, 2)}</span><span><b>{p.riot_id.split("#")[0]}</b><small>{p.member_id === "self" ? "You" : p.official_ranks?.length ? p.official_ranks.map((r: Row) => r.tier[0] + r.tier.slice(1).toLowerCase() + " " + r.division)[0] : "Tracked"}</small></span>
      <span className="prefs">{(p.preferred_roles ?? []).map((r: string) => <RoleIcon key={r} role={r} label={false} size={12} />)}</span></button>)}
      {!people.length && !catalog.busy && <Empty title="No accounts yet" />}</div>
    {tab === "roles" && <>
      <Panel title={<>Role matrix · {name(friend)}</>} actions={<>
        <Segmented label="Cohort" value={mode} onChange={v => setParams({ mode: v })} options={[["all", "All games"], ["with", "With selected"], ["without", "Without selected"]]} />
        {friend !== "self" && people.find(p => p.member_id === friend)?.player_key && <Link to={routes.player(people.find(p => p.member_id === friend)!.player_key)}>Profile →</Link>}</>}
        info="Role samples are never mixed. Adjusted win rate uses a beta prior from the account's record in other roles of this queue.">
        <div className="cohort">{people.filter(p => p.member_id !== friend).map(p => <label key={p.member_id} className="check"><input type="checkbox" checked={cohort.includes(p.member_id)}
          onChange={() => setCohort(cohort.includes(p.member_id) ? cohort.filter(x => x !== p.member_id) : [...cohort, p.member_id])} />{p.riot_id.split("#")[0]}</label>)}
          <small className="fine">Selected accounts define “with” and “without”. Partial matches are excluded from both.</small></div>
        <Async state={profile} label="Loading role observations…">{d => <>
          <div className="role-cards">{d.role_columns.map((r: Row) => <article key={r.role} className={cls("role-card", r.games === 0 && "empty")}>
            <header><RoleIcon role={r.role} size={18} /><b>{r.games}</b><small>games</small></header>
            <Interval value={r.adjusted_win_rate?.value} low={r.adjusted_win_rate?.low} high={r.adjusted_win_rate?.high} />
            <dl><dt>Raw win rate</dt><dd><Sample value={r.win_rate} percent digits={0} /></dd>
              <dt>Deathless 10 min</dt><dd><Sample value={r.deathless_10} percent digits={0} /></dd>
              <dt>{nice(r.role_metric.name)}</dt><dd><Sample value={r.role_metric} /></dd>
              {r.checkpoints.map((cp: Row) => <React.Fragment key={cp.minute}><dt>Gold diff @{cp.minute}</dt><dd><Sample value={cp.gold_difference} digits={0} /></dd></React.Fragment>)}</dl>
            <div className="role-champs">{r.champions.slice(0, 4).map((c: Row) => <span key={c.champion} title={`${champLabel(c.champion)} · ${c.games} games`}><ChampIcon name={c.champion} size={22} /><small>{c.games}</small></span>)}</div>
            {r.games > 0 && friend === "self" && <Link to={routes.matches({ role: r.role, queue })} className="fine">Matches →</Link>}
          </article>)}</div>
          {d.comparisons.length > 0 && <Panel title="With versus without" flush info="Matched comparisons by queue and role, then champion/patch or date tiers. Associations only.">
            <div className="wvw">{d.comparisons.map((r: Row) => { const diff = r.contrasts.win_rate.difference; return <div key={r.role} className="wvw-row">
              <RoleIcon role={r.role} /><span>{r.with_games} with · {r.without_games} without · {r.partial_excluded} partial</span>
              <div className="diverge"><i className={diff?.value > 0 ? "pos" : "neg"} style={{ width: Math.min(50, Math.abs((diff?.value ?? 0) * 100)) + "%", [diff?.value > 0 ? "left" : "right"]: "50%" } as any} /></div>
              <Sample value={diff} percent /></div>; })}</div></Panel>}
        </>}</Async>
        <RolePreferences member={people.find(p => p.member_id === friend)} onSaved={() => { catalog.refresh(); toast("Role preferences saved."); }} />
      </Panel>
    </>}
    {tab === "groups" && <Groups people={people} queue={queue} days={days} />}
    {tab === "explorer" && <Explorer people={people} queue={queue} days={days} />}
    {tab === "friends" && <Friends people={people} catalog={catalog} queue={queue} days={days} />}
  </div>;
}

function RolePreferences({ member, onSaved }: { member?: Row; onSaved(): void }) {
  const [state, setState] = useState<Row>({});
  const isConnected = connected(useConnection());
  const toast = useToast();
  useEffect(() => { if (member) setState(Object.fromEntries(ROLE_ORDER.map(r => [r, member.role_locks?.includes(r) ? "lock" : member.excluded_roles?.includes(r) ? "exclude" : member.preferred_roles?.includes(r) ? "prefer" : ""]))); }, [member?.member_id]);
  if (!member) return null;
  const save = () => post("/team/" + encodeURIComponent(member.member_id) + "/roles", {
    locks: ROLE_ORDER.filter(r => state[r] === "lock"), excluded: ROLE_ORDER.filter(r => state[r] === "exclude"), preferred: ROLE_ORDER.filter(r => state[r] === "prefer"),
  }).then(onSaved).catch(e => toast(e.message));
  return <div className="role-prefs"><h3>Role preferences · {member.riot_id.split("#")[0]}<Info>Locks force the role in the configuration explorer; excluded roles are never assigned; preferred roles feed the preference component.</Info></h3>
    <div className="pref-grid">{ROLE_ORDER.map(r => <div key={r} className="pref"><RoleIcon role={r} />
      <Segmented label={ROLES[r] + " preference"} value={state[r] ?? ""} onChange={v => setState({ ...state, [r]: v })} options={[["", "Neutral"], ["prefer", "Prefer"], ["lock", "Lock"], ["exclude", "Exclude"]]} /></div>)}</div>
    {isConnected ? <p className="fine">Role preferences are stored in your local archive. Try changes here for the configuration explorer; saving them is available in standalone mode.</p>
      : <button onClick={save}>Save role preferences</button>}</div>;
}

function Groups({ people, queue, days }: { people: Row[]; queue: string; days: string }) {
  const groups = useData<Row[]>("/team/groups?queue=" + queue + (days ? "&days=" + days : ""));
  const [left, setLeft] = useState("self"), [right, setRight] = useState("");
  const pairs = useData<Row>(right && left !== right ? `/team/pairs?queue=${queue}&left=${encodeURIComponent(left)}&right=${encodeURIComponent(right)}${days ? "&days=" + days : ""}` : null);
  return <div className="grid2">
    <Panel title="Recurring tracked groups" info="Overlapping archived teammate groups within the selected queue and period.">
      <Async state={groups} label="Reading team appearances…">{rows => <DataTable rows={rows} columns={[
        { key: "m", label: "Group", render: (r: Row) => r.members.join(", ") }, { key: "g", label: "Games", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" },
        { key: "l", label: "Last seen", render: (r: Row) => dateText(r.last_seen_ms), sort: (r: Row) => r.last_seen_ms }]} />}</Async></Panel>
    <Panel title="Champion pairing explorer" actions={<><select aria-label="First" value={left} onChange={e => setLeft(e.target.value)}>{people.map(p => <option key={p.member_id} value={p.member_id}>{p.riot_id}</option>)}</select>
      <select aria-label="Second" value={right} onChange={e => setRight(e.target.value)}><option value="">Select…</option>{people.filter(p => p.member_id !== left).map(p => <option key={p.member_id} value={p.member_id}>{p.riot_id}</option>)}</select></>}>
      {!right ? <Empty title="Choose two accounts" /> : <Async state={pairs} label="Checking shared role pairings…">{d => d.pairings.length ? d.pairings.map((r: Row) => <div key={r.roles.join()} className="pairing-block">
        <h3><RoleIcon role={r.roles[0]} /> + <RoleIcon role={r.roles[1]} /> <small>n={r.n}</small></h3>
        <DataTable rows={r.pairs} dense columns={[{ key: "c", label: "Champions", render: (p: Row) => <span className="champ-cell">{p.champions.map((c: string) => <ChampIcon key={c} name={c} size={22} />)}{p.champions.map(champLabel).join(" + ")}</span> },
          { key: "g", label: "Games", render: (p: Row) => p.games, align: "right" }, { key: "raw", label: "Raw", render: (p: Row) => pct(p.raw_win_rate, 0) },
          { key: "adj", label: "Adjusted", render: (p: Row) => <Sample value={p.adjusted_win_rate} percent digits={0} /> }]} /></div>) : <Empty title="No shared role pairings" />}</Async>}
    </Panel></div>;
}

function Explorer({ people, queue, days }: { people: Row[]; queue: string; days: string }) {
  // Availability: who can play now. Remembered on this PC; defaults to everyone (up to nine), always including you.
  const AVAILABLE_KEY = "draftweaver.team.available";
  const known = people.map(p => p.member_id);
  const [members, setMembersState] = useState<string[]>(() => {
    try { const saved = JSON.parse(localStorage.getItem(AVAILABLE_KEY) ?? "null"); if (Array.isArray(saved)) return ["self", ...saved.filter((x: unknown) => typeof x === "string" && x !== "self")]; } catch { /* ignore */ }
    return [];
  });
  const setMembers = (next: string[]) => { setMembersState(next); localStorage.setItem(AVAILABLE_KEY, JSON.stringify(next)); };
  useEffect(() => { if (!members.length && known.length) setMembersState(["self", ...known.filter(x => x !== "self")].slice(0, 9)); }, [known.join()]);
  const available = members.filter(x => known.includes(x));
  const [weights, setWeights] = useState<Row>({ role_performance: 35, champion_proficiency: 25, observed_teammate_compatibility: 20, consistency: 10, role_preference: 10 });
  const [result, setResult] = useState<Row>(), [busy, setBusy] = useState(false);
  const toast = useToast();
  const evaluate = () => { setBusy(true); post("/team/explore", { members: available, queue: +queue, days: days ? +days : null, weights }).then(setResult).catch(e => toast(e.message)).finally(() => setBusy(false)); };
  return <Panel title="Team configuration explorer" info="Choose five to nine people. With more than five, every lineup of five that includes you is tried, with all 120 role assignments each. A role needs at least three observed games for an account. Weights are provisional and editable.">
    <h3 className="avail-title">Who is available?</h3>
    <div className="cohort" data-testid="team-availability">{people.map(p => <label key={p.member_id} className="check"><input type="checkbox" checked={members.includes(p.member_id)} disabled={p.member_id === "self"}
      onChange={() => setMembers(members.includes(p.member_id) ? members.filter(x => x !== p.member_id) : [...members, p.member_id])} />{p.riot_id.split("#")[0]}</label>)}
      <button disabled={available.length < 5 || available.length > 9 || busy} onClick={evaluate}>{busy ? "Evaluating…" : "Evaluate assignments"}</button>
      <small className="fine">{available.length} available{available.length < 5 ? " · at least five needed" : available.length > 9 ? " · at most nine" : available.length > 5 ? " · Draftweaver picks the best five" : ""}</small></div>
    <details><summary>Compatibility weights</summary><div className="weights">{Object.entries(weights).map(([k, v]) => <label key={k} className="slider">{nice(k)} <output>{v}</output>
      <input type="range" min={0} max={60} value={v} onChange={e => setWeights({ ...weights, [k]: +e.target.value })} /></label>)}</div></details>
    {!result ? <Empty title="Select yourself and four to eight group members" /> : <>
      <p className="fine">{result.lineups_tested > 1 ? `${result.lineups_tested} lineups · ` : ""}{result.assignments_tested} assignments tested · {result.supported_assignments} supported by observed games</p>
      {result.configurations.length ? <div className="configs">{result.configurations.map((c: Row, i: number) => <article key={i} className="config">
        <header><b>#{i + 1}</b><span className="score">{num(c.score, 0)}</span><small>coverage {pct(c.coverage, 0)} · sensitivity {num(c.sensitivity.low, 0)}–{num(c.sensitivity.high, 0)}</small></header>
        <div className="diagram">{ROLE_ORDER.map(role => { const a = c.assignment.find((x: Row) => x.role === role);
          const tip = a ? [`${a.games} games as ${ROLES[role]}` + (a.role_share != null ? ` (${pct(a.role_share, 0)} of their games)` : ""),
            a.win_rate ? `adjusted win rate ${pct(a.win_rate.value, 0)} (${pct(a.win_rate.low, 0)}–${pct(a.win_rate.high, 0)})` : null,
            a.deaths?.value != null ? `${num(a.deaths.value, 1)} deaths per game` : null, a.cs_min?.value != null ? `${num(a.cs_min.value, 1)} CS/min` : null,
            a.established === false ? "fewer than 10 games: limited evidence" : null].filter(Boolean).join(" · ") : undefined;
          return <div key={role} className={cls("slot", role.toLowerCase(), a?.established === false && "limited")} title={tip}><RoleIcon role={role} size={16} /><b>{a?.riot_id?.split("#")[0] ?? "—"}</b>
            <small>n={a?.games ?? 0}{a?.established === false ? " · limited" : ""}</small></div>; })}</div>
        <p className="fine">{Object.entries(c.components).map(([k, v]) => nice(k) + " " + num(v as number, 0)).join(" · ")}</p>
        {c.least_evidence && <p className="fine" data-testid="team-evidence">Least evidence: {c.least_evidence.riot_id?.split("#")[0]} as {ROLES[c.least_evidence.role]} ({c.least_evidence.games} games)
          {c.limited_roles ? ` · ${c.limited_roles} of 5 roles have fewer than 10 games` : " · every role has at least 10 games"}.</p>}
        {c.bench?.length > 0 && <p className="fine" data-testid="team-bench">Sitting out: {c.bench.map((r: string) => r.split("#")[0]).join(", ")}</p>}
        <p className="fine">Pair evidence: {c.role_pair_evidence.map((p: Row) => p.roles.map((r: string) => ROLES[r]).join("/") + " n=" + p.n).join(" · ") || "none"}</p></article>)}</div>
        : <Empty title="No supported configuration">Every role in an assignment needs at least three observed games for that account.</Empty>}</>}
  </Panel>;
}

function Friends({ people, catalog, queue, days }: { people: Row[]; catalog: Row; queue: string; days: string }) {
  const [riot, setRiot] = useState(""), [platform, setPlatform] = useState("NA1"), [anonymize, setAnonymize] = useState(false);
  const toast = useToast();
  const isConnected = connected(useConnection());
  const register = (event: FormEvent) => {
    event.preventDefault(); toast("Resolving Riot account…");
    post("/team", { riot_id: riot, platform, region: SERVER_ROUTES[platform] }).then(r => { toast(r.riot_id + " registered."); setRiot(""); invalidate("/team"); catalog.refresh(); }).catch(e => toast(e.message));
  };
  if (isConnected) return <Panel title="Tracked accounts in this group">
    <p className="fine">Tracked accounts are managed by your group administrator (Administration → Tracked accounts). Syncing, exports and rank
      refreshes run on the server or in standalone mode; this PC never calls the Riot API while connected.</p>
    <DataTable rows={people} columns={[
      { key: "a", label: "Account", render: (p: Row) => <b>{p.riot_id}</b> },
      { key: "r", label: "Official rank observation", render: (p: Row) => p.official_ranks?.length ? p.official_ranks.map((r: Row) => `${r.queue_id === 420 ? "Solo" : "Flex"} ${r.tier} ${r.division} · ${dateText(r.observed_at_ms)}`).join(", ") : <Missing>Unavailable</Missing> }]} />
  </Panel>;
  return <Panel title="Tracked friends" actions={<><label className="check"><input type="checkbox" checked={anonymize} onChange={e => setAnonymize(e.target.checked)} /> Anonymize</label>
    <button className="ghost" onClick={() => chooseExport("/team/export", { queue: +queue, days: days ? +days : null, anonymize }, toast)}>Export roles and groups</button></>}>
    <form onSubmit={register} className="inline-form"><input value={riot} onChange={e => setRiot(e.target.value)} placeholder="Game name#Tag" required aria-label="Riot ID" />
      <select value={platform} onChange={e => setPlatform(e.target.value)} aria-label="Platform">{Object.keys(SERVER_ROUTES).map(p => <option key={p}>{p}</option>)}</select>
      <button type="submit">Register friend</button><small className="fine">Or open any archived teammate’s profile and choose “Track as friend”.</small></form>
    <DataTable rows={people} columns={[
      { key: "a", label: "Account", render: (p: Row) => p.player_key ? <Link to={routes.player(p.player_key)} className="name-link">{p.riot_id}</Link> : <b>{p.riot_id}</b> },
      { key: "r", label: "Official rank observation", render: (p: Row) => p.official_ranks?.length ? p.official_ranks.map((r: Row) => `${r.queue_id === 420 ? "Solo" : "Flex"} ${r.tier} ${r.division} · ${dateText(r.observed_at_ms)}`).join(", ") : <Missing>Unavailable</Missing> },
      { key: "x", label: "Actions", render: (p: Row) => <span className="row-actions">
        <button className="ghost small" onClick={() => post("/sync", { mode: "history", member_id: p.member_id }).then(() => toast("Sync started. Progress appears in the status bar.")).catch(e => toast(e.message))}>Sync history</button>
        {p.member_id !== "self" && <button className="ghost small" onClick={() => post("/team/" + encodeURIComponent(p.member_id) + "/rank").then(() => { toast("Rank observations refreshed."); catalog.refresh(); }).catch(e => toast(e.message))}>Refresh rank</button>}</span> }]} />
  </Panel>;
}
