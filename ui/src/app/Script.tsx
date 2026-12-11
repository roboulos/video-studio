// The script: the transcript, one paragraph for each sentence, with the speaker's name on the first sentence of each
// turn. The sentences come from the server (State.sentences). Drag across words (or Shift+click) to select, Delete to cut, and the word
// being played follows the video. A speaker's name opens a small form to name them, with their first words.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { ChevronDownIcon, ChevronUpIcon, ClapperboardIcon, CopyIcon, EllipsisIcon, MessageSquarePlusIcon, PencilIcon, PlayIcon, RotateCcwIcon, ScissorsIcon, SearchIcon, SparklesIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Kbd } from "@/components/ui/kbd"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { Host } from "../host"
import { type State, type Voice, Unread, clock, cutAt, findAt, findPhrase, findQuery, parseClock, partRequest } from "../model"
import type { Derived, Sel } from "./Editor"
import type { History } from "./history"
import type { Clock } from "./project"
import { ProposalLabel, type ScriptReview, paragraphParts } from "./Proposals"
import type { ScriptLive } from "./Live"
import { WordField, saveWordFix } from "./WordFix"
import { CheckWordsButton, CheckWordsPanel } from "./CheckWords"
import type { Doubt } from "./project"

type Props = { host: Host; projectId: string; st: State; d: Derived; clk: Clock; sel: Sel; setSel: (s: Sel) => void; seek: (t: number, play?: boolean) => void; act: (fn: () => Promise<unknown>) => Promise<void>; hist: History; cutSel: () => void; fresh: string[]
  /** The index of the word that has its fix field open, or null. */
  fixing: number | null; setFixing: (k: number | null) => void
  /** Ask before all cuts go: the same act as in the timeline menu. */
  askReset: () => void
  review: ScriptReview
  /** "Make a clip" of the selection toolbar: offered in a whole video, with the act that opens its dialog for the
   *  first and the last selected word. A clip makes no clip, so there the button is absent. */
  makeClip: { k: "offered"; open: (from: number, to: number) => void } | { k: "in a clip" }
  /** The marks of the live layer (Live.tsx): a comment on words, and the Comment button of the selection. */
  live: ScriptLive
  /** The doubtful words of the part (editor_state.doubtful): each has a dotted mark, and Check words walks them. */
  doubts: Doubt[] }

function NameSpeaker({ host, projectId, v, quote, act }: { host: Host; projectId: string; v: Voice; quote: string; act: Props["act"] }) {
  const [open, setOpen] = useState(false)
  const [name, setName] = useState(v.name)
  const save = () => {
    const n = name.trim()
    if (!n) return
    act(() => host.call("name_speaker", { project_id: projectId, speaker: v.key, name: n })).then(() => { setOpen(false); toast(n + " is named.") }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  }
  return (
    <Popover open={open} onOpenChange={(o) => { setOpen(o); if (o) setName(v.name) }}>
      <PopoverTrigger render={<button type="button" className="rounded px-0.5 text-left text-xs font-semibold hover:underline" style={{ color: v.color }} />}>{v.name}</PopoverTrigger>
      <PopoverContent className="w-[300px]" align="start">
        <form className="flex flex-col gap-2.5" onSubmit={(e) => { e.preventDefault(); save() }}>
          <strong className="text-[13px] font-semibold">Who is this?</strong>
          <p className="text-[13px] leading-[19px] text-muted-foreground">{"\u201c" + quote + "\u201d"}</p>
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} aria-label="Speaker name" onFocus={(e) => e.target.select()} />
          <div className="flex justify-end gap-1.5"><Button type="button" variant="ghost" size="sm" onClick={() => setOpen(false)}>Cancel</Button><Button type="submit" size="sm">Save <Kbd>↵</Kbd></Button></div>
        </form>
      </PopoverContent>
    </Popover>
  )
}

/** The script as other parts of the page reach it while it is open: bring a word into view (its sentence is drawn
 *  first when it is far from the view). null: the Script tab is not open. */
export const scriptView: { toWord: ((k: number, block: ScrollLogicalPosition) => void) | null } = { toWord: null }
/** The letters of one line of a sentence in the script column, for the height of a sentence that was not drawn yet. */
const LETTERS_A_LINE = 34

export function Script({ host, projectId, st, d, clk, sel, setSel, seek, act, hist, cutSel, fresh, fixing, setFixing, askReset, review, live, makeClip, doubts }: Props) {
  const doubtful = useMemo(() => new Set(doubts.map((x) => x.i)), [doubts])
  const [checking, setChecking] = useState(false)
  // The label of each proposal, by the id of the proposal. The current proposal comes into view when it changes.
  const labelEls = useRef(new Map<string, HTMLElement>())
  useEffect(() => {
    // The sentence of the current proposal can be far from the view and not drawn: the jump draws it first.
    const now = d.proposals.placed.find((p) => p.op.id === review.current)
    if (now !== undefined) toWord(now.from, "nearest")
    for (const [id, el] of labelEls.current) if (id === review.current) { follow.current.until = Date.now() + 4000; el.scrollIntoView({ block: "nearest" }) }
  }, [review.current]) // eslint-disable-line react-hooks/exhaustive-deps
  /** Save the fix of one word through fix_words, as one history entry. The tool's refusal shows as its sentence. */
  const fixWord = (k: number, text: string) => {
    saveWordFix(hist, projectId, st, k, text).then(() => setFixing(null)).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  }
  const wordEls = useRef<(HTMLSpanElement | null)[]>([])
  const box = useRef<HTMLDivElement>(null)
  const [query, setQuery] = useState("")
  const [finding, setFinding] = useState(false)
  const findRef = useRef<HTMLInputElement>(null)
  const drag = useRef<{ anchor: number } | null>(null)
  // True while the pointer drags a selection over the words. The selection toolbar waits for the end of the drag:
  // near the top of the script it stands under the first word, and it would cover the words that the drag goes to.
  const [dragging, setDragging] = useState(false)
  const follow = useRef({ on: true, until: 0 })

  const turns = useMemo(() => {
    const out: { spk: number; start: number; words: number[] }[] = []
    st.words.forEach((w, k) => { const last = out[out.length - 1]; if (last && last.spk === w.spk) last.words.push(k); else out.push({ spk: w.spk, start: w.s, words: [k] }) })
    return out
  }, [st.words])
  // The paragraphs: the server's sentences. first marks the first sentence of a speaker turn, which shows the name.
  // With no sentences from the server (none sent, or not readable), a paragraph is a speaker turn, and a line says why.
  const paras = useMemo(() => {
    const groups: [number, number][] = st.sentences === null || st.sentences instanceof Unread ? turns.map((t) => [t.words[0], t.words[t.words.length - 1]]) : st.sentences
    return groups.map(([from, to], n) => ({ from, to, spk: st.words[from].spk, start: st.words[from].s, first: n === 0 || st.words[groups[n - 1][0]].spk !== st.words[from].spk }))
  }, [st.sentences, st.words, turns])

  // A long script (R7-12): only the sentences near the view draw their words. A sentence far from the view keeps
  // its height (the height that was measured when it was drawn, else a height from its letters) and has no word
  // span. "Near" is within 1.5 heights of the view, above or below: one IntersectionObserver of the browser says it.
  const rowEls = useRef<(HTMLDivElement | null)[]>([])
  const heights = useRef<number[]>([])
  const [near, setNear] = useState<Set<number>>(() => new Set())
  // The sentence that a jump draws first (a find, a seek to a sentence, Show and Follow), and the jump that waits
  // for that draw.
  const [forced, setForced] = useState<{ row: number; n: number }>({ row: -1, n: 0 })
  const jump = useRef<{ k: number; block: ScrollLogicalPosition } | null>(null)
  const rowOf = useCallback((k: number) => findAt(paras, k, (p) => p.from), [paras])
  /** Bring a word into view. Its sentence is drawn first when it is far from the view. */
  const toWord = useCallback((k: number, block: ScrollLogicalPosition) => {
    const row = rowOf(k)
    if (row < 0) return
    follow.current.until = Date.now() + 4000
    jump.current = { k, block }
    setForced((f) => ({ row, n: f.n + 1 }))
  }, [rowOf])
  useLayoutEffect(() => {
    const j = jump.current
    if (j === null) return
    jump.current = null
    const el = wordEls.current[j.k] ?? rowEls.current[rowOf(j.k)]
    if (el) el.scrollIntoView({ block: j.block })
  }, [forced, rowOf])
  useEffect(() => {
    let root: HTMLElement | null = box.current === null ? null : box.current.parentElement
    while (root !== null && getComputedStyle(root).overflowY === "visible") root = root.parentElement
    const seen = new IntersectionObserver((entries) => {
      setNear((old) => {
        const next = new Set(old)
        for (const e of entries) { const n = Number((e.target as HTMLElement).dataset.row); if (e.isIntersecting) next.add(n); else next.delete(n) }
        return next
      })
    }, { root, rootMargin: "150% 0px" })
    for (const el of rowEls.current.slice(0, paras.length)) if (el) seen.observe(el)
    return () => seen.disconnect()
  }, [paras.length])
  // Other parts of the page (the live layer) bring a word into view through this, while the script is open.
  useEffect(() => { scriptView.toWord = toWord; return () => { scriptView.toWord = null } }, [toWord])
  const firstQuote = useMemo(() => {
    const m = new Map<number, string>()
    for (const t of turns) if (!m.has(t.spk)) m.set(t.spk, t.words.slice(0, 12).map((k) => st.words[k].text).join(" "))
    return m
  }, [turns, st.words])
  // Find: the query is a time, or a phrase. Each place where the phrase is said is a hit, and one hit is the current one.
  const asked = findQuery(query)
  const isTime = asked.kind === "time"
  const hits = useMemo(() => findPhrase(st.words, isTime ? "" : query), [query, isTime, st.words])
  const [cur, setCur] = useState(0)
  const at = hits.length === 0 ? -1 : Math.min(cur, hits.length - 1)
  const hitWords = useMemo(() => { const m = new Set<number>(); for (const h of hits) for (let k = h.from; k <= h.to; k++) m.add(k); return m }, [hits])
  // A proposed cut has a mark of its own (below), so it is not in the marks of Claude's newest edits.
  const claudeSpans = useMemo(() => st.ops.filter((o) => fresh.includes(o.id) && o.kind !== "prepend" && o.kind !== "proposed"), [st.ops, fresh])
  // For each word of a proposal, the id of that proposal.
  const proposedBy = useMemo(() => { const m = new Map<number, string>(); for (const p of d.proposals.placed) for (let k = p.from; k <= p.to; k++) m.set(k, p.op.id); return m }, [d.proposals])

  // The word being played follows the video, through the DOM, so a long script does not redraw.
  useEffect(() => {
    let last = -1
    return clk.subscribe(() => {
      const t = clk.get()
      const wi = findAt(st.words, t, (w) => w.s)
      const k = wi >= 0 && st.words[wi].e + 0.4 > t ? wi : -1
      if (k === last) return
      if (last >= 0) wordEls.current[last]?.removeAttribute("data-now")
      last = k
      const el = k >= 0 ? wordEls.current[k] : null
      // The played word is in a sentence that is not drawn: the script goes to that sentence, and it draws.
      if (!el) { if (k >= 0 && follow.current.on && Date.now() > follow.current.until) rowEls.current[rowOf(k)]?.scrollIntoView({ block: "nearest", behavior: "smooth" }); return }
      el.setAttribute("data-now", "true")
      if (follow.current.on && Date.now() > follow.current.until) el.scrollIntoView({ block: "nearest", behavior: "smooth" })
    })
  }, [clk, st.words, rowOf])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if ((e.metaKey || e.ctrlKey) && e.key === "f") { e.preventDefault(); setFinding(true); setTimeout(() => findRef.current?.focus(), 0) } }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [])

  // A selection made on the timeline can be out of view here: bring its first word into view.
  const selFrom = sel === null ? -1 : sel.from
  useEffect(() => { if (selFrom >= 0 && !drag.current) toWord(selFrom, "nearest") }, [selFrom]) // eslint-disable-line react-hooks/exhaustive-deps

  const select = useCallback((a: number, b: number) => setSel({ from: Math.min(a, b), to: Math.max(a, b) }), [setSel])
  // Go to a hit: the playhead moves to its first word, and the script shows it.
  const show = (h: { from: number; to: number }) => {
    follow.current.until = Date.now() + 4000
    seek(st.words[h.from].s)
    toWord(h.from, "center")
  }
  // While the person types a phrase, its first hit shows. A time waits for Enter.
  const type = (text: string) => {
    setQuery(text)
    setCur(0)
    const found = findPhrase(st.words, text)
    if (parseClock(text) === null && found.length > 0) show(found[0])
  }
  /** Next (1) or previous (-1) hit, around the ends. The two buttons are off when there is no hit. */
  const stepHit = (by: 1 | -1) => {
    if (hits.length > 0) { const k = (at + by + hits.length) % hits.length; setCur(k); show(hits[k]) }
  }
  /** Open the find field and put the caret in it. The field exists after the next draw. */
  const openFind = () => {
    setFinding(true)
    setTimeout(() => { const field = findRef.current; if (field) field.focus() }, 0)
  }
  /** Close the find field: the query ends, and with it each mark in the script. */
  const closeFind = () => { setFinding(false); type("") }
  /** Enter in the find field: a time moves the playhead there, a phrase goes to its next hit (Shift: the previous). */
  const enter = (back: boolean) => {
    if (asked.kind === "time") seek(asked.t)
    else stepHit(back ? -1 : 1)
  }
  /** Copy the transcript: one sentence a line, with the speaker's name before the first sentence of each turn. */
  const copyTranscript = () => {
    const lines = paras.map((para) => {
      const line = st.words.slice(para.from, para.to + 1).map((w) => w.text).join(" ")
      const v = d.people.get(para.spk)
      return para.first && v !== undefined ? v.name + ": " + line : line
    })
    navigator.clipboard.writeText(lines.join("\n")).then(
      () => { toast("The transcript is copied: " + lines.length + (lines.length === 1 ? " line." : " lines.")) },
      (e: unknown) => { toast.error("The transcript could not be copied: " + (e instanceof Error ? e.message : String(e))) },
    )
  }
  const selLen = sel ?st.words[sel.to].e - st.words[sel.from].s : 0
  const covered = sel ? st.ops.filter((o) => (o.kind === "cut" || o.kind === "cover") && o.s < st.words[sel.to].e && o.e > st.words[sel.from].s) : []
  // Where the first selected word stands in the script box, for the selection toolbar. It is measured after each
  // layout and not during the render: a proposal label that arrives over the word moves the word down, and the
  // place from the layout before would put the toolbar on that label.
  const [selTop, setSelTop] = useState(0)
  useLayoutEffect(() => {
    const host = box.current
    // The sentence of the first selected word, when that sentence is far from the view and draws no word (a long
    // script): the toolbar then stands at the sentence.
    const row = sel === null ? null : rowEls.current[rowOf(sel.from)]
    const far = row !== null && row !== undefined && row.dataset.drawn === "false" ? row : undefined
    const word = sel === null ? undefined : wordEls.current[sel.from] ?? far
    // With no selection no toolbar is drawn. A selected word whose fix field stands in its place is not drawn:
    // the toolbar then keeps its place until the word is back.
    if (host === null || word === undefined || word === null) return
    const top = word.getBoundingClientRect().top - host.getBoundingClientRect().top + host.scrollTop
    if (Math.abs(top - selTop) > 0.5) setSelTop(top)
  })

  if (!st.words.length) return <div className="flex h-full flex-col items-center justify-center gap-1 p-8 text-center"><strong className="text-sm">No script</strong><span className="text-[13px] text-muted-foreground">This video has no words to show. You can still cut it on the timeline.</span></div>

  return (
    <div className="flex h-full min-h-0 flex-col">
      {finding ? (
        <form role="search" className="flex h-10 shrink-0 items-center gap-1 border-b pr-1.5 pl-3" onSubmit={(e) => e.preventDefault()}>
          <SearchIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <Input ref={findRef} value={query} onChange={(e) => type(e.target.value)} placeholder="Find a phrase, or a time like 1:05" className="h-8 border-0 shadow-none focus-visible:ring-0" aria-label="Find"
            onKeyDown={(e) => { if (e.key === "Escape") closeFind(); else if (e.key === "Enter") { e.preventDefault(); enter(e.shiftKey) } }} />
          <span data-find-count="" aria-live="polite" className="shrink-0 px-1 font-mono text-xs whitespace-nowrap text-muted-foreground">{query.trim() === "" || isTime ? "" : at >= 0 ? at + 1 + "/" + hits.length : "No match"}</span>
          <Tooltip><TooltipTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label="Previous match" disabled={hits.length === 0} onClick={() => stepHit(-1)} />}><ChevronUpIcon /></TooltipTrigger><TooltipContent>Previous match · ⇧↵</TooltipContent></Tooltip>
          <Tooltip><TooltipTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label="Next match" disabled={hits.length === 0} onClick={() => stepHit(1)} />}><ChevronDownIcon /></TooltipTrigger><TooltipContent>Next match · ↵</TooltipContent></Tooltip>
          <Button type="button" variant="ghost" size="icon-sm" aria-label="Close find" onClick={closeFind}><XIcon /></Button>
        </form>
      ) : (
        <div className="flex h-10 shrink-0 items-center justify-between border-b pr-1.5 pl-4">
          <span className="text-xs text-muted-foreground">{paras.length} {st.sentences === null || st.sentences instanceof Unread ? "speaker turns" : "sentences"} · {st.words.length} words</span>
          <span className="flex items-center gap-0.5">
            <CheckWordsButton count={doubts.length} open={() => setChecking(true)} />
            <Tooltip><TooltipTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label="Search script" onClick={openFind} />}><SearchIcon /></TooltipTrigger><TooltipContent>Search the script · ⌘F</TooltipContent></Tooltip>
            <DropdownMenu>
              <DropdownMenuTrigger render={<Button type="button" variant="ghost" size="icon-sm" aria-label="More script actions" />}><EllipsisIcon /></DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-48">
                <DropdownMenuItem onClick={copyTranscript}><CopyIcon />Copy transcript</DropdownMenuItem>
                <DropdownMenuItem onClick={askReset}><RotateCcwIcon />Reset all cuts</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </span>
        </div>
      )}
      {checking ? <CheckWordsPanel projectId={projectId} st={st} doubts={doubts} hist={hist} seek={seek} toWord={toWord} close={() => setChecking(false)} /> : null}
      {!d.multiCam && st.naming === "unnamed" ? (
        <div className="flex flex-wrap items-center gap-2 border-b bg-muted/40 px-4 py-2.5 text-[12.5px]">
          <strong className="font-semibold">Who is speaking?</strong>
          {[...d.people.values()].map((v) => <span key={v.key} className="inline-flex items-center gap-1.5 rounded-full border bg-card px-2 py-0.5"><span className="size-2 rounded-full" style={{ background: v.color }} /><NameSpeaker host={host} projectId={projectId} v={v} quote={firstQuote.get(+v.key) ?? ""} act={act} /></span>)}
        </div>
      ) : null}
      <ScrollArea className="min-h-0 flex-1">
        <div ref={box} className="relative px-4 py-1" onWheel={() => { follow.current.until = Date.now() + 4000 }}
          onMouseUp={() => { drag.current = null; setDragging(false) }} onMouseLeave={() => { drag.current = null; setDragging(false) }}>
          {st.sentences instanceof Unread ? <p role="alert" className="m-0 py-2 text-xs text-destructive">The sentences could not be read: {st.sentences.reason}. Each block is one speaker turn.</p> : null}
          {st.sentences === null ? <p className="m-0 py-2 text-xs text-muted-foreground">This studio sent no sentences. Each block is one speaker turn.</p> : null}
          {paras.map((para, n) => {
            const v = d.people.get(para.spk)
            // Drawn: near the view, the target of a jump, or the place of the word field. Else the sentence keeps its
            // height and has no word span.
            const drawn = near.has(n) || forced.row === n || (fixing !== null && fixing >= para.from && fixing <= para.to)
            let letters = 0
            if (!drawn && heights.current[n] === undefined) for (let k = para.from; k <= para.to; k++) letters += st.words[k].text.length + 1
            return (
              <div key={n} ref={(el) => { rowEls.current[n] = el }} data-row={n} data-drawn={drawn} data-sentence-row="" data-turn-start={para.first} className="grid grid-cols-[78px_1fr] gap-2.5 py-[5px] data-[turn-start=true]:mt-2 data-[turn-start=true]:border-t data-[turn-start=true]:border-border/50 data-[turn-start=true]:pt-3 first:mt-0 first:border-t-0 first:pt-2">
                <div className="flex flex-col items-start gap-0.5 pt-[3px]">
                  {para.first ? (
                    <>
                      <span data-speaker="">{v ? (d.multiCam ? <span className="text-xs font-semibold" style={{ color: v.color }}>{v.name}</span> : <NameSpeaker host={host} projectId={projectId} v={v} quote={firstQuote.get(para.spk) ?? ""} act={act} />) : <span className="text-xs font-semibold text-muted-foreground">Speaker</span>}</span>
                      <button type="button" className="font-mono text-[11px] text-muted-foreground hover:text-foreground" onClick={() => seek(para.start, true)} aria-label={"Play from " + clock(para.start)}>{clock(para.start)}</button>
                    </>
                  ) : null}
                </div>
                <p data-sentence={n} ref={(el) => { if (el !== null && drawn) heights.current[n] = el.offsetHeight }} className="m-0 text-[15px] leading-[25px] select-none"
                  style={drawn ? undefined : { height: heights.current[n] ?? Math.max(1, Math.ceil(letters / LETTERS_A_LINE)) * 25 }}>
                  {!drawn ? null : paragraphParts(para.from, para.to, d.proposals.placed).map((part) => {
                    if (part.kind === "label") return <ProposalLabel key={"proposal-" + part.p.op.id} p={part.p} review={review} els={labelEls.current} />
                    const k = part.k
                    const w = st.words[k]
                    const inSel = sel !== null && k >= sel.from && k <= sel.to
                    const cut = cutAt(d.cuts, w.s + 0.01) !== null
                    const claude = claudeSpans.some((o) => o.s < w.e && o.e > w.s)
                    if (fixing === k) return <WordField key={"fix-" + k} word={w} save={(text) => fixWord(k, text)} close={() => setFixing(null)} />
                    return [live.before(k),
                      <span key={k} ref={(el) => { wordEls.current[k] = el }} className="vs-w" {...live.word(k)} data-i={k} data-proposed={proposedBy.get(k)} data-filler={w.filler} data-cut={cut} data-sel={inSel} data-hit={hitWords.has(k)} data-hit-now={at >= 0 && k >= hits[at].from && k <= hits[at].to} data-claude={claude} data-doubt={doubtful.has(w.i)}
                        onMouseDown={(e) => { e.preventDefault(); const had = document.activeElement; if (had instanceof HTMLElement && had !== document.body) had.blur();
                          // A press on a word of a proposal makes that proposal the current one of the review.
                          const owner = proposedBy.get(k); if (owner !== undefined) review.pick(owner)
                          if (e.shiftKey && sel) select(sel.from, k); else { drag.current = { anchor: k }; setDragging(true); select(k, k) } }}
                        onMouseEnter={() => { if (drag.current) select(drag.current.anchor, k) }}
                        onDoubleClick={() => seek(w.s, true)}>{w.text} </span>,
                    ]
                  })}
                </p>
              </div>
            )
          })}
          {sel && !dragging ? (
            // The toolbar stays inside the script column and wraps to a second row when it is wide. It stands over the
            // first selected word (its bottom edge 6 px over the word), or under that line when the word is near the top.
            <div role="toolbar" aria-label="Selection" className="vs-arrive absolute left-2 z-10 flex max-w-[calc(100%-16px)] flex-wrap items-center gap-0.5 rounded-xl bg-popover p-1 shadow-[0_8px_28px_rgba(0,0,0,0.16)] ring-1 ring-border"
              style={selTop < 90 || proposedBy.has(sel.from) ? { top: selTop + 30 } : { top: selTop - 6, translate: "0 -100%" }}>
              <Button size="sm" onClick={cutSel}><ScissorsIcon />Cut <Kbd className="bg-white/15 text-inherit">⌫</Kbd></Button>
              {covered.length ? <Button size="sm" variant="ghost" onClick={() => hist.remove("the restore at " + clock(st.words[sel.from].s, true), covered).then(() => { setSel(null); toast("Restored.") }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))}>Restore</Button> : null}
              {d.multiCam ? st.cameras.map((c) => <Button key={c.id} size="sm" variant="ghost" onClick={() => hist.add(c.person + " on screen at " + clock(st.words[sel.from].s, true), "set_camera", { project_id: projectId, timeline: "master", camera: c.id, start_ms: Math.round(st.words[sel.from].s * 1000), end_ms: Math.round(st.words[sel.to].e * 1000), note: "Set in the editor: show " + c.person }).then(() => { setSel(null); toast(c.person + " is on screen there.") }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))}><span className="size-2 rounded-full" style={{ background: c.color }} />Show {c.person}</Button>) : null}
              {sel.from === sel.to ? <Button size="sm" variant="ghost" onClick={() => setFixing(sel.from)}><PencilIcon />Fix word <Kbd>↵</Kbd></Button> : null}
              {makeClip.k === "offered" ? <Button size="sm" variant="ghost" onClick={() => makeClip.open(sel.from, sel.to)}><ClapperboardIcon />Make a clip</Button> : null}
              <Button size="sm" variant="ghost" onClick={live.comment}><MessageSquarePlusIcon />Comment <Kbd>C</Kbd></Button>
              <Button size="sm" variant="ghost" onClick={() => seek(st.words[sel.from].s, true)}><PlayIcon />Play</Button>
              <Button size="sm" variant="ghost" onClick={() => host.ask(partRequest(st, projectId, st.words[sel.from].s, st.words[sel.to].e, st.words.slice(sel.from, sel.to + 1)))}><SparklesIcon />Ask Claude</Button>
              <span className="px-1.5 font-mono text-[11px] text-muted-foreground">{selLen.toFixed(1)} s</span>
              <Button size="icon-sm" variant="ghost" aria-label="Clear the selection" onClick={() => setSel(null)}><XIcon /></Button>
            </div>
          ) : null}
        </div>
      </ScrollArea>
    </div>
  )
}
