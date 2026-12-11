"""
importer.py: turn any video into a Video Studio project, one visible step at a time.

Steps (each written to project["pipeline"] as it starts and ends, so an editor can show what happens to the video):
  receive     the file: a path on this machine, an http(s) URL, gdrive:<id>, or upload:<id> from the editor
  prepare     an edit master: H.264 with a keyframe every 12 frames and no B-frames (edits then copy untouched GOPs),
              the source's shape kept, long side at most 1920, 30 fps, AAC 48 kHz
  preview     a small copy for instant playback in the editor
  transcribe  words, speakers and fillers (Deepgram nova-3); a missing key or tool skips it with the reason
  look        counts what can be tightened: fillers with a pause on both sides, pauses longer than 1.5 s
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import time
from typing import Callable, Dict, List

import kit
import smartedit as se
import transcribe

HERE = os.path.dirname(os.path.abspath(__file__))
STEPS = [("receive", "Receiving the video"), ("prepare", "Preparing it for editing"), ("preview", "Making the preview"),
         ("transcribe", "Transcribing words and speakers"), ("look", "Finding fillers and long pauses")]
FILLERS = {"uh", "um", "uhm", "umm", "er", "erm", "ah", "hmm", "mm", "mhm"}


def new_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "video"
    return f"{slug}-{secrets.token_hex(2)}"


def pipeline_fresh() -> List[Dict]:
    return [{"id": k, "label": label, "status": "pending", "detail": "", "progress": 0.0} for k, label in STEPS]


def _ffmpeg_progress(cmd: List[str], dur: float, on: Callable[[float], None]) -> None:
    p = subprocess.Popen(cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in p.stdout:
        if line.startswith("out_time_us=") and dur > 0:
            us = line.split("=", 1)[1].strip()
            if us.isdigit():
                on(min(0.99, int(us) / 1e6 / dur))
    err = p.stderr.read()
    if p.wait() != 0:
        raise RuntimeError(se.redact(err.strip().splitlines()[-1] if err.strip() else "ffmpeg failed"))


def run(pid: str, source: str, *, path_of: Callable[..., str], load: Callable, update: Callable,
        progress: Callable[[float, str], None]) -> Dict:
    """Do every step; each step's state is saved before and after it runs, through update (a fresh read under lock)."""
    def step(key: str, status: str, detail: str = "", frac: float = 0.0) -> None:
        def apply(p):
            for s in p["pipeline"]:
                if s["id"] == key:
                    s.update(status=status, detail=detail, progress=round(frac, 3))
            return p["pipeline"]
        pipeline = update(pid, apply)
        proj = {"pipeline": pipeline}
        done = sum(1 for s in proj["pipeline"] if s["status"] in ("done", "skipped"))
        progress(min(0.99, (done + (frac if status == "working" else 0)) / len(STEPS)), detail or dict(STEPS)[key])

    # receive (on a new Mac the tools arrive first; the step says so)
    kit.wait_ready(lambda f, part: step("receive", "working", f"Getting Video Studio ready on this Mac: {part}", f))
    step("receive", "working", "Receiving the video")
    if source.startswith("upload:"):
        src = os.path.join(os.path.dirname(path_of(pid)), "_uploads", source[7:])
        if not os.path.exists(src):
            raise RuntimeError("the upload is not on the server any more: upload the file again")
    else:
        src = se.cached(source)
    if not os.path.exists(src):
        raise RuntimeError(f"no file at {source}")
    info = se.probe(src)
    if not info["has_audio"]:
        raise RuntimeError("This video has no sound track. Video Studio edits a video by its words, so it needs the sound.")
    step("receive", "done", f"{info['w']}×{info['h']}, {se.clock_text(info['duration'])}")

    # prepare
    step("prepare", "working", "Preparing it for editing")
    master = path_of(pid, "master.mp4")
    w, h = info["w"], info["h"]
    scale = "scale='if(gt(iw,ih),min(1920,iw),-2)':'if(gt(iw,ih),-2,min(1920,ih))'"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-map", "0:v:0", "-map", "0:a:0",
           "-vf", f"{scale},fps=30,format=yuv420p,setsar=1", *se.h264("6000k"), "-profile:v", "high",
           "-bf", "0", "-g", "12", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
           "-video_track_timescale", "15360", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
           master + ".part.mp4"]
    _ffmpeg_progress(cmd, info["duration"], lambda f: step("prepare", "working", "Preparing it for editing", f))
    os.replace(master + ".part.mp4", master)
    m = se.probe(master)
    step("prepare", "done", f"{m['w']}×{m['h']} at 30 fps")

    # thumbnail
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{min(10.0, m['duration'] * 0.1):.2f}", "-i", master,
                    "-frames:v", "1", "-vf", "scale='if(gt(iw,ih),480,-2)':'if(gt(iw,ih),-2,480)'", "-q:v", "4", path_of(pid, "thumb.jpg")], check=True)

    # preview: one tile, the master's shape, small
    step("preview", "working", "Making the preview")
    tw, th = (480, round(480 * m["h"] / m["w"] / 2) * 2) if m["w"] >= m["h"] else (round(480 * m["w"] / m["h"] / 2) * 2, 480)
    prev = path_of(pid, "preview.mp4")
    _ffmpeg_progress(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", master, "-vf", f"scale={tw}:{th},fps=30",
                      *se.h264("450k"), "-g", "30", "-bf", "0", "-c:a", "aac", "-b:a", "64k", "-ac", "1",
                      "-movflags", "+faststart", prev + ".part.mp4"], m["duration"], lambda f: step("preview", "working", "Making the preview", f))
    os.replace(prev + ".part.mp4", prev)
    info = {"path": prev, "tiles": ["A"], "tile_w": tw, "tile_h": th, "source": "cameras", "bytes": os.path.getsize(prev), "duration_sec": round(m["duration"], 3)}
    update(pid, lambda p: p.__setitem__("preview", info))
    step("preview", "done", f"{os.path.getsize(prev) // 1_000_000} MB")

    # transcribe
    step("transcribe", "working", "Transcribing words and speakers")
    audio = path_of(pid, "audio16k.m4a")
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", master, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "64k", audio], check=True)
    transcript = path_of(pid, "transcript.json")
    names = [n for n in re.split(r"[^\w']+", load(pid)["name"]) if len(n) > 2 and n[0].isupper()][:6]
    try:
        got = transcribe.run(audio, transcript, path_of(pid, "turns.json"), names,
                             lambda f: step("transcribe", "working", "Transcribing words and speakers", f))
    except Exception as e:  # the video stays editable without words; the step says why
        step("transcribe", "skipped", f"No transcript: {se.redact(str(e))[:160]}")
        words = []
    else:
        words = json.load(open(transcript))["results"]["channels"][0]["alternatives"][0]["words"]
        spk = sorted({w.get("speaker", 0) for w in words})

        def heard(p):
            p["transcript"] = transcript
            p["transcript_engine"] = transcribe.ENGINE
            p["speakers"] = {str(s): f"Speaker {i + 1}" for i, s in enumerate(spk)}
            p["speakers_named"] = []  # none named yet: setup asks who is speaking
        update(pid, heard)
        step("transcribe", "done", f"{got['words']} words, {got['speakers']} speaker{'s' if got['speakers'] != 1 else ''}")

    # look
    step("look", "working", "Finding fillers and long pauses")
    fillers = sum(1 for i, x in enumerate(words) if x["word"].lower().strip(".,?!") in FILLERS
                  and (i == 0 or x["start"] - words[i - 1]["end"] >= 0.12) and (i + 1 == len(words) or words[i + 1]["start"] - x["end"] >= 0.12))
    pauses = sum(1 for a, b in zip(words, words[1:]) if b["start"] - a["end"] >= 1.5)
    update(pid, lambda p: p.__setitem__("suggestions", {"fillers": fillers, "pauses": pauses}))
    step("look", "done", f"{fillers} fillers and {pauses} long pauses can go" if words else "Nothing to look at without words")
    return {"project_id": pid, "duration_sec": round(m["duration"], 3), "words": len(words)}
