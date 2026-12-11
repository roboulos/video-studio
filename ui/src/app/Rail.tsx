// The tool rail and its one panel region, between the rail and the canvas. A panel offers only work that a tool of
// the server can do: Cut has its own buttons, a panel with an agent tool gives one ready request for Claude, and a
// panel with no tool says that the part is not in Video Studio yet.
import { AudioLinesIcon, CaptionsIcon, ImagesIcon, LayersIcon, LayoutTemplateIcon, PaletteIcon, ScissorsIcon, WandSparklesIcon, XIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import type { Host } from "../host"
import type { State } from "../model"
import { CutPanel, type Review } from "./CutPanel"
import type { Derived } from "./Editor"
import { EffectPanel } from "./EffectPanel"
import type { History } from "./history"
import { OverlayPanel } from "./OverlayPanel"
import type { Parts } from "./Parts"
import { StylePanel } from "./Style"
import { SubsPanel } from "./SubsPanel"

export const PANELS = [
  { id: "cut", name: "Cut", icon: ScissorsIcon },
  { id: "layout", name: "Layout", icon: LayoutTemplateIcon },
  { id: "effect", name: "Effect", icon: WandSparklesIcon },
  { id: "overlay", name: "Overlay", icon: LayersIcon },
  { id: "style", name: "Style", icon: PaletteIcon },
  { id: "subs", name: "Subs", icon: CaptionsIcon },
  { id: "audio", name: "Audio", icon: AudioLinesIcon },
  { id: "media", name: "Media", icon: ImagesIcon },
] as const
export type PanelId = (typeof PANELS)[number]["id"]

/** The panel that the address names, or null: no panel in the address, or a name that this page does not have. */
export function parsePanel(v: string | null): PanelId | null {
  const hit = PANELS.find((p) => p.id === v)
  return hit === undefined ? null : hit.id
}

export function Rail({ open, setOpen }: { open: PanelId | null; setOpen: (id: PanelId | null) => void }) {
  return (
    <nav aria-label="Tools" className="flex w-[60px] shrink-0 flex-col items-center gap-0.5 overflow-y-auto border-r bg-card py-2">
      {PANELS.map((p) => (
        <button key={p.id} type="button" aria-pressed={open === p.id} onClick={() => setOpen(open === p.id ? null : p.id)}
          className="flex w-[52px] flex-col items-center gap-1 rounded-lg py-2 text-[10.5px] leading-none font-medium text-muted-foreground transition-colors duration-150 hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring aria-pressed:bg-muted aria-pressed:text-foreground">
          <p.icon className="size-[18px]" aria-hidden="true" />{p.name}
        </button>
      ))}
    </nav>
  )
}

/** What Claude can do in a panel whose work is a tool of the server: the sentence, the button and the request. */
const ASK: Partial<Record<PanelId, { says: string; button: string; request: string }>> = {
  layout: { says: "Claude can choose the camera for each moment of a video with more than one camera.", button: "Ask Claude to set the cameras", request: "Show the person who talks at each moment (set_camera or apply_camera_plan)." },
  overlay: { says: "Claude can put an intro clip before this video. Its loudness is matched.", button: "Ask Claude to add an intro", request: "Add an intro clip before the video (add_intro). Ask me which clip." },
  media: { says: "Claude can bring more videos into your studio, from a file or a link.", button: "Ask Claude to add a video", request: "I want to add another video to the studio (add_videos)." },
}
/** The panels with no tool yet, and how each is named in a sentence. */
const NOT_YET: Partial<Record<PanelId, string>> = { audio: "Audio tools are" }

type Props = { id: PanelId; close: () => void; host: Host; projectId: string; st: State; d: Derived; hist: History; review: Review; seek: (t: number) => void
  /** The timed parts (Parts.tsx), for the Effect panel and the Overlay panel. */
  parts: Parts }

export function ToolPanel({ id, close, host, projectId, st, d, hist, review, seek, parts }: Props) {
  const name = PANELS.find((p) => p.id === id)!.name
  const ask = ASK[id]
  const notYet = NOT_YET[id]
  return (
    <section aria-label={name} className="vs-arrive flex w-[272px] shrink-0 flex-col border-r bg-card">
      <header className="flex h-10 shrink-0 items-center justify-between border-b pr-1.5 pl-4">
        <h2 className="text-[13px] font-semibold">{name}</h2>
        <Button size="icon-sm" variant="ghost" aria-label="Close the panel" onClick={close}><XIcon /></Button>
      </header>
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4 text-[13px] leading-5">
        {id === "cut" ? <CutPanel host={host} projectId={projectId} st={st} d={d} hist={hist} review={review} /> : null}
        {id === "style" ? <StylePanel st={st} hist={hist} /> : null}
        {id === "effect" ? <EffectPanel st={st} parts={parts} projectId={projectId} /> : null}
        {id === "overlay" ? <OverlayPanel host={host} projectId={projectId} st={st} parts={parts} /> : null}
        {id === "subs" ? <SubsPanel host={host} projectId={projectId} st={st} hist={hist} seek={seek} /> : null}
        {/* The page of one text fills the Overlay panel: the request for an intro belongs to the list. */}
        {ask !== undefined && !(id === "overlay" && parts.selected !== null && parts.selected.kind === "text") ? (
          <>
            <p className="m-0 text-muted-foreground">{ask.says}</p>
            <Button size="sm" variant="outline" onClick={() => host.ask("In the Video Studio project \u201c" + st.name + "\u201d (project_id " + projectId + "): " + ask.request)}>{ask.button}</Button>
            {host.canAsk() ? null : <p className="m-0 text-xs text-muted-foreground">The button copies the request. Paste it in your chat with Claude.</p>}
          </>
        ) : null}
        {notYet !== undefined ? <p className="m-0 text-muted-foreground">{notYet} not in Video Studio yet.</p> : null}
      </div>
    </section>
  )
}
