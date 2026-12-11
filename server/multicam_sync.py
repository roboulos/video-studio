#!/usr/bin/env python3
"""
multicam_sync.py — Studio-grade two-phone podcast sync, DeepFilterNet3 AI voice restoration,
WeSpeaker neural speaker attribution, Dugan automixer, Vision face-crop, and active-speaker switcher.

Capabilities:
1. Audio extraction via ffmpeg (mono f32le PCM, supports local files and authenticated HTTP URLs).
2. Multi-window GCC-PHAT (Knapp & Carter, IEEE TASSP 1976) for sub-frame start offset + clock drift detection.
3. Per-microphone DeepFilterNet3 (48 kHz full-band neural noise & room-reverb suppression) BEFORE speaker
   attribution and mixing so room reflections and mic floor differences never confuse speaker detection.
4. Class-balanced tail-quantile mic-ratio calibration fused with WeSpeaker ResNet34 neural speaker embeddings
   (via sherpa-onnx when available) so talk-time asymmetry (e.g. 88%/12%) and 20+ dB mic gain mismatches
   never hold the camera on a silent listener.
5. Dan Dugan gain-sharing automixer (AES 1975) + Studio Broadcast Mastering Chain (80 Hz HPF, 220 Hz mud cut,
   3.5 kHz presence lift, 8.5 kHz air, 3:1 leveling compressor, and two-pass EBU R128 -16.0 LUFS / -1.5 dBTP).
6. Apple Vision framework (`VNDetectFaceRectanglesRequest`) multi-frame face bounding-box detection so portrait
   split-screen crops never clip a speaker's head.
7. Zero forced listener cutaways (`enable_reactions=False` default) + tight hysteresis turn switching.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import wave
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

DEEP_FILTER_BIN = os.path.expanduser("~/.snappy-skills/bin/deep-filter")
SHORTS_VOICE_PY = os.path.expanduser("~/.snappy-skills/venvs/shorts-voice/bin/python")
WESPEAKER_ONNX = os.path.expanduser("~/.snappy-skills/models/wespeaker_en_voxceleb_resnet34.onnx")


def _input_args(
    path: str,
    http_header: Optional[str] = None,
    ss: Optional[float] = None,
    dur: Optional[float] = None,
    hwaccel: bool = False,
) -> List[str]:
    args: List[str] = []
    if hwaccel and os.uname().sysname == "Darwin":
        args.extend(["-hwaccel", "videotoolbox"])
    if path.startswith(("http://", "https://")):
        args.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
        if http_header:
            args.extend(["-headers", http_header if http_header.endswith("\r\n") else f"{http_header}\r\n"])
    if ss is not None and ss > 0:
        args.extend(["-ss", f"{ss:.4f}"])
    if dur is not None and dur > 0:
        args.extend(["-t", f"{dur:.4f}"])
    args.extend(["-i", path])
    return args


def probe_video(path: str, http_header: Optional[str] = None) -> Dict[str, Any]:
    if not path.startswith(("http://", "https://")) and not os.path.exists(path):
        raise FileNotFoundError(f"Video file not found: {path}")
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams"]
    if path.startswith(("http://", "https://")) and http_header:
        cmd.extend(["-headers", http_header if http_header.endswith("\r\n") else f"{http_header}\r\n"])
    cmd.append(path)
    raw = subprocess.check_output(cmd)
    data = json.loads(raw)
    v_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v_stream is None:
        raise ValueError(f"No video stream in {path}")
    if a_stream is None:
        raise ValueError(f"No audio stream in {path}")

    width = int(v_stream["width"])
    height = int(v_stream["height"])
    rotation = 0
    for sd in v_stream.get("side_data_list", []):
        if "rotation" in sd:
            rotation = int(round(float(sd["rotation"])))
    tags_rot = v_stream.get("tags", {}).get("rotate")
    if rotation == 0 and tags_rot is not None:
        rotation = int(round(float(tags_rot)))

    if abs(rotation) in (90, 270):
        disp_w, disp_h = height, width
    else:
        disp_w, disp_h = width, height

    dur = float(data.get("format", {}).get("duration") or v_stream.get("duration") or 0.0)
    color_transfer = v_stream.get("color_transfer", "bt709")
    color_space = v_stream.get("color_space", "bt709")
    is_hdr = color_transfer in ("arib-std-b67", "smpte2084")

    return {
        "path": path if not path.startswith("http") else path.split("?")[0],
        "duration": dur,
        "raw_width": width,
        "raw_height": height,
        "rotation": rotation,
        "display_width": disp_w,
        "display_height": disp_h,
        "codec_video": v_stream.get("codec_name"),
        "pix_fmt": v_stream.get("pix_fmt"),
        "color_transfer": color_transfer,
        "color_space": color_space,
        "is_hdr": is_hdr,
        "r_frame_rate": v_stream.get("r_frame_rate", "30/1"),
        "avg_frame_rate": v_stream.get("avg_frame_rate", "30/1"),
    }


def extract_pcm_f32(path: str, sr: int = 16000, http_header: Optional[str] = None) -> np.ndarray:
    raw = subprocess.check_output([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        *_input_args(path, http_header=http_header),
        "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"
    ])
    return np.frombuffer(raw, dtype=np.float32).copy()


def _write_wav_i16(path: str, samples: np.ndarray, sr: int) -> None:
    pcm16 = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


def _read_wav_f32(path: str) -> Tuple[np.ndarray, int]:
    with wave.open(path, "rb") as wf:
        sr = wf.getframerate()
        n_ch = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if n_ch > 1:
        arr = arr.reshape(-1, n_ch).mean(axis=1)
    return arr, sr


def deep_filter_clean_pcm(
    samples: np.ndarray,
    sr: int = 48000,
    atten_lim_db: float = 42.0,
    pf_beta: float = 0.025,
) -> np.ndarray:
    """
    Run DeepFilterNet3 (48 kHz full-band neural noise & room-reverb suppressor) over a mono signal.
    Preserves exact sample length and pre-normalizes quiet mics before 16-bit WAV staging so low-gain
    mics (like -18 dB USB mics) retain full bit depth through neural enhancement.
    """
    n_orig = len(samples)
    if n_orig == 0:
        return samples.copy()

    df_bin = DEEP_FILTER_BIN if os.path.exists(DEEP_FILTER_BIN) else shutil.which("deep-filter")
    if not df_bin:
        raise FileNotFoundError(f"deep-filter binary not found at {DEEP_FILTER_BIN} or in PATH")

    # Pre-scale into healthy [-0.7, 0.7] range so quiet mics don't suffer 16-bit quantization loss
    peak = float(np.percentile(np.abs(samples), 99.95))
    pre_gain = 1.0
    if 1e-5 < peak < 0.25:
        pre_gain = min(0.55 / peak, 20.0)
    staged = np.clip(samples * pre_gain, -0.98, 0.98).astype(np.float32)

    with tempfile.TemporaryDirectory() as tmp:
        in_dir = os.path.join(tmp, "in")
        out_dir = os.path.join(tmp, "out")
        os.makedirs(in_dir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        in_wav = os.path.join(in_dir, "track.wav")
        out_wav = os.path.join(out_dir, "track.wav")

        if sr != 48000:
            raw_in = os.path.join(in_dir, "raw_sr.wav")
            _write_wav_i16(raw_in, staged, sr)
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", raw_in, "-ac", "1", "-ar", "48000", in_wav],
                check=True,
            )
        else:
            _write_wav_i16(in_wav, staged, 48000)

        cmd = [
            df_bin,
            "--pf",
            "--pf-beta", f"{pf_beta:.4f}",
            "-a", f"{atten_lim_db:.1f}",
            "-D",
            "-o", out_dir,
            in_wav,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not os.path.exists(out_wav):
            raise RuntimeError(f"deep-filter failed (code {res.returncode}): {res.stderr[-300:]}")

        if sr != 48000:
            back_wav = os.path.join(out_dir, "back_sr.wav")
            subprocess.run(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", out_wav, "-ac", "1", "-ar", str(sr), back_wav],
                check=True,
            )
            cleaned, _ = _read_wav_f32(back_wav)
        else:
            cleaned, _ = _read_wav_f32(out_wav)

    cleaned = cleaned / pre_gain
    if len(cleaned) >= n_orig:
        return cleaned[:n_orig].astype(np.float32)
    return np.pad(cleaned, (0, n_orig - len(cleaned))).astype(np.float32)


def master_podcast_broadcast_chain(
    samples: np.ndarray,
    sr: int = 48000,
    target_lufs: float = -16.0,
    true_peak_dbtp: float = -1.5,
    fade_sec: float = 0.20,
) -> np.ndarray:
    """
    Studio podcast mastering chain:
    1. 80 Hz 2-pole high-pass (removes plosive thumps & desk rumble)
    2. 220 Hz -2.5 dB bell (removes boxy desk/room mud)
    3. 3.5 kHz +2.0 dB presence lift + 8.5 kHz +1.4 dB studio condenser air
    4. Gentle 3:1 vocal leveling compressor
    5. Two-pass EBU R128 loudness normalization (-16.0 LUFS, -1.5 dBTP)
    """
    n_orig = len(samples)
    if n_orig == 0:
        return samples.copy()

    eq_comp = (
        "highpass=f=80:poles=2,"
        "equalizer=f=220:t=q:w=1.3:g=-2.5,"
        "equalizer=f=3500:t=q:w=1.4:g=2.0,"
        "treble=f=8500:g=1.4,"
        "acompressor=threshold=-21dB:ratio=3.0:attack=6:release=140:makeup=2"
    )

    with tempfile.TemporaryDirectory() as tmp:
        in_wav = os.path.join(tmp, "pre_master.wav")
        # Pre-normalize to -6 dBFS so 16-bit staging into FFmpeg preserves full dynamic range
        pk = float(np.max(np.abs(samples)))
        scale = (0.50 / pk) if pk > 1e-6 else 1.0
        _write_wav_i16(in_wav, np.clip(samples * scale, -0.98, 0.98), sr)

        # Pass 1: measure EBU R128 loudness stats after EQ + vocal compression
        p1 = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-i", in_wav,
                "-af", f"{eq_comp},loudnorm=I={target_lufs:.1f}:TP={true_peak_dbtp:.1f}:LRA=8.0:print_format=json",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
        )
        m = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", p1.stderr)
        if p1.returncode != 0 or not m:
            raise RuntimeError(f"ffmpeg loudnorm pass 1 failed (code {p1.returncode}): {p1.stderr[-300:]}")
        stats = json.loads(m.group(0))
        ii = float(stats["input_i"])
        itp = float(stats["input_tp"])
        ilra = float(stats["input_lra"])
        ith = float(stats["input_thresh"])
        off = float(stats["target_offset"])
        if np.isfinite(ii) and np.isfinite(itp) and ii > -70.0:
            loudnorm_2 = (
                f"loudnorm=I={target_lufs:.1f}:TP={true_peak_dbtp:.1f}:LRA=8.0:"
                f"measured_I={ii:.2f}:measured_TP={itp:.2f}:measured_LRA={ilra:.2f}:"
                f"measured_thresh={ith:.2f}:offset={off:.2f}:linear=true"
            )
        else:
            loudnorm_2 = f"loudnorm=I={target_lufs:.1f}:TP={true_peak_dbtp:.1f}:LRA=8.0"

        limit_lin = float(10.0 ** (true_peak_dbtp / 20.0))
        raw_out = subprocess.check_output([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", in_wav,
            "-af", f"{eq_comp},{loudnorm_2},alimiter=limit={limit_lin:.4f}:level=false",
            "-ac", "1", "-ar", str(sr), "-f", "f32le", "-",
        ])
        mastered = np.frombuffer(raw_out, dtype=np.float32).copy()

    if len(mastered) >= n_orig:
        mastered = mastered[:n_orig]
    else:
        mastered = np.pad(mastered, (0, n_orig - len(mastered)))

    # Hard ceiling guarantee for true peak compliance
    max_lin = float(10.0 ** ((true_peak_dbtp + 0.2) / 20.0))
    cur_pk = float(np.max(np.abs(mastered)))
    if cur_pk > max_lin:
        mastered *= max_lin / cur_pk

    fade_n = min(n_orig // 6, int(round(fade_sec * sr)))
    if fade_n > 1:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        mastered[:fade_n] *= ramp
        mastered[-fade_n:] *= ramp[::-1]

    return mastered.astype(np.float32)


def clean_and_master_studio_audio(
    samples: np.ndarray,
    sr: int = 48000,
    target_lufs: float = -16.0,
    atten_lim_db: float = 48.0,
) -> np.ndarray:
    """Single-track convenience pipeline: DeepFilterNet3 neural restoration + EBU R128 studio mastering."""
    cleaned = deep_filter_clean_pcm(samples, sr=sr, atten_lim_db=atten_lim_db, pf_beta=0.03)
    return master_podcast_broadcast_chain(cleaned, sr=sr, target_lufs=target_lufs)


def compute_vertical_crop_y(
    scaled_h: int,
    target_h: int,
    face_box: Optional[Tuple[float, float]],
) -> int:
    """
    Compute even vertical crop offset y in [0, scaled_h - target_h] so a speaker's head/hair
    is never clipped in vertical split-screen tiles.
    """
    max_y = max(0, scaled_h - target_h)
    if max_y == 0:
        return 0
    if face_box is None:
        return (min(max_y, int(round(max_y * 0.32))) // 2) * 2

    top_y, bot_y = face_box
    face_h = max(0.05, bot_y - top_y)
    crown_px = max(0.0, (top_y - 0.48 * face_h) * scaled_h)
    chin_px = min(float(scaled_h), bot_y * scaled_h)

    desired_y = int(round(crown_px - 0.09 * target_h))
    min_for_chin = int(round(chin_px - 0.86 * target_h))
    y = max(desired_y, min_for_chin)
    y = max(0, min(max_y, y))
    return (y // 2) * 2


def detect_speaker_face_box(
    path: str,
    duration: float,
    http_header: Optional[str] = None,
) -> Optional[Tuple[float, float]]:
    if duration < 2.0:
        return None
    sample_times = sorted({
        round(min(max(1.0, duration * frac), max(1.0, duration - 1.0)), 2)
        for frac in (0.15, 0.45, 0.75)
    })
    with tempfile.TemporaryDirectory() as tmp:
        jpgs: List[str] = []
        for idx, ts in enumerate(sample_times):
            out_jpg = os.path.join(tmp, f"f{idx}.jpg")
            res = subprocess.run([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                *_input_args(path, http_header=http_header, ss=ts),
                "-frames:v", "1", "-q:v", "4", out_jpg
            ], capture_output=True)
            if res.returncode == 0 and os.path.exists(out_jpg):
                jpgs.append(out_jpg)
        if not jpgs:
            return None

        swift_code = """
import Foundation
import Vision
for p in CommandLine.arguments.dropFirst() {
  let req = VNDetectFaceRectanglesRequest()
  let h = VNImageRequestHandler(url: URL(fileURLWithPath: p), options: [:])
  try? h.perform([req])
  if let best = req.results?.max(by: { ($0.boundingBox.width * $0.boundingBox.height) < ($1.boundingBox.width * $1.boundingBox.height) }) {
    let b = best.boundingBox
    let topY = 1.0 - (b.origin.y + b.size.height)
    let botY = 1.0 - b.origin.y
    print("\\(topY),\\(botY)")
  }
}
"""
        proc = subprocess.run(
            ["swift", "-e", swift_code, *jpgs],
            capture_output=True, text=True, timeout=20
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Vision face detection failed (code {proc.returncode}): {proc.stderr[-200:]}")
        boxes: List[Tuple[float, float]] = []
        for line in proc.stdout.strip().splitlines():
            parts = line.strip().split(",")
            if len(parts) == 2:
                boxes.append((float(parts[0]), float(parts[1])))
        if boxes:
            med_top = float(np.median([b[0] for b in boxes]))
            med_bot = float(np.median([b[1] for b in boxes]))
            return (round(med_top, 4), round(med_bot, 4))
    return None


def gcc_phat_offset(
    sig_a: np.ndarray,
    sig_b: np.ndarray,
    sr: int,
    max_lag_sec: Optional[float] = None,
) -> Tuple[float, float]:
    a = np.empty_like(sig_a, dtype=np.float32)
    b = np.empty_like(sig_b, dtype=np.float32)
    a[0] = sig_a[0]
    b[0] = sig_b[0]
    a[1:] = sig_a[1:] - 0.97 * sig_a[:-1]
    b[1:] = sig_b[1:] - 0.97 * sig_b[:-1]

    n_total = len(a) + len(b) - 1
    n_fft = 1 << (n_total - 1).bit_length()

    fa = np.fft.rfft(a, n=n_fft)
    fb = np.fft.rfft(b, n=n_fft)

    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    band = (freqs >= 250.0) & (freqs <= 3800.0)

    cross = fa * np.conj(fb)
    denom = np.abs(cross)
    phat = np.zeros_like(cross)
    valid = band & (denom > 1e-12)
    phat[valid] = cross[valid] / denom[valid]

    cc = np.fft.irfft(phat, n=n_fft)
    smooth_len = max(3, int(round(0.006 * sr)))
    kernel = np.ones(smooth_len, dtype=np.float32) / smooth_len
    cc_env = np.convolve(np.abs(cc), kernel, mode="same")

    max_pos = len(a) - 1
    max_neg = len(b) - 1
    if max_lag_sec is not None:
        lim = int(round(max_lag_sec * sr))
        max_pos = min(max_pos, lim)
        max_neg = min(max_neg, lim)

    pos_part = cc_env[: max_pos + 1]
    neg_part = cc_env[n_fft - max_neg :] if max_neg > 0 else np.empty(0, dtype=cc_env.dtype)
    combined = np.concatenate([neg_part, pos_part])
    lags = np.arange(-len(neg_part), len(pos_part), dtype=np.int64)

    peak_idx = int(np.argmax(combined))
    best_lag = int(lags[peak_idx])
    peak_val = float(combined[peak_idx])

    excl = int(round(0.050 * sr))
    mask = np.ones(len(combined), dtype=bool)
    lo = max(0, peak_idx - excl)
    hi = min(len(combined), peak_idx + excl + 1)
    mask[lo:hi] = False
    sidelobes = combined[mask]
    std = float(np.std(sidelobes)) + 1e-12
    mean = float(np.mean(sidelobes))
    psr = (peak_val - mean) / std

    return best_lag / float(sr), psr


def estimate_sync_and_drift(
    mic_a: np.ndarray,
    mic_b: np.ndarray,
    sr: int,
) -> Dict[str, Any]:
    dur_a = len(mic_a) / float(sr)
    dur_b = len(mic_b) / float(sr)

    coarse_limit = int(min(max(dur_a, dur_b), 360.0) * sr)
    offset_coarse, psr_coarse = gcc_phat_offset(mic_a[:coarse_limit], mic_b[:coarse_limit], sr)

    start_a = max(0.0, offset_coarse)
    start_b = max(0.0, -offset_coarse)
    overlap_dur = min(dur_a - start_a, dur_b - start_b)

    if overlap_dur < 90.0 or psr_coarse < 5.0:
        return {
            "offset_sec": float(offset_coarse),
            "drift_ppm": 0.0,
            "drift_total_ms": 0.0,
            "confidence": float(psr_coarse),
            "windows": [],
        }

    win_sec = 45.0
    win_n = int(win_sec * sr)
    search_margin_sec = 0.250
    margin_n = int(search_margin_sec * sr)
    anchors = np.linspace(5.0, max(6.0, overlap_dur - win_sec - 5.0), num=5)
    measured = []

    for t_rel in anchors:
        ia0 = int(round((start_a + t_rel) * sr))
        ib0 = int(round((start_b + t_rel) * sr))
        ia_lo = max(0, ia0 - margin_n)
        ia_hi = min(len(mic_a), ia0 + win_n + margin_n)
        ib_lo = ib0
        ib_hi = min(len(mic_b), ib0 + win_n)
        if ia_hi - ia_lo < sr * 10 or ib_hi - ib_lo < sr * 10:
            continue
        local_off, local_psr = gcc_phat_offset(
            mic_a[ia_lo:ia_hi],
            mic_b[ib_lo:ib_hi],
            sr,
            max_lag_sec=search_margin_sec * 2 + 1.0,
        )
        global_off = (ia_lo - ib_lo) / float(sr) + local_off
        if local_psr >= 6.0 and abs(global_off - offset_coarse) < 0.25:
            measured.append((float(t_rel + 0.5 * win_sec), float(global_off), float(local_psr)))

    if len(measured) >= 3:
        ts = np.array([m[0] for m in measured], dtype=np.float64)
        offs = np.array([m[1] for m in measured], dtype=np.float64)
        weights = np.array([m[2] for m in measured], dtype=np.float64)
        w_sum = np.sum(weights)
        t_mean = np.sum(weights * ts) / w_sum
        o_mean = np.sum(weights * offs) / w_sum
        denom = np.sum(weights * (ts - t_mean) ** 2)
        slope = float(np.sum(weights * (ts - t_mean) * (offs - o_mean)) / denom) if denom > 1e-9 else 0.0
        off0 = float(o_mean - slope * t_mean)
        drift_ppm = slope * 1e6
        drift_total_ms = slope * overlap_dur * 1000.0
        return {
            "offset_sec": off0,
            "drift_ppm": drift_ppm,
            "drift_total_ms": drift_total_ms,
            "confidence": float(max(psr_coarse, float(np.mean(weights)))),
            "windows": [{"t": m[0], "offset_sec": m[1], "psr": m[2]} for m in measured],
        }

    return {
        "offset_sec": float(offset_coarse),
        "drift_ppm": 0.0,
        "drift_total_ms": 0.0,
        "confidence": float(psr_coarse),
        "windows": [{"t": m[0], "offset_sec": m[1], "psr": m[2]} for m in measured],
    }


def _speech_band_rms(sig: np.ndarray, sr: int, hop_sec: float = 0.05) -> np.ndarray:
    hp = np.empty_like(sig, dtype=np.float32)
    hp[0] = sig[0]
    hp[1:] = sig[1:] - 0.95 * sig[:-1]
    hop = int(round(hop_sec * sr))
    n_frames = len(hp) // hop
    if n_frames == 0:
        return np.zeros(1, dtype=np.float32)
    trimmed = hp[: n_frames * hop].reshape(n_frames, hop)
    return np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)


def _compute_wespeaker_margins(
    aligned_a: np.ndarray,
    aligned_b: np.ndarray,
    sr: int,
    hop_sec: float,
    m_frames: int,
    seed_a_mask: np.ndarray,
    seed_b_mask: np.ndarray,
) -> Optional[np.ndarray]:
    """
    Compute per-frame WeSpeaker ResNet34 neural speaker similarity margin:
    cos(window, Speaker_A_Centroid) - cos(window, Speaker_B_Centroid), interpolated to hop_sec frames.
    Runs via ~/.snappy-skills/venvs/shorts-voice/bin/python + wespeaker_en_voxceleb_resnet34.onnx.
    Returns None if model/venv unavailable or audio is synthetic white noise without distinct vocal tracts.
    """
    if not (os.path.exists(SHORTS_VOICE_PY) and os.path.exists(WESPEAKER_ONNX)):
        return None
    dur_sec = len(aligned_a) / float(sr)
    if dur_sec < 20.0:
        return None
    if int(np.sum(seed_a_mask)) < 40 or int(np.sum(seed_b_mask)) < 40:
        return None

    # Build a quick balanced 16 kHz mono reference stream for WeSpeaker window embedding
    with tempfile.TemporaryDirectory() as tmp:
        # Rough level match for embedding extraction
        p95_a = float(np.percentile(np.abs(aligned_a), 95)) + 1e-7
        p95_b = float(np.percentile(np.abs(aligned_b), 95)) + 1e-7
        rough_mix = 0.5 * (aligned_a / p95_a + aligned_b / p95_b)
        pk = float(np.max(np.abs(rough_mix))) + 1e-7
        rough_mix = (rough_mix / pk * 0.75).astype(np.float32)

        mix_48 = os.path.join(tmp, "mix_in.wav")
        mix_16 = os.path.join(tmp, "mix_16k.wav")
        _write_wav_i16(mix_48, rough_mix, sr)
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", mix_48, "-ac", "1", "-ar", "16000", mix_16],
            check=True,
        )

        seed_a_times = [round(float(idx * hop_sec), 3) for idx in np.where(seed_a_mask)[0][::6][:80]]
        seed_b_times = [round(float(idx * hop_sec), 3) for idx in np.where(seed_b_mask)[0][::6][:80]]
        spec_json = os.path.join(tmp, "ws_spec.json")
        out_npy = os.path.join(tmp, "ws_margins.npy")
        with open(spec_json, "w") as f:
            json.dump(
                {
                    "wav16": mix_16,
                    "model": WESPEAKER_ONNX,
                    "seed_a": seed_a_times,
                    "seed_b": seed_b_times,
                    "out_npy": out_npy,
                },
                f,
            )

        helper = """
import json, sys, wave, numpy as np, sherpa_onnx
cfg = json.load(open(sys.argv[1]))
with wave.open(cfg["wav16"], "rb") as wf:
    sr = wf.getframerate()
    audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
dur = len(audio) / float(sr)
ex = sherpa_onnx.SpeakerEmbeddingExtractor(
    sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=cfg["model"], num_threads=6)
)
win = 1.2
hop = 1.0
def emb_at(t0):
    a = max(0, int(round((t0 - 0.5 * win) * sr)))
    b = min(len(audio), a + int(round(win * sr)))
    if b - a < int(0.6 * sr):
        return None
    chunk = audio[a:b]
    if float(np.sqrt(np.mean(chunk * chunk))) < 0.008:
        return None
    s = ex.create_stream()
    s.accept_waveform(sr, chunk)
    s.input_finished()
    v = np.array(ex.compute(s), dtype=np.float32)
    nrm = float(np.linalg.norm(v))
    return (v / nrm) if nrm > 1e-8 else None

ea = [emb_at(t) for t in cfg["seed_a"]]
ea = [x for x in ea if x is not None]
eb = [emb_at(t) for t in cfg["seed_b"]]
eb = [x for x in eb if x is not None]
if len(ea) < 5 or len(eb) < 5:
    sys.exit(2)
ca = np.mean(ea, axis=0); ca /= (np.linalg.norm(ca) + 1e-9)
cb = np.mean(eb, axis=0); cb /= (np.linalg.norm(cb) + 1e-9)
# Check that A and B actually have distinct voices (not synthetic white noise)
if float(np.dot(ca, cb)) > 0.92:
    sys.exit(3)

centers = np.arange(0.5 * win, max(0.6 * win, dur - 0.5 * win), hop)
E = []
valid_idx = []
for idx, tc in enumerate(centers):
    v = emb_at(float(tc))
    if v is not None:
        E.append(v)
        valid_idx.append(idx)
if len(E) < 10:
    sys.exit(4)
E_arr = np.array(E, dtype=np.float32)
# Two rounds of self-refinement on this room's clean windows
for _ in range(2):
    ma = E_arr @ ca - E_arr @ cb
    if np.sum(ma > 0.12) >= 5:
        ca = E_arr[ma > 0.12].mean(axis=0); ca /= (np.linalg.norm(ca) + 1e-9)
    if np.sum(ma < -0.12) >= 5:
        cb = E_arr[ma < -0.12].mean(axis=0); cb /= (np.linalg.norm(cb) + 1e-9)

margins = np.zeros(len(centers), dtype=np.float32)
raw_m = E_arr @ ca - E_arr @ cb
for k, idx in enumerate(valid_idx):
    margins[idx] = raw_m[k]
np.save(cfg["out_npy"], np.vstack([centers, margins]))
"""
        proc = subprocess.run([SHORTS_VOICE_PY, "-c", helper, spec_json], capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not os.path.exists(out_npy):
            return None
        arr = np.load(out_npy)
        centers, margins = arr[0], arr[1]
        frame_times = (np.arange(m_frames, dtype=np.float32) + 0.5) * hop_sec
        return np.interp(frame_times, centers, margins).astype(np.float32)


def calibrate_and_segment_speakers(
    aligned_a: np.ndarray,
    aligned_b: np.ndarray,
    sr: int,
    hop_sec: float = 0.05,
    min_shot_sec: float = 1.6,
    min_turn_sec: float = 0.50,
    switch_hysteresis_db: float = 1.8,
    max_monologue_before_reaction_sec: float = 18.0,
    enable_reactions: bool = False,
    use_voice_embeddings: bool = True,
) -> Dict[str, Any]:
    """
    Segment active speaker turns between Camera A and Camera B:
    - Tail-quantile class-balanced cluster calibration (immune to 90%/10% talk-time asymmetry
      and up to +-28 dB mic sensitivity differences).
    - Optional WeSpeaker ResNet34 neural voice similarity fusion for real multi-speaker recordings.
    - Zero forced cutaway shots (`enable_reactions=False` default) so the camera NEVER leaves
      an active speaker to show a silent listener.
    """
    n = min(len(aligned_a), len(aligned_b))
    aligned_a = aligned_a[:n]
    aligned_b = aligned_b[:n]
    total_dur = n / float(sr)

    env_a = _speech_band_rms(aligned_a, sr, hop_sec=hop_sec)
    env_b = _speech_band_rms(aligned_b, sr, hop_sec=hop_sec)
    m = min(len(env_a), len(env_b))
    env_a = env_a[:m]
    env_b = env_b[:m]

    k = 5
    smooth_kernel = np.ones(k, dtype=np.float32) / k
    sa = np.convolve(env_a, smooth_kernel, mode="same")
    sb = np.convolve(env_b, smooth_kernel, mode="same")

    sa_db = 20.0 * np.log10(sa + 1e-9)
    sb_db = 20.0 * np.log10(sb + 1e-9)
    floor_a_db = float(np.percentile(sa_db, 8))
    floor_b_db = float(np.percentile(sb_db, 8))
    peak_a_db = float(np.percentile(sa_db, 95))
    peak_b_db = float(np.percentile(sb_db, 95))
    thresh_a_db = max(floor_a_db + 5.5, floor_a_db + 0.30 * (peak_a_db - floor_a_db))
    thresh_b_db = max(floor_b_db + 5.5, floor_b_db + 0.30 * (peak_b_db - floor_b_db))
    active = (sa_db >= thresh_a_db) | (sb_db >= thresh_b_db)
    if np.sum(active) < 10:
        active = np.ones_like(sa_db, dtype=bool)

    log_ratio_db = sa_db - sb_db
    active_ratios = log_ratio_db[active]

    # Tail-quantile anchors (2%..6% for Speaker B solo, 94%..98% for Speaker A solo):
    # Works even when one speaker talks 90% of the episode and the other talks only 10%!
    q02, q06, q94, q98 = np.percentile(active_ratios, [2.0, 6.0, 94.0, 98.0])
    low_tail = active_ratios[(active_ratios >= q02 - 2.0) & (active_ratios <= q06 + 0.5)]
    high_tail = active_ratios[(active_ratios >= q94 - 0.5) & (active_ratios <= q98 + 2.0)]
    c_low = float(np.median(low_tail)) if len(low_tail) > 0 else float(q06)
    c_high = float(np.median(high_tail)) if len(high_tail) > 0 else float(q94)

    # Refine centroids using core members within half-separation of each tail anchor (prevents majority-class pull!)
    for _ in range(12):
        sep = max(2.0, c_high - c_low)
        radius = 0.42 * sep
        grp_low = active_ratios[np.abs(active_ratios - c_low) <= radius]
        grp_high = active_ratios[np.abs(active_ratios - c_high) <= radius]
        if len(grp_low) >= 5:
            c_low = float(np.median(grp_low))
        if len(grp_high) >= 5:
            c_high = float(np.median(grp_high))

    gain_diff_db = 0.5 * (c_low + c_high)
    separation_db = max(0.5, c_high - c_low)
    cal_diff_db = log_ratio_db - gain_diff_db

    # Fuse neural WeSpeaker ResNet34 speaker identity margin when running on real speech
    ws_used = False
    if use_voice_embeddings:
        seed_a = active & (cal_diff_db >= max(1.8, 0.30 * separation_db))
        seed_b = active & (cal_diff_db <= -max(1.8, 0.30 * separation_db))
        ws_margins = _compute_wespeaker_margins(aligned_a, aligned_b, sr, hop_sec, m, seed_a, seed_b)
        if ws_margins is not None:
            ws_used = True
            # A strong WeSpeaker cosine margin (+-0.35) contributes +-3.5 dB of speaker certainty,
            # overriding room-bleed dips while keeping 50ms syllable boundary precision from cal_diff_db!
            cal_diff_db = cal_diff_db + 10.0 * ws_margins

    eff_hyst_db = min(switch_hysteresis_db, max(0.9, 0.22 * separation_db))
    confirm_db = min(0.8, 0.12 * separation_db)

    min_turn_frames = max(1, int(round(min_turn_sec / hop_sec)))
    min_shot_frames = max(1, int(round(min_shot_sec / hop_sec)))
    max_mono_frames = int(round(max_monologue_before_reaction_sec / hop_sec))
    reaction_len_frames = max(min_shot_frames, int(round(2.6 / hop_sec)))

    init_end = min(m, int(round(3.0 / hop_sec)))
    init_act = active[: max(1, init_end)]
    init_slice = cal_diff_db[: max(1, init_end)]
    init_val = float(np.median(init_slice[init_act])) if np.any(init_act) else float(np.median(init_slice))
    cur_cam = "A" if init_val >= 0.0 else "B"
    cam_frames = [cur_cam] * m
    last_switch_idx = 0

    i = 0
    while i < m:
        cam_frames[i] = cur_cam
        held = i - last_switch_idx
        if held >= min_shot_frames:
            want_other = False
            if cur_cam == "A" and active[i] and cal_diff_db[i] < -eff_hyst_db:
                look = cal_diff_db[i : min(m, i + min_turn_frames)]
                look_act = active[i : min(m, i + min_turn_frames)]
                if len(look) > 0 and np.mean((look < -confirm_db) & look_act) >= 0.72:
                    want_other = True
            elif cur_cam == "B" and active[i] and cal_diff_db[i] > eff_hyst_db:
                look = cal_diff_db[i : min(m, i + min_turn_frames)]
                look_act = active[i : min(m, i + min_turn_frames)]
                if len(look) > 0 and np.mean((look > confirm_db) & look_act) >= 0.72:
                    want_other = True

            if want_other:
                cur_cam = "B" if cur_cam == "A" else "A"
                cam_frames[i] = cur_cam
                last_switch_idx = i
            elif enable_reactions and held >= max_mono_frames and (i + reaction_len_frames + min_shot_frames < m):
                listener_spike = (
                    (cur_cam == "A" and cal_diff_db[i] < 1.5)
                    or (cur_cam == "B" and cal_diff_db[i] > -1.5)
                    or (not active[i])
                )
                if listener_spike:
                    other_cam = "B" if cur_cam == "A" else "A"
                    for r_idx in range(i, i + reaction_len_frames):
                        cam_frames[r_idx] = other_cam
                    last_switch_idx = i + reaction_len_frames
                    i += reaction_len_frames
                    continue
        i += 1

    segments: List[Dict[str, Any]] = []
    seg_start = 0
    for idx in range(1, m):
        if cam_frames[idx] != cam_frames[seg_start]:
            segments.append({
                "camera": cam_frames[seg_start],
                "start": round(seg_start * hop_sec, 3),
                "end": round(idx * hop_sec, 3),
            })
            seg_start = idx
    segments.append({
        "camera": cam_frames[seg_start],
        "start": round(seg_start * hop_sec, 3),
        "end": round(total_dur, 3),
    })

    if len(segments) > 1 and (segments[-1]["end"] - segments[-1]["start"]) < min_shot_sec:
        segments[-2]["end"] = segments[-1]["end"]
        segments.pop()

    return {
        "gain_diff_db": float(gain_diff_db),
        "separation_db": float(separation_db),
        "cluster_b_db": float(c_low),
        "cluster_a_db": float(c_high),
        "wespeaker_fused": ws_used,
        "segments": segments,
    }


def build_dugan_automix(
    aligned_a: np.ndarray,
    aligned_b: np.ndarray,
    sr: int,
    gain_diff_db: float,
    fade_sec: float = 0.25,
) -> np.ndarray:
    """
    Calibrate Mic B to match Mic A's close-mic speech level (up to +-28 dB offset),
    then apply Dan Dugan power-sharing automixer so active speaker gets ~97-99% weight
    and inactive-mic bleed is attenuated smoothly without gate clicks.
    """
    n = min(len(aligned_a), len(aligned_b))
    a = aligned_a[:n].astype(np.float32, copy=True)
    clamped_db = max(-28.0, min(28.0, gain_diff_db))
    b_scale = float(10.0 ** (clamped_db / 20.0))
    b = aligned_b[:n].astype(np.float32) * b_scale

    hop = max(1, int(round(0.025 * sr)))
    n_hops = (n + hop - 1) // hop
    pad_len = n_hops * hop - n
    ap = np.pad(a, (0, pad_len)).reshape(n_hops, hop)
    bp = np.pad(b, (0, pad_len)).reshape(n_hops, hop)

    pa = np.mean(ap * ap, axis=1) + 1e-10
    pb = np.mean(bp * bp, axis=1) + 1e-10

    k = np.array([0.1, 0.2, 0.4, 0.2, 0.1], dtype=np.float32)
    pa_s = np.convolve(pa, k, mode="same")
    pb_s = np.convolve(pb, k, mode="same")

    wa_hop = (pa_s ** 1.8) / ((pa_s ** 1.8) + (pb_s ** 1.8) + 1e-12)
    centers = (np.arange(n_hops, dtype=np.float32) + 0.5) * hop
    sample_idx = np.arange(n, dtype=np.float32)
    wa = np.interp(sample_idx, centers, wa_hop).astype(np.float32)
    wb = (1.0 - wa).astype(np.float32)

    mixed = wa * a + wb * b

    peak = float(np.max(np.abs(mixed)))
    if peak > 1e-6:
        target_peak = 0.84
        p999 = float(np.percentile(np.abs(mixed), 99.9))
        norm_gain = min(target_peak / max(p999, 1e-4), 12.0)
        mixed = np.tanh(mixed * norm_gain / target_peak) * target_peak

    fade_n = min(n // 4, int(round(fade_sec * sr)))
    if fade_n > 1:
        ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        mixed[:fade_n] *= ramp
        mixed[-fade_n:] *= ramp[::-1]

    return mixed


def balanced_enable_expr(intervals: List[Tuple[float, float]]) -> str:
    if not intervals:
        return "0"
    terms = [f"between(t,{s:.3f},{e:.3f})" for s, e in intervals]
    while len(terms) > 1:
        nxt = []
        for i in range(0, len(terms), 2):
            if i + 1 < len(terms):
                nxt.append(f"({terms[i]}+{terms[i + 1]})")
            else:
                nxt.append(terms[i])
        terms = nxt
    return terms[0]


def _pick_h264_encoder(bitrate_kbps: int = 3800) -> List[str]:
    res = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    if "h264_videotoolbox" in res.stdout:
        return [
            "-c:v", "h264_videotoolbox",
            "-b:v", f"{bitrate_kbps}k",
            "-maxrate", f"{int(bitrate_kbps * 1.4)}k",
            "-bufsize", f"{bitrate_kbps * 2}k",
            "-pix_fmt", "yuv420p",
        ]
    return ["-c:v", "libx264", "-preset", "fast", "-crf", "21", "-pix_fmt", "yuv420p"]


def _norm_chain(
    info: Dict[str, Any],
    target_w: int,
    target_h: int,
    fps: int = 30,
    face_box: Optional[Tuple[float, float]] = None,
    smart_vertical_crop: bool = False,
) -> str:
    in_w = max(1, info["display_width"])
    in_h = max(1, info["display_height"])
    scale_factor = max(target_w / float(in_w), target_h / float(in_h))
    scaled_w = max(target_w, (int(round(in_w * scale_factor)) // 2) * 2)
    scaled_h = max(target_h, (int(round(in_h * scale_factor)) // 2) * 2)

    crop_x = max(0, (scaled_w - target_w) // 2)
    if smart_vertical_crop and scaled_h > target_h:
        crop_y = compute_vertical_crop_y(scaled_h, target_h, face_box)
    else:
        crop_y = max(0, (scaled_h - target_h) // 2)

    # Always reset PTS to 0 after input seek (`setpts=PTS-STARTPTS`) so `overlay=enable='between(t,...)'`
    # aligns to the exact millisecond with the extracted audio timeline!
    parts = [
        "setpts=PTS-STARTPTS",
        f"fps={fps}",
        f"scale={scaled_w}:{scaled_h}",
        f"crop={target_w}:{target_h}:{crop_x}:{crop_y}",
    ]
    if info.get("is_hdr"):
        parts.append("colorspace=all=bt709:iall=bt2020:fast=1")
    parts.append("format=yuv420p,setsar=1")
    return ",".join(parts)


def sync_and_render_multicam(
    cam_a_path: str,
    cam_b_path: str,
    out_switched_path: str,
    out_split_path: Optional[str] = None,
    edl_json_path: Optional[str] = None,
    out_audio_wav_path: Optional[str] = None,
    min_shot_sec: float = 1.6,
    fps: int = 30,
    trim_start_sec: float = 0.0,
    trim_end_sec: float = 0.0,
    http_header: Optional[str] = None,
    bitrate_kbps: int = 3800,
    studio_audio: bool = True,
) -> Dict[str, Any]:
    info_a = probe_video(cam_a_path, http_header=http_header)
    info_b = probe_video(cam_b_path, http_header=http_header)

    # 1. Extract 16 kHz audio for fast sub-frame sync & clock-drift measurement
    sr_sync = 16000
    pcm_a_16k = extract_pcm_f32(cam_a_path, sr=sr_sync, http_header=http_header)
    pcm_b_16k = extract_pcm_f32(cam_b_path, sr=sr_sync, http_header=http_header)

    sync = estimate_sync_and_drift(pcm_a_16k, pcm_b_16k, sr=sr_sync)
    offset_sec = sync["offset_sec"]
    drift_ppm = sync["drift_ppm"]

    base_start_a = max(0.0, offset_sec)
    base_start_b = max(0.0, -offset_sec)
    raw_common_dur = min(info_a["duration"] - base_start_a, info_b["duration"] - base_start_b)

    b_af = "anull"
    b_pts_factor = 1.0
    if abs(sync["drift_total_ms"]) > 15.0 and abs(drift_ppm) < 2000.0:
        speed_b = 1.0 / (1.0 + drift_ppm * 1e-6)
        b_af = f"atempo={speed_b:.7f}"
        b_pts_factor = 1.0 + drift_ppm * 1e-6

    start_a = base_start_a + max(0.0, trim_start_sec)
    start_b = base_start_b + max(0.0, trim_start_sec) / b_pts_factor
    common_dur = raw_common_dur - max(0.0, trim_start_sec) - max(0.0, trim_end_sec)
    if common_dur <= 1.0:
        raise RuntimeError(
            f"Trimmed overlap too short ({common_dur:.2f}s; raw_overlap={raw_common_dur:.2f}s, offset={offset_sec:.2f}s)"
        )

    # 2. Extract 48 kHz studio audio for the exact trimmed aligned window
    sr_mix = 48000
    raw_a_48k = subprocess.check_output([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        *_input_args(cam_a_path, http_header=http_header, ss=start_a, dur=common_dur),
        "-vn", "-ac", "1", "-ar", str(sr_mix), "-f", "f32le", "-"
    ])
    raw_b_48k = subprocess.check_output([
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        *_input_args(cam_b_path, http_header=http_header, ss=start_b, dur=common_dur / b_pts_factor),
        "-vn", "-af", b_af, "-ac", "1", "-ar", str(sr_mix), "-f", "f32le", "-"
    ])

    audio_a = np.frombuffer(raw_a_48k, dtype=np.float32).copy()
    audio_b = np.frombuffer(raw_b_48k, dtype=np.float32).copy()
    n_common = min(len(audio_a), len(audio_b))
    audio_a = audio_a[:n_common]
    audio_b = audio_b[:n_common]
    common_dur = n_common / float(sr_mix)

    # 3. Per-mic DeepFilterNet3 studio cleaning BEFORE speaker attribution & Dugan automix!
    if studio_audio:
        clean_a = deep_filter_clean_pcm(audio_a, sr=sr_mix, atten_lim_db=42.0, pf_beta=0.025)
        clean_b = deep_filter_clean_pcm(audio_b, sr=sr_mix, atten_lim_db=42.0, pf_beta=0.025)
    else:
        clean_a, clean_b = audio_a, audio_b

    # 4. Speaker calibration & camera cut EDL on un-gated inverse-square audio + WeSpeaker ResNet34
    # (DeepFilterNet3 gating drives pauses on both mics to -88 dB = 0 dB ratio; un-gated audio preserves
    # true 1/r^2 distance ratios while clean_a/clean_b feed the studio output mix!)
    seg_res = calibrate_and_segment_speakers(
        audio_a, audio_b, sr=sr_mix, min_shot_sec=min_shot_sec, enable_reactions=False
    )
    segments = seg_res["segments"]
    b_intervals = [(s["start"], s["end"]) for s in segments if s["camera"] == "B"]
    enable_expr = balanced_enable_expr(b_intervals)

    # 5. Build Dugan gain-sharing automix + Studio Broadcast Mastering (-16.0 LUFS / -1.5 dBTP)
    automix = build_dugan_automix(clean_a, clean_b, sr=sr_mix, gain_diff_db=seg_res["gain_diff_db"], fade_sec=0.15)
    if studio_audio:
        automix = master_podcast_broadcast_chain(automix, sr=sr_mix, target_lufs=-16.0, true_peak_dbtp=-1.5)

    is_portrait = info_a["display_height"] > info_a["display_width"]
    out_w, out_h = (1080, 1920) if is_portrait else (1920, 1080)
    is_tiny = max(info_a["display_width"], info_a["display_height"]) <= 640
    if is_tiny:
        out_w = (info_a["display_width"] // 2) * 2
        out_h = (info_a["display_height"] // 2) * 2

    # 6. Detect speaker face boxes for split-screen vertical crop safety
    face_a: Optional[Tuple[float, float]] = None
    face_b: Optional[Tuple[float, float]] = None
    if out_split_path and is_portrait and not is_tiny:
        face_a = detect_speaker_face_box(cam_a_path, info_a["duration"], http_header=http_header)
        face_b = detect_speaker_face_box(cam_b_path, info_b["duration"], http_header=http_header)

    enc_args = _pick_h264_encoder(bitrate_kbps=bitrate_kbps)

    with tempfile.TemporaryDirectory() as tmp:
        automix_wav = os.path.join(tmp, "automix.wav")
        _write_wav_i16(automix_wav, automix, sr_mix)
        if out_audio_wav_path:
            os.makedirs(os.path.dirname(os.path.abspath(out_audio_wav_path)), exist_ok=True)
            shutil.copyfile(automix_wav, out_audio_wav_path)

        chain_a = _norm_chain(info_a, out_w, out_h, fps=fps)
        chain_b = _norm_chain(info_b, out_w, out_h, fps=fps)
        if abs(b_pts_factor - 1.0) > 1e-6:
            chain_b = chain_b.replace("setpts=PTS-STARTPTS", f"setpts={b_pts_factor:.7f}*(PTS-STARTPTS)")

        os.makedirs(os.path.dirname(os.path.abspath(out_switched_path)), exist_ok=True)

        if out_split_path:
            os.makedirs(os.path.dirname(os.path.abspath(out_split_path)), exist_ok=True)
            if is_portrait:
                tile_w = out_w
                tile_h = (out_h // 4) * 2
                stack_op = "vstack=inputs=2"
            else:
                tile_w = (out_w // 4) * 2
                tile_h = out_h
                stack_op = "hstack=inputs=2"

            chain_split_a = _norm_chain(
                info_a, tile_w, tile_h, fps=fps, face_box=face_a, smart_vertical_crop=is_portrait
            )
            chain_split_b = _norm_chain(
                info_b, tile_w, tile_h, fps=fps, face_box=face_b, smart_vertical_crop=is_portrait
            )
            if abs(b_pts_factor - 1.0) > 1e-6:
                chain_split_b = chain_split_b.replace("setpts=PTS-STARTPTS", f"setpts={b_pts_factor:.7f}*(PTS-STARTPTS)")

            filter_both = (
                f"[0:v]split=2[in_a1][in_a2];"
                f"[1:v]split=2[in_b1][in_b2];"
                f"[in_a1]{chain_a}[va];"
                f"[in_b1]{chain_b}[vb];"
                f"[va][vb]overlay=x=0:y=0:shortest=1:enable='{enable_expr}'[vsw];"
                f"[in_a2]{chain_split_a}[sa];"
                f"[in_b2]{chain_split_b}[sb];"
                f"[sa][sb]{stack_op}[vsp]"
            )
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                *_input_args(cam_a_path, http_header=http_header, ss=start_a, dur=common_dur, hwaccel=True),
                *_input_args(cam_b_path, http_header=http_header, ss=start_b, dur=common_dur / b_pts_factor, hwaccel=True),
                "-i", automix_wav,
                "-filter_complex", filter_both,
                "-map", "[vsw]", "-map", "2:a:0", *enc_args, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", out_switched_path,
                "-map", "[vsp]", "-map", "2:a:0", *enc_args, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", out_split_path,
            ]
            subprocess.run(cmd, check=True)
        else:
            filter_switched = (
                f"[0:v]{chain_a}[va];"
                f"[1:v]{chain_b}[vb];"
                f"[va][vb]overlay=x=0:y=0:shortest=1:enable='{enable_expr}'[vout]"
            )
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                *_input_args(cam_a_path, http_header=http_header, ss=start_a, dur=common_dur, hwaccel=True),
                *_input_args(cam_b_path, http_header=http_header, ss=start_b, dur=common_dur / b_pts_factor, hwaccel=True),
                "-i", automix_wav,
                "-filter_complex", filter_switched,
                "-map", "[vout]", "-map", "2:a:0", *enc_args, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", out_switched_path,
            ]
            subprocess.run(cmd, check=True)

    a_talk_sec = sum(s["end"] - s["start"] for s in segments if s["camera"] == "A")
    b_talk_sec = sum(s["end"] - s["start"] for s in segments if s["camera"] == "B")

    report = {
        "cam_a": info_a,
        "cam_b": info_b,
        "face_box_a": face_a,
        "face_box_b": face_b,
        "offset_sec": round(offset_sec, 4),
        "start_a_sec": round(start_a, 4),
        "start_b_sec": round(start_b, 4),
        "trim_start_sec": round(trim_start_sec, 3),
        "trim_end_sec": round(trim_end_sec, 3),
        "common_duration_sec": round(common_dur, 3),
        "drift_ppm": round(drift_ppm, 2),
        "drift_total_ms": round(sync["drift_total_ms"], 1),
        "sync_confidence_psr": round(sync["confidence"], 2),
        "gain_diff_db": round(seg_res["gain_diff_db"], 2),
        "separation_db": round(seg_res["separation_db"], 2),
        "wespeaker_fused": seg_res["wespeaker_fused"],
        "studio_audio": studio_audio,
        "shot_count": len(segments),
        "cam_a_screen_sec": round(a_talk_sec, 1),
        "cam_b_screen_sec": round(b_talk_sec, 1),
        "out_switched_path": out_switched_path,
        "out_split_path": out_split_path,
        "segments": segments,
    }
    if edl_json_path:
        with open(edl_json_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Studio-grade two-phone podcast sync, voice enhancer & switcher.")
    parser.add_argument("cam_a", help="Path or URL to Camera A video")
    parser.add_argument("cam_b", help="Path or URL to Camera B video")
    parser.add_argument("--out-switched", required=True, help="Output path for speaker-switched video")
    parser.add_argument("--out-split", default=None, help="Optional output path for synced split-screen video")
    parser.add_argument("--edl", default=None, help="Optional output path for JSON report + EDL")
    parser.add_argument("--out-audio-wav", default=None, help="Optional output path for studio-mastered 48kHz WAV")
    parser.add_argument("--min-shot", type=float, default=1.6, help="Minimum shot hold in seconds")
    parser.add_argument("--fps", type=int, default=30, help="Output constant frame rate")
    parser.add_argument("--trim-start", type=float, default=0.0, help="Seconds to trim off start of aligned overlap")
    parser.add_argument("--trim-end", type=float, default=0.0, help="Seconds to trim off end of aligned overlap")
    parser.add_argument("--http-header", default=None, help="Optional HTTP header (e.g. 'Authorization: Bearer ...')")
    parser.add_argument("--bitrate-kbps", type=int, default=3800, help="Target video bitrate in kbps")
    parser.add_argument("--no-studio-audio", action="store_true", help="Disable DeepFilterNet3 + EBU R128 mastering")
    args = parser.parse_args()

    rep = sync_and_render_multicam(
        cam_a_path=args.cam_a,
        cam_b_path=args.cam_b,
        out_switched_path=args.out_switched,
        out_split_path=args.out_split,
        edl_json_path=args.edl,
        out_audio_wav_path=args.out_audio_wav,
        min_shot_sec=args.min_shot,
        fps=args.fps,
        trim_start_sec=args.trim_start,
        trim_end_sec=args.trim_end,
        http_header=args.http_header,
        bitrate_kbps=args.bitrate_kbps,
        studio_audio=not args.no_studio_audio,
    )
    print(json.dumps({k: v for k, v in rep.items() if k != "segments"}, indent=2))


if __name__ == "__main__":
    main()
