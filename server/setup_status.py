#!/usr/bin/env python3
"""
setup_status.py: the first-start server of Video Studio. Official MCP Python SDK (MCPServer), stdio transport.

A host such as Claude Code stops waiting for an MCP server after 30 s. The full environment of Video Studio is about
380 MB, and on a new Mac it does not exist yet. bin/video-studio-mcp starts this small server when `uv sync --check`
says that the full environment is not ready. This server answers the host at once, and starts one `uv sync` of the
full project in the background. Its log is <STUDIO_ROOT>/setup.log. When the sync is done, the next start of the
server is the full one.

This file runs in its own small environment (server/setup: the mcp package only). It imports nothing of the full
server. The tools of the full server need the packages of the full environment, so this process cannot serve them:
after the setup, the host must start the server again.

Inputs (set by bin/video-studio-mcp):
  VIDEO_STUDIO_FULL_PROJECT  the folder of the full uv project (server/)
  VIDEO_STUDIO_FULL_VENV     the folder of its environment
  STUDIO_ROOT                where setup.log and setup.json go (default ~/.video-studio)
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Literal, Optional

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel

ROOT = os.environ.get("STUDIO_ROOT", os.path.expanduser("~/.video-studio"))
LOG = os.path.join(ROOT, "setup.log")
STATE = os.path.join(ROOT, "setup.json")  # {"venv", "pid", "started"}: the newest sync that this computer started
EXIT = os.path.join(ROOT, "setup.exit")   # the exit code of that sync, written by its shell when it ends
LOCK = os.path.join(ROOT, "setup.lock")
PROJECT = os.environ.get("VIDEO_STUDIO_FULL_PROJECT", os.path.dirname(os.path.abspath(__file__)))
VENV = os.environ.get("VIDEO_STUDIO_FULL_VENV", "")

READY_MESSAGE = ("Video Studio is set up. Reconnect video-studio to load its tools: in Claude Code run /mcp, select "
                 "video-studio and reconnect, or restart Claude.")
INSTRUCTIONS = ("Video Studio installs its engine once on this computer (about 380 MB). Until that is done, this server has "
                "one tool: video_studio_setup_status. Call it to see the progress, and tell the person in one sentence. "
                "When its state is 'done', tell the person to reconnect video-studio (/mcp in Claude Code) or to "
                "restart Claude. Then the editing tools are there.")


class SetupStatus(BaseModel):
    state: Literal["running", "done", "failed", "unknown"]
    message: str
    elapsed_s: float
    packages_downloaded: int
    packages_to_download: int
    step: str
    log: str


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_state() -> dict:
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _exit_code() -> Optional[int]:
    try:
        with open(EXIT) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def start_sync() -> None:
    """Start one `uv sync` of the full project, unless a sync of the same environment runs now.

    The launcher starts this server only when `uv sync --check` fails, so an earlier sync that ended well is old
    (the lock changed, or the environment was removed): sync again.

    The sync runs in its own session, so it goes on when the host stops this server. A file lock makes two servers
    that start together (two Claude windows, say) start one sync."""
    os.makedirs(ROOT, exist_ok=True)
    with open(LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        st = _read_state()
        if st.get("venv") == VENV and _exit_code() is None and _alive(int(st.get("pid", 0)) or -1):
            return
        if os.path.exists(EXIT):
            os.remove(EXIT)
        uv = shutil.which("uv") or "uv"
        env = dict(os.environ, UV_PROJECT_ENVIRONMENT=VENV)
        env.pop("VIRTUAL_ENV", None)  # uv run set it to the small environment; the sync targets the full one
        # After the sync, one import of the full server warms the new environment: Python compiles each module, and
        # macOS reads each new library, once. Without it, the first start of the full server took more than 30 s on a
        # loaded Mac (2026-12-11), and the host gave up again. The import only defines the server; main() does not run.
        # The shell writes the exit code, so a later server knows the result after this one has stopped.
        script = ('echo "Video Studio setup: $(date)"; "$0" sync --project "$1" && echo "Warming up the engine" && '
                  '"$0" run --no-sync --project "$1" python -c "import studio_mcp"; c=$?; echo "$c" > "$2"; exit "$c"')
        with open(LOG, "w") as log:
            proc = subprocess.Popen(["/bin/sh", "-c", script, uv, PROJECT, EXIT], stdin=subprocess.DEVNULL, cwd=PROJECT,
                                    stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        with open(STATE + ".part", "w") as f:
            json.dump({"venv": VENV, "pid": proc.pid, "started": time.time()}, f)
        os.replace(STATE + ".part", STATE)


def status() -> SetupStatus:
    st = _read_state()
    try:
        with open(LOG, errors="replace") as f:
            lines = [ln.rstrip() for ln in f if ln.strip()]
    except OSError:
        lines = []
    started = [ln for ln in lines if ln.startswith("Downloading ")]
    done = [ln for ln in lines if ln.lstrip().startswith("Downloaded ")]
    step = next((ln.strip() for ln in reversed(lines) if not ln.startswith(" + ")), "")
    elapsed = round(time.time() - float(st.get("started", time.time())), 1)
    code = _exit_code() if st.get("venv") == VENV else None
    if code == 0:
        state, message = "done", READY_MESSAGE
    elif code is not None:
        state = "failed"
        message = (f"The setup stopped with code {code}. The last line of {LOG} says why. Fix that (a network "
                   "problem goes away by itself), then reconnect video-studio or restart Claude to try again.")
    elif st.get("venv") == VENV and _alive(int(st.get("pid", 0)) or -1):
        state = "running"
        got = f"{len(done)} of {len(started)} large downloads are in. " if started else ""
        message = (f"Video Studio installs its engine (one time, about 380 MB). {got}Call this tool again in 15 s.")
    else:
        state, message = "unknown", "No setup runs. Reconnect video-studio or restart Claude to start it."
    return SetupStatus(state=state, message=message, elapsed_s=elapsed, packages_downloaded=len(done),
                       packages_to_download=len(started), step=step, log=LOG)


mcp = MCPServer("video-studio", instructions=INSTRUCTIONS, version="setup")


@mcp.tool(name="video_studio_setup_status", title="Video Studio setup",
          annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
def video_studio_setup_status() -> SetupStatus:
    """The progress of the one-time setup of Video Studio on this computer. When the state is 'done', the person must
    reconnect video-studio (/mcp in Claude Code) or restart Claude to get the editing tools."""
    return status()


def main() -> None:
    if not VENV:
        sys.exit("setup_status.py: VIDEO_STUDIO_FULL_VENV is not set; start it through bin/video-studio-mcp")
    start_sync()
    mcp.run()


if __name__ == "__main__":
    main()
