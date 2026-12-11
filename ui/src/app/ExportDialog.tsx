// Export, as Motion's dialog does it: a format, progress with the step it is on, and at the end the checks the
// studio ran and the file. Progress comes from the studio's job events, not from polling.
import { useEffect, useState } from "react"
import { AlertTriangleIcon, CheckIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Progress } from "@/components/ui/progress"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import type { Host } from "../host"
import { Switch } from "@/components/ui/switch"
import { type State, Unread, clock, visibleLength } from "../model"
import type { Derived } from "./Editor"

type Format = "video" | "9:16" | "audio"
/** subtitles is "burned" or "none" from a studio that has subtitles. A studio before them sends no such field. */
type Checks = { ok: boolean; av_drift_ms: number; cuts_inside_words: number; subtitles?: unknown }
/** A job as get_job answers it. A status that this page does not know is "unknown". secondsLeft is null until the
 *  server can tell (5 % done), and a server before 0.15.2 sends none. */
type Job = { status: "working" | "completed" | "failed" | "cancelled" | "unknown"; progress: number; phase: string; error: string; result: { checks?: Checks }; secondsLeft: number | null }
const statuses = ["working", "completed", "failed", "cancelled"] as const
function parseJob(raw: unknown): Job {
  const j = (raw ?? {}) as Record<string, unknown>
  const status = statuses.find((x) => x === j.status) ?? "unknown"
  return { status, progress: typeof j.progress === "number" ? j.progress : 0, phase: typeof j.phase === "string" ? j.phase : "",
    error: typeof j.error === "string" ? j.error : "", result: (j.result ?? {}) as { checks?: Checks },
    secondsLeft: typeof j.seconds_left === "number" ? j.seconds_left : null }
}
/** A number of seconds as m:ss. */
function minSec(s: number): string {
  const t = Math.max(1, Math.round(s))
  return Math.floor(t / 60) + ":" + String(t % 60).padStart(2, "0")
}
type Run = { k: "choose" } | { k: "working"; jobId: string; progress: number; phase: string; left: number | null; stopping: boolean } | { k: "done"; checks: Checks | null } | { k: "stopped" } | { k: "failed"; reason: string }

export function ExportDialog({ host, projectId, st, d, jobsTick, close, refresh }: { host: Host; projectId: string; st: State; d: Derived; jobsTick: number; close: () => void; refresh: () => Promise<unknown> }) {
  const [formats, setFormats] = useState<Format[]>(["video", "audio"])
  const [run, setRun] = useState<Run>({ k: "choose" })
  const jobId = run.k === "working" ? run.jobId : ""
  useEffect(() => {
    if (!jobId) return
    host.call("get_job", { project_id: projectId, job_id: jobId }).then((raw: unknown) => {
      const j = parseJob(raw)
      if (j.status === "working") setRun((r) => ({ k: "working", jobId, progress: j.progress, phase: j.phase, left: j.secondsLeft, stopping: r.k === "working" && r.stopping }))
      else if (j.status === "completed") { setRun({ k: "done", checks: j.result.checks ?? null }); refresh() }
      else if (j.status === "cancelled") setRun({ k: "stopped" })
      else setRun({ k: "failed", reason: j.error || (j.status === "unknown" ? "the studio sent a state of the export that this page does not know" : "the export stopped with no reason given") })
    }).catch((e: unknown) => setRun({ k: "failed", reason: e instanceof Error ? e.message : String(e) }))
  }, [jobId, jobsTick, host, projectId, refresh])
  // The subtitles of the project. With none (or with a field that could not be read) the dialog has no switch, and
  // the export sends no subtitles argument: the server then burns nothing, because nothing is on.
  const captions = st.captions
  const hasSubtitles = captions !== null && !(captions instanceof Unread)
  // The person's choice for this export. "auto": no choice yet. The switch then shows what the server does with no
  // subtitles argument (it burns them when they are on), it follows the project when the subtitles change, and the
  // export sends no argument, so the server is the one owner of that rule.
  const [choice, setChoice] = useState<{ k: "auto" } | { k: "chosen"; burn: boolean }>({ k: "auto" })
  const burn = choice.k === "chosen" ? choice.burn : captions !== null && !(captions instanceof Unread) && captions.on
  /** Save the caption file of the server as a file of this device: a Blob link with the name of the project. */
  const saveCaptions = (format: "srt" | "vtt") => host.call<unknown>("get_captions_file", { project_id: projectId, format }).then((text) => {
    if (typeof text !== "string") throw new Error("get_captions_file did not answer a text")
    const link = document.createElement("a")
    link.href = URL.createObjectURL(new Blob([text], { type: format === "srt" ? "application/x-subrip" : "text/vtt" }))
    link.download = st.name.replace(/[^\p{L}\p{N} _-]/gu, "-") + "." + format
    link.click()
    URL.revokeObjectURL(link.href)
    toast("The caption file " + link.download + " is saved.")
  }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))
  const start = () => host.call("start_render", choice.k === "chosen" ? { project_id: projectId, formats, subtitles: choice.burn } : { project_id: projectId, formats })
    .then((j: { job_id: string }) => setRun({ k: "working", jobId: j.job_id, progress: 0, phase: "Starting", left: null, stopping: false }))
    .catch((e: unknown) => setRun({ k: "failed", reason: e instanceof Error ? e.message : String(e) }))
  /** Stop the export: the server kills the render and deletes its partial files. Its answer is the end state. */
  const stop = () => {
    if (run.k !== "working") return
    setRun({ ...run, stopping: true })
    host.call("cancel_job", { project_id: projectId, job_id: run.jobId }).then((raw: unknown) => {
      const j = parseJob(raw)
      if (j.status === "cancelled") setRun({ k: "stopped" })
      else if (j.status === "completed") { setRun({ k: "done", checks: j.result.checks ?? null }); refresh() }
      else setRun({ k: "failed", reason: j.error || "the export did not stop: it is " + j.status })
    }).catch((e: unknown) => { toast.error(e instanceof Error ? e.message : String(e)); setRun((r) => (r.k === "working" ? { ...r, stopping: false } : r)) })
  }
  const last = st.renders[st.renders.length - 1]
  return (
    <Dialog open onOpenChange={(o) => { if (!o) close() }}>
      <DialogContent className="sm:max-w-[440px]">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            {run.k === "done" ? <><CheckIcon className="size-4 text-success" />Exported</> : run.k === "stopped" ? "Export stopped" : run.k === "failed" ? <><AlertTriangleIcon className="size-4 text-destructive" />The export stopped</> : "Export"}
          </DialogTitle>
          <DialogDescription>{st.name} · {clock(visibleLength(st, d.cuts))} after edits</DialogDescription>
        </DialogHeader>
        {run.k === "choose" ? (
          <ToggleGroup aria-label="Formats" multiple value={formats} onValueChange={(v) => setFormats(v as Format[])} variant="outline" className="w-full">
            <ToggleGroupItem value="video" className="flex-1">Video</ToggleGroupItem>
            <ToggleGroupItem value="9:16" className="flex-1">9:16 for social</ToggleGroupItem>
            <ToggleGroupItem value="audio" className="flex-1">Podcast audio</ToggleGroupItem>
          </ToggleGroup>
        ) : null}
        {run.k === "choose" && hasSubtitles ? (
          <label className="flex items-center justify-between gap-3 text-[13px]">
            <span>Burn subtitles into the video<span className="block text-xs text-muted-foreground">{burn ? "Each frame is encoded again, one time." : "The video has no subtitles in its picture."}</span></span>
            <Switch aria-label="Burn subtitles into the video" checked={burn} onCheckedChange={(v) => setChoice({ k: "chosen", burn: v })} />
          </label>
        ) : null}
        {run.k === "choose" && st.words.length > 0 ? (
          <div role="group" aria-label="Caption file" className="flex items-center justify-between gap-3 text-[13px]">
            <span>Caption file<span className="block text-xs text-muted-foreground">The subtitles as a file, with the times of the edited video.</span></span>
            <span className="flex gap-1.5"><Button size="sm" variant="outline" onClick={() => saveCaptions("srt")}>SRT</Button><Button size="sm" variant="outline" onClick={() => saveCaptions("vtt")}>VTT</Button></span>
          </div>
        ) : null}
        {run.k === "working" ? (
          <div className="flex flex-col gap-2" role="status">
            <Progress value={run.progress * 100} />
            <div className="flex justify-between gap-3 text-[12.5px] text-muted-foreground"><span>{run.stopping ? "Stopping the export" : run.phase}</span><span className="font-mono tabular-nums">{Math.round(run.progress * 100)} %</span></div>
            <p data-time-left="" className="text-[13px] font-medium text-foreground">{run.left === null ? "working out the time left" : "about " + minSec(run.left) + " left"}</p>
            <p className="text-[12.5px] leading-[18px] text-muted-foreground">Untouched parts are copied, not encoded again, so they keep their quality. Only the edited moments are encoded.</p>
          </div>
        ) : null}
        {run.k === "done" && run.checks ? (
          <ul className="list-disc pl-5 text-[12.5px] leading-[19px] text-muted-foreground">
            <li>{run.checks.ok ? "Plays through with no errors" : "A check failed: see Exports in the Edits tab"}</li>
            <li>Sound within {run.checks.av_drift_ms} ms of the picture</li>
            <li>{run.checks.cuts_inside_words === 0 ? "No cut inside a word" : run.checks.cuts_inside_words + " cuts inside a word"}</li>
            {/* What the job says about the subtitles in the picture. A studio before subtitles sends no such check. */}
            {run.checks.subtitles === "burned" ? <li data-check="subtitles">Subtitles: burned</li>
              : run.checks.subtitles === "none" ? <li data-check="subtitles">Subtitles: none</li>
              : <li data-check="subtitles">The studio sent no check of the subtitles</li>}
          </ul>
        ) : null}
        {run.k === "done" && !run.checks ? <p className="text-[12.5px] text-muted-foreground">The studio sent no checks for this export.</p> : null}
        {run.k === "failed" ? <p role="alert" className="text-[13px] text-destructive">{run.reason}</p> : null}
        <DialogFooter>
          {run.k === "choose" ? <><Button variant="outline" onClick={close}>Cancel</Button><Button disabled={!formats.length} onClick={start}>Export now</Button></> : null}
          {run.k === "working" ? <><Button variant="outline" onClick={close}>Close · it goes on</Button><Button variant="destructive" disabled={run.stopping} onClick={stop}>Stop export</Button></> : null}
          {run.k === "stopped" ? <><Button variant="outline" onClick={close}>Close</Button><Button onClick={() => setRun({ k: "choose" })}>Export again</Button></> : null}
          {run.k === "done" ? <><Button variant="outline" onClick={close}>Done</Button>{last ? <Button onClick={() => host.call("reveal_render", { project_id: projectId, render_id: last.id }).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))}>Show in Finder</Button> : null}</> : null}
          {run.k === "failed" ? <><Button variant="outline" onClick={close}>Close</Button><Button onClick={() => setRun({ k: "choose" })}>Try again</Button></> : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
