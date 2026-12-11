// The review of the cuts that Claude proposed, as the script draws it: one label for each proposal, with the reason
// and the buttons Accept and Decline.
import { SparklesIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import type { Proposal, ProposedOp } from "../model"

/** The review of the proposals in the script: the current one, the act that makes a proposal the current one (a
 *  click on one of its words), and the two acts on one proposal. */
export type ScriptReview = { current: string | null; pick: (id: string) => void; accept: (op: ProposedOp) => void; decline: (op: ProposedOp) => void
  /** The proposals with an accept or a decline on its way to the server. Their labels take no second act: the
   *  proposal stays in the page until the new state arrives, and a second call on it would be refused. */
  busy: string[] }

/** One part of a paragraph of the script, in the order of the page: a word, or the label of a proposal. */
export type Part = { kind: "word"; k: number } | { kind: "label"; p: Proposal }
/** The parts of the paragraph with the words from..to: each word, and before the first word of a proposal the
 *  label of that proposal. The label stands on its own line, so it reads as over that word. */
export function paragraphParts(from: number, to: number, placed: Proposal[]): Part[] {
  const out: Part[] = []
  for (let k = from; k <= to; k++) {
    for (const p of placed) if (p.from === k) out.push({ kind: "label", p })
    out.push({ kind: "word", k })
  }
  return out
}

/** The label of a proposed cut: the reason, and the buttons Accept and Decline. The keys A and D act on the
 *  current proposal, so the label of the current one shows them. els keeps each label by the id of its proposal:
 *  the script brings the label of the current proposal into view. */
export function ProposalLabel({ p, review, els }: { p: Proposal; review: ScriptReview; els: Map<string, HTMLElement> }) {
  const current = review.current === p.op.id
  const busy = review.busy.includes(p.op.id)
  return (
    <span ref={(el) => { if (el === null) els.delete(p.op.id); else els.set(p.op.id, el) }} data-proposal={p.op.id} data-current={current} data-busy={busy} role="group" aria-label={"Proposed cut: " + p.op.reason} className="vs-proposal">
      <SparklesIcon className="size-3.5 shrink-0 text-claude" aria-hidden="true" />
      {/* The reason wraps inside the column. A text on one line would set the least width of the script's column,
          and the script would scroll sideways. */}
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{p.op.reason}</span>
      <Button size="sm" disabled={busy} className="h-6 gap-1 px-2 text-xs" onClick={() => review.accept(p.op)}>Accept{current ? <Kbd className="bg-white/15 text-inherit">A</Kbd> : null}</Button>
      <Button size="sm" disabled={busy} variant="outline" className="h-6 gap-1 px-2 text-xs" onClick={() => review.decline(p.op)}>Decline{current ? <Kbd>D</Kbd> : null}</Button>
    </span>
  )
}
