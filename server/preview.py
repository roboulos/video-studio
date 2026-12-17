"""
preview.py: a small preview file for the editor. Every camera of a project sits side by side as one tile each,
on the master's timeline, with the episode's sound. One <video> then plays every angle in sync, and the editor
shows the tile of the camera the edit picks at each moment. Built once per project; cuts and camera ops never
need a new preview, because the editor applies them while it plays.

Sources, in order of fidelity:
  1. each camera's own media with its framing chain (cameras[].media, offset_sec, vf): the final framing;
  2. a split-screen render of the master (project "split_media", cameras stacked top to bottom): same moments,
     tighter framing, used when camera media cannot be read (a Drive quota, an offline file).
"""
from __future__ import annotations

import os
import subprocess
from typing import Callable, Dict, List

import smartedit as se

TILE_W, TILE_H, FPS, V_KBPS, A_KBPS = 270, 480, 30, 140, 48


def _tiles_from_cameras(cams: List[Dict], dur: float) -> (List[str], str):
    args, chains = [], []
    for i, c in enumerate(cams):
        src = se.cached(c["media"])
        # A tile is a quarter of the picture: the decoder skips the deblocking filter, 16 % faster on a 31-minute
        # talk, and the tiles differ by 44.8 dB PSNR (17 Dec 2026).
        args += ["-flags2", "+fast", "-skip_loop_filter", "all", "-ss", f"{c['offset_sec']:.4f}", "-t", f"{dur:.4f}", "-i", src]
        frame = (c.get("vf") or f"scale={TILE_W * 4}:{TILE_H * 4}:force_original_aspect_ratio=increase,crop={TILE_W * 4}:{TILE_H * 4}")
        chains.append(f"[{i}:v]setpts=PTS-STARTPTS,{frame},scale={TILE_W}:{TILE_H},fps={FPS},setsar=1[t{i}]")
    return args, ";".join(chains)


def _tiles_from_split(split: str, n: int) -> (List[str], str):
    parts = [f"[0:v]setpts=PTS-STARTPTS,split={n}" + "".join(f"[s{i}]" for i in range(n))]
    for i in range(n):
        parts.append(f"[s{i}]crop=iw:ih/{n}:0:{i}*ih/{n},scale={TILE_W}:{TILE_H}:force_original_aspect_ratio=increase,"
                     f"crop={TILE_W}:{TILE_H},fps={FPS},setsar=1[t{i}]")
    return ["-i", se.cached(split)], ";".join(parts)


def build(proj: Dict, root_abs: Callable[[str], str], out: str, progress: Callable[[float, str], None],
          duration: float = 0.0, sound: bool = True) -> Dict:
    """duration: the length of the talk, when the master does not exist yet (a talk on cameras makes it last).
    sound=False: the picture only, made before the episode's sound exists; add_sound puts the sound in later."""
    master = root_abs(proj["master"])
    dur = duration or se.probe(master)["duration"]
    cams = proj["cameras"]
    n = len(cams)
    source = "cameras"
    try:
        progress(0.02, "reading camera files")
        in_args, chains = _tiles_from_cameras([{**c, "media": root_abs(c["media"])} for c in cams], dur)
    except Exception as exc:
        if not proj.get("split_media"):
            raise
        source = f"split-screen render ({se.redact(str(exc))[:120]})"
        progress(0.02, "camera files unreadable: using the split-screen render")
        in_args, chains = _tiles_from_split(root_abs(proj["split_media"]), n)
    a_idx = len([a for a in in_args if a == "-i"])
    if sound:
        audio = root_abs(proj["audio_media"]) if proj.get("audio_media") else master
        sound_in, sound_out = ["-i", se.cached(audio)], ["-map", f"{a_idx}:a:0", "-c:a", "aac", "-b:a", f"{A_KBPS}k", "-ac", "1"]
    else:
        sound_in, sound_out = [], ["-an"]
    stack = "".join(f"[t{i}]" for i in range(n)) + (f"hstack=inputs={n}[v]" if n > 1 else "copy[v]")
    tmp = out + ".part.mp4"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *in_args,
           *sound_in, "-filter_complex", f"{chains};{stack}", "-map", "[v]",
           "-t", f"{dur:.4f}", "-c:v", "h264_videotoolbox", "-b:v", f"{V_KBPS * n}k", "-g", str(FPS), "-bf", "0",
           "-pix_fmt", "yuv420p", *sound_out, "-movflags", "+faststart", tmp]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in p.stdout:
        if line.startswith("out_time_us="):
            us = line.split("=", 1)[1].strip()
            if us.isdigit():
                progress(min(0.99, 0.03 + 0.96 * int(us) / 1e6 / dur), "encoding the preview")
    err = p.stderr.read()
    if p.wait() != 0:
        raise RuntimeError(f"preview encode failed: {se.redact(err.strip().splitlines()[-1] if err.strip() else 'no message')}")
    os.replace(tmp, out)
    return {"path": out, "tiles": [c["id"] for c in cams], "tile_w": TILE_W, "tile_h": TILE_H, "source": source,
            "bytes": os.path.getsize(out), "duration_sec": round(dur, 3)}


def add_sound(path: str, audio: str, duration: float) -> None:
    """Put the episode's sound into a preview that build made without it: the picture is copied, the sound encoded
    as build encodes it."""
    tmp = path + ".sound.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", path, "-i", se.cached(audio),
                    "-map", "0:v:0", "-map", "1:a:0", "-t", f"{duration:.4f}", "-c:v", "copy", "-c:a", "aac",
                    "-b:a", f"{A_KBPS}k", "-ac", "1", "-movflags", "+faststart", tmp], check=True)
    os.replace(tmp, path)
