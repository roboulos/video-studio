// The Cut panel: what the server finds in the sound before a cut (silences by mode, filler words, the quiet start
// and end), each with its count and its seconds, and the review of the cuts that Claude proposed. Each read is a
// tool that cuts nothing. Each cut is one entry of the page history.
import { useEffect, useState } from "react"
import { ChevronDownIcon, ChevronUpIcon, SparklesIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { Host } from "../host"
import type { State } from "../model"
import type { Derived } from "./Editor"
import type { History } from "./history"

/** The review of the proposals, which the editor holds: the current proposal, and a step to the one before or after. */
export type Review = { current: string | null; go: (by: 1 | -1) => void }
type Props = { host: Host; projectId: string; st: State; d: Derived; hist: History; review: Review }

/** A read of the server: on its way, its answer, or the sentence of its failure. */
type Read<T> = { k: "loading" } | { k: "ready"; v: T } | { k: "failed"; reason: string }
/** Run a read when the panel opens, and again each time key changes (the ops of the project, the mode). */
export function useRead<T>(key: string, read: () => Promise<T>): Read<T> {
  const [state, setState] = useState<Read<T>>({ k: "loading" })
  useEffect(() => {
    let live = true
    setState({ k: "loading" })
    read().then(
      (v) => { if (live) setState({ k: "ready", v }) },
      (e: unknown) => { if (live) setState({ k: "failed", reason: e instanceof Error ? e.message : String(e) }) },
    )
    return () => { live = false }
  }, [key]) // eslint-disable-line react-hooks/exhaustive-deps
  return state
}

type Counted = { count: number; seconds: number }
/** The count and the seconds in the answer of get_silences or get_buffers. An answer in another shape is an error. */
function counted(tool: string, r: unknown): Counted {
  const o = r as { count?: unknown; seconds?: unknown } | null
  if (typeof o !== "object" || o === null || typeof o.count !== "number" || typeof o.seconds !== "number") throw new Error(tool + " did not answer a count and the seconds")
  return { count: o.count, seconds: o.seconds }
}
type Fillers = { found: number; willCut: number; seconds: number; stays: { k: "none" } | { k: "reason"; text: string } }
/** The answer of find_fillers: how many can go, and why the first one that stays does. */
function fillersFound(r: unknown): Fillers {
  const o = r as { found?: unknown; will_cut?: unknown; seconds?: unknown; fillers?: unknown } | null
  if (typeof o !== "object" || o === null || typeof o.found !== "number" || typeof o.will_cut !== "number" || typeof o.seconds !== "number" || !Array.isArray(o.fillers)) throw new Error("find_fillers did not answer its counts")
  const first = (o.fillers as { will_cut?: unknown; reason?: unknown; text?: unknown }[]).find((f) => f.will_cut === false)
  if (first === undefined) return { found: o.found, willCut: o.will_cut, seconds: o.seconds, stays: { k: "none" } }
  if (typeof first.reason !== "string" || typeof first.text !== "string") throw new Error("find_fillers did not say why a filler stays")
  return { found: o.found, willCut: o.will_cut, seconds: o.seconds, stays: { k: "reason", text: "“" + first.text + "” stays: " + first.reason + "." } }
}

const MODES = [
  { id: "natural", name: "Natural", hint: "0.8 s" },
  { id: "fast", name: "Fast", hint: "0.5 s" },
  { id: "faster", name: "Faster", hint: "0.3 s" },
] as const
type Mode = (typeof MODES)[number]["id"]
const things = (n: number, one: string, many: string) => n + " " + (n === 1 ? one : many)

/** One part of the panel: its heading, what the read found, and the button that takes the count. */
function Part({ id, title, children }: { id: string; title: string; children: React.ReactNode }) {
  return (
    <section data-part={id} aria-labelledby={"vs-cut-" + id} className="flex flex-col gap-2 rounded-xl border p-3">
      <h3 id={"vs-cut-" + id} className="m-0 text-[13px] font-semibold">{title}</h3>
      {children}
    </section>
  )
}
const Quiet = ({ text }: { text: string }) => <span role="status" className="vs-pending text-muted-foreground">{text}</span>
const Failed = ({ reason }: { reason: string }) => <span role="alert" className="text-destructive">{reason}</span>

export function CutPanel({ host, projectId, st, d, hist, review }: Props) {
  const [mode, setMode] = useState<Mode>("natural")
  // Each read runs again when the ops of the project change: a cut changes what is left to find.
  const opsKey = st.ops.map((o) => o.id + ":" + o.kind).join(",")
  const silences = useRead(opsKey + "|" + mode, async () => counted("get_silences", await host.call("get_silences", { project_id: projectId, mode })))
  const fillers = useRead(opsKey, async () => fillersFound(await host.call("find_fillers", { project_id: projectId })))
  const buffers = useRead(opsKey, async () => counted("get_buffers", await host.call("get_buffers", { project_id: projectId })))
  const shows = (e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)) }
  /** One cut tool through the page history. The tool's own note says what it did. */
  const cut = (label: string, tool: string, args: Record<string, unknown>) => hist.add(label, tool, { project_id: projectId, ...args })
    .then((r) => { toast(r.note === "" ? label + "." : r.note) }).catch(shows)
  const waiting = [...d.proposals.placed.map((p) => p.op), ...d.proposals.lost]
  const at = d.proposals.placed.findIndex((p) => p.op.id === review.current)

  return (
    <>
      <Part id="mistakes" title="Mistakes">
        <span className="text-muted-foreground">Claude finds retakes, false starts and repeats, and leaves each one in the script for your review. Nothing is cut before you accept it.</span>
        {waiting.length > 0 ? (
          <>
            <div className="flex items-center gap-1">
              <strong data-review-count="" className="flex-1 font-semibold">{waiting.length} to review{at >= 0 ? " · " + (at + 1) + " of " + d.proposals.placed.length : ""}</strong>
              <Button size="icon-sm" variant="ghost" aria-label="Previous proposal" disabled={d.proposals.placed.length === 0} onClick={() => review.go(-1)}><ChevronUpIcon /></Button>
              <Button size="icon-sm" variant="ghost" aria-label="Next proposal" disabled={d.proposals.placed.length === 0} onClick={() => review.go(1)}><ChevronDownIcon /></Button>
            </div>
            {d.proposals.lost.length > 0 ? <span className="text-xs text-muted-foreground">{things(d.proposals.lost.length, "proposal has", "proposals have")} no words in the script now. Decline all removes them.</span> : null}
            <div className="flex gap-1.5">
              <Button size="sm" className="flex-1" onClick={() => hist.accept("Accepted " + things(waiting.length, "cut", "cuts"), waiting).then(() => toast(things(waiting.length, "cut is", "cuts are") + " accepted. ⌘Z brings the words back.")).catch(shows)}>Accept all</Button>
              <Button size="sm" variant="outline" className="flex-1" onClick={() => hist.decline(waiting).then((n) => toast(things(n, "proposal is", "proposals are") + " declined. Undo cannot bring a proposal back: ask Claude again.")).catch(shows)}>Decline all</Button>
            </div>
          </>
        ) : null}
        <Button size="sm" variant="outline" onClick={() => host.ask("In the Video Studio project “" + st.name + "” (project_id " + projectId + "): find the mistakes (retakes, false starts and repeated phrases) and leave each one for my review with propose_cuts. Cut nothing.")}><SparklesIcon />Ask Claude to find mistakes</Button>
        {host.canAsk() ? null : <span className="text-xs text-muted-foreground">The button copies the request. Paste it in your chat with Claude.</span>}
      </Part>

      <Part id="silences" title="Silences">
        <ToggleGroup aria-label="Silence length" variant="outline" size="sm" value={[mode]} onValueChange={(v) => { const to = MODES.find((m) => m.id === v[0]); if (to !== undefined) setMode(to.id) }}>
          {MODES.map((m) => <ToggleGroupItem key={m.id} value={m.id} className="h-auto flex-1 flex-col gap-0 py-1"><span>{m.name}</span><span className="text-[10.5px] font-normal text-muted-foreground">{m.hint}</span></ToggleGroupItem>)}
        </ToggleGroup>
        {silences.k === "loading" ? <Quiet text="Reading the sound…" /> : silences.k === "failed" ? <Failed reason={silences.reason} />
          : silences.v.count === 0 ? <span className="text-muted-foreground">No silence of {MODES.find((m) => m.id === mode)!.hint} or more is left in the sound.</span>
          : <span className="text-muted-foreground">{things(silences.v.count, "silence", "silences")}, {silences.v.seconds.toFixed(1)} s shorter. A short breath stays in each.</span>}
        {silences.k === "ready" && silences.v.count > 0
          ? <Button size="sm" variant="outline" className="self-start" onClick={() => cut("Shortened " + things(silences.v.count, "silence", "silences"), "remove_silences", { mode })}>Shorten {things(silences.v.count, "silence", "silences")}</Button>
          : <Button size="sm" variant="outline" className="self-start" disabled>Shorten silences</Button>}
      </Part>

      <Part id="fillers" title="Filler words">
        {fillers.k === "loading" ? <Quiet text="Reading the sound…" /> : fillers.k === "failed" ? <Failed reason={fillers.reason} />
          : fillers.v.found === 0 ? <span className="text-muted-foreground">No filler word (um, uh) is in the script.</span>
          : <span className="text-muted-foreground">{fillers.v.willCut} of {things(fillers.v.found, "filler word", "filler words")} can go, {fillers.v.seconds.toFixed(1)} s shorter.</span>}
        {fillers.k === "ready" && fillers.v.stays.k === "reason" ? <span data-filler-stays="" className="text-xs text-muted-foreground">{fillers.v.stays.text}</span> : null}
        {fillers.k === "ready" && fillers.v.willCut > 0
          ? <Button size="sm" variant="outline" className="self-start" onClick={() => cut("Removed " + things(fillers.v.willCut, "filler word", "filler words"), "remove_fillers", {})}>Remove {things(fillers.v.willCut, "filler word", "filler words")}</Button>
          : <Button size="sm" variant="outline" className="self-start" disabled>Remove filler words</Button>}
      </Part>

      <Part id="buffers" title="Start and end">
        {buffers.k === "loading" ? <Quiet text="Reading the sound…" /> : buffers.k === "failed" ? <Failed reason={buffers.reason} />
          : buffers.v.count === 0 ? <span className="text-muted-foreground">The video starts and ends within 1 s of its words.</span>
          : <span className="text-muted-foreground">{things(buffers.v.count, "quiet end", "quiet ends")}, {buffers.v.seconds.toFixed(1)} s shorter. 0.3 s stay beside the first and the last word.</span>}
        {buffers.k === "ready" && buffers.v.count > 0
          ? <Button size="sm" variant="outline" className="self-start" onClick={() => cut("Trimmed " + things(buffers.v.count, "quiet end", "quiet ends"), "remove_buffers", {})}>Trim {things(buffers.v.count, "quiet end", "quiet ends")}</Button>
          : <Button size="sm" variant="outline" className="self-start" disabled>Trim the quiet ends</Button>}
      </Part>
    </>
  )
}
