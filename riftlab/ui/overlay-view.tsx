import React from "react";

/* Overlay content shared by the transparent overlay window and the in-app simulated preview.
   Only the local player's own values are shown. No sounds and no motion beyond a short fade. */

export type OverlayLayout = "minimal" | "training" | "expanded" | "milestones";
type Row = Record<string, any>;

const clock = (s?: number | null) => s == null ? "—" : Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
const csText = (cs?: number | null, step = 1) => cs == null ? "—" : step > 1 ? `${cs}–${cs + step - 1}` : String(cs);

export const SIMULATED: Row = {
  champion: "Jhin", champion_display: "Jhin", role: "BOTTOM", practice: false, game_time: 504, cs: 54, cs_granularity: 1,
  cs_per_min: 6.43, kills: 2, deaths: 1, assists: 3, level: 8, items: [1055, 3006, 6671],
  milestones: [
    { key: "cs_5", label: "25 CS by 5:00", kind: "checkpoint", target: 25, at: 300, state: "achieved" },
    { key: "cs_10", label: "60 CS by 10:00", kind: "checkpoint", target: 60, at: 600, state: "pending" },
    { key: "deathless_10", label: "Deathless first 10:00", kind: "interval", at: 600, state: "missed" },
    { key: "cs_per_minute", label: "6.5 CS per minute", kind: "final", target: 6.5, state: "pending" },
    { key: "deaths_per_game", label: "6 or fewer deaths", kind: "final", target: 6, state: "pending" },
  ],
};

function MilestoneRow({ m, session }: { m: Row; session: Row }) {
  const mark = m.state === "achieved" ? "✓" : m.state === "missed" ? "✕" : m.state === "uncertain" ? "?" : m.state === "void" ? "–" : "○";
  let detail = "";
  if (m.state === "pending" && m.kind === "checkpoint") detail = `${csText(session.cs, session.cs_granularity)}/${m.target} · ${clock(Math.max(0, m.at - session.game_time))} left`;
  else if (m.state === "pending" && m.key === "cs_per_minute") detail = session.cs_per_min == null ? "after 1:00" : `${session.cs_per_min.toFixed(1)} now`;
  else if (m.state === "pending" && m.key === "deaths_per_game") detail = `${session.deaths ?? "—"} so far`;
  else if (m.state === "pending" && m.key === "deathless_10") detail = `${clock(Math.max(0, 600 - session.game_time))} left`;
  else if (m.state === "uncertain") detail = "confirmed after the game";
  return <li className={"ov-m " + m.state}><i>{mark}</i><span>{m.label}</span>{detail && <small>{detail}</small>}</li>;
}

export function OverlayView({ session, layout, notification, preview, championIcon }: {
  session: Row | null; layout: OverlayLayout; notification?: Row | null; preview?: boolean; championIcon?: React.ReactNode;
}) {
  if (!session) return null;
  const milestones: Row[] | undefined = session.milestones;
  const kda = `${session.kills ?? "—"}/${session.deaths ?? "—"}/${session.assists ?? "—"}`;
  const toast = notification ? <div className="ov-toast" role="status">✓ {notification.label}</div> : null;
  const tag = preview ? <div className="ov-tag">Preview · simulated data</div> : session.practice ? <div className="ov-tag">Practice Tool</div> : null;
  if (layout === "milestones") return <div className="ov ov-only">{tag}{toast}</div>;
  const core = <div className="ov-core">
    <span><b>{csText(session.cs, session.cs_granularity)}</b><em>CS</em></span>
    <span><b>{session.cs_per_min == null ? "—" : session.cs_per_min.toFixed(1)}</b><em>CS/min</em></span>
    <span><b>{session.deaths ?? "—"}</b><em>deaths</em></span>
  </div>;
  return <div className={"ov ov-" + layout}>
    {tag}
    {layout === "expanded" && <div className="ov-head">{championIcon}<span><b>{session.champion_display ?? session.champion ?? "—"}</b>
      <small>{clock(session.game_time)} · level {session.level ?? "—"} · {kda}</small></span></div>}
    {core}
    {layout !== "minimal" && milestones && milestones.length > 0 && <ul className="ov-list">
      {[...milestones.filter(m => m.state === "pending" && m.kind !== "record"), ...milestones.filter(m => m.state !== "pending" && m.state !== "void")]
        .slice(0, layout === "training" ? 4 : 6)
        .map(m => <MilestoneRow key={m.key} m={m} session={session} />)}</ul>}
    {layout !== "minimal" && !milestones && <p className="ov-note">Milestones hidden (compliance gate off)</p>}
    {session.cs_granularity > 1 && layout !== "minimal" && <p className="ov-note">CS precision unverified · shown as a range</p>}
    {toast}
  </div>;
}

export const OVERLAY_CSS = `
.ov{font:600 12px "Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;color:#e8eef3;background:rgba(10,14,19,.82);border:1px solid rgba(120,200,185,.28);
  border-radius:8px;padding:8px 10px;display:grid;gap:6px;min-width:150px;max-width:280px;font-feature-settings:"tnum" 1;box-sizing:border-box}
.ov-only{background:none;border:0;padding:0}
.ov-core{display:flex;gap:12px}.ov-core span{display:grid}.ov-core b{font-size:17px;line-height:1.1}.ov-core em{font-style:normal;font-size:10px;color:#9aa8b5;font-weight:500}
.ov-head{display:flex;gap:8px;align-items:center}.ov-head span{display:grid}.ov-head small{color:#9aa8b5;font-weight:500}
.ov-list{list-style:none;margin:0;padding:0;display:grid;gap:3px}
.ov-m{display:grid;grid-template-columns:14px 1fr;column-gap:6px;font-weight:500}.ov-m i{font-style:normal;text-align:center;color:#8fa0b0}
.ov-m small{grid-column:2;color:#93a3b2;font-size:10.5px}.ov-m.achieved i{color:#6fd3bf}.ov-m.missed{opacity:.55}.ov-m.missed i{color:#e58b89}
.ov-m.uncertain i{color:#e8c46a}.ov-m.void{opacity:.4}
.ov-toast{background:rgba(30,70,64,.92);border:1px solid rgba(111,211,191,.5);border-radius:6px;padding:5px 9px;color:#dffaf4;animation:ovfade .25s ease-out}
.ov-tag{font-size:9.5px;letter-spacing:.6px;text-transform:uppercase;color:#e8c46a;font-weight:700}
.ov-note{margin:0;font-size:10px;color:#93a3b2;font-weight:500}
@keyframes ovfade{from{opacity:0}}
@media (prefers-reduced-motion:reduce){.ov-toast{animation:none}}
`;
