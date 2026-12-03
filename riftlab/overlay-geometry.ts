/* Overlay placement in device-independent pixels (DIP). Electron reports display work areas in DIP, so a stored
 * anchor (display ID + relative position) maps to the same visual spot at any Windows scaling factor. */
export type Rect = { x: number; y: number; width: number; height: number };
export type Display = { id: number; workArea: Rect; primary?: boolean };
export type Anchor = { display: number | string; x: number; y: number } | null | undefined;

export const DEFAULT_ANCHOR = { x: 0.985, y: 0.08 };
const clamp = (value: number) => Math.min(1, Math.max(0, value));

export function overlayBounds(displays: Display[], primary: Display, content: { width: number; height: number }, scale: number, anchor: Anchor): Rect {
  const width = Math.max(60, Math.round(content.width * scale)), height = Math.max(30, Math.round(content.height * scale));
  // A saved display that is no longer connected falls back to the primary display.
  const display = displays.find(d => String(d.id) === String(anchor?.display)) ?? primary;
  const area = display.workArea;
  const ax = clamp(anchor?.x ?? DEFAULT_ANCHOR.x), ay = clamp(anchor?.y ?? DEFAULT_ANCHOR.y);
  return { x: Math.round(area.x + ax * Math.max(0, area.width - width)), y: Math.round(area.y + ay * Math.max(0, area.height - height)), width, height };
}

export function anchorFromBounds(display: Display, bounds: Rect) {
  const area = display.workArea;
  return { display: display.id, x: clamp((bounds.x - area.x) / Math.max(1, area.width - bounds.width)),
    y: clamp((bounds.y - area.y) / Math.max(1, area.height - bounds.height)) };
}
