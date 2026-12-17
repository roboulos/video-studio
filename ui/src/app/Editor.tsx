// The editor, as the mock draws it: the video on the canvas, Script and Edits on the right, the timeline below.
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { AlertTriangleIcon, ClapperboardIcon, EllipsisIcon, MessageSquareIcon, MessageSquarePlusIcon, SparklesIcon, Trash2Icon, TypeIcon, ZoomInIcon } from "lucide-react"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { Skeleton } from "@/components/ui/skeleton"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { Host } from "../host"
import { type ProposedOp, type SplitOp, type State, type Step, type TimedOp, Unread, clock, cutAt, editsOf, got, latestOf, parseState, partRequest, planStatus, proposalAfter, visibleLength } from "../model"
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog"
import { CanvasBar, CanvasFrame, type CropBox, WHOLE } from "./Canvas"
import { AgentPlan } from "@/components/studio/agent-plan"
import { KeyMap } from "@/components/studio/key-map"
import { ClipsControl, MakeClipDialog } from "./Clips"
import { Edits } from "./Edits"
import { ExportDialog } from "./ExportDialog"
import { useHistory } from "./history"
import { CommentsList } from "./Comments"
import { LiveBar, useLive } from "./Live"
import { chipTracks, useParts } from "./Parts"
import { makeClock, useProject } from "./project"
import { type PanelId, Rail, ToolPanel, parsePanel } from "./Rail"
import { Script } from "./Script"
import { SPEEDS, type Speed, Timeline } from "./Timeline"
import { TitleBar } from "./TitleBar"
import { ProvidersButton, ProvidersDialog } from "./Providers"

export type Sel = { from: number; to: number } | null
/** A selected time range of the timeline, in master seconds. */
export type TimeRange = { from_s: number; to_s: number } | null
export type Derived = NonNullable<ReturnType<typeof useProject>["derived"]>

function Steps({ steps }: { steps: Step[] }) {
  return (
    <ol className="flex flex-col">
      {steps.map((s) => (
        <li key={s.id} data-status={s.status} className="grid grid-cols-[20px_1fr_auto] items-center gap-2.5 px-4 py-2.5 data-[status=working]:bg-muted/60">
          <span className="flex size-4 items-center justify-center" aria-hidden="true">
            {s.status === "done" ? <svg viewBox="0 0 14 14" className="size-3.5 fill-none stroke-success stroke-[1.8]"><path d="M3 7.5l2.5 2.5L11 4.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
              : s.status === "working" ? <span className="size-3 animate-spin rounded-full border-2 border-info border-r-transparent" />
              : s.status === "failed" ? <span className="size-2.5 rounded-full bg-destructive" />
              : <span className="size-2 rounded-full bg-border" />}
          </span>
          <span className={"text-[13px] " + (s.status === "pending" ? "text-muted-foreground" : "font-medium")}>
            {s.label}
            {s.status === "failed" ? <span className="mt-1 block text-[12.5px] font-normal leading-[18px] text-destructive">{s.detail}</span> : null}
            {s.status === "working" ? <span className="mt-1.5 block h-1 overflow-hidden rounded-full bg-muted"><span className="block h-1 rounded-full bg-info transition-[width] duration-300 ease-out" style={{ width: Math.round(s.progress * 100) + "%" }} /></span> : null}
          </span>
          <span className="font-mono text-xs text-muted-foreground">{s.status === "working" ? Math.round(s.progress * 100) + " %" : s.status === "failed" ? "" : s.detail}</span>
        </li>
      ))}
    </ol>
  )
}

export function Editor({ host, projectId, back, open, startAt }: { host: Host; projectId: string; back: () => void
  /** Open another project in the editor by its id: a clip of this video, or the full video of this clip. at is the
   *  moment (master seconds) where that project opens: the full video of a clip opens at the clip's start. */
  open: (id: string, at?: number) => void
  /** The moment where this project opens, or null: it opens at the start of its visible range. */
  startAt: number | null }) {
  // True when the video stands at startAt: the play loop puts it there one time, when the video can seek.
  const placedAtStart = useRef(false)
  const [deleting, setDeleting] = useState(false)
  // The part that the dialog Make a clip is open for, as the first and the last place in the list of words.
  const [making, setMaking] = useState<{ from: number; to: number } | null>(null)
  // It changes when this page made a clip, so the clips list of the header reads again.
  const [clipStamp, setClipStamp] = useState(0)
  const p = useProject(host, projectId)
  const clk = useMemo(makeClock, [])
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const [editsOn, setEditsOn] = useState(true)
  // Two kinds of selection, and one at a time: words of the script, or a time range of the timeline.
  const [sel, setSelState] = useState<Sel>(null)
  const [range, setRangeState] = useState<TimeRange>(null)
  const setSel = useCallback((s: Sel) => { setSelState(s); if (s !== null) setRangeState(null) }, [])
  const setRange = useCallback((r: TimeRange) => { setRangeState(r); if (r !== null) setSelState(null) }, [])
  const [resetOpen, setResetOpen] = useState(false)
  const [tab, setTab] = useState("script")
  const [exporting, setExporting] = useState(false)
  const [providers, setProviders] = useState(false)
  const [crop, setCrop] = useState<CropBox | null>(null)
  // The word that has its fix field open. The field belongs to the one selected word: another selection closes it.
  const [fixWord, setFixing] = useState<number | null>(null)
  const fixing = fixWord !== null && sel !== null && sel.from === fixWord && sel.to === fixWord ? fixWord : null
  // The open panel lives in the address (?panel=cut), so a reload or a link opens the same panel.
  const [panel, setPanelState] = useState<PanelId | null>(() => parsePanel(new URLSearchParams(location.search).get("panel")))
  const setPanel = useCallback((id: PanelId | null) => { setPanelState(id); host.address("panel", id) }, [host])
  const [src, setSrc] = useState("")
  const [, setPlanTick] = useState(0)
  const own = p.loaded.status === "ready" ? p.loaded.st : null
  const d = p.derived
  const hist = useHistory(host, projectId, p.act)
  // A clip has no media of its own: its picture and its sound are the parent's, and the state of a clip holds no
  // preview. So for a clip the page reads the parent's state one time, and takes its preview and its media address.
  const clipOf = own !== null && own.clip !== null && !(own.clip instanceof Unread) ? own.clip.of : null
  const [parent, setParent] = useState<{ k: "none" } | { k: "ready"; of: string; name: string; preview: State["preview"]; mediaUrl: string }>({ k: "none" })
  useEffect(() => {
    if (clipOf === null) return
    let live = true
    host.call<unknown>("editor_state", { project_id: clipOf }).then(
      (raw) => { const s = parseState(raw); if (live) setParent({ k: "ready", of: clipOf, name: s.name, preview: s.preview, mediaUrl: s.mediaUrl }) },
      (e: unknown) => { if (live) toast.error("The video of this clip could not be read: " + (e instanceof Error ? e.message : String(e))) },
    )
    return () => { live = false }
  }, [host, clipOf])
  const st = useMemo(() => (own !== null && clipOf !== null && parent.k === "ready" && parent.of === clipOf ? { ...own, preview: parent.preview, mediaUrl: parent.mediaUrl } : own), [own, clipOf, parent])
  // The project whose media files the page shows: the parent for a clip.
  const mediaId = clipOf === null ? projectId : clipOf
  const [rangeLo, rangeHi] = d === null ? [0, Number.POSITIVE_INFINITY] : d.range

  // The preview: a direct link when the host has one (Range requests), else the media resource.
  useEffect(() => {
    if (!st?.preview || src) return
    const direct = host.mediaUrl(mediaId) ?? (st.mediaUrl || null)
    if (direct) { setSrc(direct); return }
    host.media("media://" + mediaId + "/preview").then((b) => setSrc(URL.createObjectURL(b))).catch((e: unknown) => toast.error("The preview could not load: " + (e instanceof Error ? e.message : String(e))))
  }, [st?.preview, src, host, mediaId, st?.mediaUrl])

  // The playback loop: the clock follows the video; with edits on, a cut is skipped.
  useEffect(() => {
    let raf = 0
    const cuts = d ? d.cuts : []
    const loop = () => {
      const v = videoRef.current
      if (v) {
        if (!v.paused && editsOn) { const c = cutAt(cuts, v.currentTime); if (c) v.currentTime = c[1] + 0.001 }
        // A project that opens at a moment (the full video of a clip, at the clip's start) goes there one time.
        if (!placedAtStart.current && v.readyState >= 1) { placedAtStart.current = true; if (startAt !== null) v.currentTime = Math.min(rangeHi, Math.max(rangeLo, startAt)) }
        // The video stays in the visible range: a clip starts at its first moment, and at its end it stops.
        if (v.currentTime < rangeLo - 0.02) v.currentTime = rangeLo
        else if (v.currentTime >= rangeHi) { if (!v.paused) v.pause(); if (v.currentTime > rangeHi) v.currentTime = rangeHi }
        clk.set(v.currentTime)
      }
      raf = requestAnimationFrame(loop)
    }
    raf = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(raf)
  }, [d, editsOn, clk, rangeLo, rangeHi, startAt])

  // A seek outside the visible range goes to the nearest edge of the range.
  const seekTo = useCallback((t: number, play = false) => {
    const v = videoRef.current
    if (!v) return
    v.currentTime = Math.min(rangeHi, Math.max(rangeLo, t))
    clk.set(v.currentTime)
    if (play) v.play()
  }, [clk, rangeLo, rangeHi])
  // The current proposal of the review, which the keys A and D act on, with or without an open panel. The last act
  // wins: an arrow of the Cut panel, a click on a proposed word, a seek into a proposal, or the playhead that enters
  // one while the video plays. With no such act yet, it is the first proposal.
  const [chosenProposal, setCurrentProposal] = useState<string | null>(null)
  const placed = useMemo(() => (d ? d.proposals.placed : []), [d])
  // A proposal that was accepted or declined is not the chosen one any more.
  const pickedProposal = placed.some((p) => p.op.id === chosenProposal) ? chosenProposal : null
  const currentProposal = pickedProposal !== null ? pickedProposal : placed.length > 0 ? placed[0].op.id : null
  // The playhead enters a proposal: that one becomes the current one. Only the entry counts, so a choice of the
  // person stays while the playhead stands in the same proposal.
  useEffect(() => {
    let inside: string | null = null
    return clk.subscribe(() => {
      const t = clk.get()
      const under = placed.filter((p) => t >= p.op.s && t < p.op.e).map((p) => p.op.id)
      const now = under.length > 0 ? under[0] : null
      if (now !== inside) { inside = now; if (now !== null) setCurrentProposal(now) }
    })
  }, [clk, placed])
  const seek = useCallback((t: number, play = false) => {
    seekTo(t, play)
    const under = placed.find((p) => t >= p.op.s && t < p.op.e)
    if (under !== undefined) setCurrentProposal(under.op.id)
  }, [seekTo, placed])
  // A sentence chip of the timeline selects its words: the script shows them, so the Script tab opens.
  const pick = useCallback((s: Sel) => { setSel(s); setTab("script") }, [])
  const goProposal = useCallback((by: 1 | -1) => {
    if (placed.length === 0) return
    const at = placed.findIndex((p) => p.op.id === pickedProposal)
    // With no proposal chosen yet, the next one is the first and the previous one is the last.
    const to = placed[at < 0 ? (by === 1 ? 0 : placed.length - 1) : (at + by + placed.length) % placed.length]
    setCurrentProposal(to.op.id)
    setTab("script")
    seekTo(to.op.s)
  }, [placed, pickedProposal, seekTo])
  const review = useMemo(() => ({ current: currentProposal, go: goProposal }), [currentProposal, goProposal])
  const toggle = useCallback(() => { const v = videoRef.current; if (v) { if (v.paused) v.play(); else v.pause() } }, [])
  const [rate, setRate] = useState<Speed>(1)
  // The key L: play. When the video plays already, the speed goes one step up, and stays at the last step.
  const playFaster = useCallback(() => {
    const v = videoRef.current
    if (v === null) toast("The preview is not ready yet.")
    else if (v.paused) v.play()
    else setRate(SPEEDS[Math.min(SPEEDS.length - 1, SPEEDS.indexOf(rate) + 1)])
  }, [rate])
  // The key F and the Fullscreen button: the preview fills the screen (the Fullscreen API), and the same act leaves it.
  const fullscreen = useCallback(() => {
    const said = (e: unknown) => { toast.error("Fullscreen: " + (e instanceof Error ? e.message : String(e))) }
    const stage = document.querySelector("[data-canvas-stage]")
    if (document.fullscreenElement !== null) document.exitFullscreen().catch(said)
    else if (stage === null) toast("The preview is not ready yet.")
    else stage.requestFullscreen().catch(said)
  }, [])

  const cutSel = useCallback(() => {
    if (!sel || !st) return
    // The tool takes the index of each word in the whole video: in a clip that is not the place in the page's list.
    const idx = Array.from({ length: sel.to - sel.from + 1 }, (_, k) => st.words[sel.from + k].i)
    // The length of the cut is the server's: the render moves each edge of a cut out of spoken words (its "real").
    hist.add("the cut at " + clock(st.words[sel.from].s, true), "cut_by_transcript", { project_id: projectId, word_indices: idx, note: "Cut in the editor: \u201c" + st.words.slice(sel.from, sel.to + 1).map((w) => w.text).join(" ").slice(0, 60) + "\u201d" })
      .then((r) => { setSel(null); if (r.added > 0) toast("Cut " + r.seconds.toFixed(1) + " s.", { action: { label: "Undo", onClick: () => { hist.undo() } } }); else toast("Those words are cut already.") })
      .catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  }, [sel, st, hist.add, hist.undo, projectId]) // eslint-disable-line react-hooks/exhaustive-deps

  const shows = (e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)) }
  // The review of one proposal. After the act the review goes on to the next proposal, when one is left.
  // The proposals with an accept or a decline on its way. A proposal stays in the page until the new state
  // arrives: from the act until then its label is busy, and a second key or click on it does nothing.
  const [reviewing, setReviewing] = useState<string[]>([])
  const reviewOne = useCallback((op: ProposedOp, act: "accept" | "decline") => {
    if (reviewing.includes(op.id)) return
    setReviewing((ids) => [...ids, op.id])
    const ended = () => setReviewing((ids) => ids.filter((id) => id !== op.id))
    const next = proposalAfter(placed, op)
    const goOn = () => { if (next !== "none") { setCurrentProposal(next.op.id); seekTo(next.op.s) } }
    if (act === "accept") hist.accept("Accepted the cut “" + op.reason + "”", [op]).then(() => { toast("Cut. ⌘Z brings the words back."); goOn() }).catch(shows).finally(ended)
    else hist.decline([op]).then(() => { toast("Declined: the words stay. Undo cannot bring a proposal back."); goOn() }).catch(shows).finally(ended)
  }, [placed, reviewing, hist.accept, hist.decline, seekTo]) // eslint-disable-line react-hooks/exhaustive-deps
  const scriptReview = useMemo(() => ({ current: currentProposal, busy: reviewing, pick: (id: string) => setCurrentProposal(id), accept: (op: ProposedOp) => reviewOne(op, "accept"), decline: (op: ProposedOp) => reviewOne(op, "decline") }), [currentProposal, reviewing, reviewOne])
  // The current proposal as a list of none or one, for the keys A and D.
  const current = placed.filter((p) => p.op.id === currentProposal)
  // The timeline edits. Each is one history entry, and the tool's refusal shows as its own sentence.
  const cutRange = useCallback(() => {
    if (range === null) return
    const ms = { start_ms: Math.round(range.from_s * 1000), end_ms: Math.round(range.to_s * 1000) }
    hist.add("Cut " + clock(range.from_s, true) + " to " + clock(range.to_s, true), "cut", { project_id: projectId, ranges: [ms], timeline: "master", note: "Cut on the timeline in the editor" })
      .then((r) => { setRange(null); toast(r.added === 0 ? "That range is cut already." : r.note === "" ? "Cut " + r.seconds.toFixed(1) + " s." : "Cut " + r.seconds.toFixed(1) + " s. " + r.note + ".") })
      .catch(shows)
  }, [range, hist.add, projectId, setRange]) // eslint-disable-line react-hooks/exhaustive-deps
  const split = useCallback(() => {
    const t = clk.get()
    hist.add("Split at " + clock(t, true), "split", { project_id: projectId, at_ms: Math.round(t * 1000), timeline: "master", note: "Split in the editor" })
      .then((r) => toast(r.added === 0 ? "A split is there already." : "Split at " + clock(t, true) + ". Click a part on the ruler to select it."))
      .catch(shows)
  }, [clk, hist.add, projectId]) // eslint-disable-line react-hooks/exhaustive-deps
  const removeSplit = useCallback((op: SplitOp) => { hist.remove("the removal of the split at " + clock(op.at, true), [op]).catch(shows) }, [hist.remove]) // eslint-disable-line react-hooks/exhaustive-deps
  // The live layer (Live.tsx): the comments, and the other parts of the work with the agent on this page.
  const live = useLive({ host, projectId, st, sel, range, clk, hist, act: p.act, seek, videoRef, panel: panel ?? tab, cutSel, cutRange, cuts: d ? d.cuts : [], fresh: p.fresh, tab, setTab })
  // The timed parts (Parts.tsx): a zoom, a blur, a highlight and a text. One selection at a time: a selected part
  // drops the selected words and the selected range, and opens its panel. Words or a range drop the selected part.
  const onPart = useCallback((o: TimedOp) => { setSelState(null); setRangeState(null); setPanel(o.kind === "text" ? "overlay" : "effect") }, [setPanel])
  const parts = useParts({ host, projectId, st, hist, clk, seek, onSelect: onPart })
  const dropPart = parts.select
  useEffect(() => { if (sel !== null || range !== null) dropPart(null) }, [sel, range, dropPart])
  const cutOps = st ? st.ops.filter((o) => o.kind === "cut") : []
  // Reset all cuts asks one time. With no cut in the project there is nothing to ask.
  const askReset = () => { if (cutOps.length === 0) toast("This video has no cut."); else setResetOpen(true) }
  const resetCuts = () => {
    setResetOpen(false)
    hist.remove("Reset all cuts", cutOps).then((r) => toast(r.removed + (r.removed === 1 ? " cut is" : " cuts are") + " back in the video. Press ⌘Z to cut again.")).catch(shows)
  }

  // The crop mode: the frame shows the whole picture with a box on it. Enter applies the box, Escape leaves the mode.
  const startCrop = useCallback(() => {
    if (!st) return
    const now = latestOf(st.ops, "crop")
    // A project with no crop op shows the whole picture, so the box starts on all of it.
    setCrop(now === null ? WHOLE : { x: now.x, y: now.y, w: now.w, h: now.h })
  }, [st])
  const sendCrop = useCallback((label: string, b: CropBox) => {
    const r = (v: number) => Math.round(v * 1000) / 1000
    hist.set(label, "crop", { x: r(b.x), y: r(b.y), w: r(b.w), h: r(b.h), note: "Set in the editor" })
      .then(() => setCrop(null))
      .catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  }, [hist.set]) // eslint-disable-line react-hooks/exhaustive-deps
  const applyCrop = useCallback(() => { if (crop !== null) sendCrop("Crop to " + Math.round(crop.w * 100) + " % × " + Math.round(crop.h * 100) + " %", crop) }, [crop, sendCrop])
  const resetCrop = useCallback(() => sendCrop("Crop reset", WHOLE), [sendCrop])

  // Keys: Space plays, Delete cuts the selection, Enter applies the crop, Cmd+Z undoes and Cmd+Shift+Z or Cmd+Y redoes
  // an edit of this page session. Escape leaves one mode for each press, the top one first: an open menu or dialog
  // (the kit closes it), the crop mode, the selection, the open panel.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && e.target.closest("input, textarea, [contenteditable=true]")
      if (typing) return
      // An open menu or dialog takes the keys. One that closes (the kit marks it data-closed until it is gone) does not.
      const layered = document.querySelector('[role="menu"]:not([data-closed]), [role="dialog"]:not([data-closed]), [role="alertdialog"]:not([data-closed])') !== null
      if (layered) return
      const plain = !e.metaKey && !e.ctrlKey && !e.altKey
      const key = e.key.toLowerCase()
      // The arrow keys belong to a control that moves with them (a group of choices, a tab, a crop corner).
      const ownsArrows = e.target instanceof HTMLElement && e.target.closest("[role=group] button, [role=radiogroup] button, [role=tab], [role=radio], [data-crop-handle]") !== null
      if (e.key === " ") { e.preventDefault(); toggle() }
      // With a part selected, the arrow keys move its box, its point or its text: 1 % of the picture, 10 % with Shift.
      else if (plain && !ownsArrows && parts.selected !== null && (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === "ArrowUp" || e.key === "ArrowDown")) {
        e.preventDefault()
        const by = e.shiftKey ? 0.1 : 0.01
        parts.nudge(e.key === "ArrowLeft" ? -by : e.key === "ArrowRight" ? by : 0, e.key === "ArrowUp" ? -by : e.key === "ArrowDown" ? by : 0)
      }
      else if (plain && !ownsArrows && (e.key === "ArrowLeft" || e.key === "ArrowRight")) { e.preventDefault(); seek(clk.get() + (e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? 5 : 1)) }
      else if (plain && key === "j") { e.preventDefault(); seek(clk.get() - 5) }
      else if (plain && key === "k") { e.preventDefault(); toggle() }
      else if (plain && key === "l") { e.preventDefault(); playFaster() }
      else if (plain && !e.shiftKey && key === "c") { e.preventDefault(); live.comment() }
      else if (plain && e.shiftKey && key === "f") { e.preventDefault(); live.way.toggle() }
      else if (plain && key === "f") { e.preventDefault(); fullscreen() }
      // Home and End go to the first and the last moment of the visible range (the part of a clip, or the video).
      else if (plain && e.key === "Home") { e.preventDefault(); seek(rangeLo) }
      else if (plain && e.key === "End") { e.preventDefault(); seek(rangeHi) }
      // A and D act on the current proposal of the review. With no current proposal the keys do nothing.
      else if (plain && key === "a" && current.length === 1) { e.preventDefault(); reviewOne(current[0].op, "accept") }
      else if (plain && key === "d" && current.length === 1) { e.preventDefault(); reviewOne(current[0].op, "decline") }
      else if (e.key === "Enter" && crop !== null) { e.preventDefault(); applyCrop() }
      // Enter on exactly one selected word opens its fix field. Enter on a focused control stays that control's own.
      else if (e.key === "Enter" && sel !== null && sel.from === sel.to && !(e.target instanceof HTMLElement && e.target.closest("button, a, [role=tab], [role=slider]"))) { e.preventDefault(); setFixing(sel.from) }
      else if ((e.key === "Backspace" || e.key === "Delete") && parts.selected !== null) { e.preventDefault(); parts.remove(parts.selected) }
      else if ((e.key === "Backspace" || e.key === "Delete") && range !== null) { e.preventDefault(); live.cutRange() }
      else if ((e.key === "Backspace" || e.key === "Delete") && sel) { e.preventDefault(); live.cutSel() }
      else if (e.key === "Escape") { if (crop !== null) setCrop(null); else if (parts.selected !== null) parts.select(null); else if (range !== null) setRange(null); else if (sel) setSel(null); else if (live.way.on) live.way.stop(); else if (panel !== null) setPanel(null) }
      else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") { e.preventDefault(); if (e.shiftKey) hist.redo(); else hist.undo() }
      else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "y") { e.preventDefault(); hist.redo() }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [toggle, sel, cutSel, hist.undo, hist.redo, panel, setPanel, crop, applyCrop, range, cutRange, setRange, setSel, seek, clk, playFaster, fullscreen, current, reviewOne, live.comment, live.cutSel, live.cutRange, live.way.on, live.way.toggle, live.way.stop, parts.selected, parts.select, parts.remove, parts.nudge])

  // The plan stops reading as work when its time runs out, with no new state needed to say so.
  const wakeAt = st ? ((ps) => (ps.k === "live" ? ps.until : 0))(planStatus(st.plan, Date.now())) : 0
  useEffect(() => {
    if (wakeAt === 0) return
    const id = window.setTimeout(() => setPlanTick((n) => n + 1), wakeAt - Date.now() + 50)
    return () => clearTimeout(id)
  }, [wakeAt])

  if (p.loaded.status === "failed") return (
    <div className="flex flex-col items-start gap-3 p-6">
      <p role="alert" className="text-sm text-destructive">The project could not open: {p.loaded.reason}</p>
      <div className="flex gap-2"><Button size="sm" onClick={p.load}>Try again</Button><Button size="sm" variant="ghost" onClick={back}>All videos</Button></div>
    </div>
  )
  if (!st || !d) return (
    <div className="flex h-dvh flex-col"><TitleBar title="Opening…" status="" back={back} />
      <div className="flex flex-1"><div className="flex flex-1 items-center justify-center bg-[var(--vs-canvas)]"><Skeleton className="h-[520px] w-[292px] rounded-xl" /></div><div className="w-[400px] space-y-3 border-l bg-card p-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-16" />)}</div></div></div>
  )

  const pipe = got(st.pipeline) ?? []
  const failed = pipe.find((s) => s.status === "failed")
  // A background step (the full-quality copy) does not hold the editor: the person edits on the preview meanwhile.
  const working = !failed && pipe.some((s) => (s.status === "working" || s.status === "pending") && !s.background)
  const behind = failed ? undefined : pipe.find((s) => s.background && (s.status === "working" || s.status === "pending"))
  // The ops of the agent that wear their mark (Live.tsx): for 30 s, and until the person saw them.
  const fresh = live.marks
  const ps = planStatus(st.plan, Date.now())
  const total = visibleLength(st, d.cuts)
  // The clip that this project is, or null for a whole video (and for a clip field that could not be read).
  const clip = st.clip === null || st.clip instanceof Unread ? null : st.clip
  // The words of the selected time range: a word belongs to a range when its start lies in the range.
  const wordsInRange = range === null ? [] : st.words.flatMap((w, k) => (w.s >= range.from_s && w.s < range.to_s ? [k] : []))
  // The count on the Edits tab: a proposed cut is no edit until the person accepts it.
  const editCount = editsOf(st).length
  const web = st.web instanceof Unread || st.web === null ? null : st.web
  const thumb = web ? web.origin + "/media/" + encodeURIComponent(mediaId) + "/thumb.jpg?token=" + encodeURIComponent(web.token) : ""
  const prepared = pipe.some((s) => s.id === "prepare" && s.status === "done") || !pipe.length

  return (
    <div className="flex h-dvh flex-col bg-background">
      <TitleBar title={st.name} status={failed ? "Stopped" : working ? "Getting it ready" : behind ? "Saved · making the full-quality copy " + Math.round(behind.progress * 100) + " %" : "Saved"} tone={failed ? "stopped" : working ? "working" : "ok"} back={back} steps={hist}
        origin={clip === null ? null : (
          <span data-clip-of="" className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
            {/* The name of the parent arrives with its state. Until then the header says that this is a clip. */}
            <span>{parent.k === "ready" ? "Clip of " + parent.name : "Clip"}</span>
            <Button size="sm" variant="outline" className="h-6 px-2 text-xs" onClick={() => open(clip.of, clip.start)}>Full video</Button>
            <DropdownMenu>
              <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Clip actions" />}><EllipsisIcon /></DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="w-44">
                <DropdownMenuItem variant="destructive" onClick={() => setDeleting(true)}><Trash2Icon />Delete this clip</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </span>
        )}>
        {/* The clips of this video. A clip has no clips of its own, so its header has no such control. */}
        {st.clip === null ? <ClipsControl host={host} projectId={projectId} web={web} stamp={clipStamp} open={open} /> : null}
        <ProvidersButton host={host} onOpen={() => setProviders(true)} compact />
        <Tooltip>
          <TooltipTrigger render={<Button variant="ghost" size="sm" onClick={() => host.ask("About the Video Studio project \u201c" + st.name + "\u201d (project_id " + projectId + "): ")} />}><MessageSquareIcon />Ask Claude</TooltipTrigger>
          <TooltipContent>{host.canAsk() ? "Start a message to Claude about this video" : "Copy a request about this video, to paste in your chat with Claude"}</TooltipContent>
        </Tooltip>
        <LiveBar live={live} show={() => setTab("edits")} />
        <Tooltip>
          <TooltipTrigger render={<Button size="sm" disabled={working || !!failed} onClick={() => setExporting(true)} />}>Export</TooltipTrigger>
          <TooltipContent>Export a video or podcast audio</TooltipContent>
        </Tooltip>
      </TitleBar>
      <div className="flex min-h-0 flex-1">
        <Rail open={panel} setOpen={setPanel} />
        {panel !== null ? <ToolPanel id={panel} close={() => setPanel(null)} host={host} projectId={projectId} st={st} d={d} hist={hist} review={review} seek={seek} parts={parts} /> : null}
        <div className="relative flex min-w-0 flex-1 items-center justify-center bg-[var(--vs-canvas)] p-6">
          {failed ? (
            <div role="alert" className="flex w-[420px] flex-col gap-2.5 rounded-2xl border bg-card p-6">
              <AlertTriangleIcon className="size-5 text-destructive" aria-hidden="true" />
              <strong className="text-[15px] font-semibold">The import stopped</strong>
              <p className="text-[13.5px] leading-5 text-muted-foreground">{failed.detail}</p>
              <div className="mt-1.5 flex gap-2"><Button onClick={back}>Choose another file</Button><Button variant="outline" onClick={() => host.ask("The Video Studio import of \u201c" + st.name + "\u201d stopped: " + failed.detail + ". What can I do?")}>Ask Claude</Button></div>
            </div>
          ) : st.preview && src ? (
            <div className="flex size-full min-h-0 flex-col items-center gap-3">
              <CanvasFrame st={st} d={d} clk={clk} editsOn={editsOn} videoRef={videoRef} src={src} crop={crop} setCrop={setCrop} parts={parts} />
              <CanvasBar st={st} hist={hist} crop={crop} startCrop={startCrop} applyCrop={applyCrop} resetCrop={resetCrop} cancelCrop={() => setCrop(null)} openStyle={() => setPanel("style")} fullscreen={fullscreen} />
            </div>
          ) : (
            <div className="relative flex h-[min(100%,560px)] aspect-[9/16] items-center justify-center overflow-hidden rounded-xl bg-muted">
              {prepared && thumb ? <img src={thumb} alt="" className="absolute inset-0 size-full scale-110 object-cover opacity-60 blur-xl" /> : <div className="vs-shimmer absolute inset-0" />}
              <div className="absolute inset-0 bg-black/35" aria-hidden="true" />
              <div className="relative flex flex-col items-center gap-2 text-center">
                <span className="size-10 animate-spin rounded-full border-[3px] border-white/50 border-t-white" aria-hidden="true" />
                <strong className="text-sm font-semibold text-white drop-shadow">Getting it ready</strong>
                <span className="text-xs text-white/85 drop-shadow">{pipe.find((s) => s.status === "working")?.label ?? "Starting"}</span>
              </div>
            </div>
          )}
        </div>
        <aside className="flex w-[400px] shrink-0 flex-col border-l bg-card">
          {working || failed ? (
            <><div className="px-4 pt-4 pb-2 text-[13px] font-semibold">Steps</div><Steps steps={pipe} />
              {working ? <p className="mt-auto p-4 text-[12.5px] leading-[18px] text-muted-foreground">You can name the speakers and start cutting as soon as the words arrive.</p> : null}</>
          ) : (
            <Tabs value={tab} onValueChange={(v) => setTab(String(v))} className="flex min-h-0 flex-1 flex-col gap-0">
              <TabsList variant="line" className="h-10 w-full justify-start gap-1 rounded-none border-b px-3">
                <TabsTrigger value="script" className="flex-none">Script</TabsTrigger>
                <TabsTrigger value="edits" className="flex-none">Edits {editCount > 0 ? <span className="ml-1 text-muted-foreground">{editCount}</span> : null}</TabsTrigger>
                <TabsTrigger value="comments" className="flex-none">Comments {live.comments.open.length > 0 ? <span className="ml-1 text-muted-foreground">{live.comments.open.length}</span> : null}</TabsTrigger>
              </TabsList>
              <TabsContent value="comments" className="min-h-0 flex-1 overflow-auto"><CommentsList c={live.comments} /></TabsContent>
              <TabsContent value="script" className="min-h-0 flex-1"><Script host={host} projectId={projectId} st={st} d={d} clk={clk} sel={sel} setSel={setSel} seek={seek} act={p.act} hist={hist} cutSel={live.cutSel} fresh={fresh} fixing={fixing} setFixing={setFixing} askReset={askReset} review={scriptReview} makeClip={st.clip === null ? { k: "offered", open: (from, to) => setMaking({ from, to }) } : { k: "in a clip" }} live={live.script} doubts={p.loaded.status === "ready" ? p.loaded.doubts : []} /></TabsContent>
              <TabsContent value="edits" className="min-h-0 flex-1 overflow-auto">{ps.k === "live" || ps.k === "last" ? <AgentPlan agent="Claude" live={ps.k === "live"} items={ps.items.map((x, k) => ({ id: String(k), label: x.label, note: x.note, state: x.state }))} />
                : ps.k === "unread" ? <p role="alert" className="px-4 pt-3 text-xs text-destructive">Claude's plan could not be read: {ps.reason}</p> : null}<Edits host={host} projectId={projectId} st={st} hist={hist} fresh={fresh} seek={seek} /></TabsContent>
            </Tabs>
          )}
        </aside>
      </div>
      {st.preview && !working ? (
        <Timeline st={st} d={d} clk={clk} editsOn={editsOn} setEditsOn={setEditsOn} seek={seek} toggle={toggle} videoRef={videoRef} web={web} projectId={mediaId} sel={sel} setSel={pick} fresh={fresh} total={total}
          marks={live.timeline} tracks={chipTracks(parts, { effects: panel === "effect", text: panel === "overlay" })}
          barTools={panel === "effect" ? <Button variant="outline" size="sm" onClick={parts.addZoom}><ZoomInIcon />Add zoom</Button> : panel === "overlay" ? <Button variant="outline" size="sm" onClick={() => parts.addText("title")}><TypeIcon />Add text</Button> : null}
          rangeTools={range === null ? null : <>{st.clip !== null ? null
            : wordsInRange.length === 0 ? <Button size="sm" variant="ghost" disabled aria-label="Make a clip: no word starts in this range" title="No word starts in this range, so no clip can be made from it.">Make a clip</Button>
            : <Button size="sm" variant="ghost" onClick={() => setMaking({ from: wordsInRange[0], to: wordsInRange[wordsInRange.length - 1] })}><ClapperboardIcon />Make a clip</Button>}<Button size="sm" variant="ghost" onClick={live.comment}><MessageSquarePlusIcon />Comment <Kbd>C</Kbd></Button><Button size="sm" variant="ghost" onClick={() => host.ask(partRequest(st, projectId, range.from_s, range.to_s, st.words.filter((w) => w.s >= range.from_s && w.e <= range.to_s)))}><SparklesIcon />Ask Claude</Button></>}
          range={range} setRange={setRange} cutRange={live.cutRange} split={split} removeSplit={removeSplit} askReset={askReset} rate={rate} setRate={setRate} />
      ) : (
        <section aria-label="Timeline" className="h-[178px] shrink-0 border-t bg-card px-5 py-3">
          <p className="flex h-10 items-center text-[12.5px] text-muted-foreground">The timeline appears when the video is prepared.</p>
          <div className="vs-shimmer mt-6 h-10 rounded-md" /><div className="vs-shimmer mt-2 h-11 rounded-md" />
        </section>
      )}
      {/* Delete this clip asks one time. delete_project takes the name of the project as its confirm. After it the
          page shows the full video, at the place where the clip was. */}
      <AlertDialog open={deleting} onOpenChange={setDeleting}>
        <AlertDialogContent size="sm">
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this clip?</AlertDialogTitle>
            <AlertDialogDescription>“{st.name}” goes, with its edits and its exports. The full video does not change. This has no undo.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => { setDeleting(false); if (clip !== null) host.call("delete_project", { project_id: projectId, confirm_name: st.name }).then(() => { toast("The clip is deleted."); open(clip.of, clip.start) }).catch(shows) }}>Delete this clip</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      {making !== null ? <MakeClipDialog host={host} projectId={projectId} st={st} from={making.from} to={making.to} close={() => setMaking(null)} open={open} made={() => setClipStamp((n) => n + 1)} /> : null}
      {exporting ? <ExportDialog host={host} projectId={projectId} st={st} d={d} jobsTick={p.jobsTick} close={() => setExporting(false)} refresh={p.refresh} /> : null}
      {providers ? <ProvidersDialog host={host} close={() => setProviders(false)} /> : null}
      <AlertDialog open={resetOpen} onOpenChange={setResetOpen}>
        <AlertDialogContent size="sm">
          <AlertDialogHeader>
            <AlertDialogTitle>Reset all cuts?</AlertDialogTitle>
            <AlertDialogDescription>{cutOps.length === 1 ? "The 1 cut of this video comes back." : "The " + cutOps.length + " cuts of this video come back."} ⌘Z cuts them again.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter><AlertDialogCancel>Cancel</AlertDialogCancel><AlertDialogAction onClick={resetCuts}>Reset all cuts</AlertDialogAction></AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      <span className="sr-only" aria-live="polite">{clock(total)} after edits</span>
      {live.layer}
      <KeyMap title="Video Studio keys" keys={[
        { group: "Play", keys: ["Space"], does: "Play or pause" },
        { group: "Play", keys: ["K"], does: "Play or pause, the second key" },
        { group: "Play", keys: ["L"], does: "Play, then faster with each press" },
        { group: "Play", keys: ["J"], does: "Back 5 s" },
        { group: "Play", keys: ["←", "→"], does: "Back or forward 1 s" },
        { group: "Play", keys: ["⇧", "←", "→"], does: "Back or forward 5 s" },
        { group: "Play", keys: ["Double-click"], does: "Play from a word" },
        { group: "Edit", keys: ["⌫"], does: "Cut the selection" },
        { group: "Edit", keys: ["↵"], does: "Fix the one selected word, or apply the crop" },
        { group: "Edit", keys: ["↑", "↓", "←", "→"], does: "Move the selected part on the picture by 1 %" },
        { group: "Edit", keys: ["⇧", "↑", "↓", "←", "→"], does: "Move the selected part by 10 %" },
        { group: "Edit", keys: ["⌫"], does: "Delete the selected part" },
        { group: "Edit", keys: ["⌘", "Z"], does: "Undo your last edit in this page" },
        { group: "Edit", keys: ["⇧", "⌘", "Z"], does: "Redo" },
        { group: "Edit", keys: ["⌘", "Y"], does: "Redo, the second key" },
        { group: "Select", keys: ["Drag"], does: "Select words in the script" },
        { group: "Select", keys: ["Shift", "Click"], does: "Extend the selection" },
        { group: "Select", keys: ["Drag on the timeline"], does: "Select a time range" },
        { group: "Select", keys: ["Click a chip"], does: "Select a zoom, a blur, a highlight or a text on the timeline" },
        { group: "Select", keys: ["Esc"], does: "Clear the selection, then stop Follow, then close the open panel" },
        { group: "Claude", keys: ["C"], does: "Comment on the selection, or on the moment at the playhead" },
        { group: "Claude", keys: ["⌘", "↵"], does: "Send the comment or the reply" },
        { group: "Claude", keys: ["⇧", "F"], does: "Follow Claude: the view goes to each new change" },
        { group: "View", keys: ["F"], does: "Fullscreen preview, and back" },
        { group: "View", keys: ["⌘", "F"], does: "Find a phrase or a time in the script" },
        { group: "View", keys: ["↵"], does: "Next match, in the find field" },
        { group: "View", keys: ["⇧", "↵"], does: "Previous match, in the find field" },
        { group: "View", keys: ["?"], does: "This list" },
      ]} />
    </div>
  )
}
