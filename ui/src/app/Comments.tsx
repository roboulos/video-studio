// Comments on a span or a moment of the video. The person writes one at the selection (key C), the agent reads it
// with list_comments, does the ask, and answers under it. The page draws a pin at the words and on the timeline, the
// thread at a pin, and the list in the right column. The server keeps the comments: this file computes none.
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react"
import { CheckIcon, MessageSquareIcon, RotateCcwIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { Floating, inView } from "@/components/studio/floating"
import type { Host } from "../host"
import { type Author, type Comment, type CommentId, type State, type Word, Unread, clock, commentId, findAt } from "../model"
import type { Sel, TimeRange } from "./Editor"
import type { History } from "./history"
import type { Clock } from "./project"

/** The span that a new comment is about, taken when the composer opens. at is the part that the composer stands at. */
type Draft = { s: number; e: number; quote: string; at: { kind: "words"; from: number } | { kind: "range" } | { kind: "moment" } }

const says = (e: unknown) => (e instanceof Error ? e.message : String(e))
const authorName = (a: Author) => (a === "person" ? "You" : a === "agent" ? "Claude" : "Someone")
const spanText = (c: { s: number; e: number }) => (c.e > c.s ? clock(c.s, true) + " – " + clock(c.e, true) : "At " + clock(c.s, true))
/** How much the agent wrote in a comment: the comment itself when the agent made it, and each of its replies. */
const agentParts = (c: Comment) => (c.author === "agent" ? 1 : 0) + c.replies.filter((r) => r.author === "agent").length

/** The words of a span, as [first index, last index]: each word that starts in it. A moment has the word that is
 *  said then, or the word before it. null: the script has no word. */
export function spanWords(words: Word[], s: number, e: number): [number, number] | null {
  if (words.length === 0) return null
  let from = -1, to = -1
  for (let k = 0; k < words.length && words[k].s < e; k++) if (words[k].s >= s - 1e-3) { if (from < 0) from = k; to = k }
  if (from >= 0) return [from, to]
  const k = Math.max(0, findAt(words, s, (w) => w.s))
  return [k, k]
}

type In = { host: Host; projectId: string; st: State | null; sel: Sel; range: TimeRange; clk: Clock; hist: History; act: (fn: () => Promise<unknown>) => Promise<void>; seek: (t: number, play?: boolean) => void }
export type CommentsApi = ReturnType<typeof useComments>

export function useComments({ host, projectId, st, sel, range, clk, hist, act, seek }: In) {
  const field = st === null ? null : st.comments
  const all = useMemo(() => (field === null || field instanceof Unread ? [] : [...field].sort((a, b) => a.s - b.s || a.e - b.e)), [field])
  const open = useMemo(() => all.filter((c) => !c.resolved), [all])
  const words = st === null ? null : st.words
  const [draft, setDraft] = useState<Draft | null>(null)
  const [threadId, setThreadId] = useState<CommentId | null>(null)
  // What the person saw of the agent in each comment. null: the first comments did not arrive yet. A comment that is
  // not in the map arrived while the page was open, and the person saw nothing of it.
  const [seen, setSeen] = useState<Map<CommentId, number> | null>(null)
  useEffect(() => {
    if (st === null) return
    setSeen((m) => {
      if (m === null) return new Map(all.map((c) => [c.id, agentParts(c)]))
      // The open thread is on screen: the person sees what arrives in it.
      const shown = all.find((c) => c.id === threadId)
      if (shown === undefined || m.get(shown.id) === agentParts(shown)) return m
      return new Map(m).set(shown.id, agentParts(shown))
    })
  }, [st === null, all, threadId]) // eslint-disable-line react-hooks/exhaustive-deps
  const isNew = useCallback((c: Comment) => seen !== null && agentParts(c) > (seen.get(c.id) ?? 0), [seen])

  /** Start a comment on the selected words, on the selected range, or on the moment at the playhead. */
  const start = useCallback(() => {
    if (st === null) return
    if (field === null) { toast("This studio keeps no comments: update Video Studio."); return }
    if (sel !== null) setDraft({ s: st.words[sel.from].s, e: st.words[sel.to].e, quote: st.words.slice(sel.from, sel.to + 1).map((w) => w.text).join(" "), at: { kind: "words", from: sel.from } })
    else if (range !== null) setDraft({ s: range.from_s, e: range.to_s, quote: st.words.filter((w) => w.s >= range.from_s && w.s < range.to_s).map((w) => w.text).join(" "), at: { kind: "range" } })
    else { const t = Math.round(clk.get() * 1000) / 1000; setDraft({ s: t, e: t, quote: "", at: { kind: "moment" } }) }
    setThreadId(null)
  }, [st, field, sel, range, clk])

  const call = useCallback((tool: string, args: Record<string, unknown>) => host.call<unknown>(tool, { project_id: projectId, ...args }), [host, projectId])
  /** True when the project still holds the comment: an undo must not fail on a comment that another writer removed. */
  const holds = useCallback(async (id: CommentId) => {
    const list = await call("list_comments", { open_only: false })
    if (!Array.isArray(list)) throw new Error("list_comments did not answer a list")
    return list.some((c: { id?: unknown }) => c?.id === id)
  }, [call])

  /** Save the draft with add_comment. Undo removes the comment, and redo adds it again: the server gives the same
   *  span, text and author the same id. */
  const send = useCallback((d: Draft, text: string) => {
    const args = { text, start_ms: Math.round(d.s * 1000), end_ms: Math.round(d.e * 1000), timeline: "master", author: "person" }
    const made: CommentId[] = []
    return hist.did("the comment " + spanText(d).replace(/^At/, "at"), async () => {
      const id = commentId((await call("add_comment", args) as { id?: unknown } | null)?.id)
      if (id === null) throw new Error("add_comment did not answer the id of the comment")
      made[0] = id
    }, async () => {
      if (made.length === 0 || !(await holds(made[0]))) return "gone"
      await call("remove_comment", { comment_id: made[0] })
      return "done"
    })
  }, [hist.did, call, holds]) // eslint-disable-line react-hooks/exhaustive-deps

  const resolve = useCallback((c: Comment, resolved: boolean) => {
    const set = (to: boolean) => async () => {
      if (!(await holds(c.id))) return "gone" as const
      await call("resolve_comment", { comment_id: c.id, resolved: to })
      return "done" as const
    }
    hist.did(resolved ? "the resolve of the comment " + spanText(c).replace(/^At/, "at") : "the comment opened again", set(resolved), set(!resolved))
      .then(() => { if (resolved) { setThreadId(null); toast("Resolved. ⌘Z opens it again.") } })
      .catch((e: unknown) => toast.error(says(e)))
  }, [hist.did, call, holds]) // eslint-disable-line react-hooks/exhaustive-deps
  const reply = useCallback((c: Comment, text: string) => act(() => call("reply_comment", { comment_id: c.id, text, author: "person" })), [act, call])
  const remove = useCallback((c: Comment) => {
    act(() => call("remove_comment", { comment_id: c.id })).then(() => { setThreadId(null); toast("The comment is deleted.") }).catch((e: unknown) => toast.error(says(e)))
  }, [act, call])

  // The words of each open comment, for the mark and the pin in the script.
  const inScript = useMemo(() => {
    const marked = new Set<number>(), pins = new Map<number, Comment[]>()
    for (const c of open) {
      const ws = words === null ? null : spanWords(words, c.s, c.e)
      // Absent case: a script with no word has no place for a pin. The timeline and the list still show the comment.
      if (ws === null) continue
      if (c.e > c.s) for (let k = ws[0]; k <= ws[1]; k++) marked.add(k)
      pins.set(ws[0], [...(pins.get(ws[0]) ?? []), c])
    }
    return { marked, pins }
  }, [open, words])

  const toggle = useCallback((id: CommentId) => { setDraft(null); setThreadId((now) => (now === id ? null : id)) }, [])
  /** A row of the list: the playhead goes to the comment, and its thread opens. */
  const show = useCallback((c: Comment) => { seek(c.s); setDraft(null); setThreadId(c.id) }, [seek])
  const pin = (c: Comment, at: "script" | "timeline", more: React.ButtonHTMLAttributes<HTMLButtonElement> & { "data-kind"?: string }, inside: ReactNode) => (
    <button key={"pin-" + c.id} type="button" data-comment-pin={c.id} data-at={at} data-new={isNew(c)} data-open={threadId === c.id} data-floating-own=""
      aria-label={(isNew(c) ? "Comment with a new answer: " : "Comment: ") + c.text.slice(0, 80)} title={c.text.slice(0, 200)}
      onMouseDown={(e) => e.stopPropagation()} onClick={(e) => { e.stopPropagation(); toggle(c.id) }} {...more}>{inside}</button>
  )

  const shown = all.find((c) => c.id === threadId)
  // The card of a timeline pin under the pointer or with the focus: who wrote it, its text and its words.
  const [peek, setPeek] = useState<{ c: Comment; at: DOMRect } | null>(null)
  const peekOn = (c: Comment) => (e: React.SyntheticEvent<HTMLButtonElement>) => setPeek({ c, at: e.currentTarget.getBoundingClientRect() })
  const peekOff = () => setPeek(null)
  return {
    all, open, start, show,
    /** The reason when the server's comments could not be used: none sent, or a shape that this page cannot read. */
    state: field === null ? "absent" as const : field instanceof Unread ? field : "ok" as const,
    /** The mark of a word of the script, and the pins that stand before it. */
    marked: (k: number) => inScript.marked.has(k),
    pinsBefore: (k: number): ReactNode => (inScript.pins.get(k) ?? []).map((c) => pin(c, "script", { className: "vs-pin" }, <MessageSquareIcon aria-hidden="true" />)),
    /** The pins of the timeline: a span is a thin band, a moment is a dot. x gives the place of a time. */
    onTimeline: (x: (t: number) => number): ReactNode => open.map((c) => pin(c, "timeline", { "data-kind": c.e > c.s ? "span" : "moment", className: "vs-pin-time",
      title: undefined, onPointerEnter: peekOn(c), onPointerLeave: peekOff, onFocus: peekOn(c), onBlur: peekOff,
      style: c.e > c.s ? { left: x(c.s), width: Math.max(8, x(c.e) - x(c.s)) } : { left: x(c.s) - 5 } }, null)),
    /** The composer and the thread, when one is open. */
    layer: (
      <>
        {draft !== null ? <Composer draft={draft} send={(text) => send(draft, text)} close={() => setDraft(null)} /> : null}
        {shown !== undefined ? <Thread key={shown.id} c={shown} reply={reply} resolve={resolve} remove={remove} close={() => setThreadId(null)} /> : null}
        {peek !== null && threadId !== peek.c.id ? <PinCard c={peek.c} at={peek.at} /> : null}
      </>
    ),
  }
}

function Composer({ draft, send, close }: { draft: Draft; send: (text: string) => Promise<void>; close: () => void }) {
  const [text, setText] = useState("")
  const [busy, setBusy] = useState(false)
  const at = draft.at
  const anchor = useCallback(() => document.querySelector(at.kind === "words" ? 'span.vs-w[data-i="' + at.from + '"]' : at.kind === "range" ? "[data-range-band]" : "[data-playhead]"), [at])
  const submit = () => {
    const body = text.trim()
    if (body === "" || busy) return
    setBusy(true)
    send(body).then(close, (e: unknown) => { setBusy(false); toast.error(says(e)) })
  }
  return (
    <Floating label="New comment" anchor={anchor} close={close} stay={() => text.trim() !== ""}>
      <p className="m-0 font-mono text-[11px] text-muted-foreground">{spanText(draft)}</p>
      {draft.quote !== "" ? <p className="m-0 line-clamp-2 border-l-2 border-comment pl-2 text-xs leading-[17px] text-muted-foreground">{"“" + draft.quote + "”"}</p> : null}
      <Textarea autoFocus aria-label="Comment" placeholder="What should change here?" value={text} className="min-h-14 text-[13px] md:text-[13px]" onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit() } }} />
      <div className="flex items-center justify-end gap-1.5">
        <Button type="button" size="sm" variant="ghost" onClick={close}>Cancel <Kbd>Esc</Kbd></Button>
        <Button type="button" size="sm" disabled={text.trim() === "" || busy} onClick={submit}>Send <Kbd className="bg-white/15 text-inherit">⌘↵</Kbd></Button>
      </div>
    </Floating>
  )
}

type ThreadProps = { c: Comment; reply: (c: Comment, text: string) => Promise<void>; resolve: (c: Comment, resolved: boolean) => void; remove: (c: Comment) => void; close: () => void }
/** The card of a timeline pin: the writer, the first 80 characters of the text, and the words that it is about. It
 *  stands above the pin, in the page, so the timeline does not clip it. A click on the pin opens the thread. */
function PinCard({ c, at }: { c: Comment; at: DOMRect }) {
  const width = 280
  const left = Math.max(8, Math.min(window.innerWidth - width - 8, at.left + at.width / 2 - width / 2))
  const text = c.text.length > 80 ? c.text.slice(0, 80) + "…" : c.text
  const quote = c.quote.length > 80 ? c.quote.slice(0, 80) + "…" : c.quote
  return (
    <div role="tooltip" data-comment-card="" data-author={c.author} className="vs-pin-card" style={{ left, bottom: window.innerHeight - at.top + 8, width }}>
      <span className="flex items-center justify-between gap-2">
        <span data-writer="" className="text-[11px] font-semibold text-muted-foreground in-data-[author=agent]:text-claude">{authorName(c.author)}</span>
        <span className="font-mono text-[10.5px] text-muted-foreground">{spanText(c)}</span>
      </span>
      <span data-text="" className="text-[13px] leading-[18px]">{text}</span>
      {quote !== "" ? <span data-quote="" className="border-l-2 border-comment pl-2 text-[12px] leading-[17px] text-muted-foreground">“{quote}”</span> : null}
    </div>
  )
}

function Thread({ c, reply, resolve, remove, close }: ThreadProps) {
  const [text, setText] = useState("")
  const [busy, setBusy] = useState(false)
  const [asking, setAsking] = useState(false)
  // The thread stands at its pin that is on screen: in the script, else on the timeline. A resolved comment has no pin.
  const anchor = useCallback(() => Array.from(document.querySelectorAll('[data-comment-pin="' + c.id + '"]')).find(inView) ?? null, [c.id])
  const submit = () => {
    const body = text.trim()
    if (body === "" || busy) return
    setBusy(true)
    reply(c, body).then(() => setText(""), (e: unknown) => toast.error(says(e))).finally(() => setBusy(false))
  }
  const line = (who: Author, body: string, key: string) => (
    <li key={key} data-author={who} className="flex flex-col gap-0.5">
      <span className="text-[11px] font-semibold text-muted-foreground in-data-[author=agent]:text-claude">{authorName(who)}</span>
      <span className="text-[13px] leading-[19px] whitespace-pre-wrap">{body}</span>
    </li>
  )
  return (
    <Floating label="Comment thread" anchor={anchor} close={close} stay={() => text.trim() !== ""}>
      <p className="m-0 font-mono text-[11px] text-muted-foreground">{spanText(c)}{c.resolved ? " · Resolved" : ""}</p>
      {c.quote !== "" ? <p className="m-0 line-clamp-2 border-l-2 border-comment pl-2 text-xs leading-[17px] text-muted-foreground">{"“" + c.quote + "”"}</p> : null}
      <ol className="m-0 flex max-h-[240px] list-none flex-col gap-2 overflow-auto p-0">
        {line(c.author, c.text, "first")}
        {c.replies.map((r, k) => line(r.author, r.text, "reply-" + k))}
      </ol>
      <Textarea aria-label="Reply" placeholder="Reply" value={text} className="min-h-9 text-[13px] md:text-[13px]" onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit() } }} />
      <div className="flex items-center gap-1">
        <Button type="button" size="sm" variant="ghost" aria-label="Delete" onClick={() => setAsking(true)}><Trash2Icon />Delete</Button>
        <div className="flex-1" />
        {c.resolved ? <Button type="button" size="sm" variant="outline" onClick={() => resolve(c, false)}><RotateCcwIcon />Open again</Button>
          : <Button type="button" size="sm" variant="outline" aria-label="Resolve" onClick={() => resolve(c, true)}><CheckIcon />Resolve</Button>}
        <Button type="button" size="sm" disabled={text.trim() === "" || busy} onClick={submit}>Reply <Kbd className="bg-white/15 text-inherit">⌘↵</Kbd></Button>
      </div>
      <AlertDialog open={asking} onOpenChange={setAsking}>
        <AlertDialogContent size="sm">
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this comment?</AlertDialogTitle>
            <AlertDialogDescription>{c.replies.length === 0 ? "The comment goes." : c.replies.length === 1 ? "The comment and its 1 reply go." : "The comment and its " + c.replies.length + " replies go."} Undo cannot bring a deleted comment back. Resolve keeps it.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter><AlertDialogCancel>Cancel</AlertDialogCancel><AlertDialogAction onClick={() => { setAsking(false); remove(c) }}>Delete comment</AlertDialogAction></AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Floating>
  )
}

/** The Comments tab of the right column: the comments in time order. A row moves the playhead and opens the thread. */
export function CommentsList({ c }: { c: CommentsApi }) {
  const [withResolved, setWithResolved] = useState(false)
  const rows = withResolved ? c.all : c.open
  const resolved = c.all.length - c.open.length
  if (c.state === "absent") return <p className="p-4 text-[13px] text-muted-foreground">This studio keeps no comments. Update Video Studio to comment on the video.</p>
  if (c.state instanceof Unread) return <p role="alert" className="p-4 text-[13px] text-destructive">The comments could not be read: {c.state.reason}</p>
  return (
    <div className="flex flex-col">
      <div className="flex h-10 shrink-0 items-center justify-between border-b pr-3 pl-4">
        <span className="text-xs text-muted-foreground">{c.open.length} open{resolved > 0 ? " · " + resolved + " resolved" : ""}</span>
        <label className="flex items-center gap-2 text-xs text-muted-foreground"><Switch checked={withResolved} onCheckedChange={(v) => setWithResolved(Boolean(v))} />Show resolved</label>
      </div>
      {rows.length === 0 ? (
        <p className="p-4 text-[13px] leading-5 text-muted-foreground">{c.all.length === 0 ? "No comments yet. Select words in the script, or a range on the timeline, and press C. With no selection, C comments on the moment at the playhead." : "No open comment."}</p>
      ) : (
        <ul className="m-0 flex list-none flex-col p-0">
          {rows.map((x) => (
            <li key={x.id} data-resolved={x.resolved} className="border-b data-[resolved=true]:opacity-60">
              <button type="button" data-floating-own="" className="flex w-full flex-col gap-0.5 px-4 py-2.5 text-left hover:bg-muted/60" onClick={() => c.show(x)}>
                <span className="flex items-center gap-1.5 font-mono text-[11px] text-muted-foreground"><span className="size-2 rounded-full bg-comment" aria-hidden="true" />{spanText(x)} · {authorName(x.author)}{x.resolved ? " · Resolved" : ""}{x.replies.length > 0 ? " · " + x.replies.length + (x.replies.length === 1 ? " reply" : " replies") : ""}</span>
                <span className="line-clamp-2 text-[13px] leading-[19px]">{x.text}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
