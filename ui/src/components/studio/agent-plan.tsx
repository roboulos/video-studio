/* What the agent is doing, as Motion's scene list shows it: each unit of work now, next or done. Draw it where the
   agent's work lands, so the person sees the plan before the result. */
import { CheckIcon } from "lucide-react"

export type PlanItem = { id: string; label: string; note?: string; state: "now" | "next" | "done" | "unknown" }

/** live: the agent is still on this plan. When it is not, the list stays as its last plan and nothing reads as "Now". */
export function AgentPlan({ items, agent, live }: { items: PlanItem[]; agent: string; live: boolean }) {
  if (items.length === 0) return null
  return (
    <section aria-label={agent + "'s work"} className="flex flex-col">
      <h3 className="px-4 pt-3 pb-1 text-[11px] font-semibold tracking-[.06em] text-muted-foreground uppercase">{live ? agent + " is working" : agent + "'s last plan"}</h3>
      <ol className="flex flex-col">
        {items.map((it) => (
          <li key={it.id} data-state={live || it.state === "done" ? it.state : "left"} className="grid grid-cols-[64px_1fr] items-start gap-2 px-4 py-2 data-[state=now]:bg-claude/6">
            <span className="pt-0.5 text-[10.5px] font-semibold tracking-[.06em] whitespace-nowrap uppercase text-muted-foreground in-data-[state=done]:text-success in-data-[state=now]:text-claude">
              {it.state === "done" ? <CheckIcon className="size-3.5" aria-label="Done" /> : !live ? "Not done" : it.state === "now" ? "Now" : it.state === "next" ? "Next" : "Step"}
            </span>
            <span><span className="block text-[13px] font-medium">{it.label}</span>{it.note ? <span className="block text-xs text-muted-foreground">{it.note}</span> : null}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}
