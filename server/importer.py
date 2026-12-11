"""
importer.py: turn any video into a Video Studio project, one visible step at a time.

Steps (each written to project["pipeline"] as it starts and ends, so an editor can show what happens to the video):
  receive     the file: a path on this machine, an http(s) URL, gdrive:<id>, or upload:<id> from the editor
  prepare     an edit master: H.264 with a keyframe every 12 frames and no B-frames (edits then copy untouched GOPs),
              the source's shape kept, long side at most 1920, 30 fps, AAC 48 kHz
  preview     a small copy for instant playback in the editor
  transcribe  words, speakers and fillers (Deepgram nova-3); a missing key or tool skips it with the reason
  check       a second opinion on each doubtful word (one batched pass of the local Whisper); a failure skips it with the reason
  look        counts what can be tightened: fillers with a pause on both sides, pauses longer than 1.5 s

One talk filmed on 2 to 4 cameras (run_cameras) has the steps receive (each camera), sync, mix, master, preview,
transcribe, check and look. Sync, mix and the framing call multicam_sync.py; the speaker plan calls speaker_turns.py.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

import kit
import smartedit as se
import transcribe

HERE = os.path.dirname(os.path.abspath(__file__))
STEPS = [("receive", "Receiving the video"), ("prepare", "Preparing it for editing"), ("preview", "Making the preview"),
         ("transcribe", "Transcribing words and speakers"), ("check", "Checking the words"), ("look", "Finding fillers and long pauses")]
CAMERA_STEPS = [("receive", "Receiving the cameras"), ("sync", "Syncing the cameras by their sound"),
                ("mix", "Mixing the sound of the mics"), ("master", "Switching the picture to whoever talks"),
                ("preview", "Making the preview"), ("transcribe", "Transcribing words and speakers"),
                ("check", "Checking the words"), ("look", "Finding fillers and long pauses")]
FILLERS = {"uh", "um", "uhm", "umm", "er", "erm", "ah", "hmm", "mm", "mhm"}
# The peak-to-sidelobe ratio of GCC-PHAT under which multicam_sync.estimate_sync_and_drift calls a sync unreliable.
SYNC_MIN_PSR = 5.0
CAM_IDS = "ABCD"


def new_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "video"
    return f"{slug}-{secrets.token_hex(2)}"


def pipeline_fresh(steps: Optional[List] = None) -> List[Dict]:
    return [{"id": k, "label": label, "status": "pending", "detail": "", "progress": 0.0} for k, label in (steps or STEPS)]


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


def _check_step(pid: str, words: List[Dict], check, step) -> None:
    """The step "check", written through `step` (_stepper): `check(pid, on_progress)` hears the doubtful words again
    and keeps the second opinion in the project (studio_mcp._import_check). It gives the sentence of the step. A
    failure skips the step with the reason: the import goes on, and the words stay as the transcriber wrote them."""
    if not words or check is None:
        step("check", "skipped", "No words to check" if not words else "No second transcriber here")
        return
    step("check", "working", "Checking the words")
    try:
        said = check(pid, lambda f: step("check", "working", "Checking the words", f))
    except Exception as e:
        step("check", "skipped", f"No check of the words: {se.redact(str(e))[:160]}")
    else:
        step("check", "done", said)


def _stepper(pid: str, steps: List, update: Callable, progress: Callable[[float, str], None]) -> Callable:
    """The one writer of a step's state: it saves the step into project["pipeline"] (the page shows it), through
    update (a fresh read under lock), and reports the job's progress."""
    def step(key: str, status: str, detail: str = "", frac: float = 0.0) -> None:
        def apply(p):
            for s in p["pipeline"]:
                if s["id"] == key:
                    s.update(status=status, detail=detail, progress=round(frac, 3))
            return p["pipeline"]
        pipeline = update(pid, apply)
        done = sum(1 for s in pipeline if s["status"] in ("done", "skipped"))
        progress(min(0.99, (done + (frac if status == "working" else 0)) / len(steps)), detail or dict(steps)[key])
    return step


def _received(pid: str, source: str, path_of: Callable[..., str]) -> str:
    """The local file of a source: a path on this machine, an http(s) URL, gdrive:<id>, or upload:<id>."""
    if source.startswith("upload:"):
        src = os.path.join(os.path.dirname(path_of(pid)), "_uploads", source[7:])
        if not os.path.exists(src):
            raise RuntimeError("the upload is not on the server any more: upload the file again")
    else:
        src = se.cached(source)
    if not os.path.exists(src):
        raise RuntimeError(f"no file at {source}")
    return src


def _edit_master_args() -> List[str]:
    """The encoder settings of an edit master: H.264 with a keyframe every 12 frames and no B-frames, AAC 48 kHz."""
    return [*se.h264("6000k"), "-profile:v", "high", "-bf", "0", "-g", "12", "-color_primaries", "bt709",
            "-color_trc", "bt709", "-colorspace", "bt709", "-video_track_timescale", "15360",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart"]


def run(pid: str, source: str, *, path_of: Callable[..., str], load: Callable, update: Callable,
        progress: Callable[[float, str], None], check: Optional[Callable[..., str]] = None) -> Dict:
    """Do every step; each step's state is saved before and after it runs."""
    step = _stepper(pid, STEPS, update, progress)

    # receive (on a new Mac the tools arrive first; the step says so)
    kit.wait_ready(lambda f, part: step("receive", "working", f"Getting Video Studio ready on this Mac: {part}", f))
    step("receive", "working", "Receiving the video")
    src = _received(pid, source, path_of)
    info = se.probe(src)
    if not info["has_audio"]:
        raise RuntimeError("This video has no sound track. Video Studio edits a video by its words, so it needs the sound.")
    step("receive", "done", f"{info['w']}×{info['h']}, {se.clock_text(info['duration'])}")

    # prepare
    step("prepare", "working", "Preparing it for editing")
    master = path_of(pid, "master.mp4")
    scale = "scale='if(gt(iw,ih),min(1920,iw),-2)':'if(gt(iw,ih),-2,min(1920,ih))'"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-map", "0:v:0", "-map", "0:a:0",
           "-vf", f"{scale},fps=30,format=yuv420p,setsar=1", *_edit_master_args(), master + ".part.mp4"]
    _ffmpeg_progress(cmd, info["duration"], lambda f: step("prepare", "working", "Preparing it for editing", f))
    os.replace(master + ".part.mp4", master)
    m = se.probe(master)
    step("prepare", "done", f"{m['w']}×{m['h']} at 30 fps")
    _thumb(pid, master, m, path_of)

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

    words = _transcribe_and_look(pid, master, step, path_of=path_of, load=load, update=update, check=check)
    return {"project_id": pid, "duration_sec": round(m["duration"], 3), "words": len(words)}


def _thumb(pid: str, master: str, m: Dict, path_of: Callable[..., str]) -> None:
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{min(10.0, m['duration'] * 0.1):.2f}", "-i", master,
                    "-frames:v", "1", "-vf", "scale='if(gt(iw,ih),480,-2)':'if(gt(iw,ih),-2,480)'", "-q:v", "4", path_of(pid, "thumb.jpg")], check=True)


def _transcribe_and_look(pid: str, master: str, step: Callable, *, path_of: Callable[..., str], load: Callable,
                         update: Callable, speakers_of: Optional[Callable[[Dict, List[Dict]], Dict[str, str]]] = None,
                         check: Optional[Callable[..., str]] = None) -> List[Dict]:
    """The steps transcribe, check (_check_step) and look. speakers_of gives the names of the speakers from the project and its words (a
    talk on several cameras: the person of the camera that the plan shows while a speaker talks); the speakers are
    then named, and setup does not ask who speaks."""
    step("transcribe", "working", "Transcribing words and speakers")
    audio = path_of(pid, "audio16k.m4a")
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", master, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "64k", audio], check=True)
    transcript = path_of(pid, "transcript.json")
    proj = load(pid)
    names = [c["person"] for c in proj["cameras"] if speakers_of and c.get("person")] or \
        [n for n in re.split(r"[^\w']+", proj["name"]) if len(n) > 2 and n[0].isupper()][:6]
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
            if speakers_of is not None:
                named = speakers_of(p, words)
                p["speakers"].update(named)
                p["speakers_named"] = sorted(named)
        update(pid, heard)
        step("transcribe", "done", f"{got['words']} words, {got['speakers']} speaker{'s' if got['speakers'] != 1 else ''}")

    _check_step(pid, words, check, step)

    # look
    step("look", "working", "Finding fillers and long pauses")
    fillers = sum(1 for i, x in enumerate(words) if x["word"].lower().strip(".,?!") in FILLERS
                  and (i == 0 or x["start"] - words[i - 1]["end"] >= 0.12) and (i + 1 == len(words) or words[i + 1]["start"] - x["end"] >= 0.12))
    pauses = sum(1 for a, b in zip(words, words[1:]) if b["start"] - a["end"] >= 1.5)
    update(pid, lambda p: p.__setitem__("suggestions", {"fillers": fillers, "pauses": pauses}))
    step("look", "done", f"{fillers} fillers and {pauses} long pauses can go" if words else "Nothing to look at without words")
    return words


# ------------------------------------------------------------------ one talk on 2 to 4 cameras

def _aligned(src: str, start: float, dur: float, factor: float, sr: int) -> np.ndarray:
    """The mono sound of one camera on the master's time: from start (source seconds), dur master seconds long, its
    clock drift taken out (factor: source seconds per master second, as multicam_sync uses it)."""
    af = f"atempo={1.0 / factor:.7f}" if abs(factor - 1.0) > 1e-6 else "anull"
    raw = subprocess.check_output(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.4f}", "-t", f"{dur * factor:.4f}",
                                   "-i", src, "-vn", "-af", af, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"])
    return np.frombuffer(raw, np.float32).copy()


def _level_gap_db(a: np.ndarray, b: np.ndarray) -> float:
    """How much louder mic a is than mic b, from their loud parts (95th percentile), as speaker_turns levels the mics."""
    return float(20 * np.log10((np.percentile(np.abs(a), 95) + 1e-7) / (np.percentile(np.abs(b), 95) + 1e-7)))


def _camera_of_speakers(turns: List[Dict], mics: List[np.ndarray]) -> Dict[int, str]:
    """Each speaker of the diarization to the camera whose mic hears that speaker loudest. Two cameras: the rule of
    speaker_turns.cameras_for_speakers. More cameras: the mic with the highest median level over the speaker's
    turns, above the mean of the mics."""
    import speaker_turns
    if not turns:
        return {}
    if len(mics) == 2:
        return speaker_turns.cameras_for_speakers(turns, mics[0], mics[1])[0]
    sr = speaker_turns.SR
    gaps: Dict[int, List[np.ndarray]] = {}
    for t in turns:
        i, j = int(t["start"] * sr), int(t["end"] * sr)
        if j - i < sr // 2:
            continue
        lv = np.array([speaker_turns.level_db(m[i:j]) for m in mics])
        gaps.setdefault(t["speaker"], []).append(lv - lv.mean())
    return {spk: CAM_IDS[int(np.argmax(np.median(np.array(v), axis=0)))] for spk, v in gaps.items()}


def run_cameras(pid: str, sources: List[str], *, path_of: Callable[..., str], load: Callable, update: Callable,
                progress: Callable[[float, str], None], speakers_of: Callable[[Dict, List[Dict]], Dict[str, str]],
                check: Optional[Callable[..., str]] = None) -> Dict:
    """One talk filmed on 2 to 4 cameras to one project. Camera A is the first source. Each step is saved into
    project["pipeline"] as it starts and ends."""
    import multicam_sync as ms
    import preview
    import speaker_turns
    step = _stepper(pid, CAMERA_STEPS, update, progress)
    n = len(sources)

    # receive: each camera
    kit.wait_ready(lambda f, part: step("receive", "working", f"Getting Video Studio ready on this Mac: {part}", f))
    srcs, infos = [], []
    for i, source in enumerate(sources):
        step("receive", "working", f"Receiving camera {CAM_IDS[i]}", i / n)
        src = _received(pid, source, path_of)
        if not se.probe(src)["has_audio"]:
            raise RuntimeError(f"Camera {CAM_IDS[i]} has no sound track. The cameras are synced by their sound, so each needs it.")
        srcs.append(src)
        infos.append(ms.probe_video(src))
    step("receive", "done", ", ".join(f"{CAM_IDS[i]} {x['display_width']}×{x['display_height']} {se.clock_text(x['duration'])}"
                                      for i, x in enumerate(infos)))

    # sync: offset and drift of each camera to camera A, from the sound
    step("sync", "working", "Syncing the cameras by their sound")
    pcm = [ms.extract_pcm_f32(src, 16000) for src in srcs]
    rel, factor, syncs = [0.0], [1.0], [None]
    for i in range(1, n):
        r = ms.estimate_sync_and_drift(pcm[0], pcm[i], 16000)
        if r["confidence"] < SYNC_MIN_PSR:
            raise RuntimeError(f"the sound of camera {CAM_IDS[i]} does not match camera A: are they the same talk?")
        rel.append(float(r["offset_sec"]))  # an event at A time t is at camera time t - offset
        drifts = abs(r["drift_total_ms"]) > 15.0 and abs(r["drift_ppm"]) < 2000.0  # the rule of sync_and_render_multicam
        factor.append(1.0 + r["drift_ppm"] * 1e-6 if drifts else 1.0)
        syncs.append(r)
        step("sync", "working", f"Camera {CAM_IDS[i]} synced", i / n)
    del pcm
    start_a = max(0.0, max(rel))
    offsets = [round(start_a - o, 4) for o in rel]
    dur = min((infos[i]["duration"] - offsets[i]) / factor[i] for i in range(n))
    if dur <= 1.0:
        raise RuntimeError("the cameras film the same moments for less than a second: give the files of one talk")
    step("sync", "done", "; ".join(f"{CAM_IDS[i]} {offsets[i] - offsets[0]:+.3f} s" + (f", drift {syncs[i]['drift_ppm']:.0f} ppm" if factor[i] != 1.0 else "")
                                   for i in range(1, n)) + f"; {se.clock_text(dur)} together")

    # mix: one sound from the mics (DeepFilterNet3 per mic, Dugan automix, broadcast master)
    step("mix", "working", "Mixing the sound of the mics")
    raw = [_aligned(srcs[i], offsets[i], dur, factor[i], 48000) for i in range(n)]
    k = min(len(x) for x in raw)
    raw = [x[:k] for x in raw]
    cleaner = os.path.exists(ms.DEEP_FILTER_BIN) or shutil.which("deep-filter")
    clean = [ms.deep_filter_clean_pcm(x, sr=48000, atten_lim_db=42.0, pf_beta=0.025) if cleaner else x for x in raw]
    mix = clean[0]
    for i in range(1, n):  # 3 or 4 mics: each next mic joins the mix of the ones before it
        mix = ms.build_dugan_automix(mix, clean[i], sr=48000, gain_diff_db=_level_gap_db(raw[0], raw[i]), fade_sec=0.15)
    mix = ms.master_podcast_broadcast_chain(mix, sr=48000, target_lufs=-16.0, true_peak_dbtp=-1.5)
    mix_wav = path_of(pid, "mix.wav")
    ms._write_wav_i16(mix_wav, mix, 48000)
    del raw, clean, mix
    step("mix", "done", "Each mic cleaned, mixed, at -16 LUFS" if cleaner else "Mixed at -16 LUFS (no noise cleaner on this Mac)")

    # master: the speaker plan, and the picture switched to the camera of whoever talks
    step("master", "working", "Finding who talks when")
    mics = [_aligned(srcs[i], offsets[i], dur, factor[i], speaker_turns.SR) for i in range(n)]
    k = min(len(x) for x in mics)
    mics = [x[:k] for x in mics]
    both = sum(x / (np.percentile(np.abs(x), 95) + 1e-7) for x in mics) / n
    both = (both / (np.max(np.abs(both)) + 1e-7) * 0.8).astype(np.float32)
    turns = speaker_turns.diarize(both, n)
    cams = _camera_of_speakers(turns, mics)
    segs = speaker_turns.segments_from_turns(turns, cams, k / speaker_turns.SR, 0.8, 1.6)
    del mics, both
    w, h = infos[0]["display_width"], infos[0]["display_height"]
    fit = min(1.0, 1920.0 / max(w, h))
    out_w, out_h = int(round(w * fit / 2)) * 2, int(round(h * fit / 2)) * 2
    faces, cameras = [], []
    for i in range(n):
        step("master", "working", f"Framing camera {CAM_IDS[i]}", 0.1 + 0.1 * i / n)
        try:
            face = ms.detect_speaker_face_box(srcs[i], infos[i]["duration"])
        except Exception:  # no Vision on this machine: the frame is centred, as for a picture with no face
            face = None
        faces.append(face)
        vf = ms._norm_chain(infos[i], out_w, out_h, fps=30, face_box=face, smart_vertical_crop=True)
        if factor[i] != 1.0:
            vf = vf.replace("setpts=PTS-STARTPTS", f"setpts={factor[i]:.7f}*(PTS-STARTPTS)")
        cameras.append({"id": CAM_IDS[i], "offset_sec": offsets[i], "vf": vf,
                        "drift_ppm": round(syncs[i]["drift_ppm"], 2) if syncs[i] and factor[i] != 1.0 else 0.0})
    edl = {"segments": segs, "common_duration_sec": round(dur, 3), "speaker_camera": {str(s): c for s, c in cams.items()},
           "turn_count": len(turns), "shot_count": len(segs), "face_boxes": {CAM_IDS[i]: faces[i] for i in range(n)},
           "cameras": [{"id": c["id"], "offset_sec": c["offset_sec"], "drift_ppm": c["drift_ppm"]} for c in cameras],
           "sync_confidence": {CAM_IDS[i]: round(syncs[i]["confidence"], 2) for i in range(1, n)}}
    edl_path = path_of(pid, "master_edl.json")
    json.dump(edl, open(edl_path, "w"), indent=1)
    master = path_of(pid, "master.mp4")
    args, chains, last = [], [], "v0"
    for i in range(n):
        args += ["-ss", f"{offsets[i]:.4f}", "-t", f"{dur * factor[i]:.4f}", "-i", srcs[i]]
        chains.append(f"[{i}:v]{cameras[i]['vf']}[v{i}]")
    for i in range(1, n):
        on = ms.balanced_enable_expr([(s["start"], s["end"]) for s in segs if s["camera"] == CAM_IDS[i]])
        chains.append(f"[{last}][v{i}]overlay=x=0:y=0:shortest=1:enable='{on}'[o{i}]")
        last = f"o{i}"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args, "-i", mix_wav, "-filter_complex", ";".join(chains),
           "-map", f"[{last}]", "-map", f"{n}:a:0", "-t", f"{dur:.4f}", *_edit_master_args(), master + ".part.mp4"]
    _ffmpeg_progress(cmd, dur, lambda f: step("master", "working", "Switching the picture to whoever talks", 0.2 + 0.8 * f))
    os.replace(master + ".part.mp4", master)
    m = se.probe(master)
    _thumb(pid, master, m, path_of)

    def placed(p):
        for c, row in zip(p["cameras"], cameras):
            c.update(row)
        p["master_edl"] = edl_path
    update(pid, placed)
    seen = {c: round(sum(s["end"] - s["start"] for s in segs if s["camera"] == c)) for c in CAM_IDS[:n]}
    step("master", "done", f"{len(segs)} shots; " + ", ".join(f"{c} {v} s" for c, v in seen.items()))

    # preview: each camera as one tile, as preview.build makes it for any project with cameras
    step("preview", "working", "Making the preview")
    prev = preview.build(load(pid), lambda p: p, path_of(pid, "preview.mp4"),
                         lambda f, what: step("preview", "working", "Making the preview", f))
    update(pid, lambda p: p.__setitem__("preview", prev))
    step("preview", "done", f"{prev['bytes'] // 1_000_000} MB")

    words = _transcribe_and_look(pid, master, step, path_of=path_of, load=load, update=update, speakers_of=speakers_of, check=check)
    return {"project_id": pid, "duration_sec": round(m["duration"], 3), "words": len(words), "cameras": len(sources)}
