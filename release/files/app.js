/* Video Studio in Snappy. The editor is one page, served by the video-studio MCP server on this Mac; this page frames
 * it from the link the agent writes (editor/link) and keeps the live layer around it: the agent at work, a named
 * handoff when the link no longer opens, the view the person is in. Nothing here edits video. */
(async () => {
  "use strict";
  const live = await Live.start({ agent: "Claude" });
  const { h } = live;

  const META = { v: "number", title: "string", "subtitle?": "string" };
  const LINK = { v: "number", project_id: "string", url: "string", at: "string" };
  const READY_MS = 12000;

  const titleEl = document.getElementById("title");
  const subEl = document.getElementById("subtitle");
  const stage = document.getElementById("stage");
  let meta = null, link = null, frame = null, readyTimer = 0, ready = false;

  function drawMeta() {
    titleEl.textContent = meta ? meta.title : "Video Studio";
    subEl.textContent = meta && meta.subtitle ? meta.subtitle : (link ? "Select words to cut, pick who is on screen, export when it plays right." : "");
    live.state(titleEl, meta, { note: false });
  }

  function empty() {
    stage.replaceChildren(h("div", { class: "empty" },
      h("strong", { text: "No recording open yet" }),
      h("span", { text: "Say in the chat which episode to open, or paste your notes. The editor opens here." })));
  }

  function expired() {
    ready = false;
    const note = h("div", { class: "card ghost", "data-sn-key": "editor/link", "data-sn-label": "the editor link" });
    live.limit(note, "The editor link no longer opens: Video Studio restarted since it was made.",
      `Open the Video Studio editor again for project ${link ? link.project_id : "this one"} and write the new link.`);
    stage.replaceChildren(h("div", { class: "empty" }, h("strong", { text: "The editor did not open" }), note));
  }

  function drawLink() {
    clearTimeout(readyTimer);
    if (!link) { frame = null; empty(); return; }
    let url;
    try { url = new URL(link.url); } catch { live.state(stage, { _live: { state: "error", note: "The editor link is not an address." } }); return; }
    if (url.hostname !== "127.0.0.1" && url.hostname !== "localhost") { expired(); return; } // only this Mac's own studio
    ready = false;
    frame = h("iframe", { class: "editor", src: url.href, title: "Video Studio editor", allow: "autoplay; fullscreen; clipboard-write", referrerpolicy: "no-referrer" });
    stage.replaceChildren(frame);
    readyTimer = setTimeout(() => { if (!ready) expired(); }, READY_MS);
    live.view.set({ selected: "editor/link", label: `the editor on ${link.project_id}`, project_id: link.project_id });
  }

  window.addEventListener("message", (e) => {
    if (!frame || e.source !== frame.contentWindow) return;
    const msg = e.data || {};
    if (msg.type === "video-studio/ready") { ready = true; clearTimeout(readyTimer); }
  });

  live.watchDoc("meta/main", META, (value) => { meta = value; drawMeta(); });
  live.watchDoc("editor/link", LINK, (value) => {
    const changed = !link || !value || value.url !== link.url;
    link = value;
    drawMeta();
    if (changed) drawLink();
  });
})();
