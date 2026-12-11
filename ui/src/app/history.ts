// The history of this page session: each act of the person is one entry, with a label, a way back and a way forward.
// Undo removes only an op that this session added, by the id that the tool answered. An op of Claude, of another
// window or of an earlier session is never in the history, so no key of this page removes it.
import { useCallback, useRef, useState } from "react"
import { toast } from "sonner"
import type { Host } from "../host"
import { type Op, type ProposedOp, Unread, latestOf, parseOp } from "../model"

/** done: the step changed the project. gone: another writer already removed the ops of the entry.
 *  present: the ops that the step would add exist already. kept: a cut of another writer covers the cut of the entry,
 *  so the step removed nothing and said so. */
type Outcome = "done" | "gone" | "present" | "kept"
type Entry = { label: string; back: (present: Set<string>) => Promise<Outcome>; forward: (present: Set<string>) => Promise<Outcome> }
type Act = (fn: () => Promise<unknown>) => Promise<void>
/** What a tool that adds ops did: how many ops are new, its note, the seconds that the render removes for them
 *  (the server computes them: a cut's edges move out of spoken words), and the ids of the ops that this call added. */
export type Added = { added: number; note: string; seconds: number; ids: string[] }
export type History = ReturnType<typeof useHistory>

/** The op ids and the note in the answer of a tool that adds ops (OpsAdded). An answer in another shape is an error. */
function opsAdded(tool: string, r: unknown): { ids: string[]; note: string; seconds: number } {
  const o = r as { op_ids?: unknown; note?: unknown; seconds?: unknown } | null
  if (!o || !Array.isArray(o.op_ids) || !o.op_ids.every((x) => typeof x === "string")) throw new Error(tool + " did not answer its op ids")
  if (typeof o.note !== "string") throw new Error(tool + " did not answer its note")
  // The seconds that the render removes for the ops of this answer, as the server computed them: the page shows
  // these and computes no length of a cut of its own.
  if (typeof o.seconds !== "number") throw new Error(tool + " did not answer its seconds")
  return { ids: o.op_ids as string[], note: o.note, seconds: o.seconds }
}

/** The tool call that puts a removed op back with the same id. kind "none": no tool can (an intro, an unknown op). */
type PutBack = { kind: "call"; tool: string; args: Record<string, unknown> } | { kind: "none" }
function putBack(projectId: string, o: Op): PutBack {
  // An op with no time range that a tool can make again (a canvas, a background, a crop, a word fix, a split).
  const again = setCall(projectId, o)
  if (again !== null) return again
  if (o.asked === null || o.asked instanceof Unread) return { kind: "none" }
  const range = { start_ms: Math.round(o.asked[0] * 1000), end_ms: Math.round(o.asked[1] * 1000) }
  if (o.kind === "cut") return { kind: "call", tool: "cut", args: { project_id: projectId, ranges: [range], timeline: "master", note: o.note } }
  if (o.kind === "cover") return { kind: "call", tool: "set_camera", args: { project_id: projectId, ...range, camera: o.source, timeline: "master", note: o.note } }
  // A timed part (a zoom, a blur, a highlight, a text): its add tool makes it again with the same fields.
  const timed = (tool: string, fields: Record<string, unknown>): PutBack => ({ kind: "call", tool, args: { project_id: projectId, ...range, ...fields, timeline: "master", note: o.note } })
  if (o.kind === "zoom") return timed("add_zoom", { scale: o.scale, x: o.x, y: o.y, ease: o.ease })
  if (o.kind === "blur") return timed("add_blur", { ...o.box, strength: o.strength })
  if (o.kind === "highlight") return timed("add_highlight", { ...o.box, dim: o.dim })
  // The tool takes "none" for a text with no box.
  if (o.kind === "text") return timed("add_text", { text: o.text, preset: o.preset, x: o.x, y: o.y, size: o.size, color: o.color, box: o.box === null ? "none" : o.box, align: o.align, enter: o.enter })
  return { kind: "none" }
}

/** The tool call that makes an op with no time range (a canvas, a background, a crop, a word fix, a split) with the
 *  same id. null: the op is of another kind. */
function setCall(projectId: string, o: Op): Extract<PutBack, { kind: "call" }> | null {
  const call = (tool: string, args: Record<string, unknown>) => ({ kind: "call" as const, tool, args: { project_id: projectId, ...args, note: o.note } })
  if (o.kind === "canvas") return call("set_canvas", { ratio: o.ratio })
  // A blur background has no colour, and the tool refuses one: the argument is left out.
  if (o.kind === "background") return call("set_background", o.color === null ? { type: o.type, padding: o.padding, corners: o.corners } : { type: o.type, color: o.color, padding: o.padding, corners: o.corners })
  if (o.kind === "crop") return call("set_crop", { x: o.x, y: o.y, w: o.w, h: o.h })
  // The preset gives the colours of the look, and each other field of the look is sent, so the op has its id again.
  // The automatic position is null in the op and "auto" in the tool.
  if (o.kind === "subtitles") return call("set_subtitles", { on: o.on, preset: o.preset, position: o.style.position === null ? "auto" : o.style.position, font_size: o.style.fontSize,
    grouping: o.style.grouping, lines: o.style.lines, word_highlight: o.style.wordHighlight, text_case: o.style.textCase })
  if (o.kind === "word") return call("fix_words", { words: [{ index: o.index, text: o.text }] })
  if (o.kind === "split") return call("split", { at_ms: Math.round(o.at * 1000), timeline: "master" })
  return null
}

/** The kinds where the latest op wins, each with its tool. */
export type SetKind = "canvas" | "background" | "crop" | "subtitles"
const SET_TOOL: Record<SetKind, string> = { canvas: "set_canvas", background: "set_background", crop: "set_crop", subtitles: "set_subtitles" }

export function useHistory(host: Host, projectId: string, act: Act) {
  const past = useRef<Entry[]>([])
  const future = useRef<Entry[]>([])
  const busy = useRef<Promise<void>>(Promise.resolve())
  const [, setVersion] = useState(0)

  /** The ids of the ops in the project now, from the server. */
  const opIds = useCallback(async (): Promise<Set<string>> => {
    const list = await host.call<unknown>("list_ops", { project_id: projectId })
    if (!Array.isArray(list)) throw new Error("list_ops did not answer a list")
    return new Set(list.map((o: { id?: unknown }, k) => { if (typeof o?.id !== "string") throw new Error("op " + k + " of list_ops has no id"); return o.id }))
  }, [host, projectId])

  /** One step at a time, in the order of the keys: a second Cmd+Z waits until the first has ended. A step that
   *  fails gives its error to its own caller, and the next step still runs. */
  const inLine = useCallback(async <T,>(fn: () => Promise<T>): Promise<T> => {
    const before = busy.current
    let free = () => {}
    busy.current = new Promise<void>((r) => { free = r })
    await before
    try { return await fn() } finally { free() }
  }, [])
  /** Run a change as the person's own, and give its result back. */
  const own = useCallback(async <T,>(fn: () => Promise<T>): Promise<T> => {
    const out: T[] = []
    await act(async () => { out.push(await fn()) })
    return out[0]
  }, [act])
  const push = useCallback((e: Entry) => { past.current.push(e); future.current = []; setVersion((n) => n + 1) }, [])

  /** Two writers on the same words. For the ops with these ids: the applied cuts among them (mine), and the applied
   *  cuts of another writer that cover one of them (theirs). null: no cut of another writer covers a cut of these.
   *  list_ops gives each cut with the range that its tool took, and the same range makes the same cut again. */
  const covered = useCallback(async (ids: string[]): Promise<{ mine: Op[]; theirs: Op[] } | null> => {
    const list = await host.call<unknown>("list_ops", { project_id: projectId })
    if (!Array.isArray(list)) throw new Error("list_ops did not answer a list")
    const cuts: Op[] = list.flatMap((o: { id?: unknown; op?: unknown; state?: unknown; start?: unknown; end?: unknown; note?: unknown }) =>
      (typeof o?.id === "string" && o.op === "cut" && o.state === "applied" && typeof o.start === "number" && typeof o.end === "number"
        ? [{ kind: "cut" as const, id: o.id, s: o.start, e: o.end, asked: [o.start, o.end] as [number, number], source: "", note: typeof o.note === "string" ? o.note : "", media: "", added: "" }] : []))
    const mine = cuts.filter((c) => ids.includes(c.id))
    const theirs = cuts.filter((c) => !ids.includes(c.id) && mine.some((m) => c.s <= m.s + 1e-3 && c.e >= m.e - 1e-3))
    return theirs.length === 0 ? null : { mine, theirs }
  }, [host, projectId])
  /** The act "Restore the words" of an undo that a cut of another writer stopped. remove (below) fills it. */
  const restore = useRef<(ops: Op[]) => void>(() => {})

  /** An act that adds ops through a tool. Only the ops that this call added belong to the entry: a tool also answers
   *  the id of an op that existed already (adding is idempotent), and that op is not ours to undo. */
  const add = useCallback((label: string, tool: string, args: Record<string, unknown>): Promise<Added> => inLine(async () => {
    let mine: string[] = []
    const call = async () => {
      const before = await opIds()
      const got = opsAdded(tool, await host.call(tool, args))
      mine = got.ids.filter((id) => !before.has(id))
      return got
    }
    const got = await own(call)
    if (mine.length > 0) push({
      label,
      back: async (present) => {
        const there = mine.filter((id) => present.has(id))
        // A cut of another writer covers a cut of this entry: after the undo the words would stay cut. The undo
        // removes nothing and says so one time. The entry is dropped, so the next undo goes on to the entry before.
        const clash = there.length > 0 ? await covered(there) : null
        if (clash !== null) {
          toast("Claude also cut these words, so they stay cut.", { duration: 12000, action: { label: "Restore the words", onClick: () => restore.current([...clash.mine, ...clash.theirs]) } })
          return "kept"
        }
        for (const id of there) await host.call("remove_op", { project_id: projectId, op_id: id })
        return there.length > 0 ? "done" : "gone"
      },
      forward: async () => { await call(); return mine.length > 0 ? "done" : "present" },
    })
    return { added: mine.length, note: got.note, seconds: got.seconds, ids: mine }
  }), [inLine, own, opIds, host, projectId, push, covered])

  /** An act that changes no op (a comment, its resolve). run does it, now and at each redo. back takes it back, and
   *  answers "gone" when another writer already removed what the act made. */
  const did = useCallback((label: string, run: () => Promise<unknown>, back: () => Promise<"done" | "gone">): Promise<void> => inLine(async () => {
    await own(run)
    push({ label, back, forward: async () => { await run(); return "done" } })
  }), [inLine, own, push])

  /** An act that changes fields of a timed part (update_op). before holds the old values of the same fields, and
   *  undo sends them. The part keeps its id. A part that another writer removed is "gone". */
  const update = useCallback((label: string, opId: string, changes: Record<string, unknown>, before: Record<string, unknown>): Promise<void> => inLine(async () => {
    const send = (values: Record<string, unknown>) => host.call("update_op", { project_id: projectId, op_id: opId, changes: values })
    await own(() => send(changes))
    const step = (values: Record<string, unknown>) => async (present: Set<string>): Promise<Outcome> => {
      if (!present.has(opId)) return "gone"
      await send(values)
      return "done"
    }
    push({ label, back: step(before), forward: step(changes) })
  }), [inLine, own, host, projectId, push])

  /** An act that sets one picture setting (the canvas, the background, the crop, the subtitles). The project keeps
   *  one op of each of these kinds: a new call puts its values in that op, with the same id. So the entry holds the
   *  values before the act, as the tool call that makes them again, or that no op was there before. Undo makes that
   *  call, or removes the op when none was there before. Redo makes the call of the act again. */
  const set = useCallback((label: string, kind: SetKind, args: Record<string, unknown>): Promise<Added> => inLine(async () => {
    const tool = SET_TOOL[kind]
    const full = { project_id: projectId, ...args }
    /** The one op of the kind in the project now, with the call that makes its values again. "none": no such op. */
    const read = async (): Promise<{ id: string; again: Extract<PutBack, { kind: "call" }> } | "none"> => {
      const list = await host.call<unknown>("list_ops", { project_id: projectId })
      if (!Array.isArray(list)) throw new Error("list_ops did not answer a list")
      const unread: string[] = []
      const op = latestOf(list.map((x, k) => parseOp(x, "ops[" + k + "]", unread)), kind)
      if (op === null) return "none"
      const again = setCall(projectId, op)
      if (again === null) throw new Error("the page has no tool call for an op of kind " + op.kind)
      return { id: op.id, again }
    }
    const before = await read()
    const call = async () => { const got = opsAdded(tool, await host.call(tool, full)); return got }
    const got = await own(call)
    const after = await read()
    if (after === "none") throw new Error(tool + " answered, and the project holds no op of kind " + kind)
    // The same values as before change nothing, so they are no entry: an undo of them would do nothing.
    const changed = before === "none" || JSON.stringify(before.again.args) !== JSON.stringify(after.again.args)
    if (changed) push({
      label,
      back: async (present) => {
        if (!present.has(after.id)) return "gone"
        if (before === "none") await host.call("remove_op", { project_id: projectId, op_id: after.id })
        else await host.call(before.again.tool, before.again.args)
        return "done"
      },
      forward: async () => { await call(); return "done" },
    })
    return { added: changed ? 1 : 0, note: got.note, seconds: got.seconds, ids: changed ? [after.id] : [] }
  }), [inLine, own, host, projectId, push])

  /** The proposals among ops that still wait in the project now. The page can show a proposal that an act before
   *  this one closed, while the read of the state after that act is on the way. The review acts only on those that
   *  wait: with none left it says so in its own sentence, and the tool gets no id that is gone. */
  const waitingOf = useCallback(async (ops: ProposedOp[]): Promise<ProposedOp[]> => {
    const list = await host.call<unknown>("list_ops", { project_id: projectId })
    if (!Array.isArray(list)) throw new Error("list_ops did not answer a list")
    const waits = new Set(list.flatMap((o: { id?: unknown; op?: unknown; state?: unknown }) => (typeof o?.id === "string" && o.op === "cut" && o.state === "proposed" ? [o.id] : [])))
    const still = ops.filter((o) => waits.has(o.id))
    if (still.length === 0) throw new Error(ops.length === 1 ? "That proposal is closed already: it was accepted or declined a moment ago." : "Those proposals are closed already: they were accepted or declined a moment ago.")
    if (still.length < ops.length) toast(ops.length - still.length + " of them " + (ops.length - still.length === 1 ? "was" : "were") + " closed already.")
    return still
  }, [host, projectId])

  /** Accept proposed cuts: each one becomes a cut with the same id (accept_ops). Undo removes those cuts with
   *  remove_op: the words come back. The proposals do not come back, because only the agent can propose, and the
   *  undo says so. Redo makes the same cuts again through the tool cut, which gives each range its id again. */
  const accept = useCallback((label: string, shown: ProposedOp[]): Promise<void> => inLine(async () => {
    const ops = await waitingOf(shown)
    const ids = ops.map((o) => o.id)
    const ranges = ops.map((o) => {
      if (o.asked === null || o.asked instanceof Unread) throw new Error("the proposal " + o.id + " has no range, so the page cannot accept it")
      return { start_ms: Math.round(o.asked[0] * 1000), end_ms: Math.round(o.asked[1] * 1000) }
    })
    await own(() => host.call("accept_ops", { project_id: projectId, op_ids: ids }))
    push({
      label,
      back: async (present) => {
        const there = ids.filter((id) => present.has(id))
        for (const id of there) await host.call("remove_op", { project_id: projectId, op_id: id })
        if (there.length > 0) toast("The words are back. The proposal is closed: ask Claude to propose it again.")
        return there.length > 0 ? "done" : "gone"
      },
      forward: async () => { await host.call("cut", { project_id: projectId, ranges, timeline: "master", note: "Accepted in the editor" }); return "done" },
    })
  }), [inLine, own, host, projectId, push, waitingOf])

  /** Decline proposed cuts: each one is removed, and its words stay (decline_ops). It is no entry of the history:
   *  no tool of the page can make a proposal again, so there is no way back. Returns how many were removed. */
  const decline = useCallback((shown: ProposedOp[]): Promise<number> => inLine(async () => {
    const ops = await waitingOf(shown)
    const answer = await own(() => host.call<unknown>("decline_ops", { project_id: projectId, op_ids: ops.map((o) => o.id) }))
    const o = answer as { count?: unknown } | null
    if (typeof o !== "object" || o === null || typeof o.count !== "number") throw new Error("decline_ops did not answer its count")
    return o.count
  }), [inLine, own, host, projectId, waitingOf])

  /** An act that removes ops (the remove button of an edit, Restore). Undo puts each one back through its tool.
   *  An op that no tool can put back is removed too: kept counts those, so the caller can say it. */
  const remove = useCallback((label: string, ops: Op[]): Promise<{ removed: number; kept: number }> => inLine(async () => {
    const calls = ops.map((o) => putBack(projectId, o)).flatMap((c) => (c.kind === "call" ? [c] : []))
    const take = async (present: Set<string>) => {
      const there = ops.filter((o) => present.has(o.id))
      for (const o of there) await host.call("remove_op", { project_id: projectId, op_id: o.id })
      return there.length
    }
    const removed = await own(async () => take(await opIds()))
    if (removed > 0 && calls.length > 0) push({
      label,
      back: async () => { for (const c of calls) await host.call(c.tool, c.args); return "done" },
      forward: async (present) => ((await take(present)) > 0 ? "done" : "gone"),
    })
    return { removed, kept: ops.length - calls.length }
  }), [inLine, own, opIds, host, projectId, push])
  // Restore the words: the cut of this session and the cuts that cover it go, as one entry. Undo cuts them again.
  restore.current = (ops) => {
    remove("the restore of the words", ops).then((r) => toast(r.removed === 0 ? "Claude or another window already removed those cuts." : "The words are back. Press ⌘Z to cut them again."))
      .catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  }

  const step = useCallback(async (from: React.RefObject<Entry[]>, to: React.RefObject<Entry[]>, dir: "back" | "forward", empty: string, done: string) => {
    try {
      await inLine(async () => {
        const top = from.current[from.current.length - 1]
        if (top === undefined) { toast(empty); return }
        // Read the op list first: an undo must not cross a change of another writer.
        const out = await own(async () => top[dir](await opIds()))
        from.current.pop()
        if (out === "done") { to.current.push(top); toast(done + ": " + top.label + ".") }
        else if (out === "gone") toast("Claude or another window already removed that edit.")
        else if (out === "present") toast("That edit is in the project already.")
        // kept: the step said itself why the words stay cut, with the way to restore them.
        setVersion((n) => n + 1)
      })
    } catch (e) {
      // The person sees why the step did not happen. The entry stays, so the same key can try again.
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }, [inLine, own, opIds])

  const undo = useCallback(() => step(past, future, "back", "Nothing to undo yet.", "Undone"), [step])
  const redo = useCallback(() => step(future, past, "forward", "Nothing to redo.", "Redone"), [step])
  const top = (s: Entry[]) => (s.length > 0 ? s[s.length - 1].label : null)
  return { add, did, update, set, remove, accept, decline, undo, redo, undoLabel: top(past.current), redoLabel: top(future.current) }
}
