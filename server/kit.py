"""
kit.py: the machine parts Video Studio needs, fetched on first use, so it runs on any Mac with nothing installed by hand.

One owner for each part:
- ffmpeg and ffprobe: the static-ffmpeg build (8.0, with h264_videotoolbox, libx264 and aac), always, so every Mac runs
  the same tools; its folder goes first on PATH for this process and its children.
- speaker diarization: pyannote segmentation 3.0 and WeSpeaker ResNet34 (ONNX, run by sherpa-onnx), from the
  sherpa-onnx releases.
- words: Whisper large-v3-turbo (CTranslate2, run by faster-whisper), from Hugging Face. proof/words.json holds the
  measurement that chose it (server/measure_words.py), and test_transcribe.py holds this file to it.
Models live in <STUDIO_ROOT>/models. Downloads go to a .part file and are moved into place, under a file lock, so two
servers (Claude Desktop and Claude Code, say) that start together fetch each part once.
"""
from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.request
from typing import Callable, Dict, List, Literal, Optional

from pydantic import BaseModel

ROOT = os.environ.get("STUDIO_ROOT", os.path.expanduser("~/.video-studio"))
MODELS = os.path.join(ROOT, "models")
SEGMENTATION = os.path.join(MODELS, "sherpa-onnx-pyannote-segmentation-3-0", "model.onnx")
EMBEDDING = os.path.join(MODELS, "wespeaker_en_voxceleb_resnet34.onnx")
WHISPER = os.path.join(MODELS, "whisper-large-v3-turbo")
SEGMENTATION_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
EMBEDDING_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34.onnx"
# Whisper large-v3-turbo in CTranslate2 form, pinned to one revision of deepdml/faster-whisper-large-v3-turbo-ct2.
# Each file with its share of the 1622 MB; model.bin is most of it. preprocessor_config.json gives the 128 mel bands.
WHISPER_URL = "https://huggingface.co/deepdml/faster-whisper-large-v3-turbo-ct2/resolve/4df90f75321148c3a29a9e2351b7ddf8f5b115a8/"
WHISPER_FILES = [("config.json", 0.0001), ("preprocessor_config.json", 0.0001), ("tokenizer.json", 0.0017),
                 ("vocabulary.json", 0.0007), ("model.bin", 0.9974)]

PartId = Literal["ffmpeg", "speakers", "embeddings", "words"]


class Part(BaseModel):
    id: PartId
    label: str
    ready: bool
    mb: int


class Setup(BaseModel):
    status: Literal["ready", "working", "failed"]
    progress: float
    step: str
    error: str = ""
    parts: List[Part]


def _ffmpeg_dir() -> Optional[str]:
    from static_ffmpeg import run
    d = run.get_platform_dir()
    return d if os.path.exists(os.path.join(d, "ffmpeg")) and os.path.exists(os.path.join(d, "ffprobe")) else None


def _local_words() -> bool:
    """True when this computer transcribes (no service is connected, or the person chose "local"). Only then does it need
    the local Whisper, which is 1622 MB."""
    try:
        import services
        return services.transcriber() == "local"
    except Exception:
        return True


def parts() -> List[Part]:
    words = os.path.exists(os.path.join(WHISPER, "model.bin"))
    return [
        Part(id="ffmpeg", label="Video tools", ready=_ffmpeg_dir() is not None, mb=98),
        Part(id="speakers", label="Speaker finder", ready=os.path.exists(SEGMENTATION), mb=7),
        Part(id="embeddings", label="Voice matcher", ready=os.path.exists(EMBEDDING), mb=27),
    ] + ([Part(id="words", label="Transcriber", ready=words, mb=1622)] if words or _local_words() else [])


def use_ffmpeg() -> bool:
    """Put the static ffmpeg first on PATH when it is installed. True when it is."""
    d = _ffmpeg_dir()
    if d is None:
        return False
    if os.environ.get("PATH", "").split(os.pathsep)[0] != d:
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    return True


def _download(url: str, dest: str, on: Callable[[float], None]) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                on(got / total)
    os.replace(part, dest)


def _install_part(pid: PartId, on: Callable[[float], None]) -> None:
    if pid == "ffmpeg":
        # static_ffmpeg prints "Downloading ..." with print(), and the stdout of this process carries the MCP messages.
        # A swap of sys.stdout is not a fix: it holds for the whole process, and a stdio transport that starts during
        # the swap takes stderr as its wire (2026-12-11: the answer to initialize went to stderr, and the host timed
        # out). So the fetch runs in a child process whose stdout is our stderr (fd 2).
        subprocess.run([sys.executable, "-c", "from static_ffmpeg import run; run.get_or_fetch_platform_executables_else_raise()"],
                       stdin=subprocess.DEVNULL, stdout=2, check=True)
    elif pid == "speakers":
        tar = os.path.join(MODELS, "segmentation.tar.bz2")
        _download(SEGMENTATION_URL, tar, on)
        with tarfile.open(tar) as t:
            t.extractall(MODELS, filter="data")
        os.remove(tar)
    elif pid == "embeddings":
        _download(EMBEDDING_URL, EMBEDDING, on)
    elif pid == "words":
        part = WHISPER + ".part"
        shutil.rmtree(part, ignore_errors=True)
        done = 0.0
        for name, share in WHISPER_FILES:  # file by file, so the progress moves with the bytes
            _download(WHISPER_URL + name, os.path.join(part, name), lambda f, base=done, s=share: on(base + f * s))
            done += share
        shutil.rmtree(WHISPER, ignore_errors=True)
        os.replace(part, WHISPER)


_state: Dict[str, object] = {"status": "working", "progress": 0.0, "step": "", "error": ""}
_lock = threading.Lock()
_done = threading.Event()


def install() -> None:
    """Fetch each missing part, once, across processes. Safe to call again: ready parts are skipped."""
    os.makedirs(MODELS, exist_ok=True)
    with _lock, open(os.path.join(MODELS, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            todo = [p for p in parts() if not p.ready]
            total = sum(p.mb for p in todo) or 1
            done_mb = 0
            for p in todo:
                _state.update(step=p.label, progress=done_mb / total)
                _install_part(p.id, lambda f, base=done_mb, mb=p.mb: _state.update(progress=(base + f * mb) / total))
                done_mb += p.mb
            use_ffmpeg()
            _state.update(status="ready", progress=1.0, step="", error="")
        except Exception as e:  # the reason is shown to the person; a later call tries again
            _state.update(status="failed", error=f"{type(e).__name__}: {e}"[:300])
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            _done.set()


def start() -> None:
    """At server start: use what is installed, and fetch the rest in the background."""
    if all(p.ready for p in parts()):
        use_ffmpeg()
        _state.update(status="ready", progress=1.0)
        _done.set()
        return
    threading.Thread(target=install, daemon=True).start()


def setup() -> Setup:
    ps = parts()
    if all(p.ready for p in ps):
        use_ffmpeg()
        return Setup(status="ready", progress=1.0, step="", parts=ps)
    return Setup(status=_state["status"] if _state["status"] != "ready" else "working", progress=float(_state["progress"]),
                 step=str(_state["step"]), error=str(_state["error"]), parts=ps)


def wait_ready(on: Callable[[float, str], None]) -> None:
    """Block until every part is ready (an import that starts during first-run setup waits here), or raise."""
    if not all(p.ready for p in parts()):
        if _state["status"] == "failed" or not _done.is_set() and not any(t.name == "kit" for t in threading.enumerate()):
            _done.clear()
            threading.Thread(target=install, daemon=True, name="kit").start()
        while not _done.wait(1.0):
            on(float(_state["progress"]), str(_state["step"]))
        if not all(p.ready for p in parts()):
            raise RuntimeError("Video Studio could not fetch its tools: " + str(_state["error"]))
    use_ffmpeg()
