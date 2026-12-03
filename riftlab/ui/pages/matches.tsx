import React, { useEffect, useMemo, useState } from "react";
import { ChampIcon, ChampName, Items, RoleIcon, RuneIcon, SpellIcon, champLabel, useMeta } from "../assets";
import { Async, Empty, Row, ROLES, Segmented, ago, cls, dateText, duration, int, kda, num, pct, query, queueName, useData, useDebounced, useWorkspace, Info, Missing } from "../core";
import { Link, routes, useCrumbs, useRouter } from "../router";

const PAGE = 40;

export function MatchesPage() {
  const { location, setParams, go } = useRouter();
  const params = location.params;
  const workspace = useWorkspace();
  const mode = (workspace.preferences.history_mode as string) || "expanded";
  const [text, setText] = useState(params.get("q") ?? "");
  const debounced = useDebounced(text, 260);
  useEffect(() => { if ((params.get("q") ?? "") !== debounced) setParams({ q: debounced, page: null }); }, [debounced]);
  const page = Math.max(1, +(params.get("page") ?? 1));
  const filters = Object.fromEntries(["queue", "role", "champion", "patch", "result", "teammate", "teammate_champion",
    "opponent_champion", "block_id", "bookmarked", "q", "from", "to"].map(k => [k, params.get(k) ?? ""]));
  const path = "/matches" + query({
    queue: filters.queue, role: filters.role, champion: filters.champion, patch: filters.patch, result: filters.result,
    teammate: filters.teammate, teammate_champion: filters.teammate_champion, opponent_champion: filters.opponent_champion,
    block_id: filters.block_id, bookmarked: filters.bookmarked === "1" ? "true" : "", q: filters.q,
    since_ms: filters.from ? Date.parse(filters.from) : "", until_ms: filters.to ? Date.parse(filters.to) + 86_400_000 : "",
    offset: (page - 1) * PAGE, limit: PAGE,
  });
  const data = useData<Row>(path, { keep: true });
  const set = (update: Row) => setParams({ ...update, page: null });
  const facets = data.data?.facets;
  const teammateName = useMemo(() => {
    if (!filters.teammate || !data.data) return null;
    for (const match of data.data.matches) for (const mate of match.teammates) if (mate.player_key === filters.teammate) return mate.riot_id;
    return null;
  }, [data.data, filters.teammate]);
  useCrumbs([{ label: "Match history", to: "/matches" }], []);
  const active = Object.entries(filters).filter(([k, v]) => v && !["q"].includes(k));
  const total = data.data?.total ?? 0, pages = Math.max(1, Math.ceil(total / PAGE));
  return <div className="page matches-page">
    <div className="toolbar">
      <div className="search-box"><svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="8.5" cy="8.5" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.6" /><path d="M13 13l4 4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        <input value={text} onChange={e => setText(e.target.value)} placeholder="Search champion, player or match ID" aria-label="Search matches" /></div>
      <select aria-label="Queue" value={filters.queue} onChange={e => set({ queue: e.target.value })}><option value="">All queues</option>
        {(facets?.queues ?? [420, 440]).map((q: number) => <option key={q} value={q}>{queueName(q)}</option>)}</select>
      <select aria-label="Role" value={filters.role} onChange={e => set({ role: e.target.value })}><option value="">All roles</option>
        {Object.keys(ROLES).map(r => <option key={r} value={r}>{ROLES[r]}</option>)}</select>
      <select aria-label="Champion" value={filters.champion} onChange={e => set({ champion: e.target.value })}><option value="">All champions</option>
        {(facets?.champions ?? []).map((c: string) => <option key={c} value={c}>{champLabel(c)}</option>)}</select>
      <select aria-label="Result" value={filters.result} onChange={e => set({ result: e.target.value })}><option value="">Any result</option>
        <option value="win">Victories</option><option value="loss">Defeats</option><option value="remake">Remakes</option></select>
      <select aria-label="Patch" value={filters.patch} onChange={e => set({ patch: e.target.value })}><option value="">All patches</option>
        {(facets?.patches ?? []).map((p: string) => <option key={p}>{p}</option>)}</select>
      <select aria-label="Training block" value={filters.block_id} onChange={e => set({ block_id: e.target.value })}><option value="">Any training block</option>
        {(facets?.blocks ?? []).map((b: Row) => <option key={b.id} value={b.id}>{b.name} · {ROLES[b.role]} ({b.games})</option>)}</select>
      <label className="date">From <input type="date" value={filters.from} onChange={e => set({ from: e.target.value })} /></label>
      <label className="date">To <input type="date" value={filters.to} onChange={e => set({ to: e.target.value })} /></label>
      <label className="check"><input type="checkbox" checked={filters.bookmarked === "1"} onChange={e => set({ bookmarked: e.target.checked ? "1" : null })} /> Bookmarked</label>
      <span className="grow" />
      <Segmented label="List density" value={mode} onChange={value => workspace.setPreference("history_mode", value)} options={[["expanded", "Expanded"], ["compact", "Compact"]]} />
    </div>
    {(active.length > 0) && <div className="chips">
      {active.map(([key, value]) => <button key={key} className="chip" onClick={() => set({ [key]: null, ...(key === "teammate" ? { teammate_champion: null } : {}) })} title="Remove filter">
        {key === "teammate" ? "With " + (teammateName ?? "teammate") : key === "queue" ? queueName(+value) : key === "role" ? ROLES[value] :
          key === "bookmarked" ? "Bookmarked" : key === "block_id" ? "Training block" : key.replace("_", " ") + ": " + (key.includes("champion") ? champLabel(value) : value)} ×</button>)}
      <button className="ghost small" onClick={() => go("/matches")}>Clear all</button></div>}
    <div className="list-summary">
      {data.data ? <><b>{int(total)}</b> matches · {data.data.summary.wins}W {data.data.summary.games - data.data.summary.wins}L · <b>{pct(data.data.summary.win_rate.value)}</b> win rate
        <Info>Win rate excludes remakes and matches without a recorded result. Interval {pct(data.data.summary.win_rate.low)} – {pct(data.data.summary.win_rate.high)}.</Info>
        {data.busy && <span className="spinner" aria-label="Updating" />}</> : <span>Loading archive…</span>}
    </div>
    <Async state={data} label="Reading archived matches…">{result => result.matches.length ?
      <div className={cls("match-list", mode)}>{result.matches.map((m: Row) => <MatchRow key={m.match_id} match={m} mode={mode} />)}</div>
      : <Empty title="No matches match these filters" action={<button onClick={() => go("/matches")}>Reset filters</button>} />}</Async>
    {pages > 1 && <nav className="pager" aria-label="Pages">
      <button disabled={page <= 1} onClick={() => setParams({ page: page - 1 }, false)}>‹ Newer</button>
      <span>Page {page} of {pages}</span>
      <button disabled={page >= pages} onClick={() => setParams({ page: page + 1 }, false)}>Older ›</button></nav>}
  </div>;
}

export function MatchRow({ match: m, mode = "expanded" }: { match: Row; mode?: string }) {
  const { go } = useRouter();
  const meta = useMeta(m.game_version);
  const workspace = useWorkspace();
  const ratio = m.kda ?? kda(m.kills, m.deaths, m.assists);
  const remake = !m.eligible;
  const outcome = remake ? "remake" : m.won == null ? "unknown" : m.won ? "win" : "loss";
  const open = () => go(routes.match(m.match_id));
  const bookmarked = workspace.isBookmarked(m.match_id);
  const star = <button className={cls("star", bookmarked && "on")} aria-label={bookmarked ? "Remove bookmark" : "Bookmark match"}
    title={bookmarked ? "Remove bookmark" : "Bookmark"} onClick={e => { e.stopPropagation(); workspace.toggleBookmark(m.match_id, !bookmarked); }}>★</button>;
  if (mode === "compact") return <article className={cls("match-row compact", outcome)} onClick={open} tabIndex={0} onKeyDown={e => e.key === "Enter" && open()}>
    <i className="strip" />
    <ChampIcon id={m.champion_id} name={m.champion_name} version={m.game_version} size={30} />
    <span className="c-result">{remake ? "Remake" : m.won ? "Win" : m.won === false ? "Loss" : "—"}</span>
    <span className="c-queue">{queueName(m.queue_id, true)}</span>
    <RoleIcon role={m.role} size={14} label={false} />
    <span className="c-kda"><b>{m.kills ?? "—"}/{m.deaths ?? "—"}/{m.assists ?? "—"}</b> <small>{num(ratio, 2)}</small></span>
    <span className="c-cs">{int(m.cs)} <small>{num(m.cs_min)}/m</small></span>
    <Items items={m.items} trinket={m.trinket} version={m.game_version} size={20} meta={meta} />
    <span className="c-vs">{m.opponent ? <><small>vs</small><ChampIcon id={m.opponent.champion_id} name={m.opponent.champion_name} version={m.game_version} size={20} /></> : null}</span>
    <span className="c-date" title={dateText(m.started_ms)}>{ago(m.started_ms)}</span>
    {star}</article>;
  return <article className={cls("match-row expanded", outcome)} onClick={open} tabIndex={0} onKeyDown={e => e.key === "Enter" && open()}>
    <i className="strip" />
    <div className="m-meta">
      <b className="m-queue">{queueName(m.queue_id, true)}</b>
      <span title={dateText(m.started_ms)}>{ago(m.started_ms)}</span>
      <span className="m-result">{remake ? "Remake" : m.won ? "Victory" : m.won === false ? "Defeat" : "Unknown"}</span>
      <span>{duration(m.duration_s)} · {m.patch ?? "—"}</span>
    </div>
    <div className="m-champ">
      <span className="portrait"><ChampIcon id={m.champion_id} name={m.champion_name} version={m.game_version} size={48} />{m.level != null && <em>{m.level}</em>}</span>
      <span className="loadout"><SpellIcon id={m.spells?.[0]} version={m.game_version} meta={meta} /><SpellIcon id={m.spells?.[1]} version={m.game_version} meta={meta} />
        <RuneIcon id={m.keystone} version={m.game_version} meta={meta} className="keystone" /><RuneIcon id={m.sub_style} version={m.game_version} meta={meta} size={16} /></span>
      <span className="m-role"><ChampName name={m.champion_name} /><RoleIcon role={m.role} size={13} /></span>
    </div>
    <div className="m-kda"><b>{m.kills ?? "—"} <i>/</i> <span className="d">{m.deaths ?? "—"}</span> <i>/</i> {m.assists ?? "—"}</b>
      <span><b className={cls(ratio != null && ratio >= 4 && "great", ratio != null && ratio >= 3 && "good")}>{num(ratio, 2)}</b> KDA</span>
      {m.kill_participation != null && <span>{pct(m.kill_participation, 0)} KP</span>}</div>
    <div className="m-farm"><span><b>{int(m.cs)}</b> CS</span><span>{num(m.cs_min)} /min</span><span>{m.vision_score != null ? m.vision_score + " vision" : ""}</span></div>
    <div className="m-items"><Items items={m.items} trinket={m.trinket} version={m.game_version} size={26} meta={meta} />
      <div className="m-tags">
        {m.milestones && <span className={cls("tag", m.milestones.achieved > m.milestones.missed ? "good" : "")}
          title={(m.milestones.labels.length ? "Achieved: " + m.milestones.labels.join(", ") : "No milestones achieved") + (m.milestones.unavailable ? ` · ${m.milestones.unavailable} not measurable` : "")}>
          ◎ {m.milestones.achieved}/{m.milestones.achieved + m.milestones.missed} goals{m.milestones.block ? " · " + m.milestones.block.name : ""}</span>}
        {m.facts?.early_deaths === 0 && <span className="tag good">No deaths before 10:00</span>}
        {m.largest_multikill >= 3 && <span className="tag gold">{["", "", "", "Triple", "Quadra", "Penta"][m.largest_multikill]} kill</span>}
      </div></div>
    <div className="m-lane">{m.opponent ? <div className="vs" title={m.opponent.certain ? "Lane opponent" : "Lane opponent uncertain"}>
      <small>vs{m.opponent.certain ? "" : "?"}</small><ChampIcon id={m.opponent.champion_id} name={m.opponent.champion_name} version={m.game_version} size={30} /></div>
      : <small className="muted">No lane opponent</small>}
      {m.friends?.length > 0 && <div className="friends">{m.friends.slice(0, 4).map((f: Row) =>
        <Link key={f.player_key} to={routes.player(f.player_key)} className="friend" title={(f.riot_id ?? "Teammate") + ` · ${f.games_together} games together`}>
          <ChampIcon id={f.champion_id} name={f.champion_name} version={m.game_version} size={18} link={false} /><span>{(f.riot_id ?? "Teammate").split("#")[0]}</span></Link>)}</div>}
    </div>
    {star}
  </article>;
}

export { Missing };
