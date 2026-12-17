// The library: add a video (drop, choose, or paste a link) and every video as a card. A new video opens in the
// editor as soon as its import starts: the editor shows the import's steps live.
import { useCallback, useEffect, useRef, useState } from "react"
import { ClapperboardIcon, Trash2Icon, UploadIcon, ZapIcon } from "lucide-react"
import { toast } from "sonner"
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Progress } from "@/components/ui/progress"
import { Skeleton } from "@/components/ui/skeleton"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { Host } from "../host"
import { clock } from "../model"
import { ImportCamerasDialog, isCameraCount } from "./ImportCameras"
import { TitleBar } from "./TitleBar"
import { ProvidersButton, ProvidersDialog, type Services, useServices, Where } from "./Providers"

/** One project of list_projects. clip_of is the id of the video that a clip is a part of. A whole video has null,
 *  and a studio before clips sends no such field. */
type Row = { id: string; name: string; ops: number; renders: number; status: "ready" | "working" | "failed"; step: string; duration_sec: number; width: number; height: number; clip_of?: string | null }
/** True for a clip whose video is in the list too: it is listed under that video and is no card of its own. */
function isClipOfListed(r: Row, rows: Row[]): boolean {
  return typeof r.clip_of === "string" && rows.some((v) => v.id === r.clip_of)
}
type Web = { origin: string; token: string }
type Upload = { status: "idle" } | { status: "sending"; name: string; sent: number; total: number } | { status: "starting"; name: string } | { status: "failed"; reason: string } | { status: "added"; name: string }

function useWeb(host: Host) {
  const [web, setWeb] = useState<Web | null | "loading">("loading")
  useEffect(() => { host.call("studio_info", {}).then((i: any) => setWeb(i && typeof i.origin === "string" ? { origin: i.origin, token: i.token } : null)) }, [host])
  return web
}

/** Where the words come from. Without a key the person's computer does it, slowly, so the note opens Providers. */
function WordsNote({ services, manage }: { services: Services | null; manage: () => void }) {
  if (services === null) return null
  const name = services.services.find((x) => x.id === services.transcriber)?.name
  if (services.transcriber !== "local") {
    return (
      <p data-words-by={services.transcriber} className="-mt-2 flex items-center gap-1.5 text-[13.5px] text-muted-foreground">
        <ZapIcon className="size-3.5 text-success" aria-hidden="true" />{name} transcribes your videos in seconds.
        <button type="button" className="underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-ring" onClick={manage}>Providers</button>
      </p>
    )
  }
  return (
    <div data-words-by="local" role="note" className="flex items-center gap-3 rounded-xl border bg-card px-4 py-3">
      <ZapIcon className="size-5 shrink-0 text-muted-foreground" aria-hidden="true" />
      <div className="flex min-w-0 flex-1 flex-col">
        <strong className="text-[13.5px] font-semibold">Bring your own keys</strong>
        <span className="text-[12.5px] text-muted-foreground">Without a key, {Where(services) === "Your computer" ? "your computer" : Where(services)} does the slow jobs as a backup: many minutes for each video. Add a Deepgram key and the words arrive in seconds.</span>
      </div>
      <Button size="sm" onClick={manage}>Add keys</Button>
    </div>
  )
}

/** Drop, choose or paste a link. Calls onStarted with the new project id as soon as the import starts. */
function AddPanel({ host, web, session, onStarted, big }: { host: Host; web: Web | null | "loading"; session: string | null; onStarted: (id: string, name: string) => void; big: boolean }) {
  const [up, setUp] = useState<Upload>({ status: "idle" })
  const [link, setLink] = useState("")
  const [over, setOver] = useState(false)
  const pick = useRef<HTMLInputElement>(null)
  const start = useCallback(async (source: string, name: string | null) => {
    setUp({ status: "starting", name: name ?? source })
    try {
      const args: Record<string, unknown> = { source }
      if (name) args.name = name
      if (session) args.session = session
      const job: any = await host.call("import_video", args)
      onStarted(job.result.project_id, name ?? source)
    } catch (e: unknown) { setUp({ status: "failed", reason: e instanceof Error ? e.message : String(e) }) }
  }, [host, session, onStarted])
  /** Send one file to the studio. It gives the source for an import ("upload:<id>"), or null when it failed (the
   *  panel then shows the reason). */
  const send = useCallback((f: File): Promise<string | null> => new Promise((done) => {
    if (web === "loading" || web === null) { setUp({ status: "failed", reason: "Uploading needs the studio's local link, which is not running here. Paste a link or a path instead." }); done(null); return }
    const xhr = new XMLHttpRequest()
    xhr.open("POST", web.origin + "/upload?name=" + encodeURIComponent(f.name))
    xhr.setRequestHeader("Authorization", "Bearer " + web.token)
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) setUp({ status: "sending", name: f.name, sent: e.loaded, total: e.total }) }
    xhr.onerror = () => { setUp({ status: "failed", reason: "The upload stopped. Check that the studio is running, then try again." }); done(null) }
    xhr.onload = () => {
      if (xhr.status !== 200) { setUp({ status: "failed", reason: "The studio refused the upload (" + xhr.status + ")." }); done(null); return }
      done("upload:" + JSON.parse(xhr.responseText).upload_id)
    }
    setUp({ status: "sending", name: f.name, sent: 0, total: f.size })
    xhr.send(f)
  }), [web])
  const bare = (f: File) => f.name.replace(/\.[^.]+$/, "")
  const upload = useCallback(async (f: File) => {
    const source = await send(f)
    if (source !== null) await start(source, bare(f))
  }, [send, start])
  /** Files that came together: 2 to 4 ask one talk or N videos; one file, or more than 4, is one video each. */
  const [asking, setAsking] = useState<File[] | null>(null)
  const came = useCallback((list: FileList | null | undefined) => {
    const files = Array.from(list ?? []).filter((f) => f.type.startsWith("video/") || /\.(mov|mp4|m4v|webm)$/i.test(f.name))
    if (isCameraCount(files.length)) setAsking(files)
    else for (const f of files) void upload(f)
  }, [upload])
  const talk = useCallback(async (files: File[], people: string[]) => {
    setAsking(null)
    const sources: string[] = []
    for (const f of files) {
      const source = await send(f)
      if (source === null) return
      sources.push(source)
    }
    const name = people.join(" and ")
    setUp({ status: "starting", name })
    try {
      const args: Record<string, unknown> = { sources, people }
      if (session) args.session = session
      const job: any = await host.call("import_cameras", args)
      onStarted(job.result.project_id, name)
    } catch (e: unknown) { setUp({ status: "failed", reason: e instanceof Error ? e.message : String(e) }) }
  }, [send, host, session, onStarted])
  const videos = useCallback(async (files: File[]) => {
    setAsking(null)
    for (const f of files) await upload(f)
  }, [upload])
  return (
    <div className="flex w-full flex-col gap-3" onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); came(e.dataTransfer.files) }}>
      {asking !== null ? <ImportCamerasDialog files={asking} onTalk={(people) => void talk(asking, people)} onVideos={() => void videos(asking)} onCancel={() => setAsking(null)} /> : null}
      <button type="button" onClick={() => pick.current?.click()} data-over={over}
        className={"group flex flex-col items-center justify-center gap-2 rounded-2xl border-[1.5px] border-dashed border-border bg-card transition-colors duration-150 ease-out hover:border-foreground/30 data-[over=true]:border-ring data-[over=true]:bg-accent " + (big ? "h-64" : "h-40")}>
        <UploadIcon className="size-7 text-muted-foreground transition-transform duration-200 ease-out group-hover:-translate-y-0.5" aria-hidden="true" />
        <strong className="text-[15px] font-semibold">Drop a video here</strong>
        <span className="text-[13px] text-muted-foreground">or choose a file · MP4, MOV, WebM</span>
      </button>
      <input ref={pick} type="file" accept="video/*,.mov,.mp4,.m4v,.webm" multiple hidden onChange={(e) => { came(e.target.files); e.target.value = "" }} />
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (link.trim()) start(link.trim(), null) }}>
        <Input value={link} onChange={(e) => setLink(e.target.value)} placeholder="Or paste a link: YouTube, Google Drive, a file URL" aria-label="Video link" />
        <Button type="submit" disabled={!link.trim()}>Import</Button>
      </form>
      {up.status === "sending" ? <div className="flex flex-col gap-1.5" role="status"><Progress value={(up.sent / Math.max(1, up.total)) * 100} /><span className="text-xs text-muted-foreground">Uploading {up.name} · {Math.round(up.sent / 1e6)} of {Math.round(up.total / 1e6)} MB</span></div> : null}
      {up.status === "starting" ? <span role="status" className="text-xs text-muted-foreground">Starting {up.name}…</span> : null}
      {up.status === "failed" ? <span role="alert" className="text-xs text-destructive">{up.reason}</span> : null}
      {up.status === "added" ? <strong role="status" className="text-sm text-success">Added. You can go back to the chat: it goes on from here.</strong> : null}
    </div>
  )
}

function Card({ r, clips, web, host, open, removed }: { r: Row
  /** The clips of this video. A clip is no card of its own: the card says how many there are, and lists them. */
  clips: Row[]; web: Web | null | "loading"; host: Host; open: (id: string) => void; removed: () => void }) {
  const [asking, setAsking] = useState(false)
  const [listed, setListed] = useState(false)
  const thumb = web !== "loading" && web !== null ? web.origin + "/media/" + encodeURIComponent(r.id) + "/thumb.jpg?token=" + encodeURIComponent(web.token) : ""
  return (
    <div data-video-card={r.id} className="group relative overflow-hidden rounded-xl border bg-card text-left shadow-sm transition-shadow duration-150 ease-out hover:shadow-md">
      <button type="button" className="block w-full text-left" aria-label={r.name} onClick={() => r.status !== "failed" && open(r.id)}>
        <div className="relative h-36 bg-muted">
          {thumb && (r.status !== "working" || r.width) ? <img src={thumb} alt="" className="size-full object-cover" /> : <Skeleton className="size-full rounded-none" />}
          {r.duration_sec ? <span className="absolute right-2 bottom-2 rounded-md bg-black/55 px-1.5 py-0.5 font-mono text-[11px] text-white">{clock(r.duration_sec)}</span> : null}
        </div>
        <div className="flex flex-col gap-0.5 px-3 py-2.5">
          <strong className="truncate text-[13px] font-semibold">{r.name}</strong>
          <span className={"text-xs " + (r.status === "failed" ? "text-destructive" : "text-muted-foreground")}>
            {r.status === "working" ? r.step || "Getting it ready" : r.status === "failed" ? "Stopped: " + r.step : r.ops ? r.ops + " edit" + (r.ops === 1 ? "" : "s") : "No edits yet"}
          </span>
        </div>
      </button>
      {clips.length > 0 ? (
        <div className="border-t px-1.5 py-1">
          <button type="button" aria-expanded={listed} onClick={() => setListed(!listed)} className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
            <ClapperboardIcon className="size-3.5" aria-hidden="true" />{clips.length} {clips.length === 1 ? "clip" : "clips"}
          </button>
          {listed ? (
            <ul className="m-0 flex list-none flex-col p-0 pb-0.5">
              {clips.map((c) => (
                <li key={c.id}><button type="button" data-clip-row={c.id} onClick={() => open(c.id)} className="w-full truncate rounded-md px-1.5 py-1 text-left text-[12.5px] hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">{c.name}</button></li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      <Tooltip>
        <TooltipTrigger render={<Button variant="secondary" size="icon-sm" className="absolute top-2 right-2 opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100" aria-label={"Delete " + r.name} onClick={() => setAsking(true)} />}><Trash2Icon /></TooltipTrigger>
        <TooltipContent>Delete</TooltipContent>
      </Tooltip>
      <AlertDialog open={asking} onOpenChange={setAsking}>
        <AlertDialogContent>
          <AlertDialogHeader><AlertDialogTitle>Delete “{r.name}”?</AlertDialogTitle><AlertDialogDescription>Its prepared video, preview, edits and exports go too. The original file is not touched.</AlertDialogDescription></AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => host.call("delete_project", { project_id: r.id, confirm_name: r.name }).then(removed).catch((e: unknown) => toast.error(e instanceof Error ? e.message : String(e)))}>Delete</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}

export function Library({ host, open }: { host: Host; open: (id: string) => void }) {
  const web = useWeb(host)
  const { services } = useServices(host)
  // ?providers=1 opens the Providers view at once: a link that Claude can give, to the keys.
  const [providers, setProviders] = useState(() => new URLSearchParams(location.search).get("providers") === "1")
  const [rows, setRows] = useState<Row[] | "loading">("loading")
  const load = useCallback(() => host.call("list_projects", {}).then((r: Row[]) => setRows(r)), [host])
  useEffect(() => { load() }, [load])
  return (
    <div className="flex h-dvh flex-col bg-background">
      <TitleBar title="Video Studio" status={"On " + (Where(services) === "Your computer" ? "your computer" : Where(services))}><ProvidersButton host={host} onOpen={() => setProviders(true)} /></TitleBar>
      {providers ? <ProvidersDialog host={host} close={() => setProviders(false)} /> : null}
      <main className="flex flex-1 justify-center overflow-auto bg-[var(--vs-canvas)] px-6 py-12">
        <div className="flex w-full max-w-[720px] flex-col gap-4">
          <h1 className="text-[22px] font-semibold tracking-tight">Add a video</h1>
          <p className="-mt-2 text-[13.5px] text-muted-foreground">It is prepared and transcribed. Then you cut it by its words, or tell Claude what to change.</p>
          <WordsNote services={services} manage={() => setProviders(true)} />
          <AddPanel host={host} web={web} session={null} onStarted={(id) => open(id)} big />
          {rows === "loading" ? <div className="grid grid-cols-3 gap-3 pt-6">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-48 rounded-xl" />)}</div> : null}
          {rows !== "loading" && rows.length ? (
            <>
              <h2 className="pt-6 text-[11px] font-semibold tracking-[.06em] text-muted-foreground uppercase">Your videos</h2>
              <div className="grid grid-cols-[repeat(auto-fill,minmax(200px,1fr))] gap-3">
                {/* A clip is listed under its video. A clip whose video is not in the list keeps a card, so the person can reach it. */}
                {rows.filter((r) => !isClipOfListed(r, rows)).map((r) => <Card key={r.id} r={r} clips={rows.filter((c) => c.clip_of === r.id)} web={web} host={host} open={open} removed={load} />)}
              </div>
            </>
          ) : null}
        </div>
      </main>
    </div>
  )
}

/** The page an agent's request opens (URL elicitation): add a video, then go back to the chat. */
export function AddPage({ host, session }: { host: Host; session: string }) {
  const web = useWeb(host)
  const [added, setAdded] = useState("")
  return (
    <div className="flex h-dvh flex-col bg-background">
      <TitleBar title="Video Studio" status="Add a video for Claude" />
      <main className="flex flex-1 items-center justify-center bg-[var(--vs-canvas)] p-6">
        <div className="flex w-full max-w-[620px] flex-col gap-4">
          <h1 className="text-[22px] font-semibold tracking-tight">Add your video</h1>
          {added
            ? <strong role="status" className="text-[15px] text-success" data-state="added">Added {added}. You can go back to the chat: it goes on from here.</strong>
            : <AddPanel host={host} web={web} session={session} onStarted={(_id, name) => setAdded(name)} big />}
        </div>
      </main>
    </div>
  )
}
