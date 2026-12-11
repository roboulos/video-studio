"""
quiet.py: the one owner of the question "where is the sound quiet". The silence, filler and buffer tools of
studio_mcp.py read quiet ranges from here and from no other place.

The audio is cut into frames of FRAME_MS. A frame is quiet when its RMS level is under a floor. The floor follows the
clip: it lies FLOOR_UNDER_SPEECH_DB under the speech level (the SPEECH_PERCENTILE of the frame levels), and it never
goes under FLOOR_LOWEST_DB. This is how ffmpeg's silencedetect names a silence (a noise floor and a minimum
duration), with a floor that is relative to the clip. Times are seconds on the audio.
"""
from __future__ import annotations

import json
import os
import subprocess
from typing import List, Tuple

import numpy as np

RATE = 16000    # the audio is decoded once at this rate, mono
FRAME_MS = 10

# Calibration, measured 2026-12-10 on the test clip talking-clip-3b43 (120 s, 2 speakers, speech level -10.0 dBFS,
# so a floor of -35.0 dBFS). With these values the quiet ranges of 800 ms or more are 18.31-19.15 s and
# 89.39-90.54 s. Tella's get_silences reports 18.27-19.155 s and 89.35-90.544 s on the same clip: each edge is
# within 40 ms. At 30 dB under the speech level the first range breaks in two, and at 20 dB the count of ranges of
# 300 ms or more goes from 18 to 26.
SPEECH_PERCENTILE = 95.0
FLOOR_UNDER_SPEECH_DB = 25.0
FLOOR_LOWEST_DB = -60.0    # the absolute lower limit of the floor: a clip of digital silence is quiet, not speech
RULE = {"rate": RATE, "frame_ms": FRAME_MS, "percentile": SPEECH_PERCENTILE, "under_db": FLOOR_UNDER_SPEECH_DB, "lowest_db": FLOOR_LOWEST_DB}

Range = Tuple[float, float]


class QuietError(ValueError):
    """The audio cannot be measured. The sentence names what is wrong with it."""


def frame_levels(samples: np.ndarray, rate: int) -> np.ndarray:
    """The RMS level of each whole frame, in dBFS."""
    hop = rate * FRAME_MS // 1000
    count = len(samples) // hop
    if count == 0:
        raise QuietError(f"the audio is shorter than one frame of {FRAME_MS} ms")
    frames = np.asarray(samples[: count * hop], dtype=np.float64).reshape(count, hop)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    return 20.0 * np.log10(np.maximum(rms, 1e-7))


def speech_floor_db(samples: np.ndarray, rate: int) -> float:
    """The level under which a frame of this clip is quiet."""
    speech = float(np.percentile(frame_levels(samples, rate), SPEECH_PERCENTILE))
    return max(speech - FLOOR_UNDER_SPEECH_DB, FLOOR_LOWEST_DB)


def quiet_ranges(samples: np.ndarray, rate: int, floor_db: float, min_ms: float) -> List[Range]:
    """Each run of quiet frames of min_ms or more, as (start_s, end_s) in time order."""
    is_quiet = frame_levels(samples, rate) < floor_db
    edges = np.flatnonzero(np.diff(np.concatenate(([False], is_quiet, [False])).astype(np.int8)))
    return [(round(int(a) * FRAME_MS / 1000.0, 3), round(int(b) * FRAME_MS / 1000.0, 3))
            for a, b in zip(edges[0::2], edges[1::2]) if (int(b) - int(a)) * FRAME_MS >= min_ms]


def decode(audio: str) -> np.ndarray:
    """The sound of an audio or video file as mono float samples at RATE."""
    got = subprocess.run(["ffmpeg", "-v", "error", "-i", audio, "-vn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True)
    if got.returncode != 0:
        raise QuietError(f"ffmpeg cannot read the sound of {audio}: {got.stderr.decode(errors='replace').strip()[:200]}")
    return np.frombuffer(got.stdout, np.float32)


def project_quiet(audio: str, store: str) -> List[Range]:
    """Every quiet range of a project's audio (each run of one frame or more). The audio is decoded one time: the
    result is kept in store (the project's quiet.json) with the size and the time of the audio file and the rule that
    measured it. When one of these differs, the ranges are measured again."""
    stat = os.stat(audio)
    key = {"audio": audio, "bytes": stat.st_size, "mtime": stat.st_mtime, "rule": RULE}
    if os.path.exists(store):
        with open(store) as f:
            kept = json.load(f)
        if all(name in kept and kept[name] == value for name, value in key.items()):
            return [(float(a), float(b)) for a, b in kept["ranges"]]
    samples = decode(audio)
    floor = speech_floor_db(samples, RATE)
    ranges = quiet_ranges(samples, RATE, floor, FRAME_MS)
    tmp = store + ".tmp"
    with open(tmp, "w") as f:
        json.dump({**key, "floor_db": round(floor, 2), "ranges": [list(r) for r in ranges]}, f)
    os.replace(tmp, store)
    return ranges
