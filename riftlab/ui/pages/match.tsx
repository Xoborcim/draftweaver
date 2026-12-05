import { ContributionPanel } from "../contribution";
import React, { useEffect, useMemo, useState } from "react";
import { AbilityIcon, ChampIcon, ChampName, ItemIcon, Items, RoleIcon, RuneIcon, SpellIcon, Splash, champLabel, useMeta } from "../assets";
import { LineChart, Versus } from "../charts";
import {
  Async, Bar, Column, DataTable, Empty, Info, Missing, Panel, Row, ROLES, Stat, Tabs, Term, clock, cls, dateTime, duration, int, kilo,
  num, pct, post, queueName, signed, useData, useToast, useWorkspace, invalidate, connected, useConnection,
} from "../core";
import { evaluateGoals, goalsFor } from "../../desktop/goals";
import { Replay, MiniDeathMap, eventText } from "../map";
import { Link, routes, useCrumbs, useRouter } from "../router";
import { objectiveStory } from "../objectives";

type Tab = "overview" | "scoreboard" | "timeline" | "build" | "laning" | "coaching" | "map";
const TABS: [Tab, string][] = [["overview", "Overview"], ["scoreboard", "Scoreboard"], ["timeline", "Timeline"], ["build", "Build"],
  ["laning", "Laning"], ["coaching", "Coaching"], ["map", "Map timeline"]];

export function MatchPage({ id }: { id: string }) {
  const { location, setParams, go } = useRouter();
  const tab = (location.params.get("tab") as Tab) || "overview";
  const t = location.params.get("t");
  const data = useData<Row>("/matches/" + encodeURIComponent(id));
  const view = data.data;
  const self = view?.participants.find((p: Row) => p.is_self);
  useCrumbs([{ label: "Match history", to: "/matches" },
    { label: view ? `${champLabel(self?.champion_name)} · ${self?.won ? "Victory" : self?.won === false ? "Defeat" : "Match"}` : id }], [id, !!view]);
  useEffect(() => {
    const keys = (event: KeyboardEvent) => {
      if ((event.target as HTMLElement)?.closest("input,textarea,select") || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "[" && view?.neighbors?.newer) go(routes.match(view.neighbors.newer, tab));
      if (event.key === "]" && view?.neighbors?.older) go(routes.match(view.neighbors.older, tab));
      const index = +event.key - 1;
      if (index >= 0 && index < TABS.length) setParams({ tab: TABS[index][0], t: null });
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, [view, tab]);
  return <Async state={data} label="Reading match detail and timeline…">{() => <MatchBody view={view!} tab={tab} t={t == null ? null : +t} />}</Async>;
}

function MatchBody({ view, tab, t }: { view: Row; tab: Tab; t: number | null }) {
  const { setParams, go } = useRouter();
  const workspace = useWorkspace();
  const toast = useToast();
  const meta = useMeta(view.match.game_version);
  const self = view.participants.find((p: Row) => p.is_self);
  const match = view.match;
  const bookmarked = workspace.isBookmarked(match.match_id);
  const remake = !match.eligible;
  return <div className="page match-page">
    <header className={cls("match-hero", remake ? "remake" : self?.won ? "win" : "loss")}>
      <Splash id={self?.champion_id} name={self?.champion_name} version={match.game_version} />
      <div className="hero-body">
        <ChampIcon id={self?.champion_id} name={self?.champion_name} version={match.game_version} size={72} />
        <div className="hero-title">
          <span className={cls("hero-result", remake ? "remake" : self?.won ? "win" : "loss")}>{remake ? "Remake" : self?.won ? "Victory" : self?.won === false ? "Defeat" : "Result unavailable"}</span>
          <h1><ChampName name={self?.champion_name} /> <RoleIcon role={self?.role} /></h1>
          <p>{queueName(match.queue_id)} · {dateTime(match.started_ms)} · {duration(match.duration_s)} · Patch {match.patch ?? "—"}
            {meta && !meta.exact && meta.version && <Info>Assets use Data Dragon {meta.version}, the closest available release to game version {match.game_version}.</Info>}</p>
        </div>
        <div className="hero-kda"><b>{self?.kills} / <span className="d">{self?.deaths}</span> / {self?.assists}</b><span>{num(self?.kda, 2)} KDA · {pct(self?.kill_participation, 0)} KP</span>
          <span>{int(self?.cs)} CS ({num(self?.cs_min)}/m) · {kilo(self?.gold)} gold</span></div>
        <div className="hero-actions">
          <button className={cls("ghost", bookmarked && "on")} onClick={() => workspace.toggleBookmark(match.match_id, !bookmarked).then(() => toast(bookmarked ? "Bookmark removed" : "Match bookmarked"))}>{bookmarked ? "★ Bookmarked" : "☆ Bookmark"}</button>
          <button className="ghost" onClick={() => go("/compare?a=" + encodeURIComponent(match.match_id))}>Compare…</button>
          <div className="nav-pair">
            <button className="ghost" disabled={!view.neighbors?.newer} title="Newer match ( [ )" onClick={() => go(routes.match(view.neighbors.newer, tab))}>‹ Newer</button>
            <button className="ghost" disabled={!view.neighbors?.older} title="Older match ( ] )" onClick={() => go(routes.match(view.neighbors.older, tab))}>Older ›</button></div>
        </div>
      </div>
    </header>
    <Tabs tabs={TABS} value={tab} onChange={value => setParams({ tab: value, t: null })} />
    <div className="tab-body">
      {tab === "overview" && <Overview view={view} meta={meta} />}
      {tab === "scoreboard" && <Scoreboard view={view} meta={meta} />}
      {tab === "timeline" && <TimelineTab view={view} meta={meta} />}
      {tab === "build" && <BuildTab view={view} meta={meta} />}
      {tab === "laning" && <LaningTab view={view} meta={meta} />}
      {tab === "coaching" && <CoachingTab view={view} />}
      {tab === "map" && <Replay view={view} initialT={t} />}
    </div>
  </div>;
}

/* -------------------------------------------------------------------------------------------- overview */

function teamGoldSeries(view: Row) {
  const self = view.participants.find((p: Row) => p.is_self);
  const sign = self?.team_id === 200 ? -1 : 1;
  return view.timeline.team_gold.map((row: Row) => ({ t: row.t, v: row.diff * sign }));
}

function ObjectivesPanel({ view }: { view: Row }) {
  const { setParams } = useRouter();
  const story = useMemo(() => objectiveStory(view), [view]);
  if (!story.available || !story.rows.length) return null;
  const p = story.participation;
  return <Panel title="Objectives" className="objectives-panel" info="Epic monsters and structures in order, from the match timeline. A name in bold means you were involved (final blow or assist). Click a row to open the map timeline at that moment.">
    <p className="fine" data-testid="objective-summary">Your team {story.counts.own.monsters} monsters, {story.counts.own.structures} structures ·
      enemy {story.counts.enemy.monsters}, {story.counts.enemy.structures}
      {p && p.of > 0 ? ` · you were involved in ${p.present} of your team's ${p.of} monsters` : ""}
      {story.firsts.drake != null ? ` · first drake: ${story.firsts.drake ? "yours" : "enemy"}` : ""}
      {story.firsts.tower != null ? ` · first tower: ${story.firsts.tower ? "yours" : "enemy"}` : ""}.</p>
    <ol className="objective-list" data-testid="objective-list">{story.rows.map((r, i) =>
      <li key={i} className={cls(r.own ? "own" : "enemy", r.kind)} onClick={() => setParams({ tab: "map", t: r.t })} title="Open the map timeline here"
        tabIndex={0} role="button" onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setParams({ tab: "map", t: r.t }); } }}>
        <time>{clock(r.t)}</time><span>{r.self_involved ? <b>{r.name}</b> : r.name}{r.count > 1 ? ` ×${r.count}` : ""}</span><small>{r.own ? "Your team" : "Enemy"}</small></li>)}</ol>
  </Panel>;
}

function objectivesOf(team?: Row) {
  const o = team?.objectives ?? {};
  return [["Towers", o.tower], ["Dragons", o.dragon], ["Barons", o.baron], ["Heralds", o.riftHerald], ["Grubs", o.horde], ["Atakhan", o.atakhan], ["Inhibitors", o.inhibitor]]
    .filter(([, v]) => v && v.kills != null) as [string, Row][];
}

/** Training goals for this match. The local backend evaluates them itself; a server's match view carries none (training
 *  data never leaves this PC), so in connected mode the local goals are read from this PC and evaluated here. */
export function useMatchGoals(view: Row): { goals: Row[]; source: string | null; block: Row | null } {
  const c = useConnection();
  const serverView = connected(c) && !view.coaching?.goals?.length;
  const training = useData<Row>(serverView ? "/training" : null);
  return useMemo(() => {
    if (!serverView) return { goals: view.coaching?.goals ?? [], source: view.coaching?.goals_source ?? null, block: view.coaching?.block ?? null };
    const self = view.participants.find((p: Row) => p.is_self);
    const goals = evaluateGoals(view.summary, goalsFor(training.data, self?.role));
    return { goals, source: goals.length ? "local goals (this PC)" : null, block: null };
  }, [view, serverView, training.data]);
}

function Overview({ view, meta }: { view: Row; meta?: Row }) {
  const { setParams } = useRouter();
  const self = view.participants.find((p: Row) => p.is_self);
  const coaching = view.coaching;
  const goals = useMatchGoals(view);
  const own = view.teams.find((team: Row) => team.team_id === self?.team_id), enemy = view.teams.find((team: Row) => team.team_id !== self?.team_id);
  const deaths = view.deaths;
  return <div className="grid-main">
    <div className="col">
      <div className="stat-grid">
        <Stat label="KDA" term="KDA" value={num(self?.kda, 2)} sub={`${self?.kills}/${self?.deaths}/${self?.assists}`} />
        <Stat label="CS" term="CS/min" value={int(self?.cs)} sub={num(self?.cs_min) + " per minute"} />
        <Stat label="Gold" value={kilo(self?.gold)} sub={<>Share {pct(self?.gold_share, 0)}<Info term="Gold share" /></>} />
        <Stat label="Champion damage" value={kilo(self?.damage_to_champions)} sub={<>Share {pct(self?.damage_share, 0)}<Info term="Damage share" /></>} />
        <Stat label="Kill participation" term="Kill participation" value={pct(self?.kill_participation, 0)} sub={`${(self?.kills ?? 0) + (self?.assists ?? 0)} of ${own?.kills ?? view.participants.filter((p: Row) => p.team_id === self?.team_id).reduce((n: number, p: Row) => n + (p.kills ?? 0), 0)} team kills`} />
        <Stat label="Vision score" term="Vision" value={self?.vision_score ?? "—"} sub={`${self?.wards_placed ?? "—"} placed · ${self?.wards_killed ?? "—"} cleared`} />
        <Stat label="Time dead" term="Time dead" value={self?.time_dead_s != null ? clock(self.time_dead_s * 1000) : "—"}
          sub={self?.time_dead_s != null && view.match.duration_s ? pct(self.time_dead_s / view.match.duration_s, 0) + " of the game" : undefined} />
        <Stat label="Damage taken" value={kilo(self?.damage_taken)} sub={`${kilo(self?.damage_mitigated)} mitigated`} />
      </div>
      <Panel title="Team gold difference" info="Your team's total gold minus the enemy team's, from per-minute timeline snapshots. Click to open the map timeline at that minute.">
        {view.timeline.available ? <LineChart series={[{ name: "Team gold lead", color: "#4ea3d8", points: teamGoldSeries(view) }]} diff height={190}
          onPick={t => setParams({ tab: "map", t })} markers={deaths.map((d: Row) => ({ t: d.t, color: "#ff6b6b", label: "Your death " + clock(d.t) }))} />
          : <Missing>No timeline archived for this match.</Missing>}
        {deaths.length > 0 && <p className="fine">Red dashed lines mark your recorded deaths.</p>}
      </Panel>
      <Panel title="Compared with your history" info={coaching ? `Percentile among ${coaching.cohort_n} comparable games (${coaching.basis}).` : undefined}>
        {coaching ? <div className="bench-list">{coaching.benchmarks.map((b: Row) => <Benchmark key={b.metric} row={b} />)}</div> : <Missing>No comparable history.</Missing>}
      </Panel>
      <ContributionPanel view={view} />
    </div>
    <div className="col side">
      {view.teams.length > 0 && <Panel title="Teams">
        {[own, enemy].filter(Boolean).map((team: Row) => <div key={team.team_id} className={cls("team-line", team.side)}>
          <div className="team-name"><b>{team.team_id === self?.team_id ? "Your team" : "Enemy team"}</b> <span>{team.side} side · {team.won ? "Victory" : team.won === false ? "Defeat" : "—"}</span></div>
          <div className="team-figures"><span><b>{team.kills}</b> kills</span><span><b>{kilo(team.gold)}</b> gold</span><span><b>{kilo(team.damage)}</b> damage</span></div>
          <div className="objectives">{objectivesOf(team).map(([label, value]) => <span key={label} title={value.first ? "Took the first one" : undefined}>
            {label} <b>{value.kills}</b>{value.first ? "•" : ""}</span>)}</div>
          {team.bans?.length > 0 && <div className="bans"><small>Bans</small>{team.bans.map((ban: number) => <ChampIcon key={ban} id={ban} name={meta?.champions?.[ban]?.id} version={view.match.game_version} size={20} />)}</div>}
        </div>)}
      </Panel>}
      <ObjectivesPanel view={view} />
      <Panel title="Training goals" info="Each goal is evaluated for this single game. Block targets apply when the match counted toward a training block; otherwise the current goal version for this role is used.">
        {goals.goals.length ? <><p className="fine">{goals.block ? "Training block · " + goals.block.name : "Current " + (ROLES[self?.role] ?? "") + " targets"}</p>
          <ul className="goal-list" data-testid="match-goals">{goals.goals.map((g: Row) => <li key={g.goal} className={g.passed == null ? "na" : g.passed ? "ok" : "miss"}>
            <i>{g.passed == null ? "–" : g.passed ? "✓" : "✕"}</i><span>{g.label}</span><b>{goalValue(g)}</b><small>target {goalTarget(g)}</small></li>)}</ul></>
          : <Missing>No training targets for this role.</Missing>}
      </Panel>
      {deaths.length > 0 && <Panel title="Where you died"><MiniDeathMap deaths={deaths} mapId={view.match.map_id} gameVersion={view.match.game_version}
        onPick={t => setParams({ tab: "map", t })} /></Panel>}
    </div>
  </div>;
}

export const goalValue = (g: Row) => g.observed == null ? "—" : g.goal === "deathless_before_10_rate" ? (g.observed ? "Yes" : "No") : num(g.observed, 1);
export const goalTarget = (g: Row) => g.goal === "deathless_before_10_rate" ? "no deaths" : (g.goal.includes("death") ? "≤ " : "≥ ") + num(g.target, 2);

function Benchmark({ row }: { row: Row }) {
  const good = row.percentile == null ? null : row.higher_is_better ? row.percentile : 1 - row.percentile;
  const format = (v?: number) => row.metric === "kill_participation" || row.metric === "damage_share" ? pct(v, 0) : num(v, row.metric === "kda" ? 2 : 1);
  return <div className="bench">
    <span className="bench-label">{row.label}</span>
    <b>{format(row.value)}</b>
    <div className="bench-track" title={row.n ? `Your median ${format(row.median)} · middle half ${format(row.p25)} – ${format(row.p75)} · n=${row.n}` : "No comparable games"}>
      {row.n > 0 && <><i className="iqr" style={{ left: 25 + "%", width: 50 + "%" }} /><i className="median" style={{ left: "50%" }} /></>}
      {good != null && <i className={cls("dot", good >= .75 ? "good" : good <= .25 ? "bad" : "")} style={{ left: (row.percentile * 100) + "%" }} />}
    </div>
    <small>{row.percentile == null ? "n/a" : `${Math.round(row.percentile * 100)}th pct · n=${row.n}`}</small>
  </div>;
}

/* ------------------------------------------------------------------------------------------ scoreboard */

function PlayerCell({ p, version }: { p: Row; version: string }) {
  return <span className="player-cell">
    <span className="portrait"><ChampIcon id={p.champion_id} name={p.champion_name} version={version} size={30} />{p.level != null && <em>{p.level}</em>}</span>
    <span className="who">{p.is_self ? <b>You</b> : p.riot_id && p.player_key ? <Link to={routes.player(p.player_key)} className="name-link">{p.riot_id.split("#")[0]}<small>#{p.riot_id.split("#")[1]}</small></Link>
      : <span className="muted">{p.hidden ? "Hidden player" : "Riot ID unavailable"}</span>}
      <span className="who-sub"><ChampName name={p.champion_name} />{p.tracked_member_id && <span className="badge">Tracked</span>}
        {!p.tracked_member_id && p.games_together >= 3 && <span className="badge soft" title={`${p.games_together} archived games together`}>Friend</span>}
        {p.favorite && <span className="badge gold">★</span>}</span></span></span>;
}

function Scoreboard({ view, meta }: { view: Row; meta?: Row }) {
  const version = view.match.game_version;
  const max = (key: string) => Math.max(1, ...view.participants.map((p: Row) => p[key] ?? 0));
  const self = view.participants.find((p: Row) => p.is_self);
  const columns: Column<Row>[] = [
    { key: "player", label: "Player", render: p => <PlayerCell p={p} version={version} />, sort: p => p.champion_name, width: 220 },
    { key: "role", label: "Role", render: p => <RoleIcon role={p.role} size={14} label={false} />, sort: p => ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"].indexOf(p.role) },
    { key: "kda", label: <Term name="KDA" />, render: p => <span className="kda-cell"><b>{p.kills}/{p.deaths}/{p.assists}</b><small>{num(p.kda, 2)} · {pct(p.kill_participation, 0)}</small></span>, sort: p => p.kda },
    { key: "cs", label: "CS", render: p => <span className="kda-cell"><b>{int(p.cs)}</b><small>{num(p.cs_min)}/m</small></span>, sort: p => p.cs, align: "right" },
    { key: "gold", label: "Gold", render: p => <span className="bar-cell"><b>{kilo(p.gold)}</b><Bar value={p.gold} max={max("gold")} tone="gold" /></span>, sort: p => p.gold },
    { key: "damage", label: "Damage dealt", render: p => <span className="bar-cell"><b>{kilo(p.damage_to_champions)}</b><Bar value={p.damage_to_champions} max={max("damage_to_champions")} tone="red" label={`Physical ${kilo(p.physical_damage)} · Magic ${kilo(p.magic_damage)} · True ${kilo(p.true_damage)}`} /></span>, sort: p => p.damage_to_champions },
    { key: "taken", label: "Taken", render: p => <span className="bar-cell"><b>{kilo(p.damage_taken)}</b><Bar value={p.damage_taken} max={max("damage_taken")} tone="blue" /></span>, sort: p => p.damage_taken },
    { key: "support", label: <span title="Healing on teammates + shielding on teammates">Heal + shield</span>, render: p => p.healing_teammates == null && p.shielding_teammates == null ? <Missing>—</Missing> :
      <span className="bar-cell"><b>{kilo((p.healing_teammates ?? 0) + (p.shielding_teammates ?? 0))}</b><Bar value={(p.healing_teammates ?? 0) + (p.shielding_teammates ?? 0)} max={Math.max(1, ...view.participants.map((q: Row) => (q.healing_teammates ?? 0) + (q.shielding_teammates ?? 0)))} tone="green" /></span>,
      sort: p => (p.healing_teammates ?? 0) + (p.shielding_teammates ?? 0) },
    { key: "vision", label: "Vision", render: p => <span className="kda-cell"><b>{p.vision_score ?? "—"}</b><small>{p.control_wards ?? "—"} pink</small></span>, sort: p => p.vision_score, align: "right" },
    { key: "items", label: "Items", render: p => <Items items={p.items} trinket={p.trinket} version={version} size={22} meta={meta} /> },
    { key: "loadout", label: "Spells · runes", render: p => <span className="loadout"><SpellIcon id={p.spells[0]} version={version} meta={meta} /><SpellIcon id={p.spells[1]} version={version} meta={meta} />
      <RuneIcon id={p.runes.keystone} version={version} meta={meta} /><RuneIcon id={p.runes.sub_style} version={version} meta={meta} size={15} /></span> },
  ];
  const teams = [...view.teams].sort((a: Row, b: Row) => (a.team_id === self?.team_id ? -1 : 0) - (b.team_id === self?.team_id ? -1 : 0));
  if (!view.teams.length) return <Empty title="Team data unavailable" />;
  return <div className="scoreboard">{teams.map((team: Row) => {
    const rows = view.participants.filter((p: Row) => p.team_id === team.team_id);
    return <Panel key={team.team_id} flush className={cls("team-table", team.side)} title={<>
      <span className={cls("result-dot", team.won ? "win" : "loss")} />{team.team_id === self?.team_id ? "Your team" : "Enemy team"} <small>{team.side} side · {team.won ? "Victory" : "Defeat"} · {team.kills} kills · {kilo(team.gold)} gold</small></>}>
      <DataTable columns={columns} rows={rows} dense rowClass={p => cls(p.is_self && "self-row", p.tracked_member_id && "tracked-row")} />
    </Panel>;
  })}
    <p className="fine">Click a column header to sort. Bars compare all ten players. Hidden or anonymous players keep their champion but no profile link.</p>
  </div>;
}

/* ------------------------------------------------------------------------------------------- timeline */

const GROUPS: Row = {
  kills: ["CHAMPION_KILL", "CHAMPION_SPECIAL_KILL"], objectives: ["ELITE_MONSTER_KILL", "DRAGON_SOUL_GIVEN"],
  structures: ["BUILDING_KILL", "TURRET_PLATE_DESTROYED"], items: ["ITEM_PURCHASED", "ITEM_SOLD", "ITEM_UNDO", "ITEM_DESTROYED"],
  levels: ["LEVEL_UP"], skills: ["SKILL_LEVEL_UP"], wards: ["WARD_PLACED", "WARD_KILL"],
};

function involves(event: Row, pid: number) {
  return [event.participant_id, event.killer_id, event.victim_id, event.creator_id].includes(pid) || (event.assists ?? []).includes(pid);
}

function TimelineTab({ view, meta }: { view: Row; meta?: Row }) {
  const { setParams } = useRouter();
  const [groups, setGroups] = useState<string[]>(["kills", "objectives", "structures"]);
  const [who, setWho] = useState<string>(String(view.self_participant_id ?? "all"));
  const [cursor, setCursor] = useState<number | null>(null);
  const players: Record<string, Row> = Object.fromEntries(view.participants.map((p: Row) => [p.participant_id, p]));
  if (!view.timeline.available) return <Empty title="No timeline archived">Events and progression need the Match-V5 timeline, which is unavailable for this match.</Empty>;
  const types = new Set(groups.flatMap(g => GROUPS[g]));
  const events = view.timeline.events.filter((e: Row) => types.has(e.type) && (who === "all" || involves(e, +who)));
  const self = players[view.self_participant_id];
  const pick = who === "all" ? view.self_participant_id : +who;
  const series = (key: string) => view.timeline.frames.map((f: Row) => ({ t: f.t, v: f.participants?.[pick]?.[key] }));
  const opponentId = view.laning?.opponent?.participant_id;
  const oppSeries = (key: string) => opponentId ? view.timeline.frames.map((f: Row) => ({ t: f.t, v: f.participants?.[opponentId]?.[key] })) : [];
  const describe = (e: Row) => {
    const name = (id?: number) => id ? champLabel(players[id]?.champion_name) : "Minions/structure";
    const item = (id?: number) => meta?.items?.[String(id)]?.name ?? "item " + id;
    switch (e.type) {
      case "ITEM_PURCHASED": return `${name(e.participant_id)} bought ${item(e.item_id)}`;
      case "ITEM_SOLD": return `${name(e.participant_id)} sold ${item(e.item_id)}`;
      case "ITEM_DESTROYED": return `${name(e.participant_id)}: ${item(e.item_id)} consumed or combined`;
      case "ITEM_UNDO": return `${name(e.participant_id)} undid ${e.before_id ? "purchase of " + item(e.before_id) : "sale of " + item(e.after_id)}`;
      case "LEVEL_UP": return `${name(e.participant_id)} reached level ${e.level}`;
      case "SKILL_LEVEL_UP": return `${name(e.participant_id)} leveled ${["", "Q", "W", "E", "R"][e.skill_slot] ?? "a skill"}${e.level_up_type === "EVOLVE" ? " (evolve)" : ""}`;
      case "WARD_PLACED": return `${name(e.creator_id)} placed a ${(e.ward_type || "ward").toLowerCase().replaceAll("_", " ")}`;
      case "WARD_KILL": return `${name(e.killer_id)} cleared a ward`;
      case "CHAMPION_SPECIAL_KILL": return `${name(e.killer_id)}: ${(e.kill_type || "").replace("KILL_", "").toLowerCase().replaceAll("_", " ")}${e.multi_kill_length ? " ×" + e.multi_kill_length : ""}`;
      default: return eventText(e, players);
    }
  };
  return <div className="grid-main">
    <div className="col">
      <Panel title="Progression" info="Per-minute snapshot values. Click a chart to set the cursor and jump the event list.">
        <div className="chart-grid">
          <div><h3>Gold</h3><LineChart height={150} marker={cursor} onPick={setCursor} series={[{ name: champLabel(players[pick]?.champion_name), color: "#4ea3d8", points: series("gold") },
            ...(opponentId && pick === view.self_participant_id ? [{ name: "Lane opponent", color: "#e0605e", points: oppSeries("gold"), dashed: true }] : [])]} /></div>
          <div><h3>CS</h3><LineChart height={150} marker={cursor} onPick={setCursor} series={[{ name: champLabel(players[pick]?.champion_name), color: "#5fc9b4", points: series("cs") },
            ...(opponentId && pick === view.self_participant_id ? [{ name: "Lane opponent", color: "#e0605e", points: oppSeries("cs"), dashed: true }] : [])]} /></div>
          <div><h3>Experience</h3><LineChart height={150} marker={cursor} onPick={setCursor} series={[{ name: champLabel(players[pick]?.champion_name), color: "#b49cf0", points: series("xp") },
            ...(opponentId && pick === view.self_participant_id ? [{ name: "Lane opponent", color: "#e0605e", points: oppSeries("xp"), dashed: true }] : [])]} /></div>
          <div><h3>Team gold lead</h3><LineChart height={150} diff marker={cursor} onPick={setCursor} series={[{ name: "Your team", color: "#4ea3d8", points: teamGoldSeries(view) }]} /></div>
        </div>
      </Panel>
    </div>
    <div className="col side">
      <Panel title="Events" actions={<select aria-label="Participant" value={who} onChange={e => setWho(e.target.value)}>
        <option value="all">All participants</option>{view.participants.map((p: Row) => <option key={p.participant_id} value={p.participant_id}>
          {p.is_self ? "You · " : p.team_id === self?.team_id ? "Ally · " : "Enemy · "}{champLabel(p.champion_name)}</option>)}</select>}>
        <div className="filter-chips">{Object.keys(GROUPS).map(g => <button key={g} className={cls("chip", groups.includes(g) && "on")}
          onClick={() => setGroups(groups.includes(g) ? groups.filter(x => x !== g) : [...groups, g])}>{g}</button>)}</div>
        <label className="field jump">Jump to <input type="text" placeholder="mm:ss" onKeyDown={e => {
          if (e.key !== "Enter") return; const [m, s = "0"] = (e.target as HTMLInputElement).value.split(":"); const ms = (+m * 60 + +s) * 1000;
          if (!Number.isNaN(ms)) setCursor(ms); }} /></label>
        <div className="event-list">{events.length ? events.map((e: Row) => {
          const near = cursor != null && Math.abs(e.t - cursor) < 30000;
          const actor = players[e.killer_id ?? e.participant_id ?? e.creator_id];
          return <div key={e.frame_index + ":" + e.event_index} ref={el => { if (near && el) el.scrollIntoView({ block: "nearest" }); }}
            className={cls("event-row", near && "near", e.victim_id === view.self_participant_id && e.type === "CHAMPION_KILL" && "bad",
              e.killer_id === view.self_participant_id && e.type === "CHAMPION_KILL" && "good")}>
            <button className="time" onClick={() => setParams({ tab: "map", t: e.t })} title="Open the map timeline here">{clock(e.t)}</button>
            {actor ? <ChampIcon id={actor.champion_id} name={actor.champion_name} version={view.match.game_version} size={20} /> : <span className="asset fallback" style={{ width: 20, height: 20 }}>·</span>}
            <span>{describe(e)}</span>
            {(e.type.startsWith("ITEM") && (e.item_id || e.before_id || e.after_id)) ? <ItemIcon id={e.item_id || e.before_id || e.after_id} version={view.match.game_version} size={20} meta={meta} /> : null}
          </div>; }) : <Empty title="No events for these filters" />}</div>
      </Panel>
    </div>
  </div>;
}

/* ---------------------------------------------------------------------------------------------- build */

function BuildTab({ view, meta }: { view: Row; meta?: Row }) {
  const [pid, setPid] = useState(String(view.self_participant_id));
  const player = view.participants.find((p: Row) => String(p.participant_id) === pid);
  const version = view.match.game_version;
  const history: Row[] = view.build.items[pid] ?? [];
  const skills: Row[] = view.build.skills[pid] ?? [];
  const abilities = useData<Row>(player?.champion_name ? "/assets/abilities?champion=" + encodeURIComponent(player.champion_name) + "&version=" + encodeURIComponent(version) : null);
  const groups = useMemo(() => {
    const result: Row[] = [];
    for (const action of history.filter(a => a.action !== "destroyed")) {
      const last = result.at(-1);
      if (last && action.t - last.end <= 25000) { last.actions.push(action); last.end = action.t; }
      else result.push({ t: action.t, end: action.t, actions: [action] });
    }
    return result;
  }, [history]);
  const primary = player?.runes.primary ?? [], secondary = player?.runes.secondary ?? [];
  const ability = (slot: string) => abilities.data?.spells?.find((s: Row) => s.slot === slot);
  return <div className="grid-main">
    <div className="col">
      <Panel title="Final build" actions={<select aria-label="Player" value={pid} onChange={e => setPid(e.target.value)}>
        {view.participants.map((p: Row) => <option key={p.participant_id} value={p.participant_id}>{p.is_self ? "You · " : ""}{champLabel(p.champion_name)}</option>)}</select>}>
        <div className="final-build"><ChampIcon id={player?.champion_id} name={player?.champion_name} version={version} size={44} />
          <Items items={player?.items} trinket={player?.trinket} version={version} size={40} meta={meta} />
          <span className="loadout big"><SpellIcon id={player?.spells[0]} version={version} meta={meta} size={30} /><SpellIcon id={player?.spells[1]} version={version} meta={meta} size={30} /></span></div>
        {meta && !meta.exact && <p className="fine">Item names use Data Dragon {meta.version}; the exact patch was not published.</p>}
      </Panel>
      <Panel title="Purchase history" info="From timeline item events. Riot ITEM_UNDO events remove the matching purchase or sale; undone actions are struck through. Consumed or combined items are hidden.">
        {!view.build.available ? <Missing>No timeline archived; purchase history is unavailable.</Missing> : groups.length ?
          <ol className="purchases">{groups.map((group, index) => <li key={index}><time>{clock(group.t)}</time><div className="purchase-items">
            {group.actions.map((a: Row, i: number) => <span key={i} className={cls("purchase", a.action, a.undone && "undone")}
              title={a.action === "undo" ? "Undo" : a.action === "sale" ? "Sold" : "Purchased"}>
              {a.action === "undo" ? <span className="undo-mark">↶</span> : null}<ItemIcon id={a.item_id} version={version} size={30} meta={meta} time={clock(a.t)} />
              {a.action === "sale" && <em>sold</em>}</span>)}</div></li>)}</ol> : <Missing>No item events recorded for this player.</Missing>}
      </Panel>
    </div>
    <div className="col side">
      <Panel title="Runes">
        {player?.runes.primary_style ? <div className="rune-page">
          <div className="tree"><RuneIcon id={player.runes.primary_style} version={version} meta={meta} size={22} /><b>{meta?.runes?.[player.runes.primary_style]?.name ?? "Primary"}</b></div>
          <div className="rune-row">{primary.map((id: number, i: number) => <span key={id} className={cls("rune-pick", i === 0 && "keystone")}><RuneIcon id={id} version={version} meta={meta} size={i === 0 ? 40 : 28} /><small>{meta?.runes?.[id]?.name ?? id}</small></span>)}</div>
          <div className="tree"><RuneIcon id={player.runes.sub_style} version={version} meta={meta} size={20} /><b>{meta?.runes?.[player.runes.sub_style]?.name ?? "Secondary"}</b></div>
          <div className="rune-row">{secondary.map((id: number) => <span key={id} className="rune-pick"><RuneIcon id={id} version={version} meta={meta} size={26} /><small>{meta?.runes?.[id]?.name ?? id}</small></span>)}</div>
          <div className="shards">{player.runes.shards.map((id: number, i: number) => <span key={i}>{meta?.shards?.[id] ?? (id ? "Shard " + id : "—")}</span>)}</div>
        </div> : <Missing>Runes not recorded.</Missing>}
      </Panel>
      <Panel title="Skill order" info="From SKILL_LEVEL_UP timeline events. Only recorded level-ups are shown.">
        {!skills.length ? <Missing>No skill events recorded{view.build.available ? " for this player" : ""}.</Missing> :
          <div className="skill-grid">{["Q", "W", "E", "R"].map(slot => <div key={slot} className="skill-line">
            <AbilityIcon champion={player?.champion_name} slot={slot} version={version} title={ability(slot)?.name ? `${slot} · ${ability(slot).name}` : slot} />
            {skills.map((s, i) => <span key={i} className={cls("cell", s.slot === slot && "on", s.type === "EVOLVE" && "evolve")} title={s.slot === slot ? `Level-up ${i + 1} at ${clock(s.t)}` : undefined}>{s.slot === slot ? i + 1 : ""}</span>)}
          </div>)}</div>}
      </Panel>
    </div>
  </div>;
}

/* --------------------------------------------------------------------------------------------- laning */

function LaningTab({ view, meta }: { view: Row; meta?: Row }) {
  const laning = view.laning;
  const [scope, setScope] = useState<"solo" | "duo">("solo");
  const players: Record<string, Row> = Object.fromEntries(view.participants.map((p: Row) => [p.participant_id, p]));
  const self = players[view.self_participant_id], opponent = players[laning.opponent.participant_id];
  const version = view.match.game_version;
  if (!opponent) return <Empty title="Lane opponent not identified">{laning.opponent.reason} Laning comparisons need one opposing player in your assigned position.</Empty>;
  const rows: Row[] = laning.checkpoints?.[scope] ?? [];
  const diffSeries = (key: string) => laning.series.self.map((s: Row) => {
    const o = laning.series.opponent.find((x: Row) => x.t === s.t);
    return { t: s.t, v: s[key] != null && o?.[key] != null ? s[key] - o[key] : null };
  });
  return <div className="grid-main">
    <div className="col">
      <div className="lane-header">
        <div className="lane-side"><ChampIcon id={self.champion_id} name={self.champion_name} version={version} size={56} /><div><b>You</b><ChampName name={self.champion_name} /></div></div>
        <div className="lane-vs"><span>vs</span><small className={laning.opponent.certain ? "" : "warn"}>{laning.opponent.certain ? "Unique opposing position" : "Uncertain · " + laning.opponent.reason}</small></div>
        <div className="lane-side right"><div><b>{opponent.riot_id && opponent.player_key ? <Link to={routes.player(opponent.player_key)} className="name-link">{opponent.riot_id.split("#")[0]}</Link> : "Opponent"}</b>
          <ChampName name={opponent.champion_name} /></div><ChampIcon id={opponent.champion_id} name={opponent.champion_name} version={version} size={56} /></div>
      </div>
      {laning.duo && <div className="row-actions"><Segmented value={scope} onChange={setScope} label="Comparison scope"
        options={[["solo", "Lane opponent"], ["duo", laning.duo.certain ? "Bot lane duo (ADC + support)" : "Bot lane duo — unavailable"]]} />
        {!laning.duo.certain && scope === "duo" && <small className="warn">{laning.duo.reason}</small>}</div>}
      <Panel title="Checkpoints" info="Values at the latest recorded snapshot at or before each minute (within 75 s). Duo compares combined ADC + support totals.">
        {rows.length ? <table className="data checkpoint-table"><thead><tr><th>Minute</th><th>CS</th><th>Gold</th><th>XP</th><th>Level</th></tr></thead>
          <tbody>{rows.map(r => <tr key={r.minute}><td>{r.minute}:00 <small>@{clock(r.snapshot_t)}</small></td>
            {(["cs", "gold", "xp", "level"] as const).map(k => <td key={k}><Versus left={r[k]} right={r["opponent_" + k]} /><small className={cls("diff", r[k + "_diff"] > 0 ? "pos" : r[k + "_diff"] < 0 ? "neg" : "")}>{signed(r[k + "_diff"])}</small></td>)}
          </tr>)}</tbody></table> : <Missing>No checkpoint snapshots recorded{scope === "duo" && !laning.duo?.certain ? " for an uncertain duo" : ""}.</Missing>}
      </Panel>
      <Panel title="Differences over time (you − opponent)">
        <div className="chart-grid">
          <div><h3>CS difference</h3><LineChart height={140} diff series={[{ name: "CS diff", color: "#5fc9b4", points: diffSeries("cs") }]} /></div>
          <div><h3>Gold difference</h3><LineChart height={140} diff series={[{ name: "Gold diff", color: "#e5c07b", points: diffSeries("gold") }]} /></div>
          <div><h3>XP difference</h3><LineChart height={140} diff series={[{ name: "XP diff", color: "#b49cf0", points: diffSeries("xp") }]} /></div>
          <div><h3>Level</h3><LineChart height={140} format={v => num(v, 0)} series={[{ name: "You", color: "#4ea3d8", points: laning.series.self.map((s: Row) => ({ t: s.t, v: s.level })) },
            { name: "Opponent", color: "#e0605e", dashed: true, points: laning.series.opponent.map((s: Row) => ({ t: s.t, v: s.level })) }]} /></div>
        </div>
      </Panel>
    </div>
    <div className="col side">
      <Panel title="Deaths before 14:00">
        <div className="two-col">{(["self", "opponent"] as const).map(side => <div key={side}><h3>{side === "self" ? "You" : champLabel(opponent.champion_name)}</h3>
          {laning.early_deaths?.[side] == null ? <Missing /> : laning.early_deaths[side].length ? <ul className="plain">{laning.early_deaths[side].map((d: Row, i: number) =>
            <li key={i}><Link to={routes.match(view.match.match_id, "map", d.t)}>{clock(d.t)}</Link> {d.killer_id ? "by " + champLabel(players[d.killer_id]?.champion_name) : "to minions or structures"}</li>)}</ul>
            : <p className="ok-text">No deaths recorded</p>}</div>)}</div>
      </Panel>
      <Panel title="Recorded purchase timings" info="First shopping trips, grouped when purchases are within 25 seconds. Undone purchases are excluded.">
        {(["self", "opponent"] as const).map(side => <div key={side} className="trip-block"><h3>{side === "self" ? "You" : champLabel(opponent.champion_name)}</h3>
          {laning.purchases?.[side]?.length ? laning.purchases[side].map((g: Row, i: number) => <div key={i} className="trip"><time>{clock(g.t)}</time>
            {g.items.map((id: number, j: number) => <ItemIcon key={j} id={id} version={version} size={24} meta={meta} />)}</div>) : <Missing>No purchases recorded.</Missing>}</div>)}
      </Panel>
      <Panel title="Matchup"><p>{champLabel(self.champion_name)} into {champLabel(opponent.champion_name)}.</p>
        <Link to={routes.matches({ champion: self.champion_name, opponent_champion: opponent.champion_name })}>All archived games of this matchup →</Link>
        <br /><Link to={routes.champion(self.champion_name ?? "")}>{champLabel(self.champion_name)} profile →</Link></Panel>
    </div>
  </div>;
}

function Segmented<T extends string>(props: { options: [T, React.ReactNode][]; value: T; onChange(value: T): void; label?: string }) {
  return <div className="segmented" role="radiogroup" aria-label={props.label}>{props.options.map(([key, text]) =>
    <button key={key} role="radio" aria-checked={props.value === key} className={props.value === key ? "on" : ""} onClick={() => props.onChange(key)}>{text}</button>)}</div>;
}

/* -------------------------------------------------------------------------------------------- coaching */

function CoachingTab({ view }: { view: Row }) {
  const coaching = view.coaching;
  const { setParams } = useRouter();
  const goals = useMatchGoals(view);
  if (!coaching) return <Empty title="Coaching unavailable">This match is not in your summary index yet.</Empty>;
  return <div className="grid-main">
    <div className="col">
      <Panel title="Goals for this match">
        {goals.goals.length ? <div className="goal-columns">
          {[["Achieved", true], ["Missed", false], ["Not measurable", null]].map(([label, state]) => {
            const items = goals.goals.filter((g: Row) => g.passed === state);
            return <div key={String(label)} className={cls("goal-col", state === true ? "ok" : state === false ? "miss" : "na")}><h3>{label as string} <small>{items.length}</small></h3>
              {items.map((g: Row) => <div key={g.goal} className="goal-item"><span>{g.label}</span><b>{goalValue(g)}</b><small>target {goalTarget(g)}</small></div>)}</div>; })}
        </div> : <Missing>No training targets apply to this role or match.</Missing>}
        <p className="fine">Source: {goals.source ?? "none"}{goals.block ? " · " + goals.block.name : ""}.</p>
      </Panel>
      <Panel title="Replay-review candidates" info="Each recorded death, with facts observed around it. These are prompts for replay review — the archive cannot establish why a death happened.">
        {coaching.replay_candidates.length ? <ol className="candidates">{coaching.replay_candidates.map((c: Row, i: number) => <li key={i}>
          <button className="time" onClick={() => setParams({ tab: "map", t: c.t })}>{clock(c.t)}</button>
          <div><b>Death {i + 1}</b> · {c.phase} game{c.region?.region ? <> · {c.region.region}{!c.region.certain && <small> (approximate)</small>}</> : null}
            <p>{c.killer_champion ? "Killed by " + champLabel(c.killer_champion) : "No champion killer recorded"}{c.assisting_champions.length ? " with " + c.assisting_champions.map(champLabel).join(", ") : ", no assists recorded"}.
              {c.team_gold_diff_before != null ? ` Team gold ${signed(c.team_gold_diff_before)} at the prior snapshot.` : ""}</p>
            {c.followed_by.length > 0 && <p className="fact">Within 60 s: {c.followed_by.map((f: Row) => (f.type === "ELITE_MONSTER_KILL" ? "enemy took " + (f.monster_type || "objective").toLowerCase().replaceAll("_", " ") : "your team lost a " + (f.building_type || "structure").toLowerCase().replaceAll("_", " ")) + " at " + clock(f.t)).join("; ")}.</p>}
          </div></li>)}</ol> : <p className="ok-text">No deaths recorded in the timeline.</p>}
      </Panel>
      <Notes matchId={view.match.match_id} notes={coaching.notes} end={(view.match.duration_s ?? 0) * 1000} />
    </div>
    <div className="col side">
      <Panel title="Observed strengths" info="Directly measured: this game's value ranked high among your comparable games.">
        {coaching.strengths.length ? <ul className="facts">{coaching.strengths.map((s: Row) => <li key={s.metric}>{s.text}</li>)}</ul> : <Missing>No metric reached your top 20% in comparable games.</Missing>}
      </Panel>
      <Panel title="Personal records" info="This game's position among all eligible archived games.">
        {coaching.records.length ? <ul className="facts">{coaching.records.map((r: Row) => <li key={r.metric}><b>{r.rank === 1 ? "New best" : "#" + r.rank}</b> · {r.label}: {r.metric === "first_death_ms" ? clock(r.value) : num(r.value, 2)} <small>of {r.n}</small></li>)}</ul>
          : <Missing>No top-three personal records in this game.</Missing>}
      </Panel>
      <Panel title="Historical benchmarks" info={`${coaching.basis}, n=${coaching.cohort_n}`}>
        <div className="bench-list compact">{coaching.benchmarks.map((b: Row) => <Benchmark key={b.metric} row={b} />)}</div>
      </Panel>
      <Panel title="Coaching hypotheses" className="hypotheses" info="Hypotheses are suggestions generated from simple rules over the recorded data. They are not observations and may be wrong.">
        {coaching.hypotheses.length ? <ul>{coaching.hypotheses.map((h: string, i: number) => <li key={i}><span className="badge soft">Hypothesis</span> {h}</li>)}</ul> : <Missing>No rule-based hypotheses for this game.</Missing>}
      </Panel>
    </div>
  </div>;
}

function parseClock(text: string) {
  if (!text.trim()) return null;
  const [m, s = "0"] = text.split(":");
  const value = (+m * 60 + +s) * 1000;
  return Number.isFinite(value) && value >= 0 ? value : NaN;
}

export function Notes({ matchId, notes: initial, end }: { matchId: string; notes: Row[]; end: number }) {
  const [notes, setNotes] = useState(initial);
  const [body, setBody] = useState(""), [time, setTime] = useState(""), [editing, setEditing] = useState<number | null>(null), [error, setError] = useState("");
  const { setParams } = useRouter();
  const save = async () => {
    const stamp = parseClock(time);
    if (Number.isNaN(stamp)) return setError("Use minutes:seconds, for example 8:30.");
    try {
      setNotes(await post("/workspace/notes", editing != null ? { note_id: editing, body, timestamp_ms: stamp } : { match_id: matchId, body, timestamp_ms: stamp }));
      setBody(""); setTime(""); setEditing(null); setError(""); invalidate("/matches/" + matchId);
    } catch (e) { setError((e as Error).message); }
  };
  return <Panel title="Replay notes" info="Timestamped notes stay on this computer in the Draftweaver workspace database.">
    <div className="note-form"><input value={time} onChange={e => setTime(e.target.value)} placeholder="mm:ss" aria-label="Game time" className="time-input" />
      <textarea value={body} onChange={e => setBody(e.target.value)} placeholder="What to review or remember about this moment" rows={2} />
      <div className="row-actions"><button disabled={!body.trim()} onClick={save}>{editing != null ? "Save changes" : "Add note"}</button>
        {editing != null && <button className="ghost" onClick={() => { setEditing(null); setBody(""); setTime(""); }}>Cancel</button>}{error && <small className="warn">{error}</small>}</div></div>
    {notes.length ? <ul className="notes">{notes.map(n => <li key={n.id}>
      {n.timestamp_ms != null ? <button className="time" onClick={() => setParams({ tab: "map", t: Math.min(n.timestamp_ms, end) })}>{clock(n.timestamp_ms)}</button> : <span className="time muted">—</span>}
      <p>{n.body}</p><div className="note-actions"><button className="ghost small" onClick={() => { setEditing(n.id); setBody(n.body); setTime(n.timestamp_ms != null ? clock(n.timestamp_ms) : ""); }}>Edit</button>
        <button className="ghost small" onClick={async () => setNotes(await post("/workspace/notes", { note_id: n.id, delete: true }))}>Delete</button></div></li>)}</ul>
      : <p className="fine">No notes yet.</p>}
  </Panel>;
}
