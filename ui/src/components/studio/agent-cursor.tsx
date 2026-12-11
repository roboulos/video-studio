/* The agent's cursor, as the captured types draw a peer: an arrow with its name at the part it changes. It glides
   between targets and stands still under reduced motion. target is any element on the page, or null to hide.
   On the timeline (a target with data-agent-place) the name stands above the chip track, with a short line down to
   it: on the track it covered the cut chip that it names, and the length of that cut could not be read. */
import { useLayoutEffect, useState } from "react"

type At = { x: number; y: number; flip: boolean; above: boolean }

export function AgentCursor({ target, agent, doing }: { target: HTMLElement | null; agent: string; doing?: string }) {
  const [at, setAt] = useState<At | null>(null)
  useLayoutEffect(() => {
    if (!target) { setAt(null); return }
    const above = target.matches("[data-agent-place]")
    const place = () => {
      const r = target.getBoundingClientRect()
      // Above: the label (20 px) and the line (10 px) end 3 px under the top of the place, which is the top of the film track.
      if (above) { setAt({ x: r.left + r.width / 2, y: r.top - 27, flip: r.left > window.innerWidth - 140, above }); return }
      const x = r.left + Math.min(24, r.width / 2)
      setAt({ x, y: r.top + Math.min(18, r.height / 2), flip: x > window.innerWidth - 140, above })
    }
    place()
    const ro = new ResizeObserver(place)
    ro.observe(target)
    window.addEventListener("scroll", place, true)
    return () => { ro.disconnect(); window.removeEventListener("scroll", place, true) }
  }, [target])
  if (!at) return null
  const name = <span className="h-5 rounded-full bg-claude px-2 text-[11px] leading-5 font-semibold whitespace-nowrap text-white shadow-sm">{agent}{doing ? " · " + doing : ""}</span>
  const glide = " transition-[left,top] duration-[420ms] ease-[var(--sn-ease-out)] motion-reduce:transition-none"
  if (at.above) return (
    <div aria-hidden="true" data-agent-cursor="" data-at="timeline" className={"pointer-events-none fixed z-50 flex flex-col " + (at.flip ? "-translate-x-full items-end" : "items-start") + glide} style={{ left: at.x, top: at.y }}>
      {name}
      <span data-agent-cursor-line="" className={"block h-[10px] w-[1.5px] bg-claude " + (at.flip ? "mr-0" : "ml-0")} />
    </div>
  )
  return (
    <div aria-hidden="true" data-agent-cursor="" className={"pointer-events-none fixed z-50 flex items-start gap-0.5 " + (at.flip ? "-translate-x-full flex-row-reverse " : "") + glide} style={{ left: at.x, top: at.y }}>
      <svg width="18" height="18" viewBox="0 0 18 18" className={at.flip ? "-scale-x-100" : undefined}><path d="M3 2l11 6.5-4.6 1.2L7.2 14z" fill="var(--sn-claude)" stroke="#fff" strokeWidth="1.2" strokeLinejoin="round" /></svg>
      <span className="mt-3">{name}</span>
    </div>
  )
}
