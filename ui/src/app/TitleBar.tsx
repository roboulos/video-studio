import type { ReactNode } from "react"
import { ChevronLeftIcon, Redo2Icon, Undo2Icon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"

/** The bar over every screen: back, the name and its save state, then the screen's tools. */
export type Tone = "ok" | "working" | "stopped"
/** Undo and redo of the page history. A label is the edit that the button acts on, or null when there is none. */
export type Steps = { undo: () => void; redo: () => void; undoLabel: string | null; redoLabel: string | null }
export function TitleBar({ title, status, tone = "ok", back, steps, origin, children }: { title: string; status: string; tone?: Tone; back?: () => void; steps?: Steps
  /** What the project comes from, after its name: for a clip, the video that it is a clip of, with the road back. */
  origin?: ReactNode; children?: ReactNode }) {
  return (
    <header className="flex h-12 shrink-0 items-center gap-2.5 border-b bg-card px-3">
      {back ? (
        <Tooltip>
          <TooltipTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Back to your videos" onClick={back} />}><ChevronLeftIcon /></TooltipTrigger>
          <TooltipContent>Your videos</TooltipContent>
        </Tooltip>
      ) : <span className="ml-1 size-2.5 rounded-full bg-[var(--vs-brand)]" aria-hidden="true" />}
      <strong className="truncate text-[13.5px] font-semibold">{title}</strong>
      {origin}
      <span className="flex items-center gap-1.5 text-xs text-muted-foreground"><span data-tone={tone} className="size-1.5 rounded-full bg-success/60 data-[tone=stopped]:bg-destructive data-[tone=working]:animate-pulse data-[tone=working]:bg-info" aria-hidden="true" />{status}</span>
      {steps ? (
        <div className="ml-1 flex items-center gap-0.5">
          <Tooltip>
            <TooltipTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Undo" data-empty={steps.undoLabel === null} className="data-[empty=true]:opacity-45" onClick={steps.undo} />}><Undo2Icon /></TooltipTrigger>
            <TooltipContent>{steps.undoLabel === null ? "Nothing to undo" : "Undo " + steps.undoLabel} · ⌘Z</TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger render={<Button variant="ghost" size="icon-sm" aria-label="Redo" data-empty={steps.redoLabel === null} className="data-[empty=true]:opacity-45" onClick={steps.redo} />}><Redo2Icon /></TooltipTrigger>
            <TooltipContent>{steps.redoLabel === null ? "Nothing to redo" : "Redo " + steps.redoLabel} · ⇧⌘Z or ⌘Y</TooltipContent>
          </Tooltip>
        </div>
      ) : null}
      <div className="flex-1" />
      {children}
    </header>
  )
}

/** Claude's state, as the mock draws it: quiet when idle, the accent while it edits. */
export function AgentPill({ working, text }: { working: boolean; text: string }) {
  return (
    <span data-working={working} className="inline-flex h-[26px] items-center gap-1.5 rounded-full bg-muted px-2.5 text-xs font-medium text-muted-foreground data-[working=true]:bg-claude/12 data-[working=true]:text-claude">
      <span className="relative size-[7px] rounded-full bg-muted-foreground/40 in-data-[working=true]:bg-claude" aria-hidden="true">
        <span className="absolute inset-0 rounded-full bg-claude opacity-0 in-data-[working=true]:animate-ping in-data-[working=true]:opacity-60" />
      </span>
      {text}
    </span>
  )
}
