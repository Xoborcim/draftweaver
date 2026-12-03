import React, { useMemo, useState } from "react";
import { ChampIcon, ChampName, Items, RoleIcon, champLabel, useMeta } from "../assets";
import {
  Async, DataTable, Empty, Form, Missing, Panel, Row, ROLES, Sample, Segmented, Stat, ago, clock, cls, dateText, filterQuery, int, kilo,
  num, pct, queueName, useData, useWorkspace, GlobalFilters, signed,
} from "../core";
import { Link, routes, useCrumbs, useRouter } from "../router";
import { MatchRow } from "./matches";

/* --------------------------------------------------------------------------------------- champions */

export function ChampionsPage({ filters }: { filters: GlobalFilters }) {
  const data = useData<Row>("/analytics" + filterQuery({ ...filters, champion: "" }), { keep: true });
  const workspace = useWorkspace();
  const { go } = useRouter();
  useCrumbs([{ label: "Champions" }], []);
  const favorites = workspace.favorites.filter(f => f.kind === "champion");
  return <div className="page">
    {favorites.length > 0 && <div className="fav-strip">{favorites.map(f => <Link key={f.key} to={routes.champion(f.key)} className="fav">
      <ChampIcon name={f.key} size={28} link={false} /><span>{champLabel(f.key)}</span></Link>)}</div>}
    <Async state={data} label="Summarizing champion pool…">{a => <Panel title="Champion pool" info="Per champion, role and queue. Adjusted win rate shrinks small samples toward your record on other champions in the same role and queue.">
      <DataTable rows={a.champions} initial={["games", "desc"]} onRow={(r: Row) => go(routes.champion(r.champion, "?role=" + r.role + (r.queue ? "&queue=" + r.queue : "")))} columns={[
        { key: "c", label: "Champion", render: (r: Row) => <span className="champ-cell"><ChampIcon name={r.champion} size={28} link={false} /><b>{champLabel(r.champion)}</b>
          {workspace.isFavorite("champion", r.champion) && <span className="badge gold">★</span>}</span>, sort: (r: Row) => r.champion },
        { key: "role", label: "Role", render: (r: Row) => <RoleIcon role={r.role} />, sort: (r: Row) => r.role },
        { key: "q", label: "Queue", render: (r: Row) => queueName(r.queue, true), sort: (r: Row) => r.queue },
        { key: "games", label: "Games", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" },
        { key: "wr", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent digits={0} />, sort: (r: Row) => r.win_rate.value },
        { key: "adj", label: "Adjusted", render: (r: Row) => <Sample value={r.bayesian_win_rate} percent digits={0} />, sort: (r: Row) => r.bayesian_win_rate?.value },
        { key: "cs", label: "CS/min", render: (r: Row) => <Sample value={r.cs_min} />, sort: (r: Row) => r.cs_min.value },
        { key: "d", label: "Deaths", render: (r: Row) => <Sample value={r.deaths} />, sort: (r: Row) => r.deaths.value },
        { key: "f", label: "Familiarity", render: (r: Row) => pct(r.familiarity_share, 0), sort: (r: Row) => r.familiarity_share }]} />
    </Panel>}</Async>
  </div>;
}

/* ------------------------------------------------------------------------------------------- players */

export function PlayersPage() {
  const data = useData<Row[]>("/players");
  const workspace = useWorkspace();
  const { go } = useRouter();
  useCrumbs([{ label: "Players" }], []);
  return <div className="page"><Async state={data} label="Indexing archived players…">{rows => <Panel title="Archived players" info="Players who appear in at least two of your archived matches, plus tracked friends. No Riot requests are made from this page.">
    <DataTable rows={rows} onRow={(r: Row) => go(routes.player(r.player_key))} initial={["with", "desc"]} columns={[
      { key: "p", label: "Riot ID", render: (r: Row) => <span><b>{r.riot_id ?? "Unavailable"}</b> {r.tracked && <span className="badge">Tracked</span>} {workspace.isFavorite("player", r.player_key) && <span className="badge gold">★</span>}</span>, sort: (r: Row) => r.riot_id },
      { key: "with", label: "Games together", render: (r: Row) => r.with_games, sort: (r: Row) => r.with_games, align: "right" },
      { key: "wr", label: "Record together", render: (r: Row) => r.with_games ? `${r.with_wins}W ${r.with_games - r.with_wins}L · ${pct(r.with_wins / r.with_games, 0)}` : "—", sort: (r: Row) => r.with_games ? r.with_wins / r.with_games : null },
      { key: "g", label: "All shared", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" },
      { key: "l", label: "Last seen", render: (r: Row) => ago(r.last_ms), sort: (r: Row) => r.last_ms }]} /></Panel>}</Async></div>;
}

/* ------------------------------------------------------------------------------------------- records */

export function RecordsPage() {
  const [role, setRole] = useState(""), [queue, setQueue] = useState("");
  const data = useData<Row>("/records?" + new URLSearchParams({ ...(role ? { role } : {}), ...(queue ? { queue } : {}) }), { keep: true });
  useCrumbs([{ label: "Personal records" }], []);
  return <div className="page">
    <div className="toolbar"><select aria-label="Role" value={role} onChange={e => setRole(e.target.value)}><option value="">All roles</option>
      {Object.keys(ROLES).map(r => <option key={r} value={r}>{ROLES[r]}</option>)}</select>
      <select aria-label="Queue" value={queue} onChange={e => setQueue(e.target.value)}><option value="">All queues</option><option value="420">Ranked Solo/Duo</option><option value="440">Ranked Flex</option></select>
      {data.data && <span className="fine">{data.data.games} eligible games · longest win streak {data.data.longest_win_streak}</span>}</div>
    <Async state={data} label="Ranking personal records…">{r => <div className="record-grid">{r.records.map((rec: Row) => <Panel key={rec.metric} title={rec.label} info={`Top five of ${rec.n} games with this value recorded.` + (rec.metric === "cs_min" ? " Games under 15 minutes are excluded." : "")}>
      {rec.entries.length ? <ol className="record-list">{rec.entries.map((e: Row, i: number) => <li key={e.match_id}>
        <span className="rank">{i + 1}</span><ChampIcon id={e.champion_id} name={e.champion_name} version={e.game_version} size={26} />
        <Link to={routes.match(e.match_id)}><b>{rec.metric === "first_death_ms" ? clock(e.value) : rec.metric === "kill_participation" ? pct(e.value, 0) : rec.metric.includes("diff") ? signed(e.value) : num(e.value, 2)}</b></Link>
        <small>{queueName(e.queue_id, true)} · {dateText(e.started_ms)}</small><span className={e.won ? "pos" : "neg"}>{e.won ? "W" : "L"}</span></li>)}</ol> : <Missing>No data</Missing>}
    </Panel>)}</div>}</Async>
  </div>;
}

/* ------------------------------------------------------------------------------------------ activity */

export function ActivityPage() {
  const data = useData<Row>("/activity");
  const sessions = useData<Row>("/sessions?ranked=true");
  const { go } = useRouter();
  const [selected, setSelected] = useState<string | null>(null);
  useCrumbs([{ label: "Activity" }], []);
  const days = useMemo(() => {
    const map = new Map<string, Row[]>();
    for (const g of data.data?.games ?? []) {
      const d = new Date(g[0]); const key = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
      map.set(key, [...(map.get(key) ?? []), g]);
    }
    return map;
  }, [data.data]);
  const weeks = useMemo(() => {
    const end = new Date(); end.setHours(0, 0, 0, 0);
    const start = new Date(end); start.setDate(start.getDate() - 7 * 52 - end.getDay());
    const result: Date[][] = [];
    for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
      if (d.getDay() === 0) result.push([]);
      (result.at(-1) ?? result[result.push([]) - 1]).push(new Date(d));
    }
    return result;
  }, []);
  const key = (d: Date) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  const max = Math.max(1, ...[...days.values()].map(v => v.length));
  const picked = selected ? days.get(selected) ?? [] : [];
  return <div className="page">
    <Panel title="Activity calendar" info="Games per local day over the last year. Color shows volume; the dot shows that day's result balance.">
      <Async state={data} label="Building calendar…">{() => <div className="calendar">
        <div className="cal-grid">{weeks.map((week, i) => <div key={i} className="cal-week">{week.map(d => { const games = days.get(key(d)) ?? [];
          const wins = games.filter(g => g[1] === 1).length;
          return <button key={key(d)} className={cls("cal-day", selected === key(d) && "on")} disabled={!games.length}
            style={{ ["--level" as any]: games.length / max }} title={`${d.toDateString()} · ${games.length} games · ${wins}W ${games.length - wins}L`}
            onClick={() => setSelected(key(d))}>{games.length ? <i className={wins * 2 > games.length ? "w" : wins * 2 < games.length ? "l" : "e"} /> : null}</button>; })}</div>)}</div>
        <div className="cal-legend"><span>Less</span>{[0, .25, .5, .75, 1].map(l => <i key={l} style={{ ["--level" as any]: l }} />)}<span>More</span></div>
      </div>}</Async>
      {selected && <div className="day-detail"><h3>{new Date(selected + "T12:00").toDateString()} · {picked.length} games</h3>
        <div className="day-games">{picked.map(g => <button key={g[4]} className={cls("day-game", g[1] === 1 ? "win" : "loss")} onClick={() => go(routes.match(g[4]))}>
          <ChampIcon name={g[3]} size={26} link={false} /><span>{queueName(g[2], true)}</span><small>{new Date(g[0]).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</small></button>)}</div></div>}
    </Panel>
    <Panel title="Ranked sessions" info="A session ends after a 90-minute gap between matches. Ranked Solo/Duo and Flex only; LP is not available from Match-V5.">
      <Async state={sessions} label="Grouping sessions…">{s => <>
        <div className="form-line"><span>Last 20 ranked</span><Form games={s.form} onOpen={id => go(routes.match(id))} /></div>
        <div className="sessions">{s.sessions.slice(0, 20).map((row: Row) => <div key={row.started_ms} className={cls("session", row.wins > row.losses ? "up" : row.wins < row.losses ? "down" : "")}>
          <div className="session-head"><b>{dateText(row.started_ms)}</b><span>{new Date(row.started_ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })} · {Math.round((row.ended_ms - row.started_ms) / 60000)} min</span>
            <strong>{row.wins}W {row.losses}L</strong><small>{num(row.deaths_per_game)} deaths/game · {num(row.cs_min)} CS/min</small></div>
          <div className="session-games">{row.matches.map((m: Row) => <Link key={m.match_id} to={routes.match(m.match_id)} className={cls("session-game", m.won ? "win" : "loss")} title={`${champLabel(m.champion_name)} ${m.kills}/${m.deaths}/${m.assists}`}>
            <ChampIcon id={m.champion_id} name={m.champion_name} version={m.game_version} size={30} link={false} /></Link>)}</div></div>)}
          {!s.sessions.length && <Empty title="No ranked sessions" />}</div></>}</Async>
    </Panel>
  </div>;
}

/* ------------------------------------------------------------------------------------------ bookmarks */

export function BookmarksPage() {
  const data = useData<Row>("/matches?bookmarked=true&limit=200");
  const workspace = useWorkspace();
  const notes = workspace;
  useCrumbs([{ label: "Bookmarks" }], []);
  return <div className="page"><Async state={data} label="Loading bookmarks…">{r => r.matches.length ?
    <div className="match-list expanded">{r.matches.map((m: Row) => <MatchRow key={m.match_id} match={m} />)}</div>
    : <Empty title="No bookmarked matches">Use ☆ on any match row or match page to keep it here.</Empty>}</Async></div>;
}

/* ------------------------------------------------------------------------------------------- compare */

const COMPARE: [string, string, (p: Row, v: Row) => number | null | undefined, (v: any) => string][] = [
  ["kda", "KDA", p => p.kda, v => num(v, 2)], ["kills", "Kills", p => p.kills, int], ["deaths", "Deaths", p => p.deaths, int],
  ["assists", "Assists", p => p.assists, int], ["cs", "CS", p => p.cs, int], ["cs_min", "CS/min", p => p.cs_min, v => num(v)],
  ["gold", "Gold", p => p.gold, kilo], ["damage", "Champion damage", p => p.damage_to_champions, kilo],
  ["dshare", "Damage share", p => p.damage_share, v => pct(v, 0)], ["kp", "Kill participation", p => p.kill_participation, v => pct(v, 0)],
  ["vision", "Vision score", p => p.vision_score, int], ["dead", "Time dead", p => p.time_dead_s == null ? null : p.time_dead_s * 1000, clock],
  ["cs10", "CS at 10:00", (_, v) => v.summary?.facts?.cs_at?.["10"], int], ["gd10", "Gold diff at 10:00", (_, v) => v.summary?.facts?.gold_diff_at_10, signed],
];

export function ComparePage() {
  const { location, setParams } = useRouter();
  const a = location.params.get("a"), b = location.params.get("b");
  const left = useData<Row>(a ? "/matches/" + encodeURIComponent(a) : null);
  const right = useData<Row>(b ? "/matches/" + encodeURIComponent(b) : null);
  const recent = useData<Row>("/matches?limit=30");
  useCrumbs([{ label: "Compare matches" }], []);
  const picker = (slot: "a" | "b", value: string | null) => <select aria-label={"Match " + slot.toUpperCase()} value={value ?? ""} onChange={e => setParams({ [slot]: e.target.value })}>
    <option value="">Choose a match…</option>{value && !recent.data?.matches.some((m: Row) => m.match_id === value) && <option value={value}>{value}</option>}
    {(recent.data?.matches ?? []).map((m: Row) => <option key={m.match_id} value={m.match_id}>{dateText(m.started_ms)} · {champLabel(m.champion_name)} · {m.won ? "W" : "L"} {m.kills}/{m.deaths}/{m.assists}</option>)}</select>;
  const self = (view?: Row) => view?.participants.find((p: Row) => p.is_self);
  return <div className="page">
    <div className="toolbar">{picker("a", a)}<span>vs</span>{picker("b", b)}<span className="fine">Tip: open any match and choose Compare…</span></div>
    {left.data && right.data ? <Panel title="Side by side">
      <div className="compare-head">{[left.data, right.data].map((v, i) => { const p = self(v); return <Link key={i} to={routes.match(v.match.match_id)} className={cls("compare-card", p?.won ? "win" : "loss")}>
        <ChampIcon id={p?.champion_id} name={p?.champion_name} version={v.match.game_version} size={44} link={false} />
        <div><b>{champLabel(p?.champion_name)} · {p?.won ? "Victory" : "Defeat"}</b><small>{queueName(v.match.queue_id, true)} · {dateText(v.match.started_ms)} · {clock((v.match.duration_s ?? 0) * 1000)}</small></div></Link>; })}</div>
      <table className="data compare-table"><tbody>{COMPARE.map(([key, label, get, format]) => {
        const l = get(self(left.data)!, left.data!), r = get(self(right.data)!, right.data!);
        const better = l == null || r == null || l === r ? 0 : (key === "deaths" || key === "dead" ? (l < r ? -1 : 1) : (l > r ? -1 : 1));
        return <tr key={key}><td className={cls("num", better === -1 && "better")}>{l == null ? "—" : format(l)}</td><th>{label}</th><td className={cls("num", better === 1 && "better")}>{r == null ? "—" : format(r)}</td></tr>; })}</tbody></table>
      <p className="fine">Highlighted values are better for the listed metric. Games may differ in duration, queue and role.</p>
    </Panel> : <Empty title="Choose two matches to compare" />}
  </div>;
}
