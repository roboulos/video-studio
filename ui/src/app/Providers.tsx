// Providers: the outside services that do work for the studio, with their keys, in one place. The person sees which
// one transcribes the next video, connects or changes a key (on the studio's own page: a key never passes through the
// page or the chat), checks that a key works now, removes it, and chooses the transcriber. The server owns each fact
// (list_services, check_service, choose_transcriber, forget_service): this view draws them and computes nothing.
import { useCallback, useEffect, useState } from "react"
import { CheckIcon, CpuIcon, KeyRoundIcon, LoaderIcon, PlugIcon, XIcon } from "lucide-react"
import { siDeepgram, siElevenlabs } from "simple-icons"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { Host } from "../host"

type KeyIn = "environment" | "keychain" | "command" | "none" | "unknown"
type Job = "words" | "cleanup"
type Row = { id: string; name: string; does: string; jobs?: Job[]; connected: boolean; key_in: KeyIn; key_page: string; env: string }
export type Services = { transcriber: string; choice: string; cleaner?: string; cleaner_choice?: string; services: Row[]; local_ready?: boolean | null; say?: string; where?: string }
/** The machine that runs the studio, to start a sentence: "This computer", or its name. */
export function Where(s: Services | null): string {
  const w = s?.where ?? "your computer"
  return w === "your computer" ? "Your computer" : w
}
type Web = { origin: string; token: string }
type Check = { k: "idle" } | { k: "checking" } | { k: "ok"; say: string } | { k: "bad"; say: string }

const WHERE: Record<KeyIn, string> = {
  keychain: "Key in this computer's Keychain",
  environment: "Key from an environment variable",
  command: "Key from your settings store",
  none: "Not connected",
  unknown: "Key found",
}

/** list_services, read again when the tab gets the focus back: the person connected a service on its page. */
export function useServices(host: Host) {
  const [s, setS] = useState<Services | null>(null)
  const read = useCallback(() => { host.call("list_services", {}).then((r: Services) => setS(r)).catch(() => setS(null)) }, [host])
  useEffect(() => {
    read()
    window.addEventListener("focus", read)
    return () => window.removeEventListener("focus", read)
  }, [read])
  return { services: s, set: setS, read }
}

function useWeb(host: Host) {
  const [web, setWeb] = useState<Web | null>(null)
  useEffect(() => { host.call("studio_info", {}).then((i: any) => setWeb(i && typeof i.origin === "string" ? { origin: i.origin, token: i.token } : null)).catch(() => setWeb(null)) }, [host])
  return web
}

/** The services' own marks (simple-icons, CC0). A service with no mark there gets its first letter. */
const MARKS: Record<string, { path: string; hex: string }> = { deepgram: siDeepgram, elevenlabs: siElevenlabs }
const LETTER_HEX: Record<string, string> = { assemblyai: "2545D3" }
function Logo({ id, name }: { id: string; name: string }) {
  const m = MARKS[id]
  const hex = m?.hex ?? LETTER_HEX[id] ?? "6B6B76"
  // A black mark draws in the text colour, so it shows in a dark theme too.
  const dark = parseInt(hex.slice(0, 2), 16) + parseInt(hex.slice(2, 4), 16) + parseInt(hex.slice(4, 6), 16) < 90
  return (
    <span data-logo={id} aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-lg border bg-background">
      {m ? <svg viewBox="0 0 24 24" className="size-5" fill={dark ? "currentColor" : "#" + hex}><path d={m.path} /></svg>
        : <span className="text-[15px] font-bold" style={{ color: "#" + hex }}>{name.slice(0, 1)}</span>}
    </span>
  )
}

const JOB_NAME: Record<Job, string> = { words: "Words and speakers", cleanup: "Sound cleanup" }

function ProviderCard({ host, row, web, uses, changed }: { host: Host; row: Row; web: Web | null; uses: Job[]; changed: (s: Services) => void }) {
  const [check, setCheck] = useState<Check>({ k: "idle" })
  const keyIn: KeyIn = (["environment", "keychain", "command", "none"] as const).find((x) => x === row.key_in) ?? "unknown"
  const managed = keyIn === "environment" || keyIn === "command"
  const connect = () => {
    if (!web) { toast.error("The studio's key page is not running here. Ask Claude to connect " + row.name + "."); return }
    void host.openLink(web.origin + "/connect?service=" + row.id + "&token=" + encodeURIComponent(web.token))
  }
  const test = async () => {
    setCheck({ k: "checking" })
    try {
      const r: { ok: boolean; say: string } = await host.call("check_service", { service: row.id })
      setCheck(r.ok ? { k: "ok", say: r.say } : { k: "bad", say: r.say })
    } catch (e: unknown) { setCheck({ k: "bad", say: e instanceof Error ? e.message : String(e) }) }
  }
  const remove = async () => {
    try {
      const r: Services = await host.call("forget_service", { service: row.id })
      changed(r)
      setCheck({ k: "idle" })
      if (r.say) toast(r.say)
    } catch (e: unknown) { toast.error(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <li data-provider={row.id} data-connected={row.connected} className="flex flex-col gap-2 rounded-xl border bg-card p-3">
      <div className="flex items-start gap-3">
        <Logo id={row.id} name={row.name} />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <strong className="text-[13.5px] font-semibold">{row.name}</strong>
            {(row.jobs ?? []).map((j) => <Badge key={j} variant={uses.includes(j) ? "secondary" : "outline"} data-job={j} className="h-5 text-[11px]">{JOB_NAME[j]}</Badge>)}
          </div>
          <span className="text-[12.5px] text-muted-foreground">{row.does}</span>
        </div>
        <span data-key-in={keyIn} className={"flex shrink-0 items-center gap-1 text-xs " + (row.connected ? "text-success" : "text-muted-foreground")}>
          {row.connected ? <KeyRoundIcon className="size-3.5" aria-hidden="true" /> : null}{WHERE[keyIn]}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-2 pl-12">
        {managed ? null : <Button size="sm" variant={row.connected ? "outline" : "default"} onClick={connect}>{row.connected ? "Change key" : "Add " + row.name + " key"}</Button>}
        {row.connected ? <Button size="sm" variant="outline" onClick={() => void test()} disabled={check.k === "checking"}>
          {check.k === "checking" ? <LoaderIcon className="animate-spin" aria-hidden="true" /> : null}Test</Button> : null}
        {row.connected && !managed ? <Button size="sm" variant="ghost" onClick={() => void remove()}>Remove key</Button> : null}
        {managed ? <Tooltip>
          <TooltipTrigger render={<span className="text-xs text-muted-foreground underline decoration-dotted underline-offset-2" tabIndex={0} />}>Managed outside the studio</TooltipTrigger>
          <TooltipContent>{keyIn === "environment" ? "The variable " + row.env + " holds this key. Change it there." : "Your settings give this key (key_command). Change it in your settings store."}</TooltipContent>
        </Tooltip> : null}
        {!row.connected ? <a className="text-xs text-muted-foreground underline-offset-2 hover:underline" href={row.key_page} target="_blank" rel="noopener">Get a key</a> : null}
      </div>
      {check.k === "ok" || check.k === "bad" ? (
        <span role="status" data-check={check.k} className={"flex items-center gap-1.5 pl-12 text-xs " + (check.k === "ok" ? "text-success" : "text-destructive")}>
          {check.k === "ok" ? <CheckIcon className="size-3.5" aria-hidden="true" /> : <XIcon className="size-3.5" aria-hidden="true" />}{check.say}
        </span>
      ) : null}
    </li>
  )
}

/** One job: who does it now, and the choice. The person's computer is the backup, last and quiet. */
function JobRow({ job, now, choice, rows, backup, backupNote, choose }: { job: Job; now: string; choice: string; rows: Row[]; backup: string; backupNote: string
  choose: (c: string) => void }) {
  const able = rows.filter((r) => r.connected && (r.jobs ?? []).includes(job))
  const off = job === "cleanup" ? "off" : null
  const nowName = now === "local" ? backup : now === "none" ? "Nobody" : rows.find((r) => r.id === now)?.name ?? now
  const value = choice === "local" || choice === "off" || choice === "auto" || able.some((r) => r.id === choice) ? choice : "auto"
  return (
    <section data-job-row={job} className="flex flex-col gap-1.5" aria-label={JOB_NAME[job]}>
      <div className="flex items-center gap-2">
        <strong className="text-[13px] font-semibold">{JOB_NAME[job]}</strong>
        <span data-job-now={now} className={"ml-auto text-xs " + (now === "local" || now === "none" ? "text-warning" : "text-success")}>
          {now === "none" ? "Not done: add a key" : nowName + (now === "local" ? " (backup, slow)" : "")}
        </span>
      </div>
      <ToggleGroup aria-label={JOB_NAME[job]} value={[value]} onValueChange={(v) => { const c = (v as string[])[0]; if (c && c !== value) choose(c) }} variant="outline" size="sm" className="w-full flex-wrap">
        <ToggleGroupItem value="auto" className="flex-1 whitespace-nowrap">Fastest key</ToggleGroupItem>
        {able.map((r) => <ToggleGroupItem key={r.id} value={r.id} className="flex-1 whitespace-nowrap">{r.name}</ToggleGroupItem>)}
        <ToggleGroupItem value="local" className="flex-1 whitespace-nowrap text-muted-foreground" aria-label={"Backup: " + backup}>Backup</ToggleGroupItem>
        {off ? <ToggleGroupItem value="off" className="flex-1 text-muted-foreground">Off</ToggleGroupItem> : null}
      </ToggleGroup>
      <span className="flex items-center gap-1.5 text-[11.5px] text-muted-foreground"><CpuIcon className="size-3" aria-hidden="true" />{backupNote}</span>
    </section>
  )
}

export function ProvidersDialog({ host, close }: { host: Host; close: () => void }) {
  const { services, set } = useServices(host)
  const web = useWeb(host)
  const call = async (tool: string, choice: string) => {
    try { set(await host.call(tool, { choice })) } catch (e: unknown) { toast.error(e instanceof Error ? e.message : String(e)) }
  }
  const backup = Where(services)
  const uses = (id: string): Job[] => [...(services?.transcriber === id ? ["words" as Job] : []), ...(services?.cleaner === id ? ["cleanup" as Job] : [])]
  return (
    <Dialog open onOpenChange={(o) => { if (!o) close() }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-[560px]" data-providers="">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><PlugIcon className="size-4" aria-hidden="true" />Providers</DialogTitle>
          <DialogDescription>Bring your own keys. Each one takes a slow job off {backup === "Your computer" ? "your computer" : backup}, and you pay the service directly, with no markup. Keys never pass through the chat.</DialogDescription>
        </DialogHeader>
        {services === null ? <span className="text-sm text-muted-foreground" role="status">Reading the providers…</span> : (
          <div className="flex flex-col gap-5">
            <section className="flex flex-col gap-2" aria-label="Your keys">
              <span className="text-[11px] font-semibold tracking-[.06em] text-muted-foreground uppercase">Your keys</span>
              <ul className="m-0 flex list-none flex-col gap-2 p-0">
                {services.services.map((r) => <ProviderCard key={r.id} host={host} row={r} web={web} uses={uses(r.id)} changed={set} />)}
              </ul>
            </section>
            <section className="flex flex-col gap-4" aria-label="Who does each job">
              <span className="text-[11px] font-semibold tracking-[.06em] text-muted-foreground uppercase">Who does each job</span>
              <JobRow job="words" now={services.transcriber} choice={services.choice} rows={services.services} backup={backup}
                backupNote={"Backup: Whisper on " + (backup === "Your computer" ? "your computer" : backup) + ". Private, and many minutes for each video. " + (services.local_ready ? "Installed." : "Downloads 1.6 GB the first time.")}
                choose={(c) => void call("choose_transcriber", c)} />
              <JobRow job="cleanup" now={services.cleaner ?? "none"} choice={services.cleaner_choice ?? "auto"} rows={services.services} backup={backup}
                backupNote="For talks on 2 to 4 cameras: noise and room sound out of each mic before the mix."
                choose={(c) => void call("choose_cleanup", c)} />
            </section>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}

/** The title bar's door to the providers: a plug, with a dot when no service is connected. */
export function ProvidersButton({ host, onOpen, compact = false }: { host: Host; onOpen: () => void; compact?: boolean }) {
  const { services } = useServices(host)
  const none = services !== null && services.transcriber === "local"
  return (
    <Tooltip>
      <TooltipTrigger render={<Button variant="ghost" size={compact ? "icon-sm" : "sm"} aria-label="Providers" data-providers-button="" onClick={onOpen} className="relative gap-1.5" />}>
        <PlugIcon aria-hidden="true" />{compact ? null : "Providers"}
        {none ? <span className="absolute top-1 right-1 size-1.5 rounded-full bg-warning" aria-hidden="true" /> : null}
      </TooltipTrigger>
      <TooltipContent>{none ? "No key for the words yet: add one for words in seconds" : "Your keys and the services that do each job"}</TooltipContent>
    </Tooltip>
  )
}
