// The Subs panel: the subtitles switch, the looks of the server as tiles, and the position, the size, the grouping,
// the highlight and the case. Each change is one call of set_subtitles through the page history, so undo puts the
// values before it back. The server owns the looks and the caption blocks: the page sends a choice and draws the answer.
import { useState } from "react"
import { PencilIcon, SparklesIcon, TriangleAlertIcon } from "lucide-react"
import { SubtitleList } from "./SubtitleList"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { Host } from "../host"
import { type CaptionStyle, type Captions, type State, Unread, captionStyle } from "../model"
import { PresetSample } from "./Captions"
import { useRead } from "./CutPanel"
import type { History } from "./history"

type Props = { host: Host; projectId: string; st: State; hist: History; seek: (t: number) => void }

type Preset = { id: string; name: string; look: CaptionStyle }
/** The answer of list_subtitle_presets. An answer in another shape is an error with its reason. */
function presetsOf(r: unknown): Preset[] {
  if (!Array.isArray(r)) throw new Error("list_subtitle_presets did not answer a list")
  return r.map((p: { preset_id?: unknown; name?: unknown; style?: unknown } | null, k) => {
    if (typeof p !== "object" || p === null || typeof p.preset_id !== "string" || typeof p.name !== "string") throw new Error("the preset " + k + " has no id or no name")
    const look = captionStyle(p.style, "presets[" + k + "].style")
    if (look instanceof Unread) throw new Error("the look of the preset " + p.preset_id + " could not be read: " + look.reason)
    return { id: p.preset_id, name: p.name, look }
  })
}
type Track = { language: string; total: number; translated: number; outOfDate: number }
/** The answer of list_subtitle_languages. */
function tracksOf(r: unknown): Track[] {
  if (!Array.isArray(r)) throw new Error("list_subtitle_languages did not answer a list")
  return r.map((t: { language?: unknown; total?: unknown; translated?: unknown; out_of_date?: unknown } | null, k) => {
    if (typeof t !== "object" || t === null || typeof t.language !== "string" || typeof t.total !== "number" || typeof t.translated !== "number" || typeof t.out_of_date !== "number") throw new Error("the language " + k + " has no counts")
    return { language: t.language, total: t.total, translated: t.translated, outOfDate: t.out_of_date }
  })
}

/** One choice of some options, as a group of buttons with a name. A press on another option picks it. */
function Choice({ name, value, options, pick }: { name: string; value: string; options: { id: string; label: string }[]; pick: (id: string) => void }) {
  return (
    <ToggleGroup aria-label={name} variant="outline" size="sm" value={[value]} onValueChange={(v) => { if (v.length === 1 && v[0] !== value) pick(String(v[0])) }}>
      {options.map((o) => <ToggleGroupItem key={o.id} value={o.id} className="flex-1">{o.label}</ToggleGroupItem>)}
    </ToggleGroup>
  )
}
const Title = ({ children }: { children: React.ReactNode }) => <strong className="font-semibold">{children}</strong>
/** Which of the three position buttons the look is at. "other": a position that an agent set to another place. */
function placeOf(look: CaptionStyle): "top" | "middle" | "bottom" | "other" {
  if (look.position === null) return "bottom"
  if (look.position.x === 0.5 && look.position.y === 0.12) return "top"
  if (look.position.x === 0.5 && look.position.y === 0.5) return "middle"
  return "other"
}

export function SubsPanel({ host, projectId, st, hist, seek }: Props) {
  const captions = st.captions
  const [listing, setListing] = useState(false)
  const shows = (e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)) }
  /** One call of set_subtitles through the page history. The tool's refusal shows as its own sentence. */
  const set = (label: string, args: Record<string, unknown>) => hist.set(label, "subtitles", { ...args, note: "Set in the editor" }).catch(shows)
  if (captions instanceof Unread) return <p role="alert" className="m-0 text-destructive">The subtitles could not be read: {captions.reason}</p>
  // Edit subtitles replaces the body of the panel with the list of the caption blocks. Back returns.
  if (listing && captions !== null) return <SubtitleList projectId={projectId} st={st} captions={captions} hist={hist} seek={seek} back={() => setListing(false)} />
  return (
    <>
      <label className="flex items-center justify-between gap-2">
        <Title>Subtitles</Title>
        <Switch aria-label="Subtitles" checked={captions !== null && captions.on} onCheckedChange={(v) => set(v ? "Subtitles on" : "Subtitles off", { on: v })} />
      </label>
      {captions === null
        ? <p data-subs-empty="" className="m-0 text-muted-foreground">Turn the subtitles on to draw the words on the video while they are spoken. The export can burn them into the picture.</p>
        : <Look host={host} projectId={projectId} st={st} captions={captions} set={set} />}
      {captions === null ? null : <Button size="sm" variant="outline" onClick={() => setListing(true)}><PencilIcon />Edit subtitles</Button>}
    </>
  )
}

function Look({ host, projectId, st, captions, set }: { host: Host; projectId: string; st: State; captions: Captions; set: (label: string, args: Record<string, unknown>) => Promise<unknown> }) {
  const look = captions.style
  const presets = useRead("presets", async () => presetsOf(await host.call("list_subtitle_presets", {})))
  const tracks = useRead("languages", async () => tracksOf(await host.call("list_subtitle_languages", { project_id: projectId })))
  // The size while the person drags the slider. "look": the size of the look shows.
  const [drag, setDrag] = useState<{ k: "look" } | { k: "drag"; size: number }>({ k: "look" })
  const size = drag.k === "drag" ? drag.size : Math.round(look.fontSize)
  const one = (v: number | readonly number[]): number => (typeof v === "number" ? v : v[0])
  const place = (to: string) => {
    if (to === "top") set("Subtitles at the top", { position: { x: 0.5, y: 0.12 } })
    else if (to === "middle") set("Subtitles in the middle", { position: { x: 0.5, y: 0.5 } })
    else if (to === "bottom") set("Subtitles at the bottom", { position: "auto" })
    else toast.error("A position that this page does not know: " + to)
  }
  return (
    <>
      {captions.on ? null : <p className="m-0 text-xs text-muted-foreground">The subtitles are off: the preview and the export do not show them. The look stays for the next time.</p>}
      <div className="flex flex-col gap-2">
        <Title>Look</Title>
        {presets.k === "loading" ? <span role="status" className="vs-pending text-muted-foreground">Reading the looks…</span>
          : presets.k === "failed" ? <span role="alert" className="text-destructive">{presets.reason}</span>
          : <div className="grid grid-cols-2 gap-2">
              {presets.v.map((p) => (
                <button key={p.id} type="button" data-preset={p.id} aria-pressed={captions.preset === p.id} onClick={() => set("Subtitle look: " + p.name, { preset: p.id })}
                  className="flex flex-col gap-1 rounded-lg p-1 text-left text-xs text-muted-foreground ring-1 ring-border transition-shadow duration-150 hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring aria-pressed:text-foreground aria-pressed:ring-2 aria-pressed:ring-foreground">
                  <span className="flex h-14 items-center justify-center overflow-hidden rounded-md bg-[#3b4252]"><PresetSample look={p.look} /></span>
                  <span className="px-1 pb-0.5">{p.name}</span>
                </button>
              ))}
            </div>}
      </div>
      <div className="flex flex-col gap-2">
        <Title>Position</Title>
        <Choice name="Position" value={placeOf(look)} pick={place} options={[{ id: "top", label: "Top" }, { id: "middle", label: "Middle" }, { id: "bottom", label: "Bottom" }]} />
      </div>
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between"><Title>Size</Title><span className="font-mono text-xs text-muted-foreground">{size}</span></div>
        <Slider thumbLabel="Size" min={40} max={200} step={4} value={[size]} onValueChange={(v) => setDrag({ k: "drag", size: one(v) })}
          onValueCommitted={(v) => { set("Subtitle size " + one(v), { font_size: one(v) }).finally(() => setDrag({ k: "look" })) }} />
      </div>
      <div className="flex flex-col gap-2">
        <Title>Words</Title>
        <Choice name="Words" value={look.grouping} pick={(to) => set(to === "single_word" ? "Subtitles: one word" : "Subtitles: a few words", { grouping: to })} options={[{ id: "chunked", label: "A few words" }, { id: "single_word", label: "One word" }]} />
        {look.grouping === "chunked" ? <Choice name="Lines" value={String(look.lines)} pick={(to) => set("Subtitle lines: " + to, { lines: Number(to) })} options={[{ id: "1", label: "1 line" }, { id: "2", label: "2 lines" }, { id: "3", label: "3 lines" }]} /> : null}
      </div>
      <label className="flex items-center justify-between gap-2">
        <span>Highlight the spoken word</span>
        <Switch aria-label="Highlight the spoken word" checked={look.wordHighlight} onCheckedChange={(v) => set(v ? "Spoken word highlight on" : "Spoken word highlight off", { word_highlight: v })} />
      </label>
      <div className="flex flex-col gap-2">
        <Title>Case</Title>
        <Choice name="Case" value={look.textCase} pick={(to) => set(to === "upper" ? "Subtitles in upper case" : "Subtitles as spoken", { text_case: to })} options={[{ id: "as_spoken", label: "As spoken" }, { id: "upper", label: "Upper case" }]} />
      </div>
      <div data-part="languages" className="flex flex-col gap-2">
        <Title>Languages</Title>
        {tracks.k === "loading" ? <span role="status" className="vs-pending text-muted-foreground">Reading the languages…</span>
          : tracks.k === "failed" ? <span role="alert" className="text-destructive">{tracks.reason}</span>
          : tracks.v.length === 0 ? <span className="text-muted-foreground">The subtitles are in the spoken language only.</span>
          : <ul className="m-0 flex list-none flex-col gap-1 p-0">
              {tracks.v.map((t) => (
                <li key={t.language} className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs">{t.language}</span>
                  <span className="text-xs text-muted-foreground">{t.translated} of {t.total} sentences</span>
                  {t.outOfDate > 0 ? <span data-out-of-date="" className="flex items-center gap-1 text-xs text-warning"><TriangleAlertIcon className="size-3" aria-hidden="true" />{t.outOfDate} out of date</span> : null}
                </li>
              ))}
            </ul>}
        <Button size="sm" variant="outline" onClick={() => host.ask("In the Video Studio project “" + st.name + "” (project_id " + projectId + "): translate the subtitles with add_subtitle_language. Ask me which language.")}><SparklesIcon />Ask Claude to translate</Button>
        {host.canAsk() ? null : <span className="text-xs text-muted-foreground">The button copies the request. Paste it in your chat with Claude.</span>}
      </div>
    </>
  )
}
