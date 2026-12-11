// The timeline, as the mock draws it: transport, ruler, a filmstrip of the clips with each cut marked, the sound
// coloured by who speaks, a track of the sentences (the server's groups, the same that the script draws), the
// playhead, Claude's newest edits, and a frame preview where the pointer is.
import { useEffect, useMemo, useRef, useState } from "react"
import { EllipsisIcon, MinusIcon, PauseIcon, PlayIcon, PlusIcon, RotateCcwIcon, ScissorsIcon, SplitIcon, XIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { Kbd } from "@/components/ui/kbd"
import { Switch } from "@/components/ui/switch"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { type SplitOp, type State, Unread, clock, cutAt, findAt, got, toMaster, toOutput } from "../model"
import type { Derived, Sel, TimeRange } from "./Editor"
import { type Clock, useClock } from "./project"

const STRIP_FRAMES = 60
/** The colour of sound where nobody speaks (music, a breath, the room). */
const QUIET = "rgba(137, 135, 129, 0.45)"
/** Ruler steps in seconds; the first one at least 72 px apart is used, and the last one always fits. */
const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800]
type Props = { st: State; d: Derived; clk: Clock; editsOn: boolean; setEditsOn: (b: boolean) => void; seek: (t: number, play?: boolean) => void; toggle: () => void
  videoRef: React.RefObject<HTMLVideoElement | null>; web: { origin: string; token: string } | null; projectId: string; sel: Sel; setSel: (s: Sel) => void; fresh: string[]; total: number
  /** The selected time range (master seconds), the second kind of selection beside the words. */
  range: TimeRange; setRange: (r: TimeRange) => void; cutRange: () => void
  /** More buttons of the range toolbar, from the editor. */
  rangeTools: React.ReactNode
  /** Split at the playhead, remove one split, and ask before all cuts go. */
  split: () => void; removeSplit: (op: SplitOp) => void; askReset: () => void
  /** The playback speed. The editor holds it, because the key L changes it too. */
  rate: Speed; setRate: (s: Speed) => void
  /** The marks of the live layer (Live.tsx), placed by the place of a master time: the comment pins. */
  marks: (x: (t: number) => number) => React.ReactNode
  /** The tracks of the timed parts (Parts.tsx), above the filmstrip, with the room that they take in pixels. */
  tracks: { height: number; draw: (x: (t: number) => number, tAt: (px: number) => number) => React.ReactNode }
  /** More buttons of the timeline bar, from the editor: an add at the playhead for the open panel. */
  barTools: React.ReactNode }

function usePlaying(videoRef: Props["videoRef"]) {
  const [playing, setPlaying] = useState(false)
  useEffect(() => {
    // The timeline can draw before the video element exists, so the listeners stand on the document. A media event
    // does not bubble: the capture phase sees it. Only the events of the preview video count.
    const on = (e: Event) => { if (e.target instanceof HTMLVideoElement && e.target === videoRef.current) setPlaying(!e.target.paused) }
    document.addEventListener("play", on, true); document.addEventListener("pause", on, true)
    return () => { document.removeEventListener("play", on, true); document.removeEventListener("pause", on, true) }
  }, [videoRef])
  return playing
}

function Playhead({ clk, x }: { clk: Clock; x: (t: number) => number }) {
  const t = useClock(clk, 1 / 30)
  return <div data-playhead="" className="pointer-events-none absolute -top-1 bottom-0 z-20 w-[1.5px] bg-foreground" style={{ left: x(t) }}><span className="absolute -top-1.5 -left-[5px] size-3 rounded-full bg-foreground" /></div>
}

/** The speeds of the speed menu, in the order of the steps of the key L. */
export const SPEEDS = [0.75, 1, 1.25, 1.5, 2] as const
export type Speed = (typeof SPEEDS)[number]

/** The tracks as one slider for a screen reader: its value is the time that the label shows, and it follows the
 *  playhead. Only this part draws again when the time changes: the tracks inside it are its children. */
function Position({ clk, editsOn, cuts, span, start, width, children, ...on }: { clk: Clock; editsOn: boolean; cuts: [number, number][]; span: number; start: number; width: number; children: React.ReactNode } & Pick<React.HTMLAttributes<HTMLDivElement>, "onMouseMove" | "onMouseLeave" | "onClick">) {
  const t = useClock(clk, 0.1)
  // The value counts from the start of the visible range, as the time label does.
  const now = Math.min(span, Math.max(0, (editsOn ? toOutput(cuts, t) : t) - start))
  const tenth = (v: number) => Math.round(v * 10) / 10
  return (
    <div className="relative cursor-pointer" style={{ width }} role="slider" aria-label="Position" aria-valuemin={0} aria-valuemax={tenth(span)} aria-valuenow={tenth(now)}
      aria-valuetext={clock(now, true) + " of " + clock(span, true)} tabIndex={0} {...on}>{children}</div>
  )
}

/** The time of the playhead and the length, both counted from the start of the visible range (start is the drawn
 *  time of that first moment: 0 for a whole video). */
function TimeLabel({ clk, editsOn, cuts, total, start }: { clk: Clock; editsOn: boolean; cuts: [number, number][]; total: number; start: number }) {
  const t = useClock(clk, 0.1)
  return <span data-time-label="" className="font-mono text-[12.5px]"><span data-clock="" className="font-medium">{clock(Math.max(0, (editsOn ? toOutput(cuts, t) : t) - start), true)}</span><span className="text-muted-foreground"> / {clock(total, true)}</span></span>
}

/** The sentence chips: one for each group of the server, placed by its times. A click selects the words of the chip
 *  and moves the playhead to its start. cut says how much of the sentence the cuts remove: none, a part, or all. */
function SentenceChips({ groups, st, d, x, sel, setSel, seek }: { groups: [number, number][]; x: (t: number) => number } & Pick<Props, "st" | "d" | "sel" | "setSel" | "seek">) {
  const chips = useMemo(() => groups.map(([from, to]) => {
    let gone = 0
    for (let k = from; k <= to; k++) if (cutAt(d.cuts, st.words[k].s + 0.01) !== null) gone++
    return { from, to, s: st.words[from].s, e: st.words[to].e, spk: st.words[from].spk, text: st.words.slice(from, to + 1).map((w) => w.text).join(" "),
      cut: gone === 0 ? "none" : gone === to - from + 1 ? "all" : "part" }
  }), [groups, st.words, d.cuts])
  return chips.map((c) => {
    const width = Math.max(3, x(c.e) - x(c.s) - 1)
    // The label shows its first word whole, with room for "…" when more follows, or no text: a cut word ("N", "Tod")
    // reads as a wrong word. The whole sentence is in the tooltip. 15 px: the padding and the borders of the chip.
    const first = c.text.split(" ")[0] + (c.text.includes(" ") ? "…" : "")
    const label = textWidth(first) <= width - 15 ? <span data-chip-label="" className="block overflow-hidden text-ellipsis">{c.text}</span> : null
    return (
    <button key={c.from} type="button" tabIndex={-1} data-sentence-chip="" data-cut={c.cut} data-proposed={d.proposals.placed.some((p) => p.from <= c.to && p.to >= c.from)} data-on={sel !== null && sel.from <= c.to && sel.to >= c.from} title={c.text}
      className="absolute top-0 bottom-0 overflow-hidden rounded-[5px] border border-l-2 border-border/80 bg-muted/50 px-1.5 text-left text-[11px] leading-[24px] text-ellipsis whitespace-nowrap text-foreground/85 transition-colors duration-150 hover:bg-muted data-[cut=all]:bg-destructive/8 data-[cut=all]:text-muted-foreground data-[cut=all]:line-through data-[cut=all]:decoration-destructive data-[cut=part]:border-b-2 data-[cut=part]:border-b-destructive data-[on=true]:bg-info/15 data-[on=true]:ring-1 data-[on=true]:ring-info/50"
      style={{ left: x(c.s) + 0.5, width, borderLeftColor: d.people.get(c.spk)?.color }}
      onClick={(e) => { e.stopPropagation(); setSel({ from: c.from, to: c.to }); seek(c.s) }}>{label}</button>
    )
  })
}

/** The width of a text in the font of a sentence chip (11 px, the font of the page), measured one time for each text. */
const widths = new Map<string, number>()
let measure: CanvasRenderingContext2D | null = null
function textWidth(text: string): number {
  const known = widths.get(text)
  if (known !== undefined) return known
  if (measure === null) {
    measure = document.createElement("canvas").getContext("2d")
    if (measure === null) return Infinity  // no canvas: no label, the tooltip has the text
    measure.font = "11px " + getComputedStyle(document.body).fontFamily
  }
  const w = Math.ceil(measure.measureText(text).width)
  widths.set(text, w)
  return w
}

function rulerStep(pps: number): number {
  for (const s of STEPS) if (s * pps >= 72) return s
  return STEPS[STEPS.length - 1]
}

export function Timeline({ st, d, clk, editsOn, setEditsOn, seek, toggle, videoRef, web, projectId, sel, setSel, fresh, total, range, setRange, cutRange, rangeTools, split, removeSplit, askReset, rate, setRate, marks, tracks, barTools }: Props) {
  const outer = useRef<HTMLDivElement>(null)
  const wave = useRef<HTMLCanvasElement>(null)
  const [width, setWidth] = useState(1200)
  const [zoom, setZoom] = useState(1)
  const [hover, setHover] = useState<{ x: number; t: number } | null>(null)
  const [scroll, setScroll] = useState(0)
  const playing = usePlaying(videoRef)
  // The timeline shows the visible range of the video: the part of a clip, or the whole video. out gives the time
  // that the tracks draw for a master time (with edits on, the cuts are taken out), and start is the drawn time of
  // the first moment of the range. Each track takes its place from x, and each pointer place gives its time by tAt.
  const [lo, hi] = d.range
  const out = (t: number) => (editsOn ? toOutput(d.cuts, t) : t)
  const start = out(lo)
  const span = editsOn ? total : hi - lo
  const inner = Math.max(width, Math.round(width * zoom))
  const pps = inner / Math.max(0.1, span)
  const x = (t: number) => (out(t) - start) * pps
  const tAt = (px: number) => { const u = Math.max(0, px / pps) + start; return Math.min(hi, Math.max(lo, editsOn ? toMaster(d.cuts, u) : u)) }
  const peaks = st.peaks
  const shape = got(st.shape)
  const strip = web ? web.origin + "/media/" + encodeURIComponent(projectId) + "/strip.jpg?token=" + encodeURIComponent(web.token) : ""
  // A cut's label shows only when it clears the label before it. The red line still marks every cut.
  const labelled = new Set<number>()
  let lastLabel = -Infinity
  for (const [s] of d.cuts) if (x(s) - lastLabel > 58) { labelled.add(s); lastLabel = x(s) }

  useEffect(() => {
    const el = outer.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  useEffect(() => { const v = videoRef.current; if (v) v.playbackRate = rate }, [rate, videoRef])

  // A drag of 4 px or more on the filmstrip or the sound selects a time range. A press with no drag stays a click,
  // which seeks. "idle": no press is down.
  const press = useRef<{ x0: number; left: number; moved: boolean } | "idle">("idle")
  const dragged = useRef(false)
  const pressDown = (e: React.MouseEvent<HTMLDivElement>) => {
    dragged.current = false
    if (e.button === 0) press.current = { x0: e.clientX, left: e.currentTarget.getBoundingClientRect().left, moved: false }
  }
  useEffect(() => {
    const move = (e: MouseEvent) => {
      const p = press.current
      if (p === "idle" || (!p.moved && Math.abs(e.clientX - p.x0) < 4)) return
      p.moved = true
      const a = Math.min(p.x0, e.clientX) - p.left, b = Math.max(p.x0, e.clientX) - p.left
      setRange({ from_s: tAt(a), to_s: Math.min(st.duration, tAt(b)) })
    }
    const up = () => { const p = press.current; if (p !== "idle" && p.moved) dragged.current = true; press.current = "idle" }
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up)
    return () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up) }
  })

  // After a find, a chip click or a seek, a zoomed timeline scrolls so the playhead is in view. While the video
  // plays, it follows the playhead over the right edge. A person who scrolled away keeps their place.
  useEffect(() => {
    let last = clk.get(), wasIn = true
    return clk.subscribe(() => {
      const el = outer.current
      if (!el) return
      const t = clk.get(), px = x(t)
      const inView = px >= el.scrollLeft && px <= el.scrollLeft + el.clientWidth
      if (!inView && (Math.abs(t - last) > 0.4 || wasIn)) el.scrollLeft = Math.max(0, px - el.clientWidth / 2)
      last = t
      wasIn = px >= el.scrollLeft && px <= el.scrollLeft + el.clientWidth
    })
  }, [clk, pps, editsOn, d.cuts]) // eslint-disable-line react-hooks/exhaustive-deps
  const splits = st.ops.flatMap((o) => (o.kind === "split" ? [o] : [])).sort((a, b) => a.at - b.at)
  // The parts that the splits make, each from one split (or the start) to the next (or the end).
  const bounds = [lo, ...splits.map((o) => o.at), hi]
  const parts = splits.length === 0 ? [] : bounds.slice(0, -1).map((a, k) => ({ a, b: bounds[k + 1] }))

  // The parts of the visible range that stay: the range less each cut that lies in it.
  const kept = useMemo(() => {
    if (!editsOn) return [[lo, hi]] as [number, number][]
    const parts: [number, number][] = []
    let a = lo
    for (const [s, e] of d.cuts) {
      if (e <= lo || s >= hi) continue
      if (s > a) parts.push([a, s])
      a = Math.max(a, e)
    }
    if (a < hi) parts.push([a, hi])
    return parts
  }, [editsOn, d.cuts, lo, hi])

  // The sound, coloured by who speaks, one bar every 3 px.
  useEffect(() => {
    const c = wave.current
    if (!c || peaks === null || peaks instanceof Unread) return
    const w = Math.min(inner, 16000), h = 46, dpr = window.devicePixelRatio || 1
    c.width = w * dpr; c.height = h * dpr; c.style.width = w + "px"; c.style.height = h + "px"
    const g = c.getContext("2d")!
    g.scale(dpr, dpr); g.clearRect(0, 0, w, h)
    for (let px = 0; px < w; px += 3) {
      const t0 = tAt(px), t1 = tAt(px + 3)
      let m = 0
      for (let i = Math.floor(t0 * peaks.perSec); i <= Math.floor(t1 * peaks.perSec) && i < peaks.data.length; i++) m = Math.max(m, peaks.data[i])
      const wi = findAt(st.words, (t0 + t1) / 2, (wd) => wd.s)
      const v = wi >= 0 && st.words[wi].e + 0.3 > t0 ? d.people.get(st.words[wi].spk) : undefined
      const bh = Math.max(2, (m / 255) * h)
      g.fillStyle = v ? v.color : QUIET
      g.globalAlpha = v ? 0.85 : 1
      g.beginPath(); g.roundRect(px, (h - bh) / 2, 2, bh, 1); g.fill()
    }
  }, [inner, peaks, editsOn, d, st.words]) // eslint-disable-line react-hooks/exhaustive-deps

  const step = rulerStep(pps)
  const ticks = Array.from({ length: Math.floor(span / step) + 1 }, (_, k) => k * step)
  const frameAt = (t: number) => Math.min(STRIP_FRAMES - 1, Math.floor((t / Math.max(0.1, st.duration)) * STRIP_FRAMES))
  const speakerAt = (t: number) => { const wi = findAt(st.words, t, (w) => w.s); return wi >= 0 && st.words[wi].e + 0.3 > t ? d.people.get(st.words[wi].spk) : undefined }
  const claudeOps = st.ops.filter((o) => fresh.includes(o.id) && o.kind !== "prepend")
  const cutCount = hi - lo - total
  const hoverWho = hover ? speakerAt(hover.t) : undefined
  const fw = shape ? Math.round((70 * shape.w) / shape.h) : 0

  return (
    <section aria-label="Timeline" className="relative shrink-0 border-t bg-card px-5 pt-2 pb-3.5">
      <div className="flex h-10 items-center gap-2.5">
        <Tooltip>
          <TooltipTrigger render={<Button size="icon" className="rounded-full" aria-label={playing ? "Pause" : "Play"} onClick={toggle} />}>{playing ? <PauseIcon /> : <PlayIcon className="translate-x-px" />}</TooltipTrigger>
          <TooltipContent>{playing ? "Pause" : "Play"} · Space</TooltipContent>
        </Tooltip>
        <TimeLabel clk={clk} editsOn={editsOn} cuts={d.cuts} total={span} start={start} />
        <span className="ml-2 text-xs text-muted-foreground">{clock(hi - lo)} recorded{cutCount > 0.05 ? " · " + cutCount.toFixed(1) + " s cut" : ""}</span>
        {range !== null ? (
          <div role="toolbar" aria-label="Range selection" className="vs-arrive ml-2 flex items-center gap-0.5 rounded-xl bg-popover p-0.5 shadow-sm ring-1 ring-border">
            <span className="px-2 font-mono text-[11px] text-muted-foreground">{clock(range.from_s, true)} – {clock(range.to_s, true)}</span>
            <Button size="sm" onClick={cutRange}><ScissorsIcon />Cut <Kbd className="bg-white/15 text-inherit">⌫</Kbd></Button>
            <Button size="sm" variant="ghost" onClick={() => seek(range.from_s, true)}><PlayIcon />Play</Button>
            {rangeTools}
            <Button size="icon-sm" variant="ghost" aria-label="Clear the range" onClick={() => setRange(null)}><XIcon /></Button>
          </div>
        ) : null}
        <div className="flex-1" />
        {barTools}
        <Tooltip>
          <TooltipTrigger render={<Button variant="outline" size="sm" onClick={split} />}><SplitIcon />Split</TooltipTrigger>
          <TooltipContent>Split at the playhead</TooltipContent>
        </Tooltip>
        <DropdownMenu>
          <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" aria-label="More timeline actions" />}><EllipsisIcon /></DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="end" className="w-48">
            <DropdownMenuItem onClick={askReset}><RotateCcwIcon />Reset all cuts</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <DropdownMenu>
          <DropdownMenuTrigger render={<Button variant="outline" size="sm" className="w-14 font-mono" aria-label={"Playback speed, now " + rate + "×"} />}>{rate}×</DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="end" className="w-28">
            <DropdownMenuRadioGroup value={rate}>
              {SPEEDS.map((s) => <DropdownMenuRadioItem key={s} value={s} closeOnClick className="font-mono" onClick={() => setRate(s)}>{s}×</DropdownMenuRadioItem>)}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
        <label className="flex items-center gap-2 text-xs text-muted-foreground"><Switch checked={editsOn} onCheckedChange={(v) => setEditsOn(Boolean(v))} />Play with edits</label>
        <span className="mx-1 h-[18px] w-px bg-border" />
        <Tooltip><TooltipTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Zoom out" disabled={zoom <= 1} onClick={() => setZoom(Math.max(1, zoom / 2))} />}><MinusIcon /></TooltipTrigger><TooltipContent>Zoom out</TooltipContent></Tooltip>
        <Tooltip><TooltipTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Zoom in" disabled={zoom >= 32} onClick={() => setZoom(Math.min(32, zoom * 2))} />}><PlusIcon /></TooltipTrigger><TooltipContent>Zoom in</TooltipContent></Tooltip>
      </div>
      <div ref={outer} data-timeline-scroll="" className="overflow-x-auto overflow-y-hidden pt-5 pb-1" style={{ "--vs-film-top": 22 + tracks.height + "px" } as React.CSSProperties} onScroll={(e) => setScroll(e.currentTarget.scrollLeft)}>
        <Position clk={clk} editsOn={editsOn} cuts={d.cuts} span={span} start={start} width={inner}
          onMouseMove={(e) => { const r = e.currentTarget.getBoundingClientRect(); const px = e.clientX - r.left; setHover({ x: px, t: tAt(px) }) }}
          onMouseLeave={() => setHover(null)}
          onClick={(e) => { if (dragged.current) { dragged.current = false; return } const r = e.currentTarget.getBoundingClientRect(); seek(tAt(e.clientX - r.left)) }}>
          <div className="relative mb-2 h-3.5">
            {ticks.map((u) => <span key={u} className="absolute top-0 h-3 border-l pl-1 font-mono text-[10.5px] leading-3 text-muted-foreground" style={{ left: u * pps }}>{clock(u)}</span>)}
            {parts.map((p) => (
              <button key={p.a} type="button" tabIndex={-1} data-part="" aria-label={"Select the part " + clock(p.a, true) + " to " + clock(p.b, true)} title="Select this part"
                className="absolute top-0 h-3.5 rounded-sm transition-colors duration-150 hover:bg-info/25" style={{ left: x(p.a) + 8, width: Math.max(4, x(p.b) - x(p.a) - 16) }}
                onClick={(e) => { e.stopPropagation(); setRange({ from_s: p.a, to_s: p.b }) }} />
            ))}
          </div>
          {splits.map((o) => (
            <div key={o.id} data-split="" className="absolute top-0 bottom-0 z-10 w-px bg-foreground/70" style={{ left: x(o.at) }}>
              <button type="button" tabIndex={-1} aria-label={"Remove the split at " + clock(o.at, true)} title="Remove this split" className="absolute -top-0.5 left-1/2 flex size-3.5 -translate-x-1/2 items-center justify-center rounded-full bg-foreground text-background hover:bg-destructive"
                onClick={(e) => { e.stopPropagation(); removeSplit(o) }}><XIcon className="size-2.5" /></button>
            </div>
          ))}
          {marks(x)}
          {range !== null ? <div data-range-band="" className="pointer-events-none absolute top-0 bottom-0 z-10 rounded-md bg-info/20 ring-1 ring-info/50" style={{ left: x(range.from_s), width: Math.max(2, x(range.to_s) - x(range.from_s)) }} /> : null}
          {tracks.draw(x, tAt)}
          <div data-track="film" className="relative h-10" onMouseDown={pressDown}>
            {kept.map(([a, b]) => (
              <div key={a} className="absolute top-0 bottom-0 overflow-hidden rounded-md bg-muted ring-1 ring-black/10" style={{ left: x(a) + 1, width: Math.max(2, x(b) - x(a) - 2),
                backgroundImage: strip ? "url(" + strip + ")" : undefined, backgroundSize: st.duration * pps + "px 100%", backgroundPositionX: -a * pps + "px" }} />
            ))}
            {d.cuts.map(([s, e]) => editsOn ? (
              <div key={s} className="absolute -top-0.5 -bottom-0.5 z-10 w-[1.5px] bg-destructive" style={{ left: x(s) }}>
                {labelled.has(s) ? <span data-cut-chip="" className={"absolute top-1/2 flex h-4 -translate-y-1/2 items-center gap-0.5 rounded-full bg-destructive px-1.5 text-[10px] font-semibold whitespace-nowrap text-white shadow-sm " + (x(s) > inner - 48 ? "right-0" : x(s) < 48 ? "left-0" : "left-1/2 -translate-x-1/2")}><ScissorsIcon className="size-2.5" />{(e - s).toFixed(1)} s</span> : null}
              </div>
            ) : (
              <div key={s} className="absolute -top-0.5 -bottom-0.5 z-10 border-x-[1.5px] border-destructive bg-destructive/10" style={{ left: x(s), width: Math.max(2, x(e) - x(s)) }} />
            ))}
            {d.proposals.placed.map((p) => <div key={p.op.id} data-proposal-span="" title={"Proposed cut: " + p.op.reason} className="pointer-events-none absolute -top-1 -bottom-1 z-10 rounded-md border-[1.5px] border-dotted border-claude bg-claude/10" style={{ left: x(p.op.s), width: Math.max(4, x(p.op.e) - x(p.op.s)) }} />)}
            {claudeOps.map((o) => <div key={o.id} data-claude-span="" className="vs-pending absolute -top-1 -bottom-1 z-10 rounded-md bg-claude/20 outline-[1.5px] outline-claude outline-dashed" style={{ left: x(o.s) - 4, width: Math.max(8, x(o.e) - x(o.s) + 8) }} />)}
            {sel ? <div className="absolute -top-1 -bottom-1 z-10 rounded-md bg-info/20 ring-1 ring-info/50" style={{ left: x(st.words[sel.from].s), width: Math.max(3, x(st.words[sel.to].e) - x(st.words[sel.from].s)) }} /> : null}
          </div>
          <div data-track="sound" className="relative mt-2 h-[46px]" onMouseDown={pressDown}>
            {peaks === null ? <span className="text-xs text-muted-foreground">No sound wave yet.</span> : null}
            {peaks instanceof Unread ? <span className="text-xs text-destructive">The sound wave could not be read: {peaks.reason}</span> : null}
            <canvas ref={wave} className="block" />
          </div>
          <div data-track="sentences" className="relative mt-2 h-[26px]">
            {st.sentences === null ? <span className="text-xs text-muted-foreground">This studio sent no sentences.</span>
              : st.sentences instanceof Unread ? <span className="text-xs text-destructive">The sentences could not be read: {st.sentences.reason}</span>
              : <SentenceChips groups={st.sentences} st={st} d={d} x={x} sel={sel} setSel={setSel} seek={seek} />}
          </div>
          <Playhead clk={clk} x={x} />
        </Position>
      </div>
      {hover ? (
        <div className="pointer-events-none absolute bottom-[166px] z-30 w-[132px] -translate-x-1/2 rounded-lg bg-popover p-1 shadow-[0_8px_28px_rgba(0,0,0,0.16)] ring-1 ring-border" style={{ left: 20 + Math.min(Math.max(70, hover.x - scroll), width - 70), bottom: 166 + tracks.height }}>
          {strip && fw ? <div className="mx-auto h-[70px] rounded-[5px] bg-muted" style={{ width: fw, backgroundImage: "url(" + strip + ")", backgroundSize: STRIP_FRAMES * fw + "px 70px", backgroundPositionX: -frameAt(hover.t) * fw + "px" }} /> : null}
          <div className="px-1 pt-1 pb-0.5 text-center text-[11px] font-medium text-muted-foreground">{hoverWho ? hoverWho.name + " · " : ""}{clock(out(hover.t) - start, true)}</div>
        </div>
      ) : null}
    </section>
  )
}
