import React, { useEffect, useMemo, useRef, useState } from "react";
import { MAP_ANCHORS, MAP_ASSETS, MapAsset, MapBounds, SPAWN_ANCHORS, SUPPORTED_MAPS, flipPoint, projectRiotPoint } from "../heatmap-projection";
import { assetUrl, ChampIcon, champLabel } from "./assets";
import { Row, Segmented, clock, cls, dateText, int, num, signed, Empty, Info } from "./core";
import { useRouter, routes } from "./router";

const SIZE = 600;

export function mapAssetFor(mapId: number, prefer: "bundled" | "ddragon") {
  if (mapId === 12) return MAP_ASSETS["abyss-ddragon"];
  return prefer === "bundled" ? MAP_ASSETS["rift-base"] : MAP_ASSETS["rift-ddragon"];
}

/** Map background plus overlay. Projection: world (x,y) → screen via the asset's documented bounds, north-up. */
export function MapStage({ asset, gameVersion, flip, mapOpacity = 70, children, onFallback }: {
  asset: MapAsset; gameVersion?: string | null; flip?: boolean; mapOpacity?: number; children?: React.ReactNode; onFallback?(): void;
}) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [asset.id, gameVersion]);
  const src = asset.source === "bundled" ? "./summoners-rift-minimap.png" : assetUrl("map", gameVersion, asset.mapId);
  return <div className="map-stage">
    {!failed && <img className={cls("map-image", flip && "flipped")} src={src} alt="" draggable={false} style={{ opacity: mapOpacity / 100 }}
      onError={() => { setFailed(true); onFallback?.(); }} />}
    {failed && <div className="map-missing">Map image unavailable offline. Positions remain accurate.</div>}
    {children}
  </div>;
}

export function project(point: { x: number; y: number }, bounds: MapBounds, flip = false, size = SIZE) {
  const world = flip ? flipPoint(point.x, point.y, bounds) : point;
  return projectRiotPoint(world.x, world.y, bounds, size, size);
}

/* --------------------------------------------------------------------------------------------- heat layer */

const PALETTE = (() => {
  const canvas = document.createElement("canvas");
  canvas.width = 256; canvas.height = 1;
  const context = canvas.getContext("2d")!;
  const gradient = context.createLinearGradient(0, 0, 256, 0);
  gradient.addColorStop(0, "rgba(40,120,160,0)");
  gradient.addColorStop(.25, "rgba(64,170,170,.55)");
  gradient.addColorStop(.5, "rgba(236,200,92,.75)");
  gradient.addColorStop(.75, "rgba(238,120,72,.85)");
  gradient.addColorStop(1, "rgba(236,72,84,.95)");
  context.fillStyle = gradient;
  context.fillRect(0, 0, 256, 1);
  return context.getImageData(0, 0, 256, 1).data;
})();

function drawHeat(canvas: HTMLCanvasElement, points: { px: number; py: number }[], radius = 16) {
  const context = canvas.getContext("2d", { willReadFrequently: true })!;
  context.clearRect(0, 0, SIZE, SIZE);
  if (!points.length) return;
  const alpha = Math.min(.55, Math.max(.06, 6 / Math.sqrt(points.length)));
  for (const { px, py } of points) {
    const fill = context.createRadialGradient(px, py, 0, px, py, radius);
    fill.addColorStop(0, `rgba(0,0,0,${alpha})`);
    fill.addColorStop(1, "rgba(0,0,0,0)");
    context.fillStyle = fill;
    context.fillRect(px - radius, py - radius, radius * 2, radius * 2);
  }
  const image = context.getImageData(0, 0, SIZE, SIZE);
  const data = image.data;
  for (let i = 3; i < data.length; i += 4) {
    const level = data[i];
    if (!level) continue;
    const offset = level * 4;
    data[i - 3] = PALETTE[offset]; data[i - 2] = PALETTE[offset + 1]; data[i - 1] = PALETTE[offset + 2]; data[i] = PALETTE[offset + 3];
  }
  context.putImageData(image, 0, 0);
}

/* ------------------------------------------------------------------------------------------ death map */

type DeathPoint = { x: number; y: number; phase: string; match_id: string; timestamp_ms: number; side?: string; champion?: string;
  role?: string; queue?: number; killer_champion?: string; game_version?: string };

export function DeathMap({ points, initialAsset = "bundled" }: { points: DeathPoint[]; initialAsset?: "bundled" | "ddragon" }) {
  const { go } = useRouter();
  const [phase, setPhase] = useState("all"), [side, setSide] = useState("all"), [mode, setMode] = useState<"combined" | "heat" | "points">("combined");
  const [perspective, setPerspective] = useState<"standard" | "own">("standard");
  const [heatOpacity, setHeat] = useState(75), [mapOpacity, setMap] = useState(65), [debug, setDebug] = useState(false);
  const [assetChoice, setAssetChoice] = useState<"bundled" | "ddragon">(initialAsset);
  const [hover, setHover] = useState<(DeathPoint & { px: number; py: number }) | null>(null);
  const heat = useRef<HTMLCanvasElement>(null), dots = useRef<HTMLCanvasElement>(null);
  const asset = mapAssetFor(11, assetChoice);
  const visible = useMemo(() => points.filter(p => (phase === "all" || p.phase === phase) && (side === "all" || p.side === side))
    .map(p => ({ ...p, ...(() => { const q = project(p, asset.bounds, perspective === "own" && p.side === "red"); return { px: q.x, py: q.y }; })() }))
    .filter(p => p.px >= 0 && p.px <= SIZE && p.py >= 0 && p.py <= SIZE), [points, phase, side, perspective, asset.id]);
  useEffect(() => { if (heat.current) drawHeat(heat.current, mode === "points" ? [] : visible); }, [visible, mode]);
  useEffect(() => {
    const context = dots.current?.getContext("2d");
    if (!context) return;
    context.clearRect(0, 0, SIZE, SIZE);
    if (mode !== "heat") for (const p of visible) {
      context.beginPath(); context.arc(p.px, p.py, mode === "points" ? 3 : 2, 0, Math.PI * 2);
      context.fillStyle = p.phase === "early" ? "#7fd4c4" : p.phase === "mid" ? "#f0c674" : "#ef8a80";
      context.globalAlpha = mode === "points" ? .95 : .8; context.fill();
    }
    context.globalAlpha = 1;
    if (debug) {
      context.font = "600 11px Segoe UI, sans-serif";
      for (const anchor of [...MAP_ANCHORS, ...SPAWN_ANCHORS[11]]) {
        const q = project(anchor, asset.bounds, false);
        context.strokeStyle = "#9ff5e6"; context.lineWidth = 1.5;
        context.beginPath(); context.moveTo(q.x - 7, q.y); context.lineTo(q.x + 7, q.y); context.moveTo(q.x, q.y - 7); context.lineTo(q.x, q.y + 7); context.stroke();
        context.fillStyle = "#dffcf6"; context.textAlign = q.x > SIZE / 2 ? "right" : "left";
        context.fillText(anchor.label, q.x + (q.x > SIZE / 2 ? -10 : 10), q.y - 6);
      }
    }
  }, [visible, mode, debug, asset.id]);
  const nearest = (event: React.MouseEvent) => {
    const box = event.currentTarget.getBoundingClientRect();
    const mx = (event.clientX - box.left) / box.width * SIZE, my = (event.clientY - box.top) / box.height * SIZE;
    let best: typeof visible[number] | null = null, distance = 81;
    for (const p of visible) { const d = (p.px - mx) ** 2 + (p.py - my) ** 2; if (d < distance) { distance = d; best = p; } }
    return best;
  };
  const counts = { early: 0, mid: 0, late: 0 } as Row;
  visible.forEach(p => counts[p.phase] = (counts[p.phase] ?? 0) + 1);
  return <div className="death-map">
    <div className="map-controls">
      <Segmented label="Phase" value={phase} onChange={setPhase} options={[["all", "All"], ["early", "Early <14"], ["mid", "Mid 14–25"], ["late", "Late 25+"]]} />
      <Segmented label="Display" value={mode} onChange={setMode} options={[["combined", "Combined"], ["heat", "Heatmap"], ["points", "Points"]]} />
      <Segmented label="Side" value={side} onChange={setSide} options={[["all", "Both sides"], ["blue", "Blue side"], ["red", "Red side"]]} />
      <Segmented label="Perspective" value={perspective} onChange={setPerspective} options={[["standard", "Map north-up"], ["own", "Own base bottom-left"]]} />
    </div>
    <div className="map-layout">
      <div className="map-frame">
        <MapStage asset={asset} gameVersion={null} flip={perspective === "own" && side === "red"} mapOpacity={mapOpacity}>
          <canvas ref={heat} width={SIZE} height={SIZE} style={{ opacity: heatOpacity / 100 }} />
          <canvas ref={dots} width={SIZE} height={SIZE} className="interactive"
            onMouseMove={event => setHover(nearest(event))} onMouseLeave={() => setHover(null)}
            onClick={event => { const p = nearest(event); if (p) go(routes.match(p.match_id, "map", p.timestamp_ms)); }} />
          {hover && <div className="map-tip" style={{ left: hover.px / SIZE * 100 + "%", top: hover.py / SIZE * 100 + "%" }}>
            <b>{clock(hover.timestamp_ms)} · {champLabel(hover.champion)}</b>
            <span>{hover.killer_champion ? "Killed by " + champLabel(hover.killer_champion) : "Killer not identified"}</span>
            <span>{hover.side === "blue" ? "Blue side" : hover.side === "red" ? "Red side" : ""} · {hover.phase} game</span>
            <small>Click to open the match at this time</small></div>}
          <span className="compass">N ↑{perspective === "own" && side !== "blue" ? " · red rotated 180°" : ""}</span>
        </MapStage>
      </div>
      <div className="map-side">
        <div className="map-counts"><div><b>{visible.length}</b><span>deaths shown</span></div>
          <div><b>{counts.early ?? 0}</b><span>early</span></div><div><b>{counts.mid ?? 0}</b><span>mid</span></div><div><b>{counts.late ?? 0}</b><span>late</span></div></div>
        <label className="slider">Heat opacity <output>{heatOpacity}%</output><input type="range" min={0} max={100} value={heatOpacity} disabled={mode === "points"} onChange={e => setHeat(+e.target.value)} /></label>
        <label className="slider">Map opacity <output>{mapOpacity}%</output><input type="range" min={0} max={100} value={mapOpacity} onChange={e => setMap(+e.target.value)} /></label>
        <label className="field">Map image <select value={assetChoice} onChange={e => setAssetChoice(e.target.value as any)}>
          <option value="bundled">Base texture (bundled)</option><option value="ddragon">Data Dragon minimap (latest)</option></select></label>
        <label className="check"><input type="checkbox" checked={debug} onChange={e => setDebug(e.target.checked)} /> Show alignment anchors</label>
        <div className="legend-dots"><span><i style={{ background: "#7fd4c4" }} />Early</span><span><i style={{ background: "#f0c674" }} />Mid</span><span><i style={{ background: "#ef8a80" }} />Late</span></div>
        <p className="fine">Recorded Match-V5 death coordinates. “Own base bottom-left” rotates red-side games 180° so both sides share one orientation. Hover a point for details; click to open that match’s map timeline.</p>
      </div>
    </div>
  </div>;
}

/* --------------------------------------------------------------------------------------- match replay */

const EVENT_STYLE: Row = {
  CHAMPION_KILL: { color: "#ef8a80", label: "Kill" }, ELITE_MONSTER_KILL: { color: "#c9a2f2", label: "Objective" },
  BUILDING_KILL: { color: "#f0c674", label: "Structure" }, TURRET_PLATE_DESTROYED: { color: "#c8b07a", label: "Plate" },
};
const MAP_EVENTS = new Set(Object.keys(EVENT_STYLE));

export function eventText(event: Row, players: Record<string, Row>) {
  const name = (id?: number) => id == null || id === 0 ? "Minions or structure" : champLabel(players[id]?.champion_name);
  switch (event.type) {
    case "CHAMPION_KILL": return `${name(event.killer_id)} killed ${name(event.victim_id)}` + (event.assists?.length ? ` (+${event.assists.length})` : "");
    case "ELITE_MONSTER_KILL": return `${event.killer_team_id === 100 ? "Blue" : event.killer_team_id === 200 ? "Red" : name(event.killer_id)} took ${nice(event.monster_sub_type || event.monster_type)}`;
    case "BUILDING_KILL": return `${event.team_id === 100 ? "Blue" : "Red"} lost ${nice(event.tower_type || event.building_type)}${event.lane_type ? " · " + nice(event.lane_type) : ""}`;
    case "TURRET_PLATE_DESTROYED": return `${event.team_id === 100 ? "Blue" : "Red"} lost a turret plate${event.lane_type ? " · " + nice(event.lane_type) : ""}`;
    case "DRAGON_SOUL_GIVEN": return "Dragon soul granted";
    case "ITEM_PURCHASED": return `${name(event.participant_id)} bought item ${event.item_id}`;
    default: return nice(event.type);
  }
}
const nice = (value?: string) => (value || "").toLowerCase().replaceAll("_", " ").replace(/^./, c => c.toUpperCase());

export function Replay({ view, initialT }: { view: Row; initialT?: number | null }) {
  const { go } = useRouter();
  const match = view.match, frames: Row[] = view.timeline.frames, events: Row[] = view.timeline.events;
  const players: Record<string, Row> = Object.fromEntries(view.participants.map((p: Row) => [p.participant_id, p]));
  const self = players[view.self_participant_id];
  const end = Math.max(frames.at(-1)?.t ?? 0, (match.duration_s ?? 0) * 1000);
  const [t, setT] = useState(() => Math.min(end, Math.max(0, initialT ?? 0)));
  const [playing, setPlaying] = useState(false), [interpolate, setInterpolate] = useState(false), [flip, setFlip] = useState(false);
  const [mapOpacity, setMapOpacity] = useState(70), [assetChoice, setAssetChoice] = useState<"ddragon" | "bundled">("ddragon");
  const [trail, setTrail] = useState(60);
  const supported = SUPPORTED_MAPS.has(match.map_id);
  const asset = mapAssetFor(match.map_id, match.map_id === 12 ? "ddragon" : assetChoice);
  useEffect(() => { if (initialT != null) setT(Math.min(end, Math.max(0, initialT))); }, [initialT]);
  useEffect(() => {
    if (!playing) return;
    let last = performance.now(), id = 0;
    const tick = (now: number) => {
      setT(current => { const next = current + (now - last) * 40; if (next >= end) { setPlaying(false); return end; } return next; });
      last = now; id = requestAnimationFrame(tick);
    };
    id = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(id);
  }, [playing, end]);
  if (!view.timeline.available) return <Empty title="No timeline archived for this match">Positions and events need the Match-V5 timeline.</Empty>;
  if (!supported) return <Empty title="Map not supported">The map timeline supports Summoner’s Rift and Howling Abyss. Map {match.map_id} has no validated coordinate transform, so positions are not drawn.</Empty>;
  const frameIndex = Math.max(0, frames.findLastIndex((f: Row) => f.t <= t));
  const frame = frames[frameIndex], next = frames[frameIndex + 1];
  const weight = next ? (t - frame.t) / Math.max(1, next.t - frame.t) : 0;
  const mapEvents = events.filter(e => MAP_EVENTS.has(e.type) && e.x != null);
  const recent = mapEvents.filter(e => e.t <= t && e.t > t - trail * 1000);
  const timeline = events.filter(e => MAP_EVENTS.has(e.type) || e.type === "DRAGON_SOUL_GIVEN");
  const prev = [...timeline].reverse().find(e => e.t < t - 500), upcoming = timeline.find(e => e.t > t + 500);
  const goldRow = [...view.timeline.team_gold].reverse().find((row: Row) => row.t <= t);
  const own = frame?.participants?.[view.self_participant_id];
  const ownSign = self?.team_id === 200 ? -1 : 1;
  return <div className="replay">
    <div className="replay-head">
      <div className="replay-readout">
        <div><span>Time</span><b>{clock(t)}</b></div>
        <div><span>Snapshot</span><b>{clock(frame?.t)}</b></div>
        <div><span>Team gold (you)</span><b className={goldRow ? (goldRow.diff * ownSign >= 0 ? "pos" : "neg") : ""}>{goldRow ? signed(goldRow.diff * ownSign) : "—"}</b></div>
        <div><span>Your CS</span><b>{int(own?.cs)}</b></div><div><span>Your gold</span><b>{int(own?.gold)}</b></div>
        <div><span>Your XP / level</span><b>{int(own?.xp)} · {own?.level ?? "—"}</b></div>
      </div>
      <p className="fine">Historical statistical reconstruction from per-minute Match-V5 snapshots — not a replay. Markers show each champion’s last <b>recorded</b> position; event markers use recorded event coordinates. Movement, wards, vision and intent are not recorded.</p>
    </div>
    <div className="map-layout">
      <div className="map-frame">
        <MapStage asset={asset} gameVersion={match.game_version} flip={flip} mapOpacity={mapOpacity} onFallback={() => match.map_id === 11 && setAssetChoice("bundled")}>
          <svg className="overlay" viewBox={`0 0 ${SIZE} ${SIZE}`}>
            {recent.map(e => { const q = project(e, asset.bounds, flip); const style = EVENT_STYLE[e.type];
              const age = 1 - (t - e.t) / (trail * 1000);
              return <g key={e.frame_index + ":" + e.event_index} opacity={.35 + .65 * age} className="event-mark"
                onClick={() => setT(e.t)}><title>{clock(e.t)} · {eventText(e, players)}</title>
                {e.type === "CHAMPION_KILL" ? <path d={`M${q.x - 6} ${q.y - 6}L${q.x + 6} ${q.y + 6}M${q.x + 6} ${q.y - 6}L${q.x - 6} ${q.y + 6}`} stroke={e.victim_id === view.self_participant_id ? "#ff5d5d" : style.color} strokeWidth={e.victim_id === view.self_participant_id ? 3.4 : 2.4} />
                  : <rect x={q.x - 6} y={q.y - 6} width={12} height={12} transform={`rotate(45 ${q.x} ${q.y})`} fill={style.color} stroke="#0b0f14" />}</g>; })}
          </svg>
          {Object.entries(frame?.participants ?? {}).map(([pid, here]: [string, any]) => {
            const player = players[pid];
            if (!player || here.x == null) return null;
            const after = next?.participants?.[pid];
            const interpolated = interpolate && after?.x != null && weight > 0;
            const world = interpolated ? { x: here.x + (after.x - here.x) * weight, y: here.y + (after.y - here.y) * weight } : here;
            const q = project(world, asset.bounds, flip);
            return <button key={pid} className={cls("champ-marker", player.team_id === 100 ? "blue" : "red", player.is_self && "self", interpolated && "interpolated")}
              style={{ left: q.x / SIZE * 100 + "%", top: q.y / SIZE * 100 + "%" }}
              title={`${champLabel(player.champion_name)} · ${interpolated ? "interpolated estimate between snapshots" : "recorded at " + clock(frame.t)}`}
              onClick={() => player.player_key && !player.is_self ? go(routes.player(player.player_key)) : player.champion_name && go(routes.champion(player.champion_name))}>
              <ChampIcon id={player.champion_id} name={player.champion_name} version={match.game_version} size={26} link={false} round /></button>;
          })}
          <span className="compass">N ↑{flip ? " · rotated 180°" : ""}</span>
        </MapStage>
        <div className="scrubber">
          <button onClick={() => prev && setT(prev.t)} disabled={!prev} title="Previous event">◀</button>
          <button className="play" onClick={() => { if (t >= end) setT(0); setPlaying(!playing); }} title={playing ? "Pause" : "Play"}>{playing ? "❚❚" : "▶"}</button>
          <button onClick={() => upcoming && setT(upcoming.t)} disabled={!upcoming} title="Next event">▶</button>
          <div className="track">
            <input type="range" min={0} max={end} step={1000} value={t} onChange={e => { setPlaying(false); setT(+e.target.value); }} aria-label="Game time" />
            <div className="ticks">{timeline.map(e => <i key={e.frame_index + ":" + e.event_index} style={{ left: e.t / end * 100 + "%", background: EVENT_STYLE[e.type]?.color ?? "#889" }} />)}</div>
          </div>
          <span className="time">{clock(t)} / {clock(end)}</span>
        </div>
      </div>
      <div className="map-side">
        <label className="check"><input type="checkbox" checked={interpolate} onChange={e => setInterpolate(e.target.checked)} /> Interpolate between snapshots
          <Info>Interpolated markers use dashed outlines and are straight-line estimates between two recorded per-minute positions. They are not observed positions.</Info></label>
        <label className="check"><input type="checkbox" checked={flip} onChange={e => setFlip(e.target.checked)} /> Rotate 180° (red perspective)</label>
        <label className="field">Event trail <select value={trail} onChange={e => setTrail(+e.target.value)}>{[30, 60, 120, 300].map(s => <option key={s} value={s}>{s} s</option>)}</select></label>
        {match.map_id === 11 && <label className="field">Map image <select value={assetChoice} onChange={e => setAssetChoice(e.target.value as any)}>
          <option value="ddragon">Data Dragon (patch {match.patch})</option><option value="bundled">Base texture (bundled)</option></select></label>}
        <label className="slider">Map opacity <output>{mapOpacity}%</output><input type="range" min={0} max={100} value={mapOpacity} onChange={e => setMapOpacity(+e.target.value)} /></label>
        <div className="event-feed">{timeline.filter(e => e.t <= t).slice(-14).reverse().map(e =>
          <button key={e.frame_index + ":" + e.event_index} className={cls("feed-row", Math.abs(e.t - t) < 1500 && "now")} onClick={() => setT(e.t)}>
            <i style={{ background: EVENT_STYLE[e.type]?.color ?? "#889" }} /><time>{clock(e.t)}</time><span>{eventText(e, players)}</span></button>)}
          {!timeline.some(e => e.t <= t) && <p className="fine">No recorded events yet at this time.</p>}</div>
      </div>
    </div>
  </div>;
}

export function MiniDeathMap({ deaths, mapId, gameVersion, onPick }: { deaths: Row[]; mapId: number; gameVersion?: string; onPick?(t: number): void }) {
  if (!SUPPORTED_MAPS.has(mapId)) return <p className="fine">Map {mapId} has no validated coordinate transform.</p>;
  const asset = mapAssetFor(mapId, "ddragon");
  return <div className="mini-map"><MapStage asset={asset} gameVersion={gameVersion} mapOpacity={75}>
    <svg className="overlay" viewBox={`0 0 ${SIZE} ${SIZE}`}>{deaths.filter(d => d.x != null).map((d, i) => { const q = project(d, asset.bounds);
      return <g key={i} className="event-mark" onClick={() => onPick?.(d.t)}><title>{clock(d.t)}{d.region?.region ? " · " + d.region.region + (d.region.certain ? "" : " (approximate)") : ""}</title>
        <circle cx={q.x} cy={q.y} r={11} fill="#ff5d5d33" stroke="#ff6b6b" strokeWidth={2} /><text x={q.x} y={q.y + 4} textAnchor="middle" className="map-num">{i + 1}</text></g>; })}</svg>
  </MapStage></div>;
}

export { num, dateText };
