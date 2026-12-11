# Video Studio

Edit talk videos from a script and notes. An MCP server (official Python SDK, spec 2026-07-28) holds projects and typed edit ops; an MCP App (ext-apps 2.0.4, spec 2026-01-26) is the editor: instant preview, script editing, camera timeline, undo and export.

- Claude Code: `claude plugin marketplace add <owner>/video-studio` (the GitHub name of this repo) or `claude plugin marketplace add <this folder>`, then `claude plugin install video-studio@video-studio`. The server needs `uv` (https://docs.astral.sh/uv/). It downloads ffmpeg and the models on its first run.
- Snappy: `plugin_install` with `source` = this folder.
- Where the server runs: `~/.video-studio/config.json` `{"host": "<ssh name>", "remote_dir": "<path there>"}`, or nothing to run here.

`mcp.json` is the one server declaration for both hosts (`${CLAUDE_PLUGIN_ROOT}`, which Snappy also expands); `.claude-plugin/plugin.json` points at it.

Build the editor: `cd ui && npm ci && npm run build` (writes `ui/dist/editor.html`, which the server serves).
