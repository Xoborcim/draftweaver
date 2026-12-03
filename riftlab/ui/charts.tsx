import React, { useEffect, useMemo, useRef, useState } from "react";
import { clock, num } from "./core";

export type Series = { name: string; color: string; points: { t: number; v: number | null | undefined }[]; dashed?: boolean };

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(600);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(240, Math.floor(entries[0].contentRect.width))));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

const ticks = (min: number, max: number, count = 4) => {
  if (min === max) return [min];
  const span = max - min, raw = span / count, power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * power).find(s => span / s <= count + .5) ?? raw;
  const result = [];
  for (let value = Math.ceil(min / step) * step; value <= max + 1e-9; value += step) result.push(+value.toFixed(6));
  return result;
};

/** Time-series line chart with a hover crosshair. `diff` fills above zero in the first color and below zero in red. */
export function LineChart({ series, height = 200, diff = false, format = (v: number) => num(v, 0), marker, onPick, markers = [] }: {
  series: Series[]; height?: number; diff?: boolean; format?(v: number): string; marker?: number | null; onPick?(t: number): void;
  markers?: { t: number; color: string; label: string }[];
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const uid = React.useId().replace(/:/g, "");
  const pad = { l: 46, r: 12, t: 10, b: 22 };
  const all = series.flatMap(s => s.points.filter(p => p.v != null && p.t != null)) as { t: number; v: number }[];
  const domain = useMemo(() => {
    if (!all.length) return null;
    let lo = Math.min(...all.map(p => p.v)), hi = Math.max(...all.map(p => p.v));
    if (diff) { const m = Math.max(Math.abs(lo), Math.abs(hi), 1); lo = -m; hi = m; }
    if (lo === hi) { lo -= 1; hi += 1; }
    return { t0: Math.min(...all.map(p => p.t)), t1: Math.max(...all.map(p => p.t)), lo, hi };
  }, [series, diff]);
  if (!domain) return <div className="chart-empty">No recorded observations</div>;
  const x = (t: number) => pad.l + (t - domain.t0) / Math.max(1, domain.t1 - domain.t0) * (width - pad.l - pad.r);
  const y = (v: number) => pad.t + (domain.hi - v) / (domain.hi - domain.lo) * (height - pad.t - pad.b);
  const line = (points: Series["points"]) => points.filter(p => p.v != null).map((p, i) => (i ? "L" : "M") + x(p.t).toFixed(1) + " " + y(p.v as number).toFixed(1)).join("");
  const times = [...new Set(all.map(p => p.t))].sort((a, b) => a - b);
  const nearest = hover == null ? null : times.reduce((best, t) => Math.abs(x(t) - hover) < Math.abs(x(best) - hover) ? t : best, times[0]);
  const minuteTicks = ticks(domain.t0 / 60000, domain.t1 / 60000, Math.max(3, Math.floor(width / 90))).map(m => m * 60000);
  return <div className="chart" ref={ref}>
    <svg width={width} height={height} role="img" aria-label={series.map(s => s.name).join(", ") + " over time"}
      onMouseMove={event => setHover(event.clientX - (event.currentTarget.getBoundingClientRect().left))}
      onMouseLeave={() => setHover(null)} onClick={() => nearest != null && onPick?.(nearest)} style={{ cursor: onPick ? "pointer" : undefined }}>
      {ticks(domain.lo, domain.hi).map(v => <g key={v}><line x1={pad.l} x2={width - pad.r} y1={y(v)} y2={y(v)} className={v === 0 ? "zero" : "grid"} />
        <text x={pad.l - 6} y={y(v) + 3.5} textAnchor="end">{format(v)}</text></g>)}
      {minuteTicks.map(t => <text key={t} x={x(t)} y={height - 6} textAnchor="middle">{Math.round(t / 60000)}m</text>)}
      {diff && series[0] && <>
        <clipPath id={uid + "above"}><rect x={0} y={0} width={width} height={y(0)} /></clipPath>
        <clipPath id={uid + "below"}><rect x={0} y={y(0)} width={width} height={height} /></clipPath>
        {(["above", "below"] as const).map(part => <path key={part} clipPath={`url(#${uid}${part})`} className={"area " + part}
          d={line(series[0].points) + `L${x(series[0].points.at(-1)!.t)} ${y(0)}L${x(series[0].points[0].t)} ${y(0)}Z`} />)}
      </>}
      {markers.map((m, i) => <line key={i} x1={x(m.t)} x2={x(m.t)} y1={pad.t} y2={height - pad.b} stroke={m.color} strokeDasharray="2 3" opacity=".55"><title>{m.label}</title></line>)}
      {series.map(s => <path key={s.name} d={line(s.points)} fill="none" stroke={s.color} strokeWidth={1.8} strokeDasharray={s.dashed ? "4 3" : undefined} />)}
      {marker != null && <line x1={x(marker)} x2={x(marker)} y1={pad.t} y2={height - pad.b} className="marker" />}
      {nearest != null && <g><line x1={x(nearest)} x2={x(nearest)} y1={pad.t} y2={height - pad.b} className="cross" />
        {series.map(s => { const p = s.points.find(p => p.t === nearest); return p?.v != null ? <circle key={s.name} cx={x(nearest)} cy={y(p.v)} r={3.2} fill={s.color} /> : null; })}</g>}
    </svg>
    {nearest != null && <div className="chart-tip" style={{ left: Math.min(width - 150, Math.max(0, x(nearest) + 10)) }}>
      <b>{clock(nearest)}</b>{series.map(s => { const p = s.points.find(p => p.t === nearest);
        return <span key={s.name}><i style={{ background: s.color }} />{s.name} {p?.v == null ? "—" : format(p.v)}</span>; })}</div>}
    <div className="legend">{series.map(s => <span key={s.name}><i style={{ background: s.color }} />{s.name}</span>)}</div>
  </div>;
}

/** Two-sided comparison bar used in laning and match comparison tables. */
export function Versus({ left, right, format = (v: number) => num(v, 0) }: { left?: number | null; right?: number | null; format?(v: number): string }) {
  const total = Math.abs(left ?? 0) + Math.abs(right ?? 0);
  const share = total ? Math.abs(left ?? 0) / total : .5;
  return <div className="versus"><span>{left == null ? "—" : format(left)}</span>
    <div className="versus-bar"><i className="l" style={{ width: share * 100 + "%" }} /><i className="r" style={{ width: (1 - share) * 100 + "%" }} /></div>
    <span>{right == null ? "—" : format(right)}</span></div>;
}

export function Spark({ values, width = 90, height = 22 }: { values: (number | null)[]; width?: number; height?: number }) {
  const observed = values.filter(v => v != null) as number[];
  if (observed.length < 2) return null;
  const lo = Math.min(...observed), hi = Math.max(...observed);
  const path = values.map((v, i) => v == null ? "" : (i ? "L" : "M") + (i / (values.length - 1) * width).toFixed(1) + " " + (height - 2 - (v - lo) / Math.max(1e-9, hi - lo) * (height - 4)).toFixed(1)).join("");
  return <svg className="spark" width={width} height={height} aria-hidden="true"><path d={path} fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>;
}
