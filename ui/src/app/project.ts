// One project as the editor sees it: the engine's editor_state parsed once, kept live by the studio's events,
// with the derived views (cuts, shots, voices) and the playback clock that only the moving parts subscribe to.
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react"
import type { Host } from "../host"
import { type State, Unread, cutsOf, effectiveShots, parseState, proposals, visibleRange, voices } from "../model"

export type Loaded = { status: "loading" } | { status: "failed"; reason: string } | { status: "ready"; st: State; doubts: Doubt[] }

/** One doubtful word of editor_state.doubtful (the server's _doubtful is its one owner): the transcriber was not sure
 *  of it, or a second transcriber heard other words there. i is the word's index, as Word.i. */
export type Doubt = {
  i: number
  /** The transcriber's confidence, or null when the transcript has none. */
  confidence: number | null
  /** What the second transcriber heard there: { k: "none" } before a check of the word. */
  second: { k: "none" } | { k: "heard"; text: string }
  /** The words that the second transcriber proposes over the words first to last, or null. */
  proposal: { first: number; last: number; text: string } | null
}

/** Parse editor_state.doubtful once. A row in another shape is left out: the page shows the other words. */
export function parseDoubts(raw: unknown): Doubt[] {
  const list = raw !== null && typeof raw === "object" && Array.isArray((raw as { doubtful?: unknown }).doubtful) ? (raw as { doubtful: unknown[] }).doubtful : []
  const out: Doubt[] = []
  for (const r of list) {
    if (r === null || typeof r !== "object") continue
    const o = r as Record<string, unknown>
    if (typeof o.index !== "number" || !Number.isInteger(o.index)) continue
    const p = o.proposal as Record<string, unknown> | null | undefined
    const proposal = p !== null && typeof p === "object" && Number.isInteger(p.first) && Number.isInteger(p.last) && typeof p.text === "string"
      ? { first: p.first as number, last: p.last as number, text: p.text } : null
    out.push({ i: o.index, confidence: typeof o.confidence === "number" ? o.confidence : null,
      second: typeof o.second === "string" ? { k: "heard", text: o.second } : { k: "none" }, proposal })
  }
  return out
}

/** The playback clock: the video's time, read by the parts that move (playhead, clock, current word). */
export function makeClock() {
  let t = 0
  const subs = new Set<() => void>()
  return {
    get: () => t,
    set(v: number) { if (Math.abs(v - t) > 1e-4) { t = v; subs.forEach((f) => f()) } },
    subscribe(f: () => void) { subs.add(f); return () => { subs.delete(f) } },
  }
}
export type Clock = ReturnType<typeof makeClock>
/** The clock rounded to a step, so a part redraws only when what it shows changes. */
export function useClock(clock: Clock, step = 0.05): number {
  const get = useCallback(() => Math.round(clock.get() / step) * step, [clock, step])
  return useSyncExternalStore(clock.subscribe, get)
}

export function useProject(host: Host, projectId: string) {
  const [loaded, setLoaded] = useState<Loaded>({ status: "loading" })
  const [fresh, setFresh] = useState<Map<string, number>>(new Map())
  const [jobsTick, setJobsTick] = useState(0)
  const own = useRef(0)
  const opsBefore = useRef<Set<string> | null>(null)
  // True when a change of another writer arrived while an act of the person ran. The read of that act can be older
  // than the change, so the page reads the state one more time when the act ends. No change of another writer is lost.
  const missed = useRef(false)
  // Each read of the state has a number, in the order of the asks. A read that lands after a newer one is dropped:
  // an older state never replaces a newer one on the page.
  const asked = useRef(0)
  const shown = useRef(0)

  const refresh = useCallback(async () => {
    const n = ++asked.current
    const raw = await host.call("editor_state", { project_id: projectId })
    const st = parseState(raw)
    if (n > shown.current) { shown.current = n; setLoaded({ status: "ready", st, doubts: parseDoubts(raw) }) }
    return st
  }, [host, projectId])

  // Load, or load again after a failure: the failed screen offers it, since no event arrives before the first load.
  const load = useCallback(() => {
    setLoaded({ status: "loading" })
    refresh().catch((e: unknown) => setLoaded({ status: "failed", reason: e instanceof Error ? e.message : String(e) }))
  }, [refresh])
  useEffect(load, [load])

  /** Read the state after a change of another writer. The ops that the page did not have are that writer's new ones. */
  const readOthers = useCallback(() => {
    setLoaded((prev) => { if (prev.status === "ready") opsBefore.current = new Set(prev.st.ops.map((o) => o.id)); return prev })
    refresh().then((st) => {
      const before = opsBefore.current
      if (!before) return
      const added = st.ops.filter((o) => !before.has(o.id))
      if (added.length) setFresh((m) => { const n = new Map(m); for (const o of added) n.set(o.id, Date.now()); return n })
    })
  }, [refresh])

  // The studio says when the project or one of its jobs changes, from any process on this computer.
  const web = loaded.status === "ready" ? loaded.st.web : null
  const origin = web instanceof Unread || web === null ? "" : web.origin
  const token = web instanceof Unread || web === null ? "" : web.token
  useEffect(() => {
    if (!origin) return
    const es = new EventSource(origin + "/events?project=" + encodeURIComponent(projectId) + "&token=" + encodeURIComponent(token))
    es.addEventListener("changed", (ev) => {
      const paths: string[] = JSON.parse((ev as MessageEvent).data).paths
      if (paths.some((p) => p.startsWith("jobs/"))) setJobsTick((n) => n + 1)
      if (!paths.includes("project.json")) return
      // While an act of the person runs, the event can be of that act or of another writer: the page cannot tell.
      // It reads no state now (the act reads it), and it remembers the event for the end of the act.
      if (own.current > 0) { missed.current = true; return }
      readOthers()
    })
    return () => es.close()
  }, [origin, token, projectId, readOthers])

  /** A change the person makes here: its result is theirs, not Claude's. */
  const act = useCallback(async (fn: () => Promise<unknown>) => {
    own.current++
    try { await fn(); await refresh() } finally {
      own.current--
      // An event arrived during the act. When it was of another writer, the read of the act can be older than that
      // change: read the state again, so the change shows.
      if (own.current === 0 && missed.current) { missed.current = false; readOthers() }
    }
  }, [refresh, readOthers])

  const derived = useMemo(() => {
    if (loaded.status !== "ready") return null
    const st = loaded.st
    const shots = effectiveShots(st)
    return { cuts: cutsOf(st), shots, people: voices(st, shots), multiCam: st.cameras.length > 1, proposals: proposals(st), range: visibleRange(st) }
  }, [loaded])

  return { loaded, derived, refresh, load, act, fresh, jobsTick, web: origin ? { origin, token } : null }
}
