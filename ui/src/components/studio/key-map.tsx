/* The keyboard map every captured type has: "?" opens it, Escape closes it. A page lists its own keys once, and
   each key names its group: the list shows the groups in this order, each with its heading. */
import { useEffect, useState } from "react"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Kbd, KbdGroup } from "@/components/ui/kbd"

export const KEY_GROUPS = ["Play", "Edit", "Select", "Claude", "View"] as const
export type KeyGroup = (typeof KEY_GROUPS)[number]
export type Key = { keys: string[]; does: string; group: KeyGroup }

export function KeyMap({ keys, title = "Keyboard" }: { keys: Key[]; title?: string }) {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && e.target.closest("input, textarea, [contenteditable=true]")
      if (!typing && e.key === "?") { e.preventDefault(); setOpen(true) }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [])
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="sm:max-w-[760px]">
        <DialogHeader><DialogTitle>{title}</DialogTitle><DialogDescription>Press ? to open this list again.</DialogDescription></DialogHeader>
        <div className="columns-1 gap-8 sm:columns-2">
          {KEY_GROUPS.map((g) => {
            const rows = keys.filter((k) => k.group === g)
            // Absent case: a page with no key of a group shows no heading for it.
            if (rows.length === 0) return null
            return (
              <section key={g} data-key-group={g} aria-labelledby={"keys-" + g} className="mb-4 break-inside-avoid">
                <h3 id={"keys-" + g} className="mb-1.5 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">{g}</h3>
                <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1.5 text-[13px]">
                  {rows.map((k) => [
                    <dt key={k.does}>{k.does}</dt>,
                    <dd key={k.does + "-keys"} className="m-0 justify-self-end"><KbdGroup>{k.keys.map((x) => <Kbd key={x}>{x}</Kbd>)}</KbdGroup></dd>,
                  ])}
                </dl>
              </section>
            )
          })}
        </div>
      </DialogContent>
    </Dialog>
  )
}
