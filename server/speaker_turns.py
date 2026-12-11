#!/usr/bin/env python3
"""
speaker_turns.py: camera EDL from speaker diarization, not from mic loudness.

Why: the loudness-ratio switcher (multicam_sync.calibrate_and_segment_speakers) cut to the listener when the
host's voice leaked into the listener's phone mic, or when the listener sniffed. Dem flagged 11 such shots in two
episodes. Diarization (pyannote segmentation-3.0 + WeSpeaker embeddings, run by sherpa-onnx) labels who speaks;
non-speech (sniff, breath, mic bump) is never a turn, so it can never cause a cut.

Mapping: each speaker cluster goes to the camera whose mic hears it loudest (median over its turns).
Cutting: a cut needs a turn of at least --min-turn seconds by the other speaker; a shot holds --min-shot seconds.
Overlap and silence keep the current shot.

Usage:
  speaker_turns.py micA micB --start-a S --start-b S --duration D --out turns.json [--speakers 2]
Mic times: camera A media time = start_a + t, camera B = start_b + t (t = output time), as in the EDL.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from typing import Dict, List

import numpy as np
import sherpa_onnx

import kit

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 16000


def load(path: str, start: float, dur: float) -> np.ndarray:
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", f"{start:.4f}", "-t", f"{dur:.4f}", "-i", path,
                                   "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"])
    return np.frombuffer(raw, np.float32).copy()


def diarize(mix: np.ndarray, speakers: int | None) -> List[Dict]:
    """Who speaks when. speakers=None finds the number of speakers itself (a distance threshold on voice embeddings)."""
    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=kit.SEGMENTATION),
            num_threads=6),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=kit.EMBEDDING, num_threads=6),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=speakers) if speakers is not None
            else sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=0.8),
        min_duration_on=0.3, min_duration_off=0.5,
    )
    if not cfg.validate():
        raise RuntimeError("sherpa-onnx diarization config is not valid; check the model paths under kit.MODELS")
    sd = sherpa_onnx.OfflineSpeakerDiarization(cfg)
    res = sd.process(mix).sort_by_start_time()
    return [{"start": float(r.start), "end": float(r.end), "speaker": int(r.speaker)} for r in res]


def level_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(x * x)) + 1e-9))


def cameras_for_speakers(turns: List[Dict], a: np.ndarray, b: np.ndarray) -> Dict[int, str]:
    ratios: Dict[int, List[float]] = {}
    for t in turns:
        i, j = int(t["start"] * SR), int(t["end"] * SR)
        if j - i < SR // 2:
            continue
        ratios.setdefault(t["speaker"], []).append(level_db(a[i:j]) - level_db(b[i:j]))
    med = {spk: float(np.median(v)) for spk, v in ratios.items()}
    order = sorted(med, key=lambda s: med[s], reverse=True)
    cams = {order[0]: "A"}
    for spk in order[1:]:
        cams[spk] = "B"
    return cams, med


def segments_from_turns(turns: List[Dict], cams: Dict[int, str], dur: float, min_turn: float, min_shot: float,
                        hop: float = 0.05) -> List[Dict]:
    n = int(round(dur / hop))
    who = np.full(n, "", dtype=object)          # speaking camera per frame; "" = silence or overlap
    count = np.zeros(n, np.int16)
    for t in turns:
        i, j = int(t["start"] / hop), min(n, int(t["end"] / hop))
        cam = cams.get(t["speaker"], "")
        for k in range(i, j):
            if who[k] and who[k] != cam:
                count[k] += 1
            who[k] = cam if not who[k] else who[k]
    who[count > 0] = ""                          # overlap: hold the shot
    first = next((c for c in who if c), "A")
    cur, last_cut, frames = first, 0, [first] * n
    k = 0
    run_turn = int(round(min_turn / hop))
    run_shot = int(round(min_shot / hop))
    while k < n:
        c = who[k]
        if c and c != cur and k - last_cut >= run_shot:
            window = who[k:k + run_turn]
            if len(window) == run_turn and np.mean(window == c) >= 0.8:
                cur, last_cut = c, k
        frames[k] = cur
        k += 1
    segs, s0 = [], 0
    for k in range(1, n):
        if frames[k] != frames[s0]:
            segs.append({"camera": frames[s0], "start": round(s0 * hop, 3), "end": round(k * hop, 3)})
            s0 = k
    segs.append({"camera": frames[s0], "start": round(s0 * hop, 3), "end": round(dur, 3)})
    return segs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mic_a")
    ap.add_argument("mic_b")
    ap.add_argument("--start-a", type=float, required=True)
    ap.add_argument("--start-b", type=float, required=True)
    ap.add_argument("--duration", type=float, required=True)
    ap.add_argument("--speakers", type=int, default=2)
    ap.add_argument("--min-turn", type=float, default=0.8)
    ap.add_argument("--min-shot", type=float, default=1.6)
    ap.add_argument("--turns-cache", default=None, help="reuse diarization turns from this JSON when it exists")
    ap.add_argument("--out", required=True)
    ap.add_argument("--mix-only", action="store_true", help="write the aligned 16 kHz mic mix to --out (WAV) and stop")
    args = ap.parse_args()

    a = load(args.mic_a, args.start_a, args.duration)
    b = load(args.mic_b, args.start_b, args.duration)
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    if args.mix_only:
        pa, pb = np.percentile(np.abs(a), 95) + 1e-7, np.percentile(np.abs(b), 95) + 1e-7
        mix = 0.5 * (a / pa + b / pb)
        mix = (mix / (np.max(np.abs(mix)) + 1e-7) * 0.8 * 32767).astype(np.int16)
        import wave
        with wave.open(args.out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(mix.tobytes())
        print(json.dumps({"mix": args.out, "seconds": round(n / SR, 3)}))
        return
    if args.turns_cache and os.path.exists(args.turns_cache):
        turns = json.load(open(args.turns_cache))
    else:
        pa, pb = np.percentile(np.abs(a), 95) + 1e-7, np.percentile(np.abs(b), 95) + 1e-7
        mix = 0.5 * (a / pa + b / pb)
        mix = (mix / (np.max(np.abs(mix)) + 1e-7) * 0.8).astype(np.float32)
        turns = diarize(mix, args.speakers)
        if args.turns_cache:
            json.dump(turns, open(args.turns_cache, "w"))
    cams, med = cameras_for_speakers(turns, a, b)
    segs = segments_from_turns(turns, cams, n / SR, args.min_turn, args.min_shot)
    out = {"speaker_camera": {str(k): v for k, v in cams.items()}, "speaker_mic_ratio_db": {str(k): round(v, 2) for k, v in med.items()},
           "turn_count": len(turns), "shot_count": len(segs),
           "cam_a_screen_sec": round(sum(s["end"] - s["start"] for s in segs if s["camera"] == "A"), 1),
           "cam_b_screen_sec": round(sum(s["end"] - s["start"] for s in segs if s["camera"] == "B"), 1),
           "segments": segs}
    json.dump(out, open(args.out, "w"), indent=1)
    print(json.dumps({k: v for k, v in out.items() if k != "segments"}))


if __name__ == "__main__":
    main()
