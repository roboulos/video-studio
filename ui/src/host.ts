// The one seam between the editor and the host it runs in. MCP Apps (Claude, Snappy, ChatGPT, VS Code) today;
// a Snappy artifact frame can implement the same interface.
import { App, applyDocumentTheme, applyHostFonts, applyHostStyleVariables } from "@modelcontextprotocol/ext-apps";
import { Client, StreamableHTTPClientTransport } from "@modelcontextprotocol/client";
import { toast } from "sonner";
import { toolSentence } from "./model";

export interface Host {
  /** Call one of the server's tools; resolves its structured result, rejects with the tool's own message. */
  call<T = any>(name: string, args: Record<string, unknown>): Promise<T>;
  /** Read a media resource into a Blob. */
  media(uri: string): Promise<Blob>;
  /** A URL the page can stream from directly (Range requests), when the host has one; else null and media() is used. */
  mediaUrl(projectId: string): string | null;
  /** Tell the model what the person points at (no reply is triggered). */
  context(text: string, data: Record<string, unknown>): void;
  /** Give a request to Claude, by the first road that works: put it in the chat when the host takes a message, else
   *  copy it to the clipboard for the person to paste. It says which road it used, in a toast and in its answer. */
  ask(text: string): Promise<AskRoad>;
  /** Whether the host takes a message from the editor. With false, ask copies the request. */
  canAsk(): boolean;
  canFullscreen(): boolean;
  fullscreen(): Promise<void>;
  /** Keep a value in the address that the person sees, so a reload or a shared link opens the same view; null takes
   *  it out. A frame of a chat host has no address of its own to keep. */
  address(key: string, value: string | null): void;
  /** The project the opening tool call named; null when the host opened the library. */
  projectId(): Promise<string | null>;
  /** Open a page of this computer (the connect page of a service) in the person's browser. */
  openLink(url: string): Promise<void>;
}

/** The road that a request for Claude took. "failed": no road worked, and a toast said why. */
export type AskRoad = "sent" | "copied" | "failed";

/** The last road of ask: the request goes to the clipboard, and a toast says where to paste it. */
function copyRequest(text: string): Promise<AskRoad> {
  return navigator.clipboard.writeText(text).then(
    (): AskRoad => { toast("The request is copied. Paste it in your chat with Claude."); return "copied"; },
    (e: unknown): AskRoad => { toast.error("The request could not be copied: " + (e instanceof Error ? e.message : String(e))); return "failed"; },
  );
}

/** The answer of a tool call. A call that the tool refused throws the sentence of the refusal: toolSentence takes
 *  the envelope of the call away, so each place that shows the error to the person shows the sentence only. */
function unwrap(tool: string, r: any): any {
  if (r?.isError) {
    const parts: unknown[] = Array.isArray(r.content) ? r.content : [];
    const text = parts.flatMap((c: any) => (typeof c?.text === "string" ? [c.text] : [])).join(" ").trim();
    throw new Error(toolSentence(tool, text));
  }
  let sc = r?.structuredContent;
  if (sc && typeof sc === "object" && Object.keys(sc).length === 1 && "result" in sc) sc = sc.result;
  if (sc !== undefined) return sc;
  const text = (r?.content ?? []).find((c: any) => c.type === "text")?.text;
  try { return text ? JSON.parse(text) : null; } catch { return text; }
}

export async function connectMcpApp(): Promise<Host> {
  const app = new App({ name: "video-studio-editor", version: "0.3.0" });
  let resolveId: (id: string | null) => void;
  const idReady = new Promise<string | null>((r) => (resolveId = r));
  // Registered before connect: the tool result can arrive first.
  // open_editor names a project; open_studio does not, and then the library opens.
  app.ontoolinput = (p: any) => { const id = p?.arguments?.project_id; if (typeof id === "string") resolveId(id); };
  app.ontoolresult = (r: any) => { const id = r?.structuredContent?.project_id; resolveId(typeof id === "string" ? id : null); };
  app.onhostcontextchanged = (ctx: any) => theme(ctx);
  await app.connect();
  theme(app.getHostContext());
  let ctxTimer: number | undefined;
  return {
    async call(name, args) { return unwrap(name, await app.callServerTool({ name, arguments: args })); },
    mediaUrl() { return null; },
    async media(uri) {
      const r: any = await app.readServerResource({ uri });
      const c = r?.contents?.[0];
      if (!c?.blob) throw new Error("the preview came back empty");
      const bin = Uint8Array.from(atob(c.blob), (ch) => ch.charCodeAt(0));
      return new Blob([bin], { type: c.mimeType || "video/mp4" });
    },
    context(text, data) {
      if (!app.getHostCapabilities()?.updateModelContext) return;
      clearTimeout(ctxTimer);
      ctxTimer = window.setTimeout(() => { app.updateModelContext({ content: [{ type: "text", text }], structuredContent: data }).catch(() => {}); }, 400);
    },
    canAsk() { return Boolean(app.getHostCapabilities()?.message); },
    async ask(text) {
      // A host that takes no message: the request goes to the clipboard.
      if (!app.getHostCapabilities()?.message) return copyRequest(text);
      const r: any = await app.sendMessage({ role: "user", content: [{ type: "text", text }] });
      // A host that refused the message: the next road is the clipboard.
      if (r?.isError) return copyRequest(text);
      return "sent";
    },
    canFullscreen() {
      const ctx: any = app.getHostContext();
      return Boolean(ctx?.availableDisplayModes?.includes("fullscreen")) && ctx?.displayMode !== "fullscreen";
    },
    async fullscreen() { await app.requestDisplayMode({ mode: "fullscreen" }); },
    address() { /* The frame's address belongs to the host: the person never sees it, and a reload is the host's. */ },
    projectId() { return idReady; },
    async openLink(url) {
      // A chat host opens a link for its frame (ui/open-link). A host without it: a new tab, which a frame may refuse.
      if (app.getHostCapabilities()?.openLinks) { await app.openLink({ url }); return; }
      window.open(url, "_blank", "noopener");
    },
  };
}

function theme(ctx: any) {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
  const inset = ctx.safeAreaInsets;
  if (inset) for (const k of ["top", "right", "bottom", "left"]) document.documentElement.style.setProperty(`--inset-${k}`, `${inset[k] ?? 0}px`);
}

const TOKEN_KEY = "video-studio/token";
/** The token that this browser tab opened with, kept for a reload. null in a frame (a chat host gives the frame no
 *  token and no storage of its own), and in a tab that no studio link opened. */
export function tabToken(): string | null {
  return window.parent === window ? sessionStorage.getItem(TOKEN_KEY) : null;
}

/** Set or take out one value of the address, in place: no new entry in the browser history. */
function address(key: string, value: string | null): void {
  const q = new URLSearchParams(location.search);
  if (value === null) q.delete(key); else q.set(key, value);
  const text = q.toString();
  history.replaceState(null, "", location.pathname + (text === "" ? "" : "?" + text));
}

/** The same editor in a plain browser tab: the official MCP client over Streamable HTTP to the server's side-car. */
export async function connectWeb(token: string, projectId: string | null): Promise<Host> {
  const client = new Client({ name: "video-studio-editor-web", version: "0.3.0" });
  const transport = new StreamableHTTPClientTransport(new URL("/mcp", location.origin), {
    requestInit: { headers: { Authorization: `Bearer ${token}` } },
  });
  await client.connect(transport);
  // Keep the token out of the visible URL, and keep the rest of it (the project, the open panel). The tab holds the
  // token for a reload: a top-level tab has its own session storage, which ends when the tab closes.
  address("token", null);
  if (window.parent === window) sessionStorage.setItem(TOKEN_KEY, token);
  return {
    mediaUrl(pid) { return `/media/${encodeURIComponent(pid)}/preview?token=${encodeURIComponent(token)}`; },
    async call(name, args) { return unwrap(name, await client.callTool({ name, arguments: args })); },
    async media(uri) {
      const r: any = await client.readResource({ uri });
      const c = r?.contents?.[0];
      if (!c?.blob) throw new Error("the preview came back empty");
      const bin = Uint8Array.from(atob(c.blob), (ch) => ch.charCodeAt(0));
      return new Blob([bin], { type: c.mimeType || "video/mp4" });
    },
    context() {},
    canAsk() { return false; },
    // A browser tab has no chat: the request goes to the clipboard.
    ask(text) { return copyRequest(text); },
    canFullscreen() { return false; },
    async fullscreen() {},
    address,
    async projectId() { return projectId; },
    async openLink(url) { window.open(url, "_blank", "noopener"); },
  };
}
