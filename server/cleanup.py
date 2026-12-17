"""
cleanup.py: noise and room sound taken out of one mic by a service (ElevenLabs Audio Isolation, official SDK).

The local cleaner (DeepFilterNet, multicam_sync.deep_filter_clean_pcm) took 186 s for the two mics of a 31-minute
episode, and it runs only where deep-filter is installed. ElevenLabs cleaned one such mic in 71 s, upload included,
and the mics go at the same time (proof/speed.json). The cleaned sound has the length of the mic; its start is a few
ms late, so each cleaned mic is moved back by the lag that cross-correlation measures (the median of 5 windows).
"""
from __future__ import annotations

import os
import subprocess
import tempfile

import numpy as np

SR = 48000


def _lag(raw: np.ndarray, clean: np.ndarray, sr: int = SR) -> int:
    """How many samples clean is late against raw: the median of the cross-correlation peaks of 5 windows of 10 s."""
    win, reach = 10 * sr, sr // 10
    n = min(len(raw), len(clean))
    lags = []
    for k in range(5):
        a = int((n - win - 2 * reach) * (k + 0.5) / 5) + reach
        if a < reach or a + win + reach > n:
            continue
        x = raw[a:a + win]
        y = clean[a - reach:a + win + reach]
        m = len(x) + len(y)
        cc = np.fft.irfft(np.fft.rfft(y, m) * np.conj(np.fft.rfft(x, m)), m)[:len(y)]
        if float(np.max(np.abs(x))) > 1e-4:
            lags.append(int(np.argmax(cc)) - reach)
    return int(np.median(lags)) if lags else 0


# ElevenLabs' price of audio isolation: 1,000 credits for each minute of audio (elevenlabs.io/docs, Voice Isolator FAQ;
# the help centre says credits, the FAQ characters; the subscription counts both as character_count).
CREDITS_PER_MINUTE = 1000


class CleanupRefused(Exception):
    """The service will not clean the mics now. The text is the sentence for the person."""


def credits_left(key: str) -> int:
    """The credits that the ElevenLabs plan of this key has left this period."""
    from elevenlabs.client import ElevenLabs
    s = ElevenLabs(api_key=key).user.subscription.get(request_options={"timeout_in_seconds": 20, "max_retries": 1})
    return int(s.character_limit) - int(s.character_count)


def credits_needed(seconds: float, mics: int) -> int:
    import math
    return int(math.ceil(seconds / 60.0)) * CREDITS_PER_MINUTE * mics


def check_credits(key: str, seconds: float, mics: int) -> None:
    """Refuse at once, before any upload, when the plan has fewer credits left than cleaning these mics needs."""
    left, need = credits_left(key), credits_needed(seconds, mics)
    if left < need:
        raise CleanupRefused(f"ElevenLabs has {left:,} credits left on this plan, and cleaning {mics} mics of "
                             f"{seconds / 60:.0f} minutes needs about {need:,}")


def _said(e: Exception) -> str:
    """An ElevenLabs refusal as one sentence: its own message, never its headers."""
    body = getattr(e, "body", None)
    detail = body.get("detail") if isinstance(body, dict) else None
    message = detail.get("message") if isinstance(detail, dict) else (detail if isinstance(detail, str) else None)
    code = getattr(e, "status_code", None)
    return f"ElevenLabs answered {code}" + (f": {message}" if message else "")


def isolate(samples: np.ndarray, key: str) -> np.ndarray:
    """The mic without its noise and room sound: same length and sample rate (48 kHz mono float), aligned."""
    from elevenlabs.client import ElevenLabs
    with tempfile.TemporaryDirectory() as tmp:
        up, down = os.path.join(tmp, "mic.m4a"), os.path.join(tmp, "clean.mp3")
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1",
                        "-i", "-", "-c:a", "aac", "-b:a", "96k", up], input=samples.astype(np.float32).tobytes(), check=True)
        from elevenlabs.core.api_error import ApiError
        try:
            with open(up, "rb") as f, open(down, "wb") as out:
                for chunk in ElevenLabs(api_key=key).audio_isolation.convert(audio=f, request_options={"timeout_in_seconds": 1800, "max_retries": 2}):
                    out.write(chunk)
        except ApiError as e:
            raise CleanupRefused(_said(e)) from None
        raw = subprocess.check_output(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", down, "-ac", "1", "-ar", str(SR),
                                       "-f", "f32le", "-"])
    clean = np.frombuffer(raw, np.float32).copy()
    lag = _lag(samples, clean)
    clean = clean[lag:] if lag > 0 else np.concatenate([np.zeros(-lag, np.float32), clean])
    if len(clean) < len(samples):
        clean = np.concatenate([clean, np.zeros(len(samples) - len(clean), np.float32)])
    return clean[:len(samples)]
