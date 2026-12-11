// The timed parts of a video on the page: a zoom, a blur, a highlight and a text (server/effects.py). One place for
// what the preview draws for them, for their chips on the timeline, and for each act on one part. The preview draws
// in the order of the render: the blur and the highlight on the picture, then the zoom of the picture, then the text
// over the frame (a text is not zoomed). Each number of a part comes from the server: this file computes no rule of
// its own, and model.ts holds the ease and the part of the picture that a zoom shows.
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { EyeOffIcon, SunIcon, TypeIcon, ZoomInIcon } from "lucide-react"
import { toast } from "sonner"
import type { Host } from "../host"
import { type Box, type State, type TimedOp, type ZoomOp, LIMITS, clock, isTimed, zoomPart, zoomScaleAt } from "../model"
import type { History } from "./history"
import { type Clock, useClock } from "./project"

const says = (e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)) }
const pct = (v: number) => v * 100 + "%"
const round = (v: number, places = 4) => { const k = 10 ** places; return Math.round(v * k) / k }
const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches

/** The name of a kind in a sentence, and its icon (lucide, the set of the page). */
export const KIND = {
  zoom: { name: "Zoom", icon: ZoomInIcon }, blur: { name: "Blur", icon: EyeOffIcon }, highlight: { name: "Highlight", icon: SunIcon }, text: { name: "Text", icon: TypeIcon },
} as const
/** The short label of a part: the scale of a zoom, the words of a text, the name of the kind for the others. */
export const partLabel = (o: TimedOp) => (o.kind === "zoom" ? o.scale.toFixed(2).replace(/0$/, "") + "×" : o.kind === "text" ? o.text.split("\n")[0] : KIND[o.kind].name)
export const partTimes = (o: TimedOp) => clock(o.s, true) + " – " + clock(o.e, true)

/** The fields of a part that the person changes. A draft holds them while a drag or a text field is at work. */
export type Patch = Partial<Omit<ZoomOp, "kind" | "id">> & { box?: Partial<Box> | string | null; strength?: number; dim?: number; text?: string; preset?: string; size?: number; color?: string; align?: "left" | "center" | "right"; enter?: "none" | "fade" }
/** A part with a patch on it. The box of a blur or a highlight takes only the sides that the patch holds: a move
 *  holds x and y, so it never carries a width or a height from a state that is older than the newest size. */
const patched = (o: TimedOp, p: Patch): TimedOp => {
  if ((o.kind === "blur" || o.kind === "highlight") && typeof p.box === "object" && p.box !== null) return { ...o, ...p, box: { ...o.box, ...p.box } } as TimedOp
  return { ...o, ...p } as TimedOp
}
const SIDES = ["x", "y", "w", "h"] as const
/** The sides of a box that differ from the box at the start of a drag: the sides that the drag changed. */
const changedSides = (from: Box, to: Box): Partial<Box> => Object.fromEntries(SIDES.filter((k) => round(from[k]) !== round(to[k])).map((k) => [k, to[k]]))
/** The look of a text: another preset gives each of these, so an undo of a preset change sends them all. */
const LOOK = ["x", "y", "size", "color", "box", "align"]

/** A patch as update_op takes it: start_ms and end_ms for the times, x, y, w and h for a box, "none" for a text with
 *  no box. changes holds the new values, and before the old values of the same fields (the way back). */
function wire(o: TimedOp, p: Patch): { changes: Record<string, unknown>; before: Record<string, unknown> } {
  const next = patched(o, p)
  // A change of a box sends only the sides that the patch holds. A move holds x and y, so it does not write a width
  // that the page held from a state older than the newest change of the size (an undo that was on the way).
  const held = typeof p.box === "object" && p.box !== null ? p.box : {}
  const sides = o.kind === "blur" || o.kind === "highlight" ? SIDES.filter((k) => k in held) : []
  const flat = (from: TimedOp, keys: string[]) => {
    const out: Record<string, unknown> = {}
    for (const k of keys) {
      if (k === "s") out.start_ms = Math.round(from.s * 1000)
      else if (k === "e") out.end_ms = Math.round(from.e * 1000)
      else if (k === "box" && (from.kind === "blur" || from.kind === "highlight")) for (const side of sides) out[side] = round(from.box[side])
      else if (k === "box" && from.kind === "text") out.box = from.box === null ? "none" : from.box
      else { const v = (from as unknown as Record<string, unknown>)[k]; out[k] = typeof v === "number" ? round(v) : v }
    }
    return out
  }
  const keys = Object.keys(p)
  return { changes: flat(next, keys), before: flat(o, keys.includes("preset") ? [...new Set([...keys, ...LOOK])] : keys) }
}

type In = { host: Host; projectId: string; st: State | null; hist: History; clk: Clock; seek: (t: number, play?: boolean) => void
  /** Called when a part becomes the selection: the editor drops the selected words and the selected range. */
  onSelect: (o: TimedOp) => void }
export type Parts = ReturnType<typeof useParts>

/** The timed parts of the project, the selected one, and each act on a part. Each act is one entry of the history. */
export function useParts({ projectId, st, hist, clk, seek, onSelect }: In) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [draft, setDraft] = useState<{ id: string; patch: Patch } | null>(null)
  const stored = st === null ? null : st.ops
  const ops = useMemo(() => (stored === null ? [] : stored.filter(isTimed).map((o) => (draft !== null && draft.id === o.id ? patched(o, draft.patch) : o))), [stored, draft])
  // A part that left the project (an undo, a delete of the agent) is no selection any more.
  const selected = ops.find((o) => o.id === selectedId) ?? null
  const duration = st === null ? 0 : st.duration

  const select = useCallback((o: TimedOp | null) => {
    setSelectedId(o === null ? null : o.id)
    if (o === null) return
    onSelect(o)
    // The playhead goes to the part when it is outside it, so the picture shows the part.
    const t = clk.get()
    if (t < o.s || t >= o.e) seek(o.s + 0.001)
  }, [onSelect, clk, seek])

  /** Add a part of len seconds at the playhead, cut to the end of the video. The new part becomes the selection. */
  const add = useCallback((what: string, tool: string, len: number, fields: Record<string, unknown>) => {
    const at = Math.min(clk.get(), Math.max(0, duration - LIMITS.minSec))
    const range = { start_ms: Math.round(at * 1000), end_ms: Math.round(Math.min(duration, at + len) * 1000) }
    return hist.add(what + " at " + clock(at, true), tool, { project_id: projectId, ...range, ...fields, timeline: "master", note: "Added in the editor" })
      .then((r) => { if (r.ids.length > 0) setSelectedId(r.ids[0]); else toast("That part is in the video already."); return r.ids })
      .catch((e: unknown) => { says(e); return [] as string[] })
  }, [clk, duration, hist.add, projectId]) // eslint-disable-line react-hooks/exhaustive-deps
  const addZoom = useCallback(() => add("the zoom", "add_zoom", 3, { scale: 1.5, x: 0.5, y: 0.35, ease: "smooth" }), [add])
  const addBlur = useCallback(() => add("the blur", "add_blur", 4, { x: 0.35, y: 0.4, w: 0.3, h: 0.2, strength: 0.6 }), [add])
  const addHighlight = useCallback(() => add("the highlight", "add_highlight", 4, { x: 0.35, y: 0.4, w: 0.3, h: 0.2, dim: 0.7 }), [add])
  const addText = useCallback((preset: string) => add("the text", "add_text", 4, { text: "Your text", preset, enter: "fade" }), [add])

  /** Save a change of a part with update_op. The draft of that part ends when the new state is on the page. */
  const change = useCallback((o: TimedOp, patch: Patch, what: string) => {
    const base = stored === null ? undefined : stored.filter(isTimed).find((x) => x.id === o.id)
    // Absent case: the part left the project while the person changed it. Nothing is sent.
    if (base === undefined) { setDraft(null); return Promise.resolve() }
    const { changes, before } = wire(base, patch)
    if (JSON.stringify(changes) === JSON.stringify(before)) { setDraft(null); return Promise.resolve() }
    return hist.update(what + " of the " + base.kind + " at " + clock(base.s, true), o.id, changes, before).catch(says)
      // The draft ends when it holds what was saved. A draft that the person changed after the save started stays.
      .finally(() => setDraft((d) => (d !== null && d.id === o.id && JSON.stringify(d.patch) === JSON.stringify(patch) ? null : d)))
  }, [stored, hist.update]) // eslint-disable-line react-hooks/exhaustive-deps
  const remove = useCallback((o: TimedOp) => {
    hist.remove("the removal of the " + o.kind + " at " + clock(o.s, true), [o]).then(() => toast("The " + o.kind + " is removed. Press ⌘Z to bring it back.")).catch(says)
  }, [hist.remove]) // eslint-disable-line react-hooks/exhaustive-deps

  /** Move the selected part by a part of the picture (the arrow keys). The box follows each key, and one update_op
   *  saves the place 500 ms after the last key. */
  const rest = useRef<number | null>(null)
  // The part as the keys moved it so far. Two keys can come before the page draws again, so each key adds to this
  // value and not to the value of the last draw.
  const moving = useRef<TimedOp | null>(null)
  const nudge = useCallback((dx: number, dy: number) => {
    if (selected === null) return
    const o = moving.current !== null && moving.current.id === selected.id ? moving.current : selected
    const inside = (v: number, max: number) => round(Math.min(max, Math.max(0, v)))
    // The move of a box holds x and y only: its size is not a part of a move.
    const patch: Patch = o.kind === "blur" || o.kind === "highlight" ? { box: { x: inside(o.box.x + dx, 1 - o.box.w), y: inside(o.box.y + dy, 1 - o.box.h) } } : { x: inside(o.x + dx, 1), y: inside(o.y + dy, 1) }
    moving.current = patched(o, patch)
    setDraft({ id: o.id, patch })
    if (rest.current !== null) window.clearTimeout(rest.current)
    rest.current = window.setTimeout(() => { rest.current = null; moving.current = null; change(o, patch, "the place") }, 500)
  }, [selected, change])
  useEffect(() => () => { if (rest.current !== null) window.clearTimeout(rest.current) }, [])

  return { ops, selected, select, draft: setDraft, change, remove, nudge, addZoom, addBlur, addHighlight, addText, duration }
}

// ---------------------------------------------------------------- the box of the selected part, on the picture

/** The 8 handles of a box: where each stands on the box (0, 0.5 or 1 of each side). A handle at 0 or 1 of a side
 *  moves that edge, and a handle at 0.5 leaves the two edges of that side. */
const HANDLES = [
  { id: "nw", fx: 0, fy: 0, cursor: "nwse-resize" }, { id: "n", fx: 0.5, fy: 0, cursor: "ns-resize" }, { id: "ne", fx: 1, fy: 0, cursor: "nesw-resize" }, { id: "e", fx: 1, fy: 0.5, cursor: "ew-resize" },
  { id: "se", fx: 1, fy: 1, cursor: "nwse-resize" }, { id: "s", fx: 0.5, fy: 1, cursor: "ns-resize" }, { id: "sw", fx: 0, fy: 1, cursor: "nesw-resize" }, { id: "w", fx: 0, fy: 0.5, cursor: "ew-resize" },
] as const
type Handle = (typeof HANDLES)[number]

/** A box after a drag by (dx, dy), parts of the picture. grip "all": the box moves. A handle: its edges move. The
 *  box stays inside the picture, and no side is under the smallest side of the engine. */
function boxAfter(b: Box, grip: Handle | "all", dx: number, dy: number): Box {
  const within = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))
  if (grip === "all") return { x: round(within(b.x + dx, 0, 1 - b.w)), y: round(within(b.y + dy, 0, 1 - b.h)), w: b.w, h: b.h }
  let x0 = b.x, y0 = b.y, x1 = b.x + b.w, y1 = b.y + b.h
  if (grip.fx === 0) x0 = within(x0 + dx, 0, x1 - LIMITS.minBox)
  if (grip.fx === 1) x1 = within(x1 + dx, x0 + LIMITS.minBox, 1)
  if (grip.fy === 0) y0 = within(y0 + dy, 0, y1 - LIMITS.minBox)
  if (grip.fy === 1) y1 = within(y1 + dy, y0 + LIMITS.minBox, 1)
  return { x: round(x0), y: round(y0), w: round(x1 - x0), h: round(y1 - y0) }
}

/** The selected part on the picture: a blur and a highlight as a box with 8 handles (a drag of the box moves it, a
 *  drag of a handle sizes it), a zoom as its point with a ring (a drag moves the point). The part follows the
 *  pointer, and one update_op at the drop saves it. The layer is inside the picture, so a place on it is a part of
 *  the picture. The size of the layer is read at the press: a zoom that moves under the pointer does not shake it. */
export function PartBoxLayer({ parts }: { parts: Parts }) {
  const layer = useRef<HTMLDivElement>(null)
  const held = useRef<{ grip: Handle | "all"; cx: number; cy: number; w: number; h: number; box: Box; patch: Patch | null } | null>(null)
  const o = parts.selected
  if (o === null || o.kind === "text") return null
  const from: Box = o.kind === "zoom" ? { x: o.x, y: o.y, w: 0, h: 0 } : o.box
  const down = (e: React.PointerEvent<HTMLDivElement>) => {
    const r = layer.current === null ? null : layer.current.getBoundingClientRect()
    if (e.button !== 0 || r === null) return
    e.preventDefault(); e.stopPropagation()
    e.currentTarget.setPointerCapture(e.pointerId)
    const grip = HANDLES.find((h) => e.target instanceof HTMLElement && e.target.dataset.partHandle === h.id)
    held.current = { grip: grip === undefined ? "all" : grip, cx: e.clientX, cy: e.clientY, w: r.width, h: r.height, box: from, patch: null }
  }
  const move = (e: React.PointerEvent) => {
    const h = held.current
    if (h === null) return
    const dx = (e.clientX - h.cx) / h.w, dy = (e.clientY - h.cy) / h.h
    if (h.patch === null && Math.abs(e.clientX - h.cx) < 3 && Math.abs(e.clientY - h.cy) < 3) return
    const within = (v: number) => round(Math.min(1, Math.max(0, v)))
    // A box: only the sides that this drag changed (x and y for a move, the edges of a handle for a resize).
    h.patch = o.kind === "zoom" ? { x: within(h.box.x + dx), y: within(h.box.y + dy) } : { box: changedSides(h.box, boxAfter(h.box, h.grip, dx, dy)) }
    parts.draft({ id: o.id, patch: h.patch })
  }
  const up = () => {
    const h = held.current
    held.current = null
    if (h !== null && h.patch !== null) parts.change(o, h.patch, h.grip === "all" ? "the place" : "the size")
  }
  const drag = { onPointerDown: down, onPointerMove: move, onPointerUp: up, onPointerCancel: () => { held.current = null; parts.draft(null) } }
  return (
    <div ref={layer} className="pointer-events-none absolute inset-0 z-[4]">
      {o.kind === "zoom" ? (
        <div data-part-point={o.id} role="group" aria-label="The point of the zoom. Drag it, or move it with the arrow keys." {...drag}
          className="pointer-events-auto absolute size-7 -translate-x-1/2 -translate-y-1/2 cursor-move touch-none rounded-full border-2 border-white bg-info/30 shadow ring-1 ring-black/50" style={{ left: pct(o.x), top: pct(o.y) }}>
          <span aria-hidden="true" className="absolute top-1/2 left-1/2 size-1.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white" />
        </div>
      ) : (
        <div data-part-box={o.id} role="group" aria-label={"The box of the " + o.kind + ". Drag it, drag a handle, or move it with the arrow keys."} {...drag}
          className="pointer-events-auto absolute cursor-move touch-none border border-white shadow-[0_0_0_1px_rgba(0,0,0,0.55)]" style={{ left: pct(o.box.x), top: pct(o.box.y), width: pct(o.box.w), height: pct(o.box.h) }}>
          {HANDLES.map((h) => <span key={h.id} data-part-handle={h.id} aria-hidden="true" className="absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border border-black/50 bg-white shadow" style={{ left: pct(h.fx), top: pct(h.fy), cursor: h.cursor }} />)}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- the preview

/** The picture of the preview with the zoom of the playhead. The element has data-picture, and a zoom sets its CSS
 *  transform through the DOM at each move of the clock, so the page does not draw again for each frame. The picture
 *  shows the same part as the render: 1/scale of each side around the point, inside the picture. off: the crop mode,
 *  which shows the bare picture. Under prefers-reduced-motion a smooth zoom jumps. */
export function ZoomedPicture({ ops, clk, off, children }: { ops: TimedOp[]; clk: Clock; off: boolean; children: ReactNode }) {
  const el = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const zooms = off ? [] : ops.flatMap((o) => (o.kind === "zoom" ? [o] : []))
    const jump = reducedMotion()
    const apply = () => {
      const node = el.current
      if (node === null) return
      const t = clk.get()
      const z = zooms.find((o) => t >= o.s && t < o.e)
      const scale = z === undefined ? 1 : zoomScaleAt(jump ? { ...z, ease: "cut" } : z, t)
      // No zoom at this time, or a zoom at its first frame: the whole picture.
      if (z === undefined || scale === 1) { node.style.transform = "none"; node.dataset.zoom = ""; return }
      const part = zoomPart(scale, z.x, z.y)
      node.style.transform = "scale(" + scale + ") translate(" + -part.x * 100 + "%, " + -part.y * 100 + "%)"
      node.dataset.zoom = z.id
    }
    apply()
    return clk.subscribe(apply)
  }, [ops, clk, off])
  return <div ref={el} data-picture="" className="absolute inset-0 origin-top-left will-change-transform">{children}</div>
}

/** The blurs and the highlights of the playhead, on the picture (inside the zoom, so they move with it). w and h are
 *  the pixels of the picture after the crop, and widthPart is the width of the picture as a part of the frame: the
 *  blur has the strength of the render (a part of the short side of the picture, or of its box when that is larger). */
export function PictureParts({ ops, clk, w, h, widthPart }: { ops: TimedOp[]; clk: Clock; w: number; h: number; widthPart: number }) {
  const t = useClock(clk, 1 / 30)
  const on = ops.filter((o) => t >= o.s && t < o.e)
  const lights = on.flatMap((o) => (o.kind === "highlight" ? [o] : []))
  return (
    <>
      {on.flatMap((o) => (o.kind === "blur" ? [o] : [])).map((o) => {
        const sigma = o.strength * Math.max(0.04 * Math.min(w, h), 0.4 * Math.min(o.box.w * w, o.box.h * h))
        const blur = "blur(calc(100cqw * " + round((widthPart * sigma) / w, 5) + "))"
        return <div key={o.id} data-part={o.id} data-part-kind="blur" aria-hidden="true" className="pointer-events-none absolute" style={{ left: pct(o.box.x), top: pct(o.box.y), width: pct(o.box.w), height: pct(o.box.h), backdropFilter: blur, WebkitBackdropFilter: blur }} />
      })}
      {lights.length > 0 ? (
        // One dark layer with the strongest dim, and each box clear in it, as the render does with two highlights.
        <svg data-highlight-dim="" aria-hidden="true" viewBox="0 0 1 1" preserveAspectRatio="none" className="pointer-events-none absolute inset-0 size-full" style={{ opacity: Math.max(...lights.map((o) => o.dim)) }}>
          <mask id="vs-highlight-mask"><rect width="1" height="1" fill="white" />{lights.map((o) => <rect key={o.id} x={o.box.x} y={o.box.y} width={o.box.w} height={o.box.h} fill="black" />)}</mask>
          <rect width="1" height="1" fill="black" mask="url(#vs-highlight-mask)" />
        </svg>
      ) : null}
      {lights.map((o) => <div key={o.id} data-part={o.id} data-part-kind="highlight" aria-hidden="true" className="pointer-events-none absolute" style={{ left: pct(o.box.x), top: pct(o.box.y), width: pct(o.box.w), height: pct(o.box.h) }} />)}
    </>
  )
}

/** The room between a text and the edge of its box, and the width of the outline of a text with no box, as parts of
 *  the font size (server/captions.py BOX_PART and OUTLINE_PART). The fade of a text lasts FADE_S (effects.py FADE_SEC). */
const TEXT_BOX_PART = 0.18, TEXT_OUTLINE_PART = 0.07, TEXT_OUTLINE = "#111111", FADE_S = 0.25

/** One text in its look. fontSize is a CSS size. The font is Arial bold, the family that the render burns. */
export function TextLookView({ o, fontSize }: { o: { text: string; color: string; box: string | null; align: "left" | "center" | "right" }; fontSize: string }) {
  const edge: React.CSSProperties = o.box !== null ? { backgroundColor: o.box, padding: TEXT_BOX_PART + "em" }
    : { WebkitTextStroke: TEXT_OUTLINE_PART * 2 + "em " + TEXT_OUTLINE, paintOrder: "stroke fill" }
  return <div style={{ fontFamily: "Arial, Helvetica, sans-serif", fontWeight: 700, fontSize, lineHeight: 1.15, color: o.color, textAlign: o.align, whiteSpace: "pre", ...edge }}>{o.text}</div>
}

/** The texts of the playhead, over the frame. The frame is a size container, so 100cqw is its width: size is pixels
 *  on a frame 1080 wide. x and y are the centre of the text. A text with the enter "fade" fades in and out in 0.25 s,
 *  and not at all under prefers-reduced-motion. */
export function TextParts({ parts, clk }: { parts: Parts; clk: Clock }) {
  const t = useClock(clk, 1 / 30)
  const still = reducedMotion()
  // The selected text has an outline, and a drag moves its centre on the frame. One update_op at the drop.
  const held = useRef<{ cx: number; cy: number; w: number; h: number; x: number; y: number; patch: Patch | null } | null>(null)
  return parts.ops.flatMap((o) => (o.kind === "text" && t >= o.s && t < o.e ? [o] : [])).map((o) => {
    const on = parts.selected !== null && parts.selected.id === o.id
    const fade = o.enter === "fade" && !still && !on ? Math.min(1, (t - o.s) / FADE_S + 0.04, (o.e - t) / FADE_S) : 1
    const down = (e: React.PointerEvent<HTMLDivElement>) => {
      const frame = e.currentTarget.closest("[data-canvas-frame]")
      if (e.button !== 0 || frame === null) return
      e.preventDefault()
      e.currentTarget.setPointerCapture(e.pointerId)
      const r = frame.getBoundingClientRect()
      held.current = { cx: e.clientX, cy: e.clientY, w: r.width, h: r.height, x: o.x, y: o.y, patch: null }
    }
    const move = (e: React.PointerEvent) => {
      const h = held.current
      if (h === null || (h.patch === null && Math.abs(e.clientX - h.cx) < 3 && Math.abs(e.clientY - h.cy) < 3)) return
      const within = (v: number) => round(Math.min(1, Math.max(0, v)))
      h.patch = { x: within(h.x + (e.clientX - h.cx) / h.w), y: within(h.y + (e.clientY - h.cy) / h.h) }
      parts.draft({ id: o.id, patch: h.patch })
    }
    const up = () => { const h = held.current; held.current = null; if (h !== null && h.patch !== null) parts.change(o, h.patch, "the place") }
    const drag = on ? { onPointerDown: down, onPointerMove: move, onPointerUp: up, onPointerCancel: () => { held.current = null; parts.draft(null) } } : {}
    return (
      <div key={o.id} data-text-op={o.id} data-part={o.id} data-part-kind="text" data-on={on} {...drag}
        className="pointer-events-none absolute z-[6] w-max touch-none data-[on=true]:pointer-events-auto data-[on=true]:cursor-move data-[on=true]:outline-1 data-[on=true]:outline-offset-4 data-[on=true]:outline-white data-[on=true]:outline-dashed"
        style={{ left: pct(o.x), top: pct(o.y), translate: "-50% -50%", opacity: round(Math.max(0, fade), 3) }}>
        <TextLookView o={o} fontSize={"calc(100cqw * " + o.size / 1080 + ")"} />
      </div>
    )
  })
}

// ---------------------------------------------------------------- the chips of the timeline

const LANE_PX = 22
type Track = { id: "effects" | "text"; name: string; lanes: TimedOp[][] }
/** The parts of a track in lanes: a part that overlaps another one in time goes to the next lane. */
function lanesOf(ops: TimedOp[]): TimedOp[][] {
  const lanes: TimedOp[][] = []
  for (const o of [...ops].sort((a, b) => a.s - b.s)) {
    const free = lanes.find((lane) => lane[lane.length - 1].e <= o.s + 1e-6)
    if (free === undefined) lanes.push([o]); else free.push(o)
  }
  return lanes
}

/** The tracks of the timed parts, above the filmstrip: "Effects" (zoom, blur, highlight) and "Text". A track shows
 *  when the project has such a part or its panel is open. height is the room that the tracks take, in pixels. */
export function chipTracks(parts: Parts, open: { effects: boolean; text: boolean }) {
  const effects = parts.ops.filter((o) => o.kind !== "text"), texts = parts.ops.filter((o) => o.kind === "text")
  const tracks: Track[] = []
  if (effects.length > 0 || open.effects) tracks.push({ id: "effects", name: "Effects", lanes: lanesOf(effects) })
  if (texts.length > 0 || open.text) tracks.push({ id: "text", name: "Text", lanes: lanesOf(texts) })
  const height = tracks.reduce((sum, t) => sum + Math.max(1, t.lanes.length) * LANE_PX + 4, 0)
  return {
    height,
    draw: (x: (t: number) => number, tAt: (px: number) => number): ReactNode => tracks.map((track) => (
      // No group role here: the editor gives the arrow keys to a button of a group, and a selected chip must leave
      // them to the editor, which moves the part on the picture. Each chip names its kind, its label and its times.
      <div key={track.id} data-chip-track={track.id} data-track-name={track.name} className="relative mb-1 rounded-sm bg-muted/40" style={{ height: Math.max(1, track.lanes.length) * LANE_PX }}>
        {track.lanes.length === 0 ? <span className="pointer-events-none absolute inset-y-0 left-1.5 text-[10.5px] leading-[22px] text-muted-foreground">{track.name}</span> : null}
        {track.lanes.map((lane, n) => lane.map((o) => <Chip key={o.id} o={o} lane={n} parts={parts} x={x} tAt={tAt} />))}
      </div>
    )),
  }
}

/** One part on its track. A click selects it. A drag of the chip moves it, and a drag of an edge trims it: the chip
 *  follows the pointer, and one update_op at the drop saves the new times. */
function Chip({ o, lane, parts, x, tAt }: { o: TimedOp; lane: number; parts: Parts; x: (t: number) => number; tAt: (px: number) => number }) {
  const held = useRef<{ edge: "start" | "end" | "all"; x0: number; s: number; e: number; moved: boolean } | null>(null)
  const Icon = KIND[o.kind].icon
  const on = parts.selected !== null && parts.selected.id === o.id
  const down = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return
    e.stopPropagation()
    e.currentTarget.setPointerCapture(e.pointerId)
    const r = e.currentTarget.getBoundingClientRect()
    const edge = r.width > 24 && e.clientX - r.left < 6 ? "start" : r.width > 24 && r.right - e.clientX < 6 ? "end" : "all"
    held.current = { edge, x0: e.clientX, s: o.s, e: o.e, moved: false }
  }
  const at = (e: React.PointerEvent): { s: number; e: number } | null => {
    const h = held.current
    if (h === null) return null
    const dx = e.clientX - h.x0
    if (!h.moved && Math.abs(dx) < 3) return null
    h.moved = true
    const len = h.e - h.s
    if (h.edge === "start") return { s: Math.max(0, Math.min(tAt(x(h.s) + dx), h.e - LIMITS.minSec)), e: h.e }
    if (h.edge === "end") return { s: h.s, e: Math.min(parts.duration, Math.max(tAt(x(h.e) + dx), h.s + LIMITS.minSec)) }
    const s = Math.max(0, Math.min(tAt(Math.max(0, x(h.s) + dx)), parts.duration - len))
    return { s, e: s + len }
  }
  const move = (e: React.PointerEvent) => { const to = at(e); if (to !== null) parts.draft({ id: o.id, patch: { s: round(to.s, 3), e: round(to.e, 3) } }) }
  const up = (e: React.PointerEvent) => {
    const h = held.current, to = at(e)
    held.current = null
    if (h === null) return
    // A press with no drag is a click: the chip becomes the selection.
    if (!h.moved || to === null) { parts.select(o); return }
    parts.change(o, { s: round(to.s, 3), e: round(to.e, 3) }, h.edge === "all" ? "the move" : "the trim")
  }
  return (
    <button type="button" tabIndex={-1} data-chip={o.id} data-chip-kind={o.kind} data-on={on} aria-pressed={on} aria-label={KIND[o.kind].name + " " + partLabel(o) + ", " + partTimes(o)} title={KIND[o.kind].name + " · " + partTimes(o) + " · drag to move, drag an edge to trim"}
      className="absolute flex cursor-grab touch-none items-center gap-1 overflow-hidden rounded-[5px] border border-info/50 bg-info/15 px-1.5 text-left text-[11px] leading-none whitespace-nowrap text-foreground/90 transition-colors duration-150 hover:bg-info/25 active:cursor-grabbing data-[on=true]:border-info data-[on=true]:bg-info/35 data-[on=true]:ring-1 data-[on=true]:ring-info"
      style={{ left: x(o.s), width: Math.max(6, x(o.e) - x(o.s)), top: lane * LANE_PX + 1, height: LANE_PX - 2 }}
      onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={() => { held.current = null; parts.draft(null) }} onClick={(e) => e.stopPropagation()}>
      <span aria-hidden="true" className="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize" /><span aria-hidden="true" className="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize" />
      <Icon className="size-3 shrink-0" aria-hidden="true" /><span className="truncate">{partLabel(o)}</span>
    </button>
  )
}
