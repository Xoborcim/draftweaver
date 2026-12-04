import React from "react";
import { ChampIcon, ProfileIcon, RoleIcon, champLabel } from "../assets";
import { DataTable, Empty, Panel, Row, ago, cls, connectionAction, dateTime, int, pct, queueName, useConnection } from "../core";
import { Link, useCrumbs, useRouter } from "../router";
import { RemoteBlock, useRemote } from "./connect";

/* Community (v1.0 D/E): every registered member of the current group, then tracked external players. Data comes from
   the group-scoped GET /v1/groups/{g}/community; figures are counts from the same summaries as the analytics pages. */

const TIERS: Row = { IRON: "Iron", BRONZE: "Bronze", SILVER: "Silver", GOLD: "Gold", PLATINUM: "Platinum", EMERALD: "Emerald",
  DIAMOND: "Diamond", MASTER: "Master", GRANDMASTER: "Grandmaster", CHALLENGER: "Challenger" };
const SYNC_TEXT: Row = { idle: "Up to date", running: "Synchronizing", queued: "Queued", waiting: "Waiting for Riot", retrying: "Retrying", failed: "Sync failed", never: "Not synchronized" };
const rankText = (rank: Row | null) => rank ? `${TIERS[rank.tier] ?? rank.tier}${["MASTER", "GRANDMASTER", "CHALLENGER"].includes(rank.tier) ? "" : " " + rank.division}` : null;

function useCommunity() {
  const c = useConnection();
  const group = c?.selection?.group ?? c?.groups?.[0]?.id ?? null;
  return { c, group, state: useRemote<Row>(group ? `/v1/groups/${encodeURIComponent(group)}/community` : null, [c?.generation]) };
}

export function CommunityPage() {
  const { c, group, state } = useCommunity();
  useCrumbs([{ label: "Community" }], []);
  if (c?.mode !== "connected") return <div className="page"><Empty title="Community needs your group's server">Connect to your group's Draftweaver server to see its members.</Empty></div>;
  if (!group) return <div className="page"><Empty title="No group">Your account is not in a group yet.</Empty></div>;
  return <div className="page community-page" data-testid="community-page">
    <RemoteBlock state={state} label="Loading members…">{data => <>
      <Panel title={`Members · ${data.members.length}`} info="Everyone registered in this group. Figures come from the matches stored on your group's server.">
        <div className="member-grid">{data.members.map((m: Row) => <MemberCard key={m.id} member={m} />)}</div>
      </Panel>
      {data.external.length > 0 && <Panel title="Tracked players" info="League accounts your group tracks that do not belong to a registered member.">
        <div className="member-grid external">{data.external.map((a: Row) => <AccountCard key={a.id} account={a} />)}</div>
      </Panel>}
      <GroupOverview overview={data.overview} />
    </>}</RemoteBlock>
  </div>;
}

function MemberCard({ member }: { member: Row }) {
  const s = member.summary, main = member.accounts[0];
  const top = s.champions[0];
  return <Link to={"/member/" + encodeURIComponent(member.id)} className="member-card" data-testid="member-card">
    <div className="member-art">{main?.profile_icon != null ? <ProfileIcon id={main.profile_icon} size={52} />
      : top ? <ChampIcon id={top.champion_id} name={top.champion_name} size={52} link={false} round /> : <span className="asset fallback" style={{ width: 52, height: 52 }}>{member.display_name.slice(0, 2)}</span>}</div>
    <div className="member-body">
      <strong>{member.display_name}{member.you && <span className="badge soft">You</span>}{member.role === "admin" && <span className="badge gold">Admin</span>}</strong>
      <small>{member.accounts.length ? member.accounts.map((a: Row) => a.riot_id).join(" · ") : "No League account linked"}</small>
      {s.matches ? <>
        <div className="member-line">{s.roles.primary && <RoleIcon role={s.roles.primary} />}{s.roles.secondary && <RoleIcon role={s.roles.secondary} />}
          {s.champions.map((ch: Row) => <ChampIcon key={ch.champion_name} id={ch.champion_id} name={ch.champion_name} size={22} link={false} />)}</div>
        <div className="member-line fine">
          {s.recent && <span title={`${s.recent.wins} wins in the last ${s.recent.games} games`}>{pct(s.recent.wins / s.recent.games, 0)} last {s.recent.games}</span>}
          <span>{int(s.matches)} matches</span>
          {s.latest_ms && <span>played {ago(s.latest_ms)}</span>}
        </div></> : <div className="member-line fine">{member.accounts.length ? "No matches stored yet" : "Not linked to a League account yet"}</div>}
      <div className="member-line fine">{main?.rank && <span title={`Official Riot observation, ${dateTime(main.rank.observed_at_ms)}`}>{rankText(main.rank)} · {main.rank.queue_id === 440 ? "Flex" : "Solo/Duo"}</span>}
        {main && <span className={cls("sync-dot", main.sync_state)}>{SYNC_TEXT[main.sync_state] ?? main.sync_state}</span>}</div>
    </div>
  </Link>;
}

function AccountCard({ account }: { account: Row }) {
  const { go } = useRouter();
  return <div className="member-card external" data-testid="external-card">
    <div className="member-art">{account.profile_icon != null ? <ProfileIcon id={account.profile_icon} size={44} /> : <span className="asset fallback" style={{ width: 44, height: 44 }}>?</span>}</div>
    <div className="member-body"><strong>{account.riot_id}</strong><small>Tracked player · not a registered member</small>
      <div className="member-line fine"><span>{int(account.matches)} matches</span>{account.recent && <span>{pct(account.recent.wins / account.recent.games, 0)} last {account.recent.games}</span>}</div>
      <button className="ghost small" onClick={() => viewAccount(account.id, "/overview", go)}>Open stats</button></div>
  </div>;
}

/** Switch the viewed account (never the League account signed in on this PC) and open a page. */
async function viewAccount(account: string, to: string, go: (to: string) => void, group?: string) {
  const c = await window.riftlab.connection();
  await connectionAction("select", { group: group ?? c?.selection?.group ?? c?.groups?.[0]?.id, account });
  go(to);
}

function GroupOverview({ overview }: { overview: Row }) {
  const roles = Object.entries(overview.role_games as Row).sort((a, b) => (b[1] as number) - (a[1] as number));
  return <div className="grid-main"><div className="col">
    <Panel title="Recent group activity" info="Each match appears once, with every member and tracked player who played in it.">
      <DataTable dense rows={overview.recent} empty="No matches stored yet." columns={[
        { key: "when", label: "When", render: r => r.started_ms ? ago(r.started_ms) : "—", sort: r => r.started_ms },
        { key: "queue", label: "Queue", render: r => queueName(r.queue_id) },
        { key: "players", label: "Players", render: r => <span className="player-chips">{r.players.map((p: Row, i: number) =>
          <span key={i} className={cls("chip", p.won ? "win" : p.won === false ? "loss" : "")} title={`${p.name} · ${champLabel(p.champion_name)}`}>
            <ChampIcon id={p.champion_id} name={p.champion_name} size={18} link={false} />{p.name}</span>)}</span> },
      ]} />
    </Panel>
  </div><div className="col side">
    <Panel title="Group totals" info="Shared matches are counted once.">
      <dl className="facts"><dt>Matches</dt><dd>{int(overview.matches)}</dd><dt>Played together</dt><dd>{int(overview.shared_matches)}</dd></dl>
      {roles.length > 0 && <div className="role-bars">{roles.map(([role, games]) => <div key={role}><RoleIcon role={role} /><span>{int(games as number)}</span></div>)}</div>}
    </Panel>
    <Panel title="Frequent teammates" info="Pairs who played on the same team, with wins in those games. Observational: it does not show that a pairing causes wins.">
      {overview.pairs.length ? <ul className="plain">{overview.pairs.map((p: Row) => <li key={p.players.join()}>{p.players.join(" + ")} · {p.games} games · {p.wins} wins</li>)}</ul>
        : <p className="fine">No shared games yet.</p>}
    </Panel>
    <Panel title="Shared champion pools">
      {overview.common_champions.length ? <ul className="plain">{overview.common_champions.map((ch: Row) => <li key={ch.champion_name}>{champLabel(ch.champion_name)}: {ch.players.join(", ")}</li>)}</ul>
        : <p className="fine">No champion played by more than one person yet.</p>}
    </Panel>
  </div></div>;
}

export function MemberPage({ id }: { id: string }) {
  const { c, group, state } = useCommunity();
  const { go } = useRouter();
  const member = state.data?.members?.find((m: Row) => m.id === id);
  useCrumbs([{ label: "Community", to: "/community" }, { label: member?.display_name ?? "Member" }], [member?.display_name]);
  if (c?.mode !== "connected") return <div className="page"><Empty title="Profiles need your group's server" /></div>;
  return <div className="page member-page" data-testid="member-page">
    <RemoteBlock state={state} label="Loading profile…">{() => !member ? <Empty title="Member not found">They may have left the group.</Empty> : <>
      <header className="member-hero">
        <h1>{member.display_name}{member.you && <span className="badge soft">You</span>}</h1>
        <p className="fine">{member.accounts.length ? member.accounts.map((a: Row) => a.riot_id + (a.main ? " (main)" : "")).join(" · ") : "No League account linked yet."}</p>
        <p className="fine" data-testid="profile-scope">You are viewing {member.you ? "your own" : member.display_name + "’s"} profile. The League account signed in on this PC is not changed.</p>
      </header>
      {member.accounts.length === 0 ? <Empty title="Nothing to show yet">{member.display_name} has not linked a League account. Statistics appear once an administrator approves their account and matches are synchronized.</Empty> :
        member.accounts.map((a: Row) => <Panel key={a.id} title={a.riot_id} info="Open this account in the full analytics pages. Statistics are the same for every member of your group.">
          <div className="stat-grid">
            <div className="stat"><span>Matches</span><strong>{int(a.matches)}</strong></div>
            <div className="stat"><span>Recent form</span><strong>{a.recent ? pct(a.recent.wins / a.recent.games, 0) : "—"}</strong><small>{a.recent ? `${a.recent.wins} wins in ${a.recent.games}` : "No games yet"}</small></div>
            <div className="stat"><span>Roles</span><strong>{a.roles.primary ? <RoleIcon role={a.roles.primary} /> : "—"}</strong><small>{a.roles.secondary ? <>then <RoleIcon role={a.roles.secondary} /></> : "Not enough games for a second role"}</small></div>
            <div className="stat"><span>Official rank</span><strong>{rankText(a.rank) ?? "—"}</strong><small>{a.rank ? `observed ${dateTime(a.rank.observed_at_ms)}` : "No official observation"}</small></div>
          </div>
          <div className="member-line">{a.champions.map((ch: Row) => <span key={ch.champion_name} className="chip"><ChampIcon id={ch.champion_id} name={ch.champion_name} size={22} link={false} />{champLabel(ch.champion_name)} · {ch.games}</span>)}</div>
          <div className="row-actions">
            {([["Overview", "/overview"], ["Match history", "/matches"], ["Champions", "/champions"], ["Career and trends", "/analytics/career"], ["Roles", "/analytics/roles"], ["Laning", "/analytics/laning"],
              ["Economy", "/analytics/economy"], ["Deaths", "/analytics/deaths"], ["Records", "/records"]] as [string, string][]).map(([label, to]) =>
              <button key={to} className="ghost small" onClick={() => viewAccount(a.id, to, go, group!)}>{label}</button>)}
            {!member.you && <button className="small" data-testid="profile-duo" onClick={() => viewAccount(a.id, "/duo", go, group!)}>Duo Lab</button>}
            <button className="ghost small" onClick={() => viewAccount(a.id, "/team", go, group!)}>Team Lab</button>
          </div>
        </Panel>)}
      <Panel title="Compare">
        <div className="row-actions">{state.data!.members.filter((m: Row) => m.id !== member.id && m.accounts.length).map((m: Row) =>
          <button key={m.id} className="ghost small" onClick={() => go(`/member/${encodeURIComponent(m.id)}`)}>{m.you ? "Me" : m.display_name}</button>)}</div>
        <p className="fine">Open another member to compare their figures side by side with these.</p>
      </Panel>
    </>}</RemoteBlock>
  </div>;
}
