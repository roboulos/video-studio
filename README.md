# Video Studio

Edit talk videos from a script and notes. An MCP server (official Python SDK, spec 2026-07-28) holds projects and typed edit ops; an MCP App (ext-apps 2.0.4, spec 2026-01-26) is the editor: instant preview, script editing, camera timeline, undo and export.

- Claude Code: `claude plugin marketplace add <owner>/video-studio` (the GitHub name of this repo) or `claude plugin marketplace add <this folder>`, then `claude plugin install video-studio@video-studio`. The server needs `uv` (https://docs.astral.sh/uv/). The first start on a computer installs the engine (about 380 MB) in the background: video-studio connects at once with one tool, `video_studio_setup_status`, which shows the progress. The log is `~/.video-studio/setup.log`. When the setup is done, reconnect video-studio (`/mcp`) or restart Claude to get the editing tools. The server then downloads ffmpeg and the models on its first run.
- Snappy: `plugin_install` with `source` = this folder.
- Fast words: with no service, Whisper transcribes on this computer (about 10 minutes for 2 minutes of talk under load, 16 Dec 2026). Connect Deepgram or AssemblyAI once (the library's "Connect Deepgram" button, or the `connect_service` tool): a page of this computer checks the key with the service and keeps it in the macOS Keychain, item "Video Studio". An environment variable (`DEEPGRAM_API_KEY`, `ASSEMBLYAI_API_KEY`) comes first. A Mac with a service does not download the 1.6 GB Whisper model. `choose_transcriber` "local" keeps the sound on this computer.
- Where the server runs: `~/.video-studio/config.json` `{"host": "<ssh name>", "remote_dir": "<path there>"}`, or nothing to run here.

Skills (each one is `skills/<name>/SKILL.md`):

- `video-studio`: the tool guide. The other skills read it for the detail of each tool.
- `start`: asks what the person wants today, then hands over to one of the skills below.
- `new-episode`: brings in one video or 2 to 4 cameras, learns who talks, and keeps her notes.
- `long-form`: her notes become cuts, then the ums and pauses (after she hears the count), the intro, the subtitles, a preview, and the export of the video and an MP3.
- `clips`: the platform, how many, how long, the moments, a picture of each clip, then the export of the clips.
- `captions`: the doubtful words and the names, places and numbers, one question at a time, then the export again.

Each interview skill asks one question at a time, with a recommended answer. It exports or deletes only after the person says yes.

`mcp.json` is the one server declaration for both hosts (`${CLAUDE_PLUGIN_ROOT}`, which Snappy also expands); `.claude-plugin/plugin.json` points at it.

Build the editor: `cd ui && npm ci && npm run build` (writes `ui/dist/editor.html`, which the server serves).
