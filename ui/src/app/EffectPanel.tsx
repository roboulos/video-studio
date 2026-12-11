// The Effect panel: a zoom, a blur and a highlight. Each row adds one at the playhead and lists the ones that exist.
// A click on one opens its page in the panel: its time range, its fields, and Delete. Each change is one update_op
// and one entry of the history (Parts.tsx). The page of a part is also what the Overlay panel uses for a text.
import { type ReactNode, useEffect, useState } from "react"
import { ArrowLeftIcon, PlusIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Slider } from "@/components/ui/slider"
import { type Box, type State, type TimedOp, type ZoomOp, LIMITS, Unread, clock, parseClock } from "../model"
import { KIND, type Parts, partLabel, partTimes } from "./Parts"

const one = (v: number | readonly number[]): number => (typeof v === "number" ? v : v[0])
type Kind = "zoom" | "blur" | "highlight"
const ROWS: { kind: Kind; says: string }[] = [
  { kind: "zoom", says: "The picture goes closer to a point for a moment." },
  { kind: "blur", says: "A box of the picture is blurred: a name, a number, a face." },
  { kind: "highlight", says: "The picture around a box goes darker, so the box stands out." },
]

type Props = { st: State; parts: Parts; projectId: string }

export function EffectPanel({ st, parts, projectId }: Props) {
  const open = parts.selected
  if (open !== null && open.kind !== "text") return <PartPage o={open} parts={parts}>{open.kind === "zoom" ? <ZoomFields o={open} parts={parts} st={st} projectId={projectId} /> : <Strength o={open} parts={parts} />}</PartPage>
  const add = { zoom: parts.addZoom, blur: parts.addBlur, highlight: parts.addHighlight }
  return (
    <>
      {ROWS.map((row) => {
        const Icon = KIND[row.kind].icon
        const list = parts.ops.filter((o) => o.kind === row.kind)
        return (
          <section key={row.kind} data-effect-row={row.kind} aria-labelledby={"vs-effect-" + row.kind} className="flex flex-col gap-2 rounded-xl border p-3">
            <div className="flex items-center gap-2">
              <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <h3 id={"vs-effect-" + row.kind} className="m-0 flex-1 text-[13px] font-semibold">{KIND[row.kind].name}</h3>
              <Button size="sm" variant="outline" aria-label={"Add a " + row.kind} onClick={add[row.kind]}><PlusIcon />Add</Button>
            </div>
            <span className="text-xs leading-[17px] text-muted-foreground">{row.says} Add puts one at the playhead.</span>
            <PartList list={list} parts={parts} />
          </section>
        )
      })}
    </>
  )
}

/** The parts of one kind that exist, in time order. A click opens the page of one. */
export function PartList({ list, parts }: { list: TimedOp[]; parts: Parts }) {
  if (list.length === 0) return null
  return (
    <ul className="m-0 flex list-none flex-col gap-1 p-0">
      {[...list].sort((a, b) => a.s - b.s).map((o) => (
        <li key={o.id}>
          <button type="button" data-part-row={o.id} className="flex w-full items-center justify-between gap-2 rounded-md bg-muted/50 px-2 py-1.5 text-left text-xs hover:bg-muted" onClick={() => parts.select(o)}>
            <span className="min-w-0 truncate font-medium">{partLabel(o)}</span><span className="shrink-0 font-mono text-[11px] text-muted-foreground">{partTimes(o)}</span>
          </button>
        </li>
      ))}
    </ul>
  )
}

/** The page of one part: the way back, its time range, its own fields (children), and Delete. */
export function PartPage({ o, parts, children }: { o: TimedOp; parts: Parts; children: ReactNode }) {
  return (
    <section data-part-page={o.id} aria-label={KIND[o.kind].name + " settings"} className="flex flex-col gap-3">
      <div className="flex items-center gap-1.5">
        <Button size="icon-sm" variant="ghost" aria-label="Back to the list" onClick={() => parts.select(null)}><ArrowLeftIcon /></Button>
        <h3 className="m-0 flex-1 text-[13px] font-semibold">{KIND[o.kind].name}</h3>
        <Button size="sm" variant="ghost" aria-label={"Delete this " + o.kind} onClick={() => parts.remove(o)}><Trash2Icon />Delete</Button>
      </div>
      <TimeRange o={o} parts={parts} />
      {children}
    </section>
  )
}

/** The start and the end of a part, each a field in m:ss.s. Enter, or a move out of the field, saves the time. */
function TimeRange({ o, parts }: { o: TimedOp; parts: Parts }) {
  return (
    <div className="grid grid-cols-2 gap-2">
      <TimeField name="Start" value={o.s} save={(t) => parts.change(o, { s: t }, "the start")} />
      <TimeField name="End" value={o.e} save={(t) => parts.change(o, { e: t }, "the end")} />
    </div>
  )
}
function TimeField({ name, value, save }: { name: string; value: number; save: (t: number) => void }) {
  const [text, setText] = useState(clock(value, true))
  useEffect(() => setText(clock(value, true)), [value])
  const commit = () => {
    const t = parseClock(text)
    // Unreadable case: the text is no time. The field shows the saved time again, and a sentence says the shape.
    if (t === null) { toast("Write a time as minutes and seconds, like 0:07.5."); setText(clock(value, true)); return }
    if (Math.abs(t - value) >= 0.05) save(Math.round(t * 1000) / 1000)
  }
  return (
    <label className="flex flex-col gap-1 text-xs text-muted-foreground">{name}
      <Input value={text} aria-label={name + " time"} className="h-8 font-mono text-xs text-foreground" spellCheck={false} onChange={(e) => setText(e.target.value)} onBlur={commit}
        onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); e.currentTarget.blur() } }} />
    </label>
  )
}

/** A slider of a part. It draws the value at once (a draft), and sends one update_op when the drag ends. */
export function PartSlider({ name, value, min, max, step, show, draft, save }: { name: string; value: number; min: number; max: number; step: number; show: (v: number) => string; draft: (v: number) => void; save: (v: number) => void }) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between"><strong className="font-semibold">{name}</strong><span data-slider-value="" className="font-mono text-xs text-muted-foreground">{show(value)}</span></div>
      <Slider thumbLabel={name} min={min} max={max} step={step} value={[value]} onValueChange={(v) => draft(one(v))} onValueCommitted={(v) => save(one(v))} />
    </div>
  )
}

function Strength({ o, parts }: { o: TimedOp; parts: Parts }) {
  if (o.kind === "blur") return <PartSlider name="Strength" value={o.strength} min={LIMITS.strength[0]} max={LIMITS.strength[1]} step={0.05} show={(v) => Math.round(v * 100) + " %"}
    draft={(v) => parts.draft({ id: o.id, patch: { strength: v } })} save={(v) => parts.change(o, { strength: v }, "the strength")} />
  if (o.kind === "highlight") return <PartSlider name="Dim" value={o.dim} min={LIMITS.dim[0]} max={LIMITS.dim[1]} step={0.05} show={(v) => Math.round(v * 100) + " %"}
    draft={(v) => parts.draft({ id: o.id, patch: { dim: v } })} save={(v) => parts.change(o, { dim: v }, "the dim")} />
  return null
}

/** The fields of a zoom: its scale, the point that it goes to (a click on a small picture of the frame sets it), and
 *  its ease. The small picture is the thumb of the video, cut to the crop of the project. */
function ZoomFields({ o, parts, st, projectId }: { o: ZoomOp; parts: Parts; st: State; projectId: string }) {
  const web = st.web instanceof Unread || st.web === null ? null : st.web
  const shape = st.shape instanceof Unread || st.shape === null ? { w: 16, h: 9 } : st.shape
  const crop: Box = st.picture === null || st.picture === "bare" || st.picture instanceof Unread ? { x: 0, y: 0, w: 1, h: 1 } : st.picture.crop
  const thumb = web === null ? undefined : "url(" + web.origin + "/media/" + encodeURIComponent(projectId) + "/thumb.jpg?token=" + encodeURIComponent(web.token) + ")"
  const place = (v: number, side: number) => (side >= 1 ? "0%" : (v / (1 - side)) * 100 + "%")
  const setPoint = (e: React.MouseEvent<HTMLButtonElement>) => {
    const r = e.currentTarget.getBoundingClientRect()
    const part = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 1000) / 1000
    parts.change(o, { x: part((e.clientX - r.left) / r.width), y: part((e.clientY - r.top) / r.height) }, "the point")
  }
  return (
    <>
      <PartSlider name="Scale" value={o.scale} min={LIMITS.scale[0]} max={LIMITS.scale[1]} step={0.05} show={(v) => v.toFixed(2) + "×"}
        draft={(v) => parts.draft({ id: o.id, patch: { scale: v } })} save={(v) => parts.change(o, { scale: v }, "the scale")} />
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Point</strong>
        <button type="button" data-zoom-point="" aria-label={"The point of the zoom, now " + Math.round(o.x * 100) + " % from the left and " + Math.round(o.y * 100) + " % from the top. Click to set it."}
          className="relative w-full cursor-crosshair overflow-hidden rounded-lg bg-muted ring-1 ring-border" style={{ aspectRatio: String((shape.w * crop.w) / (shape.h * crop.h)), maxHeight: 220,
            backgroundImage: thumb, backgroundSize: 100 / crop.w + "% " + 100 / crop.h + "%", backgroundPosition: place(crop.x, crop.w) + " " + place(crop.y, crop.h) }} onClick={setPoint}>
          <span aria-hidden="true" className="absolute size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-info shadow ring-1 ring-black/40" style={{ left: o.x * 100 + "%", top: o.y * 100 + "%" }} />
        </button>
        <span className="text-xs text-muted-foreground">Click the picture where the zoom goes.</span>
      </div>
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Motion</strong>
        <div role="group" aria-label="Motion of the zoom" className="grid grid-cols-2 gap-1.5">
          {(["smooth", "cut"] as const).map((ease) => (
            <Button key={ease} size="sm" variant={o.ease === ease ? "default" : "outline"} aria-pressed={o.ease === ease} onClick={() => parts.change(o, { ease }, "the motion")}>{ease === "smooth" ? "Smooth" : "Cut"}</Button>
          ))}
        </div>
      </div>
    </>
  )
}
