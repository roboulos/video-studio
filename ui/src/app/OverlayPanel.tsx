// The Text part of the Overlay panel: the looks of the server (list_text_presets) as tiles, a click adds a text at
// the playhead and opens its page. The page changes the words (shown on the picture at each key, saved after a
// short rest or when the field loses the focus), the look, the size, the colour, the box, the align, the fade and the
// times. Under the looks: the ready requests for Claude, in our own words.
import { useEffect, useRef, useState } from "react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import type { Host } from "../host"
import { type State, type TextOp, LIMITS } from "../model"
import { PartList, PartPage, PartSlider } from "./EffectPanel"
import { type Parts, TextLookView } from "./Parts"

/** One look of a text, as list_text_presets answers it. */
type Look = { id: string; name: string; size: number; color: string; box: string | null; align: "left" | "center" | "right" }
type Looks = { k: "loading" } | { k: "failed"; reason: string } | { k: "ready"; list: Look[] }

/** Read the answer of list_text_presets one time. A look that cannot be read is left out, and the count says so. */
function readLooks(raw: unknown): Looks {
  if (!Array.isArray(raw)) return { k: "failed", reason: "list_text_presets did not answer a list" }
  const list: Look[] = []
  for (const p of raw as { preset_id?: unknown; name?: unknown; style?: { size?: unknown; color?: unknown; box?: unknown; align?: unknown } }[]) {
    const s = p?.style
    if (typeof p?.preset_id !== "string" || typeof p.name !== "string" || typeof s !== "object" || s === null) continue
    if (typeof s.size !== "number" || typeof s.color !== "string" || (s.box !== null && typeof s.box !== "string")) continue
    if (s.align !== "left" && s.align !== "center" && s.align !== "right") continue
    list.push({ id: p.preset_id, name: p.name, size: s.size, color: s.color, box: s.box, align: s.align })
  }
  return list.length === 0 ? { k: "failed", reason: "no look of list_text_presets could be read" } : { k: "ready", list }
}

/** The colour of a box that the switch turns on: the box colour of the looks of the server that have one. */
const BOX_COLOUR = "#111111"
/** The requests for Claude about texts, in the words of this page. */
const ASKS = [
  { button: "Ask Claude for a title on each section", request: "Put a short title on the picture at the start of each section of the video (add_text with the preset title). Show me the sections and the titles first." },
  { button: "Ask Claude for a lower third with each speaker's name", request: "Put a lower third with the name of each speaker where that person first talks (add_text with the preset lower-third). Ask me for a name that you do not know." },
]

type Props = { host: Host; projectId: string; st: State; parts: Parts }

export function OverlayPanel({ host, projectId, st, parts }: Props) {
  const [looks, setLooks] = useState<Looks>({ k: "loading" })
  useEffect(() => {
    let live = true
    host.call<unknown>("list_text_presets", {}).then((raw) => { if (live) setLooks(readLooks(raw)) }, (e: unknown) => { if (live) setLooks({ k: "failed", reason: e instanceof Error ? e.message : String(e) }) })
    return () => { live = false }
  }, [host])
  const open = parts.selected
  if (open !== null && open.kind === "text") return <PartPage o={open} parts={parts}><TextFields key={open.id} o={open} parts={parts} looks={looks.k === "ready" ? looks.list : []} /></PartPage>
  const texts = parts.ops.filter((o) => o.kind === "text")
  return (
    <>
      <section aria-labelledby="vs-overlay-text" className="flex flex-col gap-2 rounded-xl border p-3">
        <h3 id="vs-overlay-text" className="m-0 text-[13px] font-semibold">Text</h3>
        <span className="text-xs leading-[17px] text-muted-foreground">Choose a look. The text goes on the picture at the playhead for 4 s.</span>
        {looks.k === "loading" ? <span role="status" className="vs-pending text-xs text-muted-foreground">Reading the looks…</span> : null}
        {looks.k === "failed" ? <span role="alert" className="text-xs text-destructive">The looks could not be read: {looks.reason}</span> : null}
        {looks.k === "ready" ? (
          <div className="grid grid-cols-2 gap-1.5">
            {looks.list.map((look) => (
              <button key={look.id} type="button" data-look={look.id} aria-label={"Add a text in the look " + look.name} title={look.name} onClick={() => { parts.addText(look.id) }}
                className="flex h-[58px] flex-col items-center justify-center gap-0.5 overflow-hidden rounded-lg bg-[#4a4a47] ring-1 ring-border transition-transform duration-150 hover:scale-[1.02] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring">
                <TextLookView o={{ text: "Title", color: look.color, box: look.box, align: look.align }} fontSize={Math.round(Math.min(26, Math.max(11, look.size * 0.17))) + "px"} />
                <span className="text-[9.5px] leading-none text-white/70">{look.name}</span>
              </button>
            ))}
          </div>
        ) : null}
        <PartList list={texts} parts={parts} />
      </section>
      <p className="m-0 text-muted-foreground">Claude can write the texts of a whole video.</p>
      {ASKS.map((a) => <Button key={a.button} size="sm" variant="outline" className="h-auto min-h-7 py-1 whitespace-normal" onClick={() => host.ask("In the Video Studio project “" + st.name + "” (project_id " + projectId + "): " + a.request)}>{a.button}</Button>)}
    </>
  )
}

/** The fields of one text. The words: each key shows on the picture at once (a draft), and they are saved after
 *  600 ms with no key, or when the field loses the focus. */
function TextFields({ o, parts, looks }: { o: TextOp; parts: Parts; looks: Look[] }) {
  const [words, setWords] = useState(o.text)
  const [hex, setHex] = useState(o.color)
  useEffect(() => setHex(o.color), [o.color])
  const rest = useRef<number | null>(null)
  const typed = useRef(o.text)
  const save = () => {
    if (rest.current !== null) { window.clearTimeout(rest.current); rest.current = null }
    const text = typed.current
    // A text needs one letter or more: the server refuses an empty one, so the page keeps the saved words.
    if (text.trim() === "") { parts.draft(null); setWords(o.text); typed.current = o.text; toast("A text needs at least one letter."); return }
    parts.change(o, { text }, "the words")
  }
  const type = (text: string) => {
    setWords(text)
    typed.current = text
    if (text.trim() !== "") parts.draft({ id: o.id, patch: { text } })
    if (rest.current !== null) window.clearTimeout(rest.current)
    rest.current = window.setTimeout(save, 600)
  }
  useEffect(() => () => { if (rest.current !== null) window.clearTimeout(rest.current) }, [])
  const colours = [...new Set([...looks.map((l) => l.color), BOX_COLOUR])].slice(0, 4)
  const saveHex = () => {
    const c = hex.trim().toLowerCase()
    if (!/^#[0-9a-f]{6}$/.test(c)) { toast("Write a colour as # and 6 hex digits, like #ffd23f."); setHex(o.color); return }
    if (c !== o.color) parts.change(o, { color: c }, "the colour")
  }
  return (
    <>
      <label className="flex flex-col gap-1 text-xs text-muted-foreground">Text
        <Textarea autoFocus aria-label="Text" value={words} rows={2} maxLength={200} className="min-h-14 text-[13px] text-foreground md:text-[13px]" onFocus={(e) => e.target.select()} onChange={(e) => type(e.target.value)}
          onBlur={() => { if (typed.current !== o.text) save() }} onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); e.currentTarget.blur() } }} />
      </label>
      {looks.length > 0 ? (
        <div className="flex flex-col gap-2">
          <strong className="font-semibold">Look</strong>
          <div role="group" aria-label="Look" className="grid grid-cols-2 gap-1.5">
            {looks.map((l) => <Button key={l.id} size="sm" variant={o.preset === l.id ? "default" : "outline"} aria-pressed={o.preset === l.id} onClick={() => { if (o.preset !== l.id) parts.change(o, { preset: l.id }, "the look") }}>{l.name}</Button>)}
          </div>
        </div>
      ) : null}
      <PartSlider name="Size" value={o.size} min={LIMITS.size[0]} max={LIMITS.size[1]} step={2} show={(v) => String(Math.round(v))}
        draft={(v) => parts.draft({ id: o.id, patch: { size: v } })} save={(v) => parts.change(o, { size: v }, "the size")} />
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Colour</strong>
        <div className="flex items-center gap-1.5">
          {colours.map((c) => <button key={c} type="button" aria-label={"Colour " + c} aria-pressed={o.color === c} className="size-7 shrink-0 rounded-full ring-1 ring-border aria-pressed:ring-2 aria-pressed:ring-info focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring" style={{ backgroundColor: c }} onClick={() => { if (o.color !== c) parts.change(o, { color: c }, "the colour") }} />)}
          <Input value={hex} aria-label="Hex colour of the text" className="h-8 min-w-0 flex-1 font-mono text-xs" spellCheck={false} onChange={(e) => setHex(e.target.value)} onBlur={saveHex}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); e.currentTarget.blur() } }} />
        </div>
      </div>
      <label className="flex items-center justify-between gap-2"><strong className="font-semibold">Box behind the text</strong>
        <Switch aria-label="Box behind the text" checked={o.box !== null} onCheckedChange={(v) => parts.change(o, { box: v ? BOX_COLOUR : null }, "the box")} /></label>
      <div className="flex flex-col gap-2">
        <strong className="font-semibold">Align</strong>
        <div role="group" aria-label="Align" className="grid grid-cols-3 gap-1.5">
          {(["left", "center", "right"] as const).map((a) => <Button key={a} size="sm" variant={o.align === a ? "default" : "outline"} aria-pressed={o.align === a} onClick={() => parts.change(o, { align: a }, "the align")}>{a === "left" ? "Left" : a === "center" ? "Centre" : "Right"}</Button>)}
        </div>
      </div>
      <label className="flex items-center justify-between gap-2"><strong className="font-semibold">Fade in and out</strong>
        <Switch aria-label="Fade in and out" checked={o.enter === "fade"} onCheckedChange={(v) => parts.change(o, { enter: v ? "fade" : "none" }, "the fade")} /></label>
    </>
  )
}
