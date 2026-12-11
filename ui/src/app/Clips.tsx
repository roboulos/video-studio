// Clips: a clip is a project of a part of a long video (the server's create_clip). This file holds the dialog that
// makes a clip from the words that the person selected.
import { useCallback, useEffect, useState } from "react"
import { ClapperboardIcon } from "lucide-react"
import { toast } from "sonner"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Progress } from "@/components/ui/progress"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Kbd } from "@/components/ui/kbd"
import { Switch } from "@/components/ui/switch"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { Host } from "../host"
import { type State, clock } from "../model"

/** The shapes that the dialog offers. "video" keeps the shape of the video: the tool takes null for it. */
const SHAPES = [{ id: "9:16", label: "9:16" }, { id: "1:1", label: "1:1" }, { id: "16:9", label: "16:9" }, { id: "video", label: "As the video" }] as const
type Shape = (typeof SHAPES)[number]["id"]
/** The look of the subtitles of a new clip, when the switch is on: the default of create_clip. */
const CLIP_SUBTITLES = "spoken-word"
const TITLE_MAX = 60

/** The id and the name in the answer of create_clip. An answer in another shape is an error. */
function clipMade(r: unknown): { id: string; name: string } {
  const o = r as { clip_id?: unknown; name?: unknown } | null
  if (typeof o !== "object" || o === null || typeof o.clip_id !== "string" || typeof o.name !== "string") throw new Error("create_clip did not answer the id and the name of the clip")
  return { id: o.clip_id, name: o.name }
}

/** One clip of list_clips. newest is the newest export: its number and if its checks passed, or "none". */
type ClipRow = { id: string; name: string; startMs: number; seconds: number; newest: { n: number; ok: boolean } | "none" }
/** The answer of list_clips. An answer in another shape is an error with its reason. */
function clipRows(r: unknown): ClipRow[] {
  if (!Array.isArray(r)) throw new Error("list_clips did not answer a list")
  return r.map((c: { clip_id?: unknown; name?: unknown; start_ms?: unknown; seconds?: unknown; newest_render?: unknown } | null, k) => {
    if (typeof c !== "object" || c === null || typeof c.clip_id !== "string" || typeof c.name !== "string" || typeof c.start_ms !== "number" || typeof c.seconds !== "number") throw new Error("the clip " + k + " of list_clips has no id, name, start or length")
    const row = { id: c.clip_id, name: c.name, startMs: c.start_ms, seconds: c.seconds }
    if (c.newest_render === null) return { ...row, newest: "none" as const }
    const last = c.newest_render as { n?: unknown; checks?: { ok?: unknown } | null } | undefined
    if (typeof last !== "object" || typeof last.n !== "number" || typeof last.checks !== "object" || last.checks === null || typeof last.checks.ok !== "boolean") throw new Error("the newest export of the clip " + c.clip_id + " could not be read")
    return { ...row, newest: { n: last.n, ok: last.checks.ok } }
  })
}

type ClipJob = { clipId: string; jobId: string }
type ClipSkipped = { clipId: string; reason: string }
/** The answer of export_clips: one job for each clip that is rendered, and each clip that was skipped with the reason. */
function exportStarted(r: unknown): { jobs: ClipJob[]; skipped: ClipSkipped[] } {
  const o = r as { jobs?: unknown; skipped?: unknown } | null
  if (typeof o !== "object" || o === null || !Array.isArray(o.jobs) || !Array.isArray(o.skipped)) throw new Error("export_clips did not answer its jobs")
  const jobs = o.jobs.map((j: { clip_id?: unknown; job_id?: unknown } | null) => {
    if (typeof j !== "object" || j === null || typeof j.clip_id !== "string" || typeof j.job_id !== "string") throw new Error("a job of export_clips has no clip id or no job id")
    return { clipId: j.clip_id, jobId: j.job_id }
  })
  const skipped = o.skipped.map((s: { clip_id?: unknown; reason?: unknown } | null) => {
    if (typeof s !== "object" || s === null || typeof s.clip_id !== "string" || typeof s.reason !== "string") throw new Error("a skipped clip of export_clips has no id or no reason")
    return { clipId: s.clip_id, reason: s.reason }
  })
  return { jobs, skipped }
}

type JobNow = { k: "working"; progress: number; phase: string } | { k: "completed" } | { k: "failed"; reason: string }
/** The answer of get_job, as the state of one progress line. */
function jobNow(r: unknown): JobNow {
  const j = r as { status?: unknown; progress?: unknown; phase?: unknown; error?: unknown } | null
  if (typeof j !== "object" || j === null) throw new Error("get_job did not answer a job")
  if (j.status === "completed") return { k: "completed" }
  if (j.status === "failed") return { k: "failed", reason: typeof j.error === "string" && j.error !== "" ? j.error : "the export stopped, and the job gave no reason" }
  if (j.status !== "working" || typeof j.progress !== "number" || typeof j.phase !== "string") throw new Error("get_job answered a job in a state that this page does not know: " + String(j.status))
  return { k: "working", progress: j.progress, phase: j.phase }
}

type Web = { origin: string; token: string } | null

/** One progress line of an export: the job of one clip. It reads the job when it starts and at each event of the
 *  studio for that clip (the studio says when a job file changes). ended tells the list to read the clips again. */
function JobLine({ host, web, job, name, ended }: { host: Host; web: Web; job: ClipJob; name: string; ended: () => void }) {
  const [now, setNow] = useState<JobNow>({ k: "working", progress: 0, phase: "Waiting for its turn" })
  useEffect(() => {
    let live = true
    const read = () => {
      host.call<unknown>("get_job", { project_id: job.clipId, job_id: job.jobId }).then(
        (r) => { if (live) { const next = jobNow(r); setNow(next); if (next.k !== "working") ended() } },
        (e: unknown) => { if (live) setNow({ k: "failed", reason: e instanceof Error ? e.message : String(e) }) },
      )
    }
    read()
    // A host with no studio address sends no events: the line then shows the state at its start.
    if (web === null) return () => { live = false }
    const events = new EventSource(web.origin + "/events?project=" + encodeURIComponent(job.clipId) + "&token=" + encodeURIComponent(web.token))
    events.addEventListener("changed", read)
    return () => { live = false; events.close() }
  }, [host, web, job.clipId, job.jobId]) // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <li data-clip-job={job.clipId} data-status={now.k} className="flex flex-col gap-1">
      <span className="flex items-center justify-between gap-2"><span className="truncate">{name}</span>
        <span className="shrink-0 text-xs text-muted-foreground">{now.k === "working" ? now.phase + " · " + Math.round(now.progress * 100) + " %" : now.k === "completed" ? "Exported" : "Stopped"}</span></span>
      {now.k === "working" ? <Progress value={now.progress * 100} /> : null}
      {now.k === "failed" ? <span role="alert" className="text-xs text-destructive">{now.reason}</span> : null}
    </li>
  )
}

type ListProps = { host: Host; projectId: string; web: Web
  /** A number that changes when the video gets a clip in this page, so the list reads again. */
  stamp: number; open: (id: string) => void }

/** The header control "Clips" with the count, and its panel: one row for each clip of the video, with Open and
 *  Export, and Export all clips with one progress line for each job. */
export function ClipsControl({ host, projectId, web, stamp, open }: ListProps) {
  const [shown, setShown] = useState(false)
  const [rows, setRows] = useState<{ k: "loading" } | { k: "ready"; v: ClipRow[] } | { k: "failed"; reason: string }>({ k: "loading" })
  const [run, setRun] = useState<{ jobs: ClipJob[]; skipped: ClipSkipped[] }>({ jobs: [], skipped: [] })
  const load = useCallback(() => {
    host.call<unknown>("list_clips", { project_id: projectId }).then(
      (r) => setRows({ k: "ready", v: clipRows(r) }),
      (e: unknown) => setRows({ k: "failed", reason: e instanceof Error ? e.message : String(e) }),
    )
  }, [host, projectId])
  // The list reads when the editor opens, when the panel opens, and when the page made a clip.
  useEffect(load, [load, shown, stamp])
  const shows = (e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)) }
  const start = (ids: string[] | "all") => host.call<unknown>("export_clips", ids === "all" ? { project_id: projectId } : { project_id: projectId, clip_ids: ids }).then((r) => setRun(exportStarted(r))).catch(shows)
  const nameOf = (id: string, list: ClipRow[]) => list.filter((c) => c.id === id).map((c) => c.name).concat([id])[0]
  return (
    <Popover open={shown} onOpenChange={setShown}>
      <PopoverTrigger render={<Button variant="ghost" size="sm" />}><ClapperboardIcon /><span>Clips{rows.k === "ready" ? <span className="text-muted-foreground"> {rows.v.length}</span> : null}</span></PopoverTrigger>
      <PopoverContent align="end" aria-label="Clips" className="flex max-h-[70vh] w-[380px] flex-col gap-3 overflow-y-auto text-[13px]">
        <strong className="font-semibold">Clips</strong>
        {rows.k === "loading" ? <span role="status" className="vs-pending text-muted-foreground">Reading the clips…</span>
          : rows.k === "failed" ? <span role="alert" className="text-destructive">{rows.reason}</span>
          : rows.v.length === 0 ? <p data-clips-empty="" className="m-0 text-muted-foreground">This video has no clip yet. Select the words of a part in the script, or drag a range on the timeline, and choose Make a clip.</p>
          : (
            <>
              <Button size="sm" className="self-start" onClick={() => start("all")}>Export all clips</Button>
              {run.jobs.length > 0 ? <ul aria-label="Exports" className="m-0 flex list-none flex-col gap-2 rounded-lg border p-2.5">{run.jobs.map((j) => <JobLine key={j.jobId} host={host} web={web} job={j} name={nameOf(j.clipId, rows.v)} ended={load} />)}</ul> : null}
              {run.skipped.map((s) => <p key={s.clipId} data-clip-skipped={s.clipId} className="m-0 text-xs text-muted-foreground">{nameOf(s.clipId, rows.v)}: {s.reason}</p>)}
              <ul className="m-0 flex list-none flex-col divide-y p-0">
                {rows.v.map((c) => {
                  // The newest export of the clip: its file is shown in the folder by the same act as in the export dialog.
                  const made = c.newest
                  return (
                    <li key={c.id} data-clip-row={c.id} className="flex flex-col gap-1 py-2">
                      <span className="flex items-baseline justify-between gap-2"><strong className="truncate font-medium">{c.name}</strong><span className="shrink-0 font-mono text-xs text-muted-foreground">{clock(c.startMs / 1000, true)} · {c.seconds.toFixed(1)} s</span></span>
                      <span className="flex items-center gap-1">
                        <span className="flex-1 text-xs text-muted-foreground">{made === "none" ? "Not exported" : made.ok ? "Exported, and its checks passed" : "Exported, and a check failed"}</span>
                        {made !== "none" ? <Button size="sm" variant="ghost" onClick={() => host.call("reveal_render", { project_id: c.id, render_id: "v" + made.n }).catch(shows)}>Show in Finder</Button> : null}
                        <Button size="sm" variant="ghost" onClick={() => start([c.id])}>Export</Button>
                        <Button size="sm" variant="outline" onClick={() => { setShown(false); open(c.id) }}>Open</Button>
                      </span>
                    </li>
                  )
                })}
              </ul>
            </>
          )}
      </PopoverContent>
    </Popover>
  )
}

type MakeProps = { host: Host; projectId: string; st: State
  /** The first and the last word of the part, as places in the page's list of words. */
  from: number; to: number; close: () => void
  /** Open a project in the editor by its id. */
  open: (id: string) => void
  /** Tell the editor that the video has one more clip, so the clips list reads again. */
  made: () => void }

/** The dialog "Make a clip": a title (optional), the shape, the subtitles, and the length of the part. Enter or the
 *  button makes the clip. Escape leaves. Making a clip has no undo: the toast says where the clip is deleted. */
export function MakeClipDialog({ host, projectId, st, from, to, close, open, made: tell }: MakeProps) {
  const [title, setTitle] = useState("")
  const [shape, setShape] = useState<Shape>("9:16")
  const [subtitles, setSubtitles] = useState(true)
  const [busy, setBusy] = useState(false)
  const first = st.words[from], last = st.words[to]
  const make = () => {
    setBusy(true)
    // The tool takes the index of each word in the whole video, null for the shape of the video, and null for no subtitles.
    const part = { project_id: projectId, first_word: first.i, last_word: last.i, canvas: shape === "video" ? null : shape, subtitles: subtitles ? CLIP_SUBTITLES : null }
    const named = title.trim()
    host.call<unknown>("create_clip", named === "" ? part : { ...part, title: named }).then((r) => {
      const made = clipMade(r)
      tell()
      close()
      toast("Clip made: " + made.name, { description: "It is in the Clips list of the header. To delete it, open it and choose Delete this clip in its menu.", duration: 12000, action: { label: "Open", onClick: () => open(made.id) } })
    }).catch((e: unknown) => { setBusy(false); toast.error(e instanceof Error ? e.message : String(e)) })
  }
  return (
    <Dialog open onOpenChange={(o) => { if (!o) close() }}>
      <DialogContent className="sm:max-w-[420px]">
        <DialogHeader>
          <DialogTitle>Make a clip</DialogTitle>
          <DialogDescription>A clip is a short video of its own, made from this part. The full video does not change.</DialogDescription>
        </DialogHeader>
        <form id="vs-make-clip" className="flex flex-col gap-3 text-[13px]" onSubmit={(e) => { e.preventDefault(); make() }}>
          <p data-clip-length="" className="m-0 text-muted-foreground">{clock(first.s, true)} to {clock(last.e, true)} · {(last.e - first.s).toFixed(1)} s · from “{first.text}” to “{last.text}”</p>
          <label className="flex flex-col gap-1.5">
            <span className="font-medium">Title</span>
            <Input aria-label="Title" autoFocus value={title} maxLength={TITLE_MAX} onChange={(e) => setTitle(e.target.value)} placeholder="Optional. It shows over the clip, and names it." />
          </label>
          <div className="flex flex-col gap-1.5">
            <span className="font-medium">Shape</span>
            <ToggleGroup aria-label="Shape" variant="outline" size="sm" value={[shape]} onValueChange={(v) => { const to = SHAPES.find((s) => s.id === v[0]); if (v.length === 1 && to !== undefined) setShape(to.id) }}>
              {/* Each button is as wide as its label needs: "As the video" is longer than a ratio. */}
              {SHAPES.map((s) => <ToggleGroupItem key={s.id} value={s.id} className="flex-auto px-3 whitespace-nowrap">{s.label}</ToggleGroupItem>)}
            </ToggleGroup>
          </div>
          <label className="flex items-center justify-between gap-3">
            <span><span className="font-medium">Subtitles</span><span className="block text-xs text-muted-foreground">The words on the clip, with the spoken word marked.</span></span>
            <Switch aria-label="Subtitles" checked={subtitles} onCheckedChange={(v) => setSubtitles(v)} />
          </label>
        </form>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={close}>Cancel</Button>
          <Button type="submit" form="vs-make-clip" disabled={busy}>Make the clip <Kbd className="bg-white/15 text-inherit">↵</Kbd></Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
