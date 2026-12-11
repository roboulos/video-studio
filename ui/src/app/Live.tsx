// The live layer of the editor: the work of the person and of the agent on the same page. One place for each part:
// the comments (Comments.tsx), the report of the view to the agent, and what the script and the timeline draw for
// them. The editor mounts this layer and gives it the selection, the playhead and the history. The server holds each
// fact: this layer computes none.
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react"
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog"
import { LocateFixedIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { AgentCursor } from "@/components/studio/agent-cursor"
import { inView } from "@/components/studio/floating"
import type { Host } from "../host"
import { toast } from "sonner"
import { type State, Unread, clock, cutAt, isTimed, planStatus } from "../model"
import { useComments } from "./Comments"
import type { Sel, TimeRange } from "./Editor"
import type { History } from "./history"
import type { Clock } from "./project"
import { scriptView } from "./Script"
import { AgentPill } from "./TitleBar"

/** What the script draws for the live layer: the marks of one word, the parts that stand before it (a comment pin),
 *  and the act of the Comment button. */
export type ScriptLive = { word: (k: number) => { "data-comment"?: "true"; "data-held"?: "claude" }; before: (k: number) => ReactNode; comment: () => void }
/** What the timeline draws for the live layer, placed by x, the place of a master time. */
export type TimelineLive = (x: (t: number) => number) => ReactNode

type In = { host: Host; projectId: string; st: State | null; sel: Sel; range: TimeRange; clk: Clock; hist: History
  act: (fn: () => Promise<unknown>) => Promise<void>; seek: (t: number, play?: boolean) => void
  videoRef: React.RefObject<HTMLVideoElement | null>
  /** The open panel: the tool panel when one is open, else the tab of the right column. */
  panel: string
  /** The cut of the selected words and of the selected range, as the editor does them. This layer asks first when
   *  the agent holds the part. */
  cutSel: () => void; cutRange: () => void
  /** The applied cuts, merged (master seconds). */
  cuts: [number, number][]
  /** When each op of another writer arrived (ms), by its id, and the tab of the right column with its setter. */
  fresh: Map<string, number>; tab: string; setTab: (t: string) => void }
export type Live = ReturnType<typeof useLive>

/** A part of the video that the agent holds: the step of its plan that it is on, with the range of that step
 *  (master seconds) and the words there (first and last index, or null when no word is there). */
type Held = { label: string; s: number; e: number; words: [number, number] | null }

/** The parts that the agent holds now: each step in the state "now" that has a range, while the plan is live. */
function heldParts(st: State | null, live: boolean): Held[] {
  if (st === null || !live || st.plan === null || st.plan instanceof Unread) return []
  const out: Held[] = []
  for (const it of st.plan.items) {
    if (it.state !== "now") continue
    const r = it.range
    // Absent case: a step with no part of the video ("Export") holds nothing.
    if (r === null) continue
    // Unreadable case: the range is listed in State.unread, and the page marks no part that it could not read.
    if (r instanceof Unread) continue
    const inside = st.words.flatMap((w, k) => (touches(r, w.s, w.e) ? [k] : []))
    out.push({ label: it.label, s: r.s, e: r.e, words: inside.length === 0 ? null : [inside[0], inside[inside.length - 1]] })
  }
  return out
}
/** True when the span s..e touches the part. A part of one moment is touched by a span that holds that moment. */
const touches = (part: { s: number; e: number }, s: number, e: number) => (part.e > part.s ? s < part.e && e > part.s : s <= part.s && e >= part.s)

export function useLive(a: In) {
  const { st, sel, range } = a
  const comments = useComments(a)
  const blind = useViewReport(a)

  // The part that the agent holds. The plan stops being live when its time runs out: the editor draws again then.
  const planLive = st !== null && planStatus(st.plan, Date.now()).k === "live"
  const plan = st === null ? null : st.plan, words = st === null ? null : st.words
  const held = useMemo(() => heldParts(st, planLive), [plan, words, planLive]) // eslint-disable-line react-hooks/exhaustive-deps
  const heldWords = useMemo(() => {
    const marked = new Set<number>(), labels = new Map<number, string>()
    for (const h of held) if (h.words !== null) { for (let k = h.words[0]; k <= h.words[1]; k++) marked.add(k); labels.set(h.words[0], h.label) }
    return { marked, labels }
  }, [held])
  // A cut that touches a held part does not run at once: the person chooses Cut anyway or Wait.
  const [asked, setAsked] = useState<{ label: string; cut: () => void } | null>(null)
  const guarded = (s: number, e: number, cut: () => void) => {
    const h = held.find((x) => touches(x, s, e))
    if (h === undefined) cut()
    else setAsked({ label: h.label, cut })
  }
  // Two writers on the same words: when each word of the selection is inside an applied cut already (of the agent or
  // of the person), a second cut there changes nothing. The page adds no op and says so.
  const cutSel = () => {
    if (st === null || sel === null) return
    if (st.words.slice(sel.from, sel.to + 1).every((w) => cutAt(a.cuts, w.s + 0.01) !== null)) toast("Those words are cut already.")
    else guarded(st.words[sel.from].s, st.words[sel.to].e, a.cutSel)
  }
  const cutRange = () => {
    if (range === null) return
    const under = cutAt(a.cuts, range.from_s + 0.001)
    if (under !== null && under[1] >= range.to_s - 0.001) toast("That range is cut already.")
    else guarded(range.from_s, range.to_s, a.cutRange)
  }

  // The marks of the agent's new parts, the newest place of the agent, and the way to it.
  const marks = useMarks(a.fresh, st)
  const heldKey = held.map((h) => h.s + " " + h.e + " " + h.label).join("|")
  const [heldAt, setHeldAt] = useState(0)
  useEffect(() => { if (heldKey !== "") setHeldAt(Date.now()) }, [heldKey])
  const place = useMemo(() => agentPlace(st, marks, a.fresh, held, heldAt), [st, marks.join(","), a.fresh, held, heldAt]) // eslint-disable-line react-hooks/exhaustive-deps
  const way = useFollow(place, a.tab, a.setTab)
  const pill = usePill(st, a.fresh, marks.length)

  const script: ScriptLive = {
    word: (k) => ({ ...(comments.marked(k) ? { "data-comment": "true" as const } : {}), ...(heldWords.marked.has(k) ? { "data-held": "claude" as const } : {}) }),
    before: (k) => {
      const label = heldWords.labels.get(k)
      const pins = comments.pinsBefore(k)
      return label === undefined ? pins : [<span key={"held-" + k} data-held-label="" className="vs-held-label">Claude · {label}</span>, pins]
    },
    comment: comments.start,
  }
  const timeline: TimelineLive = (x) => [
    // A held part: a band in the agent's colour over the film, the sound and the sentences, with the label of its step.
    held.map((h, n) => <div key={"held-" + n} data-held-span="" title={"Claude is working here: " + h.label} className="vs-held-span" style={{ left: x(h.s), width: Math.max(6, x(h.e) - x(h.s)) }}>
      <span data-held-span-label="" className="vs-held-span-label">Claude · {h.label}</span>
    </div>),
    comments.onTimeline(x),
    // The newest place of the agent on the timeline. It draws nothing: Show and Follow scroll to it, and the cursor stands at it.
    place === null ? null : <span key="agent-place" data-agent-place="" aria-hidden="true" className="pointer-events-none absolute h-[48px] w-0.5" style={{ left: x(place.s), top: "calc(var(--vs-film-top, 22px) - 4px)" }} />,
  ]
  const layer = (
    <>
      <AgentCursor target={way.cursorAt} agent="Claude" doing={place === null ? undefined : place.doing} />
      {comments.layer}
      <AlertDialog open={asked !== null} onOpenChange={(open) => { if (!open) setAsked(null) }}>
        <AlertDialogContent size="sm">
          <AlertDialogHeader>
            <AlertDialogTitle>Claude is working on this part</AlertDialogTitle>
            <AlertDialogDescription>{asked === null ? "" : "The step “" + asked.label + "” of Claude changes this part now. A cut here can cross that edit."}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter><AlertDialogCancel>Wait</AlertDialogCancel><AlertDialogAction onClick={() => { if (asked !== null) asked.cut(); setAsked(null) }}>Cut anyway</AlertDialogAction></AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  )
  return { comments, script, timeline, comment: comments.start, layer, blind, cutSel, cutRange, marks, place, way, pill }
}

/** The pill says "editing" for this long after the newest write of the agent. */
const EDITING_MS = 20000

/** A step in the state now keeps the pill on "editing" only while the plan is at most this old. */
const NOW_STEP_MS = 60000

/** What the pill says. "Claude is editing" only while the agent writes: its newest write (a change of its plan, or
 *  an op of another writer) is at most 20 s old, or a step of a live plan is in the state now and the plan is at most
 *  60 s old. The count holds the steps that are done only. After that: "Claude edited · n" while n marks of new parts
 *  are on the page, else "Claude". The age of the plan comes from the server (State.plan.changedAt). The page reads
 *  all of this from its own state and asks nothing of the host. */
function usePill(st: State | null, arrived: Map<string, number>, marks: number): { working: boolean; text: string } {
  const [, setTick] = useState(0)
  const plan = st === null || st.plan === null || st.plan instanceof Unread ? null : st.plan
  const now = Date.now()
  const ps = st === null ? null : planStatus(st.plan, now)
  const live = ps !== null && ps.k === "live" ? ps.items : null
  // Absent case: no plan, or a plan with no age (the server sent no stale_in_s). Such a plan is no write that the
  // page can date, and its step in the state now does not count.
  const changedAt = plan === null ? null : plan.changedAt
  const wrote = Math.max(changedAt === null ? 0 : changedAt, ...arrived.values())
  const stepUntil = changedAt !== null && live !== null && live.some((x) => x.state === "now") ? changedAt + NOW_STEP_MS : 0
  const until = Math.max(wrote + EDITING_MS, stepUntil)
  // The pill changes when the time runs out, with no new state needed to say so.
  useEffect(() => {
    const left = until - Date.now()
    if (left <= 0) return
    const id = window.setTimeout(() => setTick((n) => n + 1), left + 30)
    return () => window.clearTimeout(id)
  }, [until])
  const working = now < until
  if (working) return { working, text: live === null ? "Claude is editing" : "Claude is editing · " + live.filter((x) => x.state === "done").length + " of " + live.length }
  return { working, text: marks > 0 ? "Claude edited · " + marks : "Claude" }
}

/** A new part of the agent keeps its mark for this long, and longer when the person did not see it yet. */
const MARK_MS = 30000
/** A part counts as seen after this long on screen, in one unbroken stretch. */
const SEEN_MS = 2000

/** The part of the page that shows an op: its first word in the script, else its row in the Edits tab, else the
 *  marks of the agent on the timeline. null: no part of the page shows it now. */
function opPart(st: State, id: string): Element | null {
  const o = st.ops.find((x) => x.id === id)
  if (o === undefined) return null
  const k = o.kind === "word" ? o.index : o.e > o.s || o.kind === "split" ? st.words.findIndex((w) => w.e > o.s && w.s < Math.max(o.e, o.s + 0.001)) : -1
  const word = k < 0 ? null : document.querySelector('span.vs-w[data-i="' + k + '"]')
  // The script is open and the word is in a sentence far from the view (not drawn): the part is not on screen.
  if (k >= 0 && word === null && scriptView.toWord !== null) return null
  return word ?? document.querySelector('[data-op="' + id + '"]') ?? (o.e > o.s ? document.querySelector("[data-claude-span]") : null)
}

/** The ops of the agent that wear their mark, as ids. A mark stays for 30 s. A part that changed while the person
 *  looked at another place keeps its mark after that, until it was on screen for 2 s in one stretch. */
function useMarks(arrived: Map<string, number>, st: State | null): string[] {
  const [seen, setSeen] = useState<Set<string>>(new Set())
  const [, setTick] = useState(0)
  const now = useRef({ arrived, st, seen })
  now.current = { arrived, st, seen }
  const at = Date.now()
  const marks = st === null ? [] : st.ops.flatMap((o) => { const t = arrived.get(o.id); return t === undefined || (seen.has(o.id) && at - t >= MARK_MS) ? [] : [o.id] })
  const key = marks.join(",")
  useEffect(() => {
    if (key === "") return
    const since = new Map<string, number>()
    const id = window.setInterval(() => {
      const c = now.current, t = Date.now()
      if (c.st === null) return
      const fresh: string[] = []
      let ended = false
      for (const m of key.split(",")) {
        if (c.seen.has(m)) { if (t - (c.arrived.get(m) ?? 0) >= MARK_MS) ended = true; continue }
        const el = opPart(c.st, m)
        if (el === null || !inView(el)) { since.delete(m); continue }
        const from = since.get(m) ?? t
        since.set(m, from)
        if (t - from >= SEEN_MS) fresh.push(m)
      }
      if (fresh.length > 0) setSeen((s) => new Set([...s, ...fresh]))
      if (ended) setTick((n) => n + 1)
    }, 500)
    return () => window.clearInterval(id)
  }, [key])
  return marks
}

/** The newest place of the agent: the part that it holds, or its newest edit that wears a mark. word is the first
 *  word there (null: no word). doing is the label of the held step. */
type Place = { key: string; s: number; word: number | null; says: string; doing: string | undefined }
function agentPlace(st: State | null, marks: string[], arrived: Map<string, number>, held: Held[], heldAt: number): Place | null {
  if (st === null) return null
  const wordAt = (s: number, e: number) => { const k = st.words.findIndex((w) => w.e > s && w.s < Math.max(e, s + 0.001)); return k < 0 ? null : k }
  // The newest edit with a place in time. An edit of the whole video (a canvas, a background) has no such place.
  let edit: { id: string; s: number; e: number; at: number } | null = null
  for (const o of st.ops) {
    const t = arrived.get(o.id)
    if (t === undefined || !marks.includes(o.id)) continue
    const s = o.kind === "word" && o.index < st.words.length ? st.words[o.index].s : o.s, e = o.kind === "word" && o.index < st.words.length ? st.words[o.index].e : o.e
    const timed = o.kind === "cut" || o.kind === "cover" || o.kind === "duck" || o.kind === "split" || o.kind === "proposed" || o.kind === "word" || isTimed(o)
    if (timed && (edit === null || t >= edit.at)) edit = { id: o.id, s, e, at: t }
  }
  const part = held.length > 0 ? held[0] : null
  if (part !== null && (edit === null || heldAt >= edit.at)) return { key: "held " + part.s + " " + part.e, s: part.s, word: part.words === null ? null : part.words[0], says: "Claude is at " + clock(part.s), doing: part.label }
  if (edit !== null) return { key: "op " + edit.id, s: edit.s, word: wordAt(edit.s, edit.e), says: "Claude edited at " + clock(edit.s), doing: undefined }
  return null
}

/** The way to the agent's place. away: the place is outside the window. show scrolls the script and the timeline to
 *  it. While Follow is on, each new place comes into view. A wheel, a press on the script or the timeline, a key that
 *  moves, or Escape (the editor calls stop) ends Follow. cursorAt is the part of the place that is on screen, or null. */
function useFollow(place: Place | null, tab: string, setTab: (t: string) => void) {
  const [on, setOn] = useState(false)
  const [away, setAway] = useState(false)
  const [cursorAt, setCursorAt] = useState<HTMLElement | null>(null)
  const now = useRef({ place, tab, setTab })
  now.current = { place, tab, setTab }
  const parts = () => {
    const p = now.current.place
    const word = p === null || p.word === null ? null : document.querySelector<HTMLElement>('span.vs-w[data-i="' + p.word + '"]')
    return { word, time: p === null ? null : document.querySelector<HTMLElement>("[data-agent-place]") }
  }
  const look = useCallback(() => {
    const { word, time } = parts()
    const drawn = [word, time].flatMap((el) => (el === null ? [] : [el]))
    // The script is open and the word of the place is in a sentence far from the view (not drawn): the place is away.
    const p = now.current.place
    const far = p !== null && p.word !== null && word === null && scriptView.toWord !== null
    setAway(far || drawn.some((el) => !inView(el)))
    setCursorAt(drawn.find(inView) ?? null)
  }, [])
  const show = useCallback(() => {
    const p = now.current.place
    if (p === null) return
    // The words are in the Script tab: it opens, and the scroll waits for its first draw.
    if (p.word !== null && now.current.tab !== "script") now.current.setTab("script")
    window.setTimeout(() => {
      const { word, time } = parts()
      if (word !== null) {
        // The script follows the played word. A wheel event of this page (not of the person) makes it wait, as a scroll of the person does.
        const box = word.closest("[data-sentence-row]")?.parentElement
        if (box) box.dispatchEvent(new WheelEvent("wheel", { bubbles: true }))
        word.scrollIntoView({ block: "center" })
      }
      // The word is in a sentence far from the view: the script draws that sentence first, then shows the word.
      else if (p.word !== null && scriptView.toWord !== null) scriptView.toWord(p.word, "center")
      if (time !== null) time.scrollIntoView({ block: "nearest", inline: "center" })
      look()
      window.setTimeout(look, 300)
    }, 60)
  }, [look])
  const key = place === null ? "" : place.key
  // A new place, another tab, a scroll or a new size of the window: look again where the place is.
  useEffect(() => {
    const id = window.setTimeout(look, 150)
    let frame = 0
    const again = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(look) }
    window.addEventListener("scroll", again, true)
    window.addEventListener("resize", again)
    return () => { window.clearTimeout(id); cancelAnimationFrame(frame); window.removeEventListener("scroll", again, true); window.removeEventListener("resize", again) }
  }, [key, tab, look])
  useEffect(() => { if (on && key !== "") show() }, [on, key, show])
  useEffect(() => {
    if (!on) return
    const stop = () => setOn(false)
    // Only an event of the person stops Follow: the scroll of Show sends a wheel event of its own.
    const wheel = (e: WheelEvent) => { if (e.isTrusted) stop() }
    const press = (e: PointerEvent) => { if (e.target instanceof Element && e.target.closest("[data-sentence-row], section[aria-label=Timeline]") !== null) stop() }
    const moves = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " ", "j", "k", "l", "J", "K", "L"])
    const keyDown = (e: KeyboardEvent) => { if (moves.has(e.key) && !e.metaKey && !e.ctrlKey) stop() }
    window.addEventListener("wheel", wheel, { passive: true, capture: true })
    document.addEventListener("pointerdown", press, true)
    window.addEventListener("keydown", keyDown, true)
    return () => { window.removeEventListener("wheel", wheel, true); document.removeEventListener("pointerdown", press, true); window.removeEventListener("keydown", keyDown, true) }
  }, [on])
  return { on, away: away && place !== null, show, cursorAt: place === null ? null : cursorAt, toggle: useCallback(() => setOn((v) => !v), []), stop: useCallback(() => setOn(false), []) }
}

/** The agent in the title bar: where it edited when that place is outside the window, the Follow button, and the pill. */
export function LiveBar({ live, show }: { live: Live; show: () => void }) {
  const { way, place } = live
  const { working, text } = live.pill
  return (
    <>
      {way.away && !way.on && place !== null ? <Button variant="outline" size="sm" className="vs-arrive border-claude/50 text-claude" onClick={way.show}>{place.says} · Show</Button> : null}
      <Tooltip>
        <TooltipTrigger render={<Button variant={way.on ? "secondary" : "ghost"} size="sm" aria-pressed={way.on} data-on={way.on} className="data-[on=true]:text-claude" onClick={way.toggle} />}><LocateFixedIcon />{way.on ? "Following" : "Follow"} <Kbd>⇧F</Kbd></TooltipTrigger>
        <TooltipContent>{way.on ? "The view goes to each new change of Claude. A scroll, a click in the script or Escape stops it." : "Keep the view on each new change of Claude · ⇧F"}</TooltipContent>
      </Tooltip>
      <LivePill working={working} text={text} blind={live.blind} show={show} />
    </>
  )
}

/** A change of the selection or of the panel, and the playhead of a paused video, go out at most one time in this many ms. */
const VIEW_GAP_MS = 500
/** While the video plays, the playhead alone goes out one time in this many ms. */
const PLAYING_GAP_MS = 5000
/** After this many reports in a row that failed, the page says that the agent cannot see the selection. */
const BLIND_AFTER = 3

/** The one place that tells the agent what the person sees: the selection (words or a range), the playhead and the
 *  open panel. It calls set_view (the road in each host) and host.context (an MCP Apps host puts it in the model's
 *  context). A throttle: the first change goes out at once, and the newest value goes out when the gap ends.
 *  Returns true when the agent cannot see the view: the last reports failed. */
function useViewReport(a: Pick<In, "host" | "projectId" | "st" | "sel" | "range" | "clk" | "videoRef" | "panel">): boolean {
  const [fails, setFails] = useState(0)
  const now = useRef(a)
  now.current = a
  const sent = useRef<{ key: string; still: string; at: number; timer: number | null }>({ key: "", still: "", at: 0, timer: null })
  const report = useCallback(() => {
    const { host, projectId, st, sel, range, clk, videoRef, panel } = now.current
    const s = sent.current
    if (s.timer !== null) { window.clearTimeout(s.timer); s.timer = null }
    if (st === null) return
    const ms = (t: number) => Math.round(t * 1000)
    // A selection of words that the script does not hold any more (the words were made again) is no selection.
    const words = sel !== null && sel.to < st.words.length ? st.words.slice(sel.from, sel.to + 1) : range !== null ? st.words.filter((w) => w.s >= range.from_s && w.s < range.to_s) : []
    const span = sel !== null && words.length > 0 ? { s: words[0].s, e: words[words.length - 1].e } : range !== null ? { s: range.from_s, e: range.to_s } : null
    const selection = span === null ? null : { start_ms: ms(span.s), end_ms: ms(span.e) }
    const playhead_ms = Math.max(0, ms(clk.get()))
    const still = JSON.stringify([selection, panel])
    const key = still + playhead_ms
    if (key === s.key) return
    const v = videoRef.current
    const playing = v !== null && !v.paused
    const wait = s.at + (still === s.still && playing ? PLAYING_GAP_MS : VIEW_GAP_MS) - Date.now()
    if (wait > 0) { s.timer = window.setTimeout(report, wait); return }
    s.key = key; s.still = still; s.at = Date.now()
    // A report that fails is silent for the person, and it is counted.
    host.call("set_view", { project_id: projectId, playhead_ms, selection, panel }).then(() => setFails(0), () => setFails((n) => n + 1))
    const quote = words.map((w) => w.text).join(" ").slice(0, 200)
    host.context(span === null ? "The playhead is at " + clock(playhead_ms / 1000, true) : "The person selected " + clock(span.s, true) + " to " + clock(span.e, true) + ": “" + quote + "”",
      { project_id: projectId, playhead_ms, selection: selection === null ? null : { ...selection, quote }, panel })
  }, [])
  const loaded = a.st !== null
  useEffect(report, [report, loaded, a.sel, a.range, a.panel])
  // The playhead: each move while a report waits changes nothing here, because the report reads the newest time.
  useEffect(() => a.clk.subscribe(() => { if (sent.current.timer === null) report() }), [a.clk, report])
  useEffect(() => {
    // A pause sends the place where the video stopped. A media event does not bubble: the capture phase sees it.
    const on = (e: Event) => { if (e.target === now.current.videoRef.current) report() }
    document.addEventListener("pause", on, true)
    const s = sent.current
    return () => { document.removeEventListener("pause", on, true); if (s.timer !== null) window.clearTimeout(s.timer) }
  }, [report])
  return fails >= BLIND_AFTER
}

/** The pill of the agent in the title bar. A press shows the agent's work. blind: the agent cannot see the selection. */
export function LivePill({ working, text, blind, show }: { working: boolean; text: string; blind: boolean; show: () => void }) {
  return (
    <Tooltip>
      <TooltipTrigger render={<button type="button" className="rounded-full" data-blind={blind} onClick={show} aria-label={blind ? "Show Claude's work. Claude cannot see your selection now." : "Show Claude's work"} />}><AgentPill working={working} text={text} /></TooltipTrigger>
      <TooltipContent>{blind ? "Claude cannot see your selection now: the report of this page did not arrive. Name the part in your message." : "Show Claude's work"}</TooltipContent>
    </Tooltip>
  )
}
