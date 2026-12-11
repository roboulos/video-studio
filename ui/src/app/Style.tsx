// The Style panel: the background behind the picture, its padding and its corners. Each change is one call of
// set_background through the page history. "None" removes each background op, as one history entry.
import { useState } from "react"
import { toast } from "sonner"
import { Input } from "@/components/ui/input"
import { Slider } from "@/components/ui/slider"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { CORNERS, type Corners, type State, latestOf } from "../model"
import type { History } from "./history"

/** Our own swatches. */
export const SWATCHES = [
  { name: "Ink", color: "#101828" }, { name: "Slate", color: "#334155" }, { name: "Stone", color: "#57534e" }, { name: "Snow", color: "#f8fafc" },
  { name: "Violet", color: "#7161e0" }, { name: "Forest", color: "#0f7e5c" }, { name: "Rose", color: "#c04873" }, { name: "Sky", color: "#2a78d6" },
] as const
/** The form of a colour that set_background takes: # and 6 hex digits. */
const HEX = /^#[0-9a-fA-F]{6}$/
const CORNER_NAME: Record<Corners, string> = { none: "None", regular: "Regular", round: "Round" }
type Frame = { padding: number; corners: Corners }
/** A background to ask for. frame "tool": set_background gives its own padding and corners (the page sends none). */
type Want = { frame: Frame | "tool" } & ({ type: "blur" } | { type: "solid"; color: string })

/** The arguments of set_background for a wanted background. A blur background takes no colour. */
function args(w: Want): Record<string, unknown> {
  const look = w.type === "solid" ? { type: "solid", color: w.color, note: "Set in the editor" } : { type: "blur", note: "Set in the editor" }
  return w.frame === "tool" ? look : { ...look, padding: w.frame.padding, corners: w.frame.corners }
}

type Props = { st: State; hist: History }
/** What the controls show and send. The two states of a project give it: no background op, or the latest one. */
type View = {
  type: "none" | "blur" | "solid"
  /** The colour of a solid background. "no-colour": the project has none (no background, or a blur). */
  color: string
  /** The padding and the corners that the render draws now. */
  shown: Frame
  /** The frame of a new background of another type or colour. */
  keep: Frame | "tool"
}

export function StylePanel({ st, hist }: Props) {
  const bg = latestOf(st.ops, "background")
  // The project has no background op: the render draws no margin and square corners, and a new background takes the
  // frame of the tool.
  if (bg === null) return <Controls st={st} hist={hist} view={{ type: "none", color: "no-colour", shown: { padding: 0, corners: "none" }, keep: "tool" }} />
  const frame = { padding: bg.padding, corners: bg.corners }
  if (bg.color === null) return <Controls st={st} hist={hist} view={{ type: "blur", color: "no-colour", shown: frame, keep: frame }} />
  return <Controls st={st} hist={hist} view={{ type: "solid", color: bg.color, shown: frame, keep: frame }} />
}

function Controls({ st, hist, view }: Props & { view: View }) {
  // The text of the hex field while the person types in it. "project": the field shows the colour of the project.
  const [typed, setTyped] = useState<{ k: "project" } | { k: "typed"; text: string }>({ k: "project" })
  // The slider's value while the person drags it, in percent. "project": the padding of the project shows.
  const [drag, setDrag] = useState<{ k: "project" } | { k: "drag"; percent: number }>({ k: "project" })
  // True after Enter on a text that is no colour, until the person types again.
  const [hexFault, setHexFault] = useState(false)
  const refused = (e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)) }
  /** One call of set_background through the page history. The tool's refusal shows as its own sentence. */
  const send = (label: string, w: Want) => hist.set(label, "background", args(w)).catch(refused)
  /** A choice of a swatch or of a type: the hex field then shows the colour of the project again. The reset comes
   *  with the click, not with the answer of the tool: a late answer must not take away what the person types then. */
  const solid = (color: string, name: string) => { setTyped({ k: "project" }); return send("Background " + name, { type: "solid", color, frame: view.keep }) }
  /** Enter in the hex field. The field goes back to the colour of the project only when this text was saved and the
   *  person did not type another text in the meantime. A refusal keeps the text, so the person can correct it. */
  const saveHex = (text: string) => hist.set("Background " + text, "background", args({ type: "solid", color: text, frame: view.keep }))
    .then(() => setTyped((now) => (now.k === "typed" && now.text.trim() === text ? { k: "project" } : now)), refused)
  const setType = (v: string) => {
    setTyped({ k: "project" })
    if (v === "none") hist.remove("Background none", st.ops.filter((o) => o.kind === "background")).catch(refused)
    else if (v === "blur") send("Background blur", { type: "blur", frame: view.keep })
    else if (v !== "solid") toast.error("A background type that this page does not know: " + v)
    // Colour: the colour of the project when it has one. With none, it is a click on our first swatch.
    else if (view.color === "no-colour") solid(SWATCHES[0].color, SWATCHES[0].name)
    else solid(view.color, view.color)
  }
  /** A change of the padding or the corners keeps the background. A project with none gets a blur background. */
  const reframe = (label: string, frame: Frame) => (view.type === "solid" ? send(label, { type: "solid", color: view.color, frame }) : send(label, { type: "blur", frame }))
  const percent = drag.k === "drag" ? drag.percent : Math.round(view.shown.padding * 100)
  /** One value of the slider: the kit answers a number, or a list for a slider with more than one thumb. */
  const one = (v: number | readonly number[]): number => (typeof v === "number" ? v : v[0])
  const field = typed.k === "typed" ? { value: typed.text } : view.color === "no-colour" ? { value: "", placeholder: "#101828" } : { value: view.color }

  return (
    <>
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Background</strong>
        <ToggleGroup aria-label="Background type" variant="outline" size="sm" value={[view.type]} onValueChange={(v) => { if (v.length === 1 && v[0] !== view.type) setType(String(v[0])) }}>
          <ToggleGroupItem value="none" className="flex-1">None</ToggleGroupItem>
          <ToggleGroupItem value="blur" className="flex-1">Blur</ToggleGroupItem>
          <ToggleGroupItem value="solid" className="flex-1">Colour</ToggleGroupItem>
        </ToggleGroup>
        <p className="m-0 text-xs text-muted-foreground">{view.type === "none" ? "The video fills the canvas. Where its shape leaves space, a blurred copy fills it." : view.type === "blur" ? "A blurred copy of the video is behind the frame." : "One colour is behind the frame."}</p>
      </div>
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Colour</strong>
        <div role="radiogroup" aria-label="Colour" className="grid grid-cols-8 gap-1.5">
          {SWATCHES.map((s) => (
            <button key={s.color} type="button" role="radio" aria-checked={view.color === s.color} aria-label={s.name} title={s.name + " " + s.color} onClick={() => solid(s.color, s.name)}
              className="aspect-square rounded-md ring-1 ring-border transition-shadow duration-150 focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring aria-checked:ring-2 aria-checked:ring-foreground" style={{ backgroundColor: s.color }} />
          ))}
        </div>
        {/* The field checks the text before a call: a text that is no colour is marked, with the form that a colour
            has, and nothing goes to the tool. The next key takes the mark away. */}
        <form onSubmit={(e) => { e.preventDefault(); if (typed.k !== "typed") return; if (HEX.test(typed.text.trim())) saveHex(typed.text.trim()); else setHexFault(true) }}>
          <Input {...field} onChange={(e) => { setTyped({ k: "typed", text: e.target.value }); setHexFault(false) }} aria-label="Hex colour" aria-invalid={hexFault} aria-describedby={hexFault ? "vs-hex-reason" : undefined} className="h-8 font-mono text-xs" spellCheck={false} />
          {hexFault ? <span id="vs-hex-reason" role="alert" data-hex-reason="" className="mt-1 block text-xs text-destructive">A colour is # and 6 digits from 0 to 9 and a to f, for example #101828.</span> : null}
        </form>
      </div>
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between"><strong className="font-semibold">Padding</strong><span className="font-mono text-xs text-muted-foreground">{percent} %</span></div>
        <Slider thumbLabel="Padding" min={0} max={20} step={1} value={[percent]} onValueChange={(v) => setDrag({ k: "drag", percent: one(v) })}
          onValueCommitted={(v) => { reframe("Padding " + one(v) + " %", { padding: one(v) / 100, corners: view.shown.corners }).finally(() => setDrag({ k: "project" })) }} />
      </div>
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Corners</strong>
        <ToggleGroup aria-label="Corners" variant="outline" size="sm" value={[view.shown.corners]} onValueChange={(v) => { const to = CORNERS.find((c) => c === v[0]); if (v.length === 1 && to !== undefined && to !== view.shown.corners) reframe("Corners " + CORNER_NAME[to].toLowerCase(), { padding: view.shown.padding, corners: to }) }}>
          {CORNERS.map((c) => <ToggleGroupItem key={c} value={c} className="flex-1">{CORNER_NAME[c]}</ToggleGroupItem>)}
        </ToggleGroup>
      </div>
    </>
  )
}
