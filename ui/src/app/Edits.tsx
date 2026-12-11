// Edits: every edit with its undo, Claude's newest marked, and the exports. What can still go (silences, fillers)
// is in the Cut panel, which reads it from the sound.
import { RotateCcwIcon, SparklesIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { Host } from "../host"
import { type Op, type State, clock, editsOf } from "../model"
import type { History } from "./history"

type Props = { host: Host; projectId: string; st: State; hist: History; fresh: string[]; seek: (t: number, play?: boolean) => void }

function label(st: State, o: Op) {
  const c = st.cameras.find((x) => x.id === o.source)
  return o.kind === "cut" ? "Cut " + clock(o.s, true) + " – " + clock(o.e, true) + " · " + (o.e - o.s).toFixed(1) + " s"
    : o.kind === "cover" ? (c ? c.person : o.source) + " on screen " + clock(o.s) + " – " + clock(o.e)
    : o.kind === "prepend" ? "The intro plays first" : o.kind === "duck" ? "Quieter " + clock(o.s) + " – " + clock(o.e)
    : o.kind === "canvas" ? "Canvas " + o.ratio
    : o.kind === "background" ? (o.color === null ? "Background blur" : "Background " + o.color) + " · padding " + Math.round(o.padding * 100) + " % · corners " + o.corners
    : o.kind === "crop" ? "Crop to " + Math.round(o.w * 100) + " % × " + Math.round(o.h * 100) + " %"
    : o.kind === "word" ? "Word " + (o.index + 1) + " reads “" + o.text + "”"
    : o.kind === "split" ? "Split at " + clock(o.at, true)
    : o.kind === "subtitles" ? "Subtitles " + (o.on ? "on" : "off") + " · look " + o.preset
    : o.kind === "proposed" ? "Proposed cut " + clock(o.s, true) + " – " + clock(o.e, true)
    : o.kind === "zoom" ? "Zoom " + o.scale.toFixed(2) + "× " + clock(o.s, true) + " – " + clock(o.e, true)
    : o.kind === "blur" ? "Blur " + clock(o.s, true) + " – " + clock(o.e, true)
    : o.kind === "highlight" ? "Highlight " + clock(o.s, true) + " – " + clock(o.e, true)
    : o.kind === "text" ? "Text “" + o.text.slice(0, 40) + "” " + clock(o.s, true) + " – " + clock(o.e, true)
    : o.kind === "unknown" && o.why !== null ? "An edit that could not be read: " + o.why.reason
    : "An edit this page cannot show"
}

export function Edits({ host, projectId, st, hist, fresh, seek }: Props) {
  const failed = (what: string) => (e: unknown) => { toast.error(what + ": " + (e instanceof Error ? e.message : String(e))) }
  // Each button is an act of the person, so it goes through the page history: Cmd+Z brings the edit back.
  const remove = (what: string, text: string, ops: Op[]) => hist.remove(text, ops).then((r) => toast(r.removed === 0 ? "Claude or another window already removed that edit." : r.kept > 0 ? "Removed. Undo cannot bring this kind of edit back." : "Removed. Press ⌘Z to bring it back.")).catch(failed(what))
  const plan = st.ops.filter((o) => o.kind === "cover" && o.note === "speaker plan")
  // A proposed cut is no edit until the person accepts it: the script shows it, and this list does not.
  const edits = editsOf(st)
  const rest = edits.filter((o) => !plan.includes(o)).sort((a, b) => a.s - b.s)
  return (
    <div className="flex flex-col">
      {edits.length === 0 ? (
        <Empty className="mx-3 border"><EmptyHeader><EmptyTitle>No edits yet</EmptyTitle><EmptyDescription>Select words in the script and press Delete, or tell Claude what to change.</EmptyDescription></EmptyHeader></Empty>
      ) : (
        <ul className="flex flex-col">
          {plan.length ? (
            <li className="flex items-center gap-2 border-b px-4 py-2.5"><span className="flex-1"><span className="block text-[13px] font-medium">The camera follows who talks</span><span className="block text-xs text-muted-foreground">{plan.length} shots changed from the original</span></span>
              <Button size="sm" variant="ghost" onClick={() => remove("Camera plan", "the removal of the camera plan", plan)}>Undo all</Button></li>
          ) : null}
          {rest.map((o) => {
            const isFresh = fresh.includes(o.id)
            return (
              <li key={o.id} data-op={o.id} data-fresh={isFresh} className="group flex items-center gap-2 border-b px-4 py-2.5 data-[fresh=true]:bg-claude/6 data-[fresh=true]:vs-arrive">
                <button type="button" className="min-w-0 flex-1 text-left" onClick={() => o.kind !== "prepend" && seek(Math.max(0, o.s - 2), true)}>
                  <span className="flex items-center gap-1.5 text-[13px] font-medium">{isFresh ? <Badge className="h-[18px] bg-claude px-1.5 text-[10.5px] text-white"><SparklesIcon />Claude</Badge> : null}{label(st, o)}</span>
                  {o.note ? <span className="block truncate text-xs text-muted-foreground">{o.note}</span> : null}
                </button>
                <Tooltip>
                  <TooltipTrigger render={<Button size="icon-sm" variant="ghost" aria-label={"Undo " + label(st, o)} className="opacity-60 group-hover:opacity-100" onClick={() => remove("Undo", "the removal of \u201c" + label(st, o) + "\u201d", [o])} />}><RotateCcwIcon /></TooltipTrigger>
                  <TooltipContent>Undo this edit</TooltipContent>
                </Tooltip>
              </li>
            )
          })}
        </ul>
      )}
      {st.renders.length ? (
        <div className="flex flex-col gap-1 p-4">
          <h3 className="text-[11px] font-semibold tracking-[.06em] text-muted-foreground uppercase">Exports</h3>
          {[...st.renders].reverse().map((r) => {
            const c = r.checks as { ok?: boolean; av_drift_ms?: number }
            return (
              <div key={r.id} className="flex items-center gap-2 py-1 text-[13px]">
                <strong className={c.ok ? "text-success" : "text-destructive"}>{r.id}</strong>
                <span className="flex-1 text-muted-foreground">{c.ok ? "checked · sound within " + c.av_drift_ms + " ms" : "a check failed"}</span>
                <Button size="sm" variant="ghost" onClick={() => host.call("reveal_render", { project_id: projectId, render_id: r.id }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))}>Show in Finder</Button>
              </div>
            )
          })}
        </div>
      ) : null}
    </div>
  )
}
