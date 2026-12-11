// Check words: the person fixes the doubtful words herself, one after the other, with no agent. The script header
// has the button "Check words (N)". The panel shows one doubtful word in its sentence, plays that sentence, offers the
// transcript's text and the second transcriber's text as two buttons, and has a field: Enter saves the typed text,
// Escape skips the word, and "Mark as right" keeps it as written. Each act goes through a tool of the server
// (fix_words, merge_words, mark_words_read) as one history entry, so undo takes it back.
import { useEffect, useMemo, useState } from "react"
import { CheckIcon, PlayIcon, SpellCheckIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import { type State, Unread } from "../model"
import type { History } from "./history"
import type { Doubt } from "./project"

/** The button of the script header. It shows only when the part has doubtful words. */
export function CheckWordsButton({ count, open }: { count: number; open: () => void }) {
  if (count === 0) return null
  return (
    <Button type="button" variant="ghost" size="sm" className="h-7 gap-1 px-2 text-xs text-[var(--sn-warning)]" onClick={open} data-check-words="">
      <SpellCheckIcon aria-hidden="true" />Check words ({count})
    </Button>
  )
}

type Props = { projectId: string; st: State; doubts: Doubt[]; hist: History; seek: (t: number, play?: boolean) => void
  /** Bring a word into view in the script, by its place in st.words. */
  toWord: (k: number, block: ScrollLogicalPosition) => void
  close: () => void }

/** The words first to last, by their indices, as the script shows them. */
function textOf(st: State, kOf: Map<number, number>, first: number, last: number): string {
  const out: string[] = []
  for (let i = first; i <= last; i++) { const k = kOf.get(i); if (k !== undefined) out.push(st.words[k].text) }
  return out.join(" ")
}

export function CheckWordsPanel({ projectId, st, doubts, hist, seek, toWord, close }: Props) {
  const kOf = useMemo(() => new Map(st.words.map((w, k) => [w.i, k])), [st.words])
  // The words that the person skipped in this walk: they stay doubtful, and the walk goes on to the next one.
  const [skipped, setSkipped] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState(false)
  const shown = doubts.filter((d) => kOf.has(d.i))
  const now = shown.find((d) => !skipped.has(d.i)) ?? null
  const k = now === null ? -1 : kOf.get(now.i) ?? -1
  const word = k >= 0 ? st.words[k] : null
  // What the person typed, for one word. Another word (or a new text of this word) shows its own text at once, in the
  // same render: an effect one render later let an Enter save an empty text after "Start again".
  const [typed, setTyped] = useState<{ i: number; was: string; text: string } | null>(null)
  const text = now !== null && word !== null && typed !== null && typed.i === now.i && typed.was === word.text ? typed.text : word?.text ?? ""
  const setText = (t: string) => { if (now !== null && word !== null) setTyped({ i: now.i, was: word.text, text: t }) }
  useEffect(() => { if (k >= 0) toWord(k, "center") }, [now?.i]) // eslint-disable-line react-hooks/exhaustive-deps

  const sentence = useMemo(() => {
    if (k < 0) return null
    const groups = st.sentences === null || st.sentences instanceof Unread ? null : st.sentences
    const g = groups?.find(([a, b]) => a <= k && k <= b)
    return g === undefined ? { from: k, to: k } : { from: g[0], to: g[1] }
  }, [k, st.sentences])

  const run = (label: string, tool: string, args: Record<string, unknown>, said: string) => {
    setBusy(true)
    hist.add(label, tool, { project_id: projectId, ...args })
      .then(() => toast(said))
      .catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false))
  }
  const keep = () => { if (now !== null && word !== null) run("Marked a word as right", "mark_words_read", { indices: [now.i] }, "“" + word.text + "” stays as written.") }
  /** Write `value` over the words first to last: one word over one word is fix_words, the rest is merge_words. */
  const write = (first: number, last: number, value: string) => {
    const v = value.trim().split(/\s+/).join(" ")
    if (v === "") { toast.error("A word needs at least one letter."); return }
    if (first === last && !v.includes(" ")) run("Fixed a word", "fix_words", { words: [{ index: first, text: v }], note: "Fixed in Check words" }, "The word reads “" + v + "”.")
    else run("Fixed words", "merge_words", { first, last, text: v, note: "Fixed in Check words" }, "The words read “" + v + "”.")
  }
  const save = () => {
    if (now === null || word === null) return
    if (text.trim() === word.text) keep()  // Enter on her own text, unchanged: the word is right as written
    else write(now.i, now.i, text)
  }
  const skip = () => { if (now !== null) setSkipped((s) => new Set(s).add(now.i)) }

  if (now === null || word === null || sentence === null) {
    return (
      <div role="region" aria-label="Check words" className="flex items-center justify-between gap-2 border-b bg-muted/40 px-4 py-2.5 text-[13px]">
        <span>{shown.length === 0 ? "No doubtful words are left." : "You skipped the other " + shown.length + " doubtful words."}</span>
        <span className="flex gap-1">
          {shown.length > 0 ? <Button type="button" variant="ghost" size="sm" onClick={() => setSkipped(new Set())}>Start again</Button> : null}
          <Button type="button" variant="ghost" size="icon-sm" aria-label="Close Check words" onClick={close}><XIcon /></Button>
        </span>
      </div>
    )
  }
  const p = now.proposal
  const second = p !== null ? { first: p.first, last: p.last, text: p.text } : now.second.k === "heard" && now.second.text !== "" ? { first: now.i, last: now.i, text: now.second.text } : null
  const written = second === null ? word.text : textOf(st, kOf, second.first, second.last)
  const place = shown.indexOf(now) + 1
  return (
    <div role="region" aria-label="Check words" className="flex flex-col gap-2 border-b bg-muted/40 px-4 py-3 text-[13px]">
      <div className="flex items-center justify-between gap-2">
        <strong className="font-semibold">Word {place} of {shown.length}</strong>
        <span className="flex items-center gap-1">
          <span className="text-xs text-muted-foreground">{now.confidence === null ? "" : "Sure: " + Math.round(now.confidence * 100) + "%"}</span>
          <Button type="button" variant="ghost" size="icon-sm" aria-label="Close Check words" onClick={close}><XIcon /></Button>
        </span>
      </div>
      <p className="m-0 text-[15px] leading-[22px]" data-check-sentence="">
        {st.words.slice(sentence.from, sentence.to + 1).map((w, n) => {
          const at = sentence.from + n === k
          return <span key={w.i} data-check-word={at ? "" : undefined} className={at ? "rounded-[3px] bg-[color-mix(in_oklab,var(--sn-warning)_28%,transparent)] px-0.5 font-semibold" : ""}>{w.text} </span>
        })}
      </p>
      <div className="flex flex-wrap items-center gap-1.5">
        <Button type="button" variant="outline" size="sm" onClick={() => seek(st.words[sentence.from].s, true)}><PlayIcon />Play</Button>
        <Button type="button" variant="outline" size="sm" disabled={busy} onClick={keep} aria-label={"Keep the transcript's text: " + written}>
          <span className="text-muted-foreground">Transcript:</span> {written}
        </Button>
        {second === null
          ? <span className="text-xs text-muted-foreground">{now.second.k === "none" ? "No second opinion yet." : "The second transcriber heard nothing here."}</span>
          : <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => write(second.first, second.last, second.text)} aria-label={"Take the second opinion: " + second.text}>
              <span className="text-muted-foreground">Second opinion:</span> {second.text}
            </Button>}
      </div>
      <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); save() }}>
        <input aria-label="The right word" autoFocus value={text} spellCheck={false} disabled={busy} data-check-field=""
          className="h-8 min-w-0 flex-1 rounded-md border bg-background px-2 text-[14px] outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onChange={(e) => setText(e.target.value)} onFocus={(e) => e.target.select()}
          // The editor's own keys (Enter fixes a selected word, Escape clears the selection) do not reach the page.
          onKeyDown={(e) => {
            if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); skip() }
            else if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); save() }
          }} />
        <Button type="submit" size="sm" disabled={busy}>Save <Kbd>↵</Kbd></Button>
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={skip}>Skip <Kbd>Esc</Kbd></Button>
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={keep}><CheckIcon />Mark as right</Button>
      </form>
    </div>
  )
}
