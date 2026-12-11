#!/usr/bin/env python3
"""
remix_audio.py: rebuild the episode audio with each mic open only while its own speaker talks.

Why: the Dugan automix gives gain to whichever mic is loudest, so a sniff or a mic bump on the listener's phone
reached the mix (a guest's notes on a test episode). Gating each mic by diarization turns (speaker_turns.py) removes
non-speech from the listener's mic. Overlap opens both mics. The clean, automix and mastering stages are the
pipeline's own (multicam_sync.py), so loudness and tone match v2.

Usage: remix_audio.py micA micB --edl EDL.json --turns turns.json --turns-edl turns-edl.json --out mix.wav
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from multicam_sync import (_write_wav_i16, build_dugan_automix, deep_filter_clean_pcm,  # noqa: E402
                           master_podcast_broadcast_chain)

SR = 48000


def load(path: str, start: float, dur: float) -> np.ndarray:
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", f"{start:.4f}", "-t", f"{dur:.4f}", "-i", path,
                                   "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"])
    return np.frombuffer(raw, np.float32).copy()


def gate(n: int, spans, floor_db: float, pre: float, post: float, ramp: float) -> np.ndarray:
    hop = int(0.01 * SR)
    m = n // hop + 1
    g = np.full(m, 10 ** (floor_db / 20.0), np.float32)
    for s, e in spans:
        g[max(0, int((s - pre) * 100)):min(m, int((e + post) * 100) + 1)] = 1.0
    k = max(1, int(ramp * 100))
    g = np.convolve(g, np.ones(k, np.float32) / k, mode="same")
    return np.interp(np.arange(n), np.arange(m) * hop, g).astype(np.float32)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mic_a")
    ap.add_argument("mic_b")
    ap.add_argument("--edl", required=True, help="multicam_sync EDL: start_a_sec, start_b_sec, common_duration_sec, gain_diff_db")
    ap.add_argument("--turns", required=True, help="diarization turns (speaker_turns.py --turns-cache)")
    ap.add_argument("--turns-edl", required=True, help="speaker_turns.py output: speaker_camera mapping")
    ap.add_argument("--floor-db", type=float, default=-24.0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    edl = json.load(open(args.edl))
    turns = json.load(open(args.turns))
    cam_of = json.load(open(args.turns_edl))["speaker_camera"]
    dur = edl["common_duration_sec"]
    a = load(args.mic_a, edl["start_a_sec"], dur)
    b = load(args.mic_b, edl["start_b_sec"], dur)
    n = min(len(a), len(b))
    a, b = deep_filter_clean_pcm(a[:n], sr=SR), deep_filter_clean_pcm(b[:n], sr=SR)
    n = min(len(a), len(b))
    spans = {"A": [], "B": []}
    for t in turns:
        spans[cam_of.get(str(t["speaker"]), "A")].append((t["start"], t["end"]))
    a = a[:n] * gate(n, spans["A"], args.floor_db, 0.15, 0.25, 0.04)
    b = b[:n] * gate(n, spans["B"], args.floor_db, 0.15, 0.25, 0.04)
    mix = build_dugan_automix(a, b, sr=SR, gain_diff_db=edl["gain_diff_db"], fade_sec=0.15)
    mix = master_podcast_broadcast_chain(mix, sr=SR, target_lufs=-16.0, true_peak_dbtp=-1.5)
    _write_wav_i16(args.out, mix, SR)
    print(json.dumps({"out": args.out, "seconds": round(len(mix) / SR, 3), "a_turns": len(spans["A"]), "b_turns": len(spans["B"])}))


if __name__ == "__main__":
    main()
