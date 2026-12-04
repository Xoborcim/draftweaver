import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { OVERLAY_CSS, OverlayView, SIMULATED } from "./ui/overlay-view";

type State = { payload: Record<string, any>; preview: boolean; locked: boolean };
declare global { interface Window { riftlabOverlay: { onState(cb: (s: State) => void): void; reportSize(w: number, h: number): void } } }

const style = document.createElement("style");
style.textContent = OVERLAY_CSS;
document.head.appendChild(style);

function Overlay() {
  const [state, setState] = useState<State | null>(null);
  const [toast, setToast] = useState<Record<string, any> | null>(null);
  const queue = useRef<Record<string, any>[]>([]);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => window.riftlabOverlay.onState(next => {
    setState(next);
    queue.current.push(...(next.payload?.notifications ?? []));
  }), []);
  useEffect(() => {  // one achievement at a time, five seconds each
    if (!toast) {
      if (queue.current.length) setToast(queue.current.shift()!);
      return;
    }
    const id = setTimeout(() => setToast(null), 5000);
    return () => clearTimeout(id);
  }, [toast, state]);
  useLayoutEffect(() => {
    document.body.classList.toggle("unlocked", state ? !state.locked : false);
    const box = root.current?.getBoundingClientRect();
    if (box) window.riftlabOverlay.reportSize(Math.ceil(box.width) + 6, Math.ceil(box.height) + 6);
  });
  if (!state) return null;
  const layout = state.payload?.overlay?.layout ?? "minimal";
  const session = state.preview ? SIMULATED : state.payload?.session ?? null;
  if (!session) return <div ref={root}><div className="ov"><span className="ov-note">Draftweaver · {state.payload?.reason ?? "Waiting for a game"}</span></div></div>;
  const demoToast = state.preview && layout === "milestones" ? { label: "25 CS by 5:00" } : toast;
  return <div ref={root}><OverlayView session={session} layout={layout} notification={demoToast} preview={state.preview}
    championIcon={session?.champion ? <img src={"rlasset://img/champion/latest/" + encodeURIComponent(session.champion)} width={28} height={28} style={{ borderRadius: 5 }} alt="" /> : null} /></div>;
}

createRoot(document.getElementById("root")!).render(<Overlay />);
