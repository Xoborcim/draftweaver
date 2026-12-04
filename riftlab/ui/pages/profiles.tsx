import React from "react";
import { ChampIcon, ChampName, ItemIcon, RoleIcon, RuneIcon, Splash, champLabel, useMeta } from "../assets";
import {
  Async, Column, DataTable, Empty, Form, Info, Missing, Panel, Row, ROLES, Sample, Stat, Tabs, ago, cls, dateText, int, num, pct,
  post, query, queueName, useData, useToast, useWorkspace, invalidate,
} from "../core";
import { DeathMap } from "../map";
import { Link, routes, useCrumbs, useRouter } from "../router";

const winCell = (row: Row) => <span className="wr"><b>{pct(row.win_rate?.value, 0)}</b> <small>{row.wins}W {row.games - row.wins}L</small></span>;
const adjCell = (row: Row) => <Sample value={row.adjusted_win_rate} percent digits={0} />;

/* ----------------------------------------------------------------------------------------- champion */

export function ChampionPage({ name }: { name: string }) {
  const { location, setParams, go } = useRouter();
  const p = location.params;
  const workspace = useWorkspace();
  const tab = p.get("tab") || "overview";
  const path = "/champions/" + encodeURIComponent(name) + query({ role: p.get("role"), queue: p.get("queue"), patch: p.get("patch"),
    since_ms: p.get("from") ? Date.parse(p.get("from")!) : "", until_ms: p.get("to") ? Date.parse(p.get("to")!) + 86_400_000 : "" });
  const data = useData<Row>(path, { keep: true });
  useCrumbs([{ label: "Champions", to: "/champions" }, { label: champLabel(name) }], [name]);
  const favorite = workspace.isFavorite("champion", name);
  return <Async state={data} label="Building champion profile…">{c => {
    const a = c.analytics;
    const version = c.game_version;
    const matchLink = (extra: Row = {}) => routes.matches({ champion: name, role: c.selected_role, queue: p.get("queue"), ...extra });
    return <div className="page champion-page">
      <header className="profile-hero">
        <Splash id={c.champion_id} name={name} version={version} />
        <div className="hero-body">
          <ChampIcon id={c.champion_id} name={name} version={version} size={76} link={false} />
          <div className="hero-title"><h1>{champLabel(name)}</h1>
            <p>{c.games} games as {ROLES[c.selected_role] ?? "Unknown role"}{p.get("queue") ? " · " + queueName(+p.get("queue")!) : " · all queues"}</p>
            <Form games={c.form} onOpen={id => go(routes.match(id))} /></div>
          <div className="hero-figures">
            <Stat label="Win rate" term="Win rate interval" value={pct(c.win_rate.value, 0)} sub={`${c.wins}W ${c.games - c.wins}L`} />
            <Stat label="Adjusted" term="Adjusted win rate" value={pct(c.adjusted_win_rate?.value, 0)}
              sub={c.adjusted_win_rate ? `${pct(c.adjusted_win_rate.low, 0)} – ${pct(c.adjusted_win_rate.high, 0)}` : "No sample"} />
            <Stat label="KDA" term="KDA" value={num(c.averages.kda.value, 2)} sub={`${num(c.averages.kills.value)} / ${num(c.averages.deaths.value)} / ${num(c.averages.assists.value)}`} />
            <Stat label="CS/min" term="CS/min" value={num(c.averages.cs_min.value)} sub={`CS@10 ${num(c.averages.cs_at_10.value, 0)} (n=${c.averages.cs_at_10.n})`} />
          </div>
          <div className="hero-actions"><button className={cls("ghost", favorite && "on")} onClick={() => workspace.toggleFavorite("champion", name, !favorite, champLabel(name))}>{favorite ? "★ Favorite" : "☆ Favorite"}</button>
            <Link to={matchLink()} className="button ghost">All {c.games} matches →</Link></div>
        </div>
      </header>
      <div className="toolbar">
        <div className="role-switch" role="radiogroup" aria-label="Role">{c.roles.map((r: Row) => <button key={r.role} className={cls(r.role === c.selected_role && "on")}
          onClick={() => setParams({ role: r.role })}><RoleIcon role={r.role} size={14} /> <small>{r.games}</small></button>)}</div>
        <select aria-label="Queue" value={p.get("queue") ?? ""} onChange={e => setParams({ queue: e.target.value })}><option value="">All queues</option>
          <option value="420">Ranked Solo/Duo</option><option value="440">Ranked Flex</option><option value="400">Normal Draft</option><option value="450">ARAM</option></select>
        <input aria-label="Patch" placeholder="Patch e.g. 16.8" defaultValue={p.get("patch") ?? ""} onKeyDown={e => e.key === "Enter" && setParams({ patch: (e.target as HTMLInputElement).value })} />
        <label className="date">From <input type="date" value={p.get("from") ?? ""} onChange={e => setParams({ from: e.target.value })} /></label>
        <label className="date">To <input type="date" value={p.get("to") ?? ""} onChange={e => setParams({ to: e.target.value })} /></label>
        <span className="fine">Samples never mix roles. Select a role above.</span>
      </div>
      {!c.games ? <Empty title="No eligible games with these filters" /> : <>
        <Tabs tabs={[["overview", "Overview"], ["laning", "Laning"], ["deaths", "Deaths"], ["matchups", "Matchups"], ["builds", "Builds & runes"], ["team", "Teammates"], ["matches", "Matches"]]}
          value={tab as any} onChange={v => setParams({ tab: v })} />
        <div className="tab-body">
          {tab === "overview" && <div className="grid-main"><div className="col">
            <Panel title="Recent windows" info="Latest dated games on this champion in this role.">
              {a ? <DataTable columns={[{ key: "w", label: "Window", render: (r: Row) => "Last " + r.window },
                { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" },
                { key: "wr", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent /> },
                { key: "cs", label: "CS/min", render: (r: Row) => <Sample value={r.cs_min} /> },
                { key: "d", label: "Deaths", render: (r: Row) => <Sample value={r.deaths} /> }]} rows={a.rolling.filter((r: Row) => r.games)} /> : <Missing />}
            </Panel>
            <Panel title="Farming and early game">
              <div className="stat-grid">
                <Stat label="Kill participation" term="Kill participation" value={pct(c.averages.kill_participation.value, 0)} sub={"n=" + c.averages.kill_participation.n} />
                <Stat label="Damage share" term="Damage share" value={pct(c.averages.damage_share.value, 0)} sub={"n=" + c.averages.damage_share.n} />
                <Stat label="Vision / min" value={num(c.averages.vision_per_min.value, 2)} sub={"n=" + c.averages.vision_per_min.n} />
                <Stat label="Early death rate" term="Early deaths" value={pct(c.early_death_rate.value, 0)} sub={`games with a death before 10:00 · n=${c.early_death_rate.n}`} />
              </div>
            </Panel>
          </div><div className="col side">
            <Panel title="Personal records">{c.records.filter((r: Row) => r.entries.length).map((r: Row) => <div key={r.metric} className="record-line">
              <span>{r.label}</span><Link to={routes.match(r.entries[0].match_id)}><b>{r.metric === "first_death_ms" ? Math.floor(r.entries[0].value / 60000) + ":" + String(Math.floor(r.entries[0].value / 1000) % 60).padStart(2, "0") : num(r.entries[0].value, 2)}</b></Link>
              <small>{dateText(r.entries[0].started_ms)}</small></div>)}</Panel>
            <Panel title="Adjusted win rate" info="Shrinks a small sample toward your record with other champions in this role and queue.">
              <p>Prior {pct(c.prior.value, 0)} from {c.prior.n} other-champion games in this role. Posterior {pct(c.adjusted_win_rate?.value, 1)} with a 95% interval of {pct(c.adjusted_win_rate?.low, 0)} – {pct(c.adjusted_win_rate?.high, 0)}.</p>
            </Panel></div></div>}
          {tab === "laning" && <Panel title="Laning checkpoints" info="Lane opponent identified by unique opposing assigned position. Values at the latest snapshot at or before each minute.">
            {a?.checkpoints?.length ? <DataTable rows={a.checkpoints} columns={[
              { key: "m", label: "Minute", render: (r: Row) => r.minute + ":00" }, { key: "n", label: "Games", render: (r: Row) => r.games_reached, align: "right" },
              { key: "cs", label: "CS", render: (r: Row) => <Sample value={r.cs} /> }, { key: "csd", label: "CS diff", render: (r: Row) => <Sample value={r.cs_difference} /> },
              { key: "gd", label: "Gold diff", render: (r: Row) => <Sample value={r.gold_difference} /> }, { key: "xd", label: "XP diff", render: (r: Row) => <Sample value={r.xp_difference} /> },
              { key: "tg", label: "Team gold", render: (r: Row) => <Sample value={r.team_gold_difference} /> }]} /> : <Missing>No timeline checkpoints.</Missing>}
          </Panel>}
          {tab === "deaths" && <Panel title={`Where you die on ${champLabel(name)}`}>{a?.heatmap?.points?.length ? <DeathMap points={a.heatmap.points} /> : <Missing>No recorded Summoner’s Rift deaths.</Missing>}
            {a && <p className="fine">Median first death {a.first_death.median_ms ? Math.floor(a.first_death.median_ms / 60000) + ":" + String(Math.floor(a.first_death.median_ms / 1000) % 60).padStart(2, "0") : "—"} across {a.first_death.n} games.</p>}</Panel>}
          {tab === "matchups" && <Panel title="Lane matchups" info="Opponent in your assigned position. Gold diff at 10:00 against that opponent.">
            <DataTable rows={c.matchups} initial={["games", "desc"]} columns={[
              { key: "c", label: "Opponent", render: (r: Row) => <span className="champ-cell"><ChampIcon name={r.key} version={version} size={26} /><ChampName name={r.key} /></span>, sort: (r: Row) => r.key },
              { key: "games", label: "Games", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" },
              { key: "wr", label: "Win rate", render: winCell, sort: (r: Row) => r.win_rate.value },
              { key: "gd", label: "Gold @10", render: (r: Row) => r.gold_diff_at_10.value == null ? <Missing>—</Missing> : <span className={r.gold_diff_at_10.value > 0 ? "pos" : "neg"}>{num(r.gold_diff_at_10.value, 0)} <small>n={r.gold_diff_at_10.n}</small></span>, sort: (r: Row) => r.gold_diff_at_10.value },
              { key: "go", label: "", render: (r: Row) => <Link to={matchLink({ opponent_champion: r.key })}>Matches →</Link> }]} /></Panel>}
          {tab === "builds" && <BuildStats c={c} version={version} />}
          {tab === "team" && <div className="grid2">
            <Panel title="Lane partner pairings" info="ADC ↔ support champion pairings on your team.">
              <DataTable rows={c.pairings} columns={[
                { key: "c", label: "Partner champion", render: (r: Row) => <span className="champ-cell"><ChampIcon name={r.key} version={version} size={24} /><ChampName name={r.key} /></span> },
                { key: "g", label: "Games", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" },
                { key: "wr", label: "Win rate", render: winCell, sort: (r: Row) => r.win_rate.value }, { key: "adj", label: "Adjusted", render: adjCell }]} /></Panel>
            <Panel title="Recurring teammates" info="Teammates with at least three archived games with you, two or more on this champion.">
              <DataTable rows={c.teammates} empty="No recurring teammates on this champion." columns={[
                { key: "p", label: "Player", render: (r: Row) => <Link to={routes.player(r.key)} className="name-link">{c.teammate_names[r.key] ?? "Teammate"}</Link> },
                { key: "g", label: "Games", render: (r: Row) => r.games, sort: (r: Row) => r.games, align: "right" },
                { key: "wr", label: "Win rate", render: winCell, sort: (r: Row) => r.win_rate.value },
                { key: "m", label: "", render: (r: Row) => <Link to={matchLink({ teammate: r.key })}>Matches →</Link> }]} /></Panel></div>}
          {tab === "matches" && <Panel title="Recent matches" actions={<Link to={matchLink()}>Open in match history →</Link>}>
            <DataTable rows={c.matches} onRow={(r: Row) => go(routes.match(r.match_id))} rowClass={(r: Row) => r.won ? "win-row" : "loss-row"} columns={[
              { key: "d", label: "Date", render: (r: Row) => ago(r.started_ms) }, { key: "q", label: "Queue", render: (r: Row) => queueName(r.queue_id, true) },
              { key: "r", label: "Result", render: (r: Row) => r.won ? "Win" : "Loss" }, { key: "k", label: "K/D/A", render: (r: Row) => `${r.kills}/${r.deaths}/${r.assists}` },
              { key: "cs", label: "CS/min", render: (r: Row) => num(r.cs_min) },
              { key: "o", label: "Opponent", render: (r: Row) => r.opponent ? <ChampIcon id={r.opponent.champion_id} name={r.opponent.champion_name} version={r.game_version} size={22} /> : "—" }]} /></Panel>}
        </div></>}
    </div>;
  }}</Async>;
}

function BuildStats({ c, version }: { c: Row; version?: string }) {
  const meta = useMeta(version);
  return <div className="grid2">
    <Panel title="Final items" info="Share of games where the item was in the final inventory.">
      <DataTable rows={c.items} columns={[
        { key: "i", label: "Item", render: (r: Row) => <span className="champ-cell"><ItemIcon id={r.item_id} version={version} meta={meta} size={26} />{meta?.items?.[r.item_id]?.name ?? r.item_id}</span> },
        { key: "s", label: "Games", render: (r: Row) => <span>{r.games} <small>{pct(r.share, 0)}</small></span>, sort: (r: Row) => r.games },
        { key: "w", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent digits={0} />, sort: (r: Row) => r.win_rate.value }]} /></Panel>
    <div className="col">
      <Panel title="Keystones"><DataTable rows={c.keystones} columns={[
        { key: "k", label: "Keystone", render: (r: Row) => <span className="champ-cell"><RuneIcon id={+r.key} version={version} meta={meta} size={26} />{meta?.runes?.[r.key]?.name ?? r.key}</span> },
        { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" }, { key: "w", label: "Win rate", render: winCell }]} /></Panel>
      <Panel title="Rune trees"><DataTable rows={c.rune_trees} columns={[
        { key: "k", label: "Primary · secondary", render: (r: Row) => { const [a, b] = String(r.key).split("-");
          return <span className="champ-cell"><RuneIcon id={+a} version={version} meta={meta} size={20} /><RuneIcon id={+b} version={version} meta={meta} size={18} />{meta?.runes?.[a]?.name ?? a} · {meta?.runes?.[b]?.name ?? b}</span>; } },
        { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" }, { key: "w", label: "Win rate", render: winCell }]} /></Panel>
    </div>
  </div>;
}

/* ------------------------------------------------------------------------------------------- player */

export function PlayerPage({ playerKey }: { playerKey: string }) {
  const data = useData<Row>("/players/" + encodeURIComponent(playerKey));
  const workspace = useWorkspace();
  const toast = useToast();
  const { go } = useRouter();
  useCrumbs([{ label: "Players", to: "/players" }, { label: data.data?.riot_id ?? "Player" }], [playerKey, data.data?.riot_id]);
  return <Async state={data} label="Reading shared matches…">{p => {
    const favorite = workspace.isFavorite("player", playerKey);
    const [name, tag] = (p.riot_id ?? "Riot ID unavailable#").split("#");
    const track = async () => {
      if (!confirm(`Track ${p.riot_id}? Draftweaver will resolve this Riot ID with your Riot API key. Match collection still needs an explicit sync.`)) return;
      try { await post("/players/" + encodeURIComponent(playerKey) + "/track"); invalidate("/players"); invalidate("/team"); data.refresh(); toast(p.riot_id + " is now a tracked friend."); }
      catch (e) { toast((e as Error).message); }
    };
    const ind = p.independent;
    return <div className="page player-page">
      <header className="player-hero">
        <div className="avatar-lg">{name.slice(0, 2)}</div>
        <div className="hero-title"><h1>{name}<small>#{tag}</small></h1>
          <p>{p.shared_games} shared games · first seen {dateText(p.first_seen_ms)} · last seen {ago(p.last_seen_ms)}{p.platform ? " · " + p.platform : ""}</p>
          <div className="badges">{p.tracked_member_id ? <span className="badge">Tracked friend</span> : null}{p.with.games >= 3 && <span className="badge soft">Recurring teammate</span>}</div></div>
        <div className="hero-figures">
          <Stat label="With you" value={pct(p.with.win_rate.value, 0)} sub={`${p.with.wins}W ${p.with.games - p.with.wins}L`} term="Win rate interval" />
          <Stat label="Against you" value={pct(p.against.win_rate.value, 0)} sub={`your record · ${p.against.wins}W ${p.against.games - p.against.wins}L`} />
          <Stat label="Their average KDA" value={`${num(p.averages.kills)} / ${num(p.averages.deaths)} / ${num(p.averages.assists)}`} sub="in shared games" />
        </div>
        <div className="hero-actions">
          <button className={cls("ghost", favorite && "on")} onClick={() => workspace.toggleFavorite("player", playerKey, !favorite, p.riot_id ?? undefined)}>{favorite ? "★ Favorite" : "☆ Favorite"}</button>
          {!p.tracked_member_id && p.riot_id && <button onClick={track} title="Registers this Riot ID as a tracked friend (one Riot account lookup).">Track as friend</button>}
          {p.with.games > 0 && <Link to={routes.matches({ teammate: playerKey })} className="button ghost">Games together →</Link>}
        </div>
      </header>
      <div className="grid-main"><div className="col">
        <Panel title="Shared match history" info="Matches in your archive that include this player. Statistics describe their performance in those games only.">
          <DataTable rows={p.matches} onRow={(r: Row) => go(routes.match(r.match_id))} rowClass={(r: Row) => r.my_won ? "win-row" : "loss-row"} columns={[
            { key: "d", label: "Date", render: (r: Row) => ago(r.started_ms), sort: (r: Row) => r.started_ms },
            { key: "s", label: "Side", render: (r: Row) => r.same_team ? <span className="badge soft">Teammate</span> : <span className="badge red">Opponent</span> },
            { key: "q", label: "Queue", render: (r: Row) => queueName(r.queue_id, true) },
            { key: "c", label: "Their champion", render: (r: Row) => <span className="champ-cell"><ChampIcon id={r.champion_id} name={r.champion_name} version={r.game_version} size={22} /><RoleIcon role={r.role} label={false} size={13} /></span> },
            { key: "k", label: "Their K/D/A", render: (r: Row) => `${r.kills}/${r.deaths}/${r.assists}` },
            { key: "m", label: "You", render: (r: Row) => <ChampIcon id={r.my_champion_id} name={r.my_champion} version={r.game_version} size={22} /> },
            { key: "r", label: "Your result", render: (r: Row) => r.my_won ? "Win" : "Loss" }]} />
        </Panel>
        {ind && <Panel title="Independently collected history" info="Matches discovered for this tracked account through its own syncs. Collection only happens when you start a sync.">
          {ind.games ? <>
            <div className="stat-grid three"><Stat label="Games" value={ind.games} sub={<Form games={ind.form} onOpen={id => go(routes.match(id))} />} />
              <Stat label="Win rate" value={pct(ind.win_rate.value, 0)} sub={`${ind.wins}W ${ind.games - ind.wins}L`} />
              <Stat label="Official rank" value={ind.ranks?.length ? ind.ranks.map((r: Row) => r.tier[0] + r.tier.slice(1).toLowerCase() + " " + r.division).join(" · ") : "—"}
                sub={ind.ranks?.length ? "observed " + dateText(ind.ranks[0].observed_at_ms) : "Refresh in Team Lab"} /></div>
            <div className="grid2"><DataTable rows={ind.roles} columns={[{ key: "r", label: "Role", render: (r: Row) => <RoleIcon role={r.role} /> },
              { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" }, { key: "w", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent digits={0} /> }]} />
              <DataTable rows={ind.champions} max={8} columns={[{ key: "c", label: "Champion pool", render: (r: Row) => <span className="champ-cell"><ChampIcon name={r.champion_name} size={22} /><ChampName name={r.champion_name} /></span> },
                { key: "g", label: "Games", render: (r: Row) => r.games, align: "right" }, { key: "w", label: "Win rate", render: (r: Row) => <Sample value={r.win_rate} percent digits={0} /> }]} /></div>
          </> : <Empty title="No independent history yet">Start a sync for this friend in Team Lab or Data synchronization.</Empty>}
          <div className="row-actions"><Link to={"/team?member=" + encodeURIComponent(p.tracked_member_id)} className="button ghost">With-versus-without in Team Lab →</Link>
            {p.partner_id && <Link to={"/duo?partner=" + encodeURIComponent(p.partner_id)} className="button ghost">Duo Lab metrics →</Link>}
            <button className="ghost" onClick={() => post("/sync", { mode: "history", member_id: p.tracked_member_id }).then(() => toast("Friend sync started.")).catch(e => toast(e.message))}>Collect their matches</button></div>
        </Panel>}
      </div><div className="col side">
        <Panel title="Champions they played"><div className="champ-list">{p.champions.map((c: Row) => <div key={c.champion_name} className="champ-row">
          <ChampIcon id={c.champion_id} name={c.champion_name} size={26} /><ChampName name={c.champion_name} /><small>{c.games} games</small></div>)}</div></Panel>
        <Panel title="Roles"><div className="champ-list">{p.roles.map((r: Row) => <div key={r.role} className="champ-row"><RoleIcon role={r.role} /><small>{r.games} games</small></div>)}</div></Panel>
        {!p.tracked_member_id && <p className="fine">Only matches already in your archive are shown. Draftweaver makes no Riot requests when you open a profile. Use “Track as friend” to collect their own history.</p>}
      </div></div>
    </div>;
  }}</Async>;
}
