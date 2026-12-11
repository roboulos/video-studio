/* A small card that stands at a part of the page (a comment composer at the selection, a thread at its pin). It is a
   mode: Escape or a press outside leaves it. inView says if a part is inside the window and inside each box that clips it. */
import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react"

/** True when the middle of el is inside the window and inside each ancestor that clips its content. */
export function inView(el: Element): boolean {
  const r = el.getBoundingClientRect()
  if (r.width === 0 && r.height === 0) return false
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2
  if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return false
  for (let p = el.parentElement; p !== null; p = p.parentElement) {
    const s = getComputedStyle(p)
    if (s.overflowX === "visible" && s.overflowY === "visible") continue
    const b = p.getBoundingClientRect()
    if (cx < b.left || cx > b.right || cy < b.top || cy > b.bottom) return false
  }
  return true
}

type Props = { label: string
  /** The part that the card stands at, read at each placement. null: the part is not drawn now. */
  anchor: () => Element | null
  close: () => void
  /** True when a press outside must not close the card (a text that the person started). */
  stay?: () => boolean
  children: ReactNode }

export function Floating({ label, anchor, close, stay, children }: Props) {
  const el = useRef<HTMLDivElement>(null)
  const [at, setAt] = useState<{ left: number; top: number } | null>(null)
  const now = useRef({ close, stay })
  now.current = { close, stay }

  useLayoutEffect(() => {
    const place = () => {
      const card = el.current
      if (card === null) return
      const w = card.offsetWidth, h = card.offsetHeight
      const a = anchor()
      // Absent case: the part is not drawn (another tab shows). The card stands in the middle of the window.
      if (a === null) { setAt({ left: Math.round((window.innerWidth - w) / 2), top: Math.round((window.innerHeight - h) / 2) }); return }
      const r = a.getBoundingClientRect()
      const below = r.bottom + 8 + h <= window.innerHeight - 8
      const left = Math.min(Math.max(8, r.left), Math.max(8, window.innerWidth - w - 8))
      setAt({ left: Math.round(left), top: Math.round(below ? r.bottom + 8 : Math.max(8, r.top - 8 - h)) })
    }
    place()
    const ro = new ResizeObserver(place)
    if (el.current !== null) ro.observe(el.current)
    window.addEventListener("scroll", place, true)
    window.addEventListener("resize", place)
    return () => { ro.disconnect(); window.removeEventListener("scroll", place, true); window.removeEventListener("resize", place) }
  }, [anchor])

  useEffect(() => {
    // A question over this card (a delete dialog) is the top mode: it takes Escape and each press first.
    const asked = () => document.querySelector('[role="alertdialog"]:not([data-closed])') !== null
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || asked()) return
      e.preventDefault()
      now.current.close()
    }
    const onPress = (e: PointerEvent) => {
      const t = e.target
      if (!(t instanceof Element) || el.current === null || el.current.contains(t) || asked()) return
      // A control that opens or closes a card does its own work.
      if (t.closest("[data-floating-own]") !== null) return
      const keep = now.current.stay
      if (keep !== undefined && keep()) return
      now.current.close()
    }
    window.addEventListener("keydown", onKey)
    document.addEventListener("pointerdown", onPress, true)
    return () => { window.removeEventListener("keydown", onKey); document.removeEventListener("pointerdown", onPress, true) }
  }, [])

  return (
    <div ref={el} role="dialog" aria-label={label} tabIndex={-1} className="fixed z-50 flex w-[320px] flex-col gap-2 rounded-xl bg-popover p-3 text-popover-foreground shadow-[0_8px_28px_rgba(0,0,0,0.18)] ring-1 ring-border outline-none"
      style={at === null ? { left: 0, top: 0, visibility: "hidden" } : { left: at.left, top: at.top }}>{children}</div>
  )
}
