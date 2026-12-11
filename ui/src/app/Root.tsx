// Which host the editor runs in (a browser tab with the studio's link, or an MCP Apps host), and which screen it shows.
import { useEffect, useState } from "react"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { type Host, connectMcpApp, connectWeb, tabToken } from "../host"
import { AddPage, Library } from "./Library"
import { Editor } from "./Editor"

type Screen =
  | { k: "boot" }
  | { k: "failed"; reason: string }
  | { k: "library"; host: Host }
  | { k: "add"; host: Host; session: string }
  /** at: the moment (master seconds) where the project opens, or null for the start of what it shows. */
  | { k: "editor"; host: Host; id: string; at: number | null }

export function Root() {
  const [screen, setScreen] = useState<Screen>({ k: "boot" })
  useEffect(() => {
    const q = new URLSearchParams(location.search)
    // After a reload the link no longer shows the token (connectWeb takes it out): the tab kept it.
    const linkToken = q.get("token"), project = q.get("project")
    const token = linkToken === null ? tabToken() : linkToken
    // A browser tab with no token has no way to the studio: a chat host always draws the page in a frame.
    if (token === null && window.parent === window) { setScreen({ k: "failed", reason: "this tab has no link to the running Video Studio. Ask Claude for a new link." }); return }
    const connect = token !== null ? connectWeb(token, project) : connectMcpApp()
    connect.then(async (host) => {
      const session = q.get("session")
      if (q.get("mode") === "add" && session) { setScreen({ k: "add", host, session }); return }
      const named = await Promise.race([host.projectId(), new Promise<null>((r) => setTimeout(() => r(null), 1500))])
      setScreen(named ? { k: "editor", host, id: named, at: null } : { k: "library", host })
      if (window.parent !== window) window.parent.postMessage({ type: "video-studio/ready", project: named }, "*")
    }).catch((e: unknown) => setScreen({ k: "failed", reason: e instanceof Error ? e.message : String(e) }))
  }, [])
  return (
    <TooltipProvider delay={350}>
      {screen.k === "boot" ? <div className="vs-boot" aria-busy="true" /> : null}
      {screen.k === "failed" ? <p role="alert" className="p-6 text-sm text-destructive">Video Studio could not start: {screen.reason}</p> : null}
      {screen.k === "library" ? <Library host={screen.host} open={(id) => { screen.host.address("project", id); setScreen({ k: "editor", host: screen.host, id, at: null }) }} /> : null}
      {screen.k === "add" ? <AddPage host={screen.host} session={screen.session} /> : null}
      {/* The editor of one project. open goes to another project (a clip, or the full video of a clip): the address
          takes its id, so a reload opens the same one, and the key makes a new editor for it. */}
      {screen.k === "editor" ? <Editor key={screen.id} host={screen.host} projectId={screen.id} startAt={screen.at} back={() => { screen.host.address("project", null); setScreen({ k: "library", host: screen.host }) }}
        open={(id, at) => { screen.host.address("project", id); setScreen({ k: "editor", host: screen.host, id, at: at === undefined ? null : at }) }} /> : null}
      <Toaster position="bottom-center" />
    </TooltipProvider>
  )
}
