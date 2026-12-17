"""
transcribe.py: the words of a video with who says each one.

The transcriber is services.transcriber(): a connected service (Deepgram nova-3, AssemblyAI), else the local Whisper on
this computer. Each one writes the same shape, so the rest of Video Studio does not know which one made the words. The
engine name of the result says which one did (project["transcript_engine"]).

The local road:

Whisper large-v3-turbo (faster-whisper; kit.py names the model, and proof/words.json holds its measurement) gives words
with times; diarization (speaker_turns.diarize, sherpa-onnx) gives who speaks when; each word takes the speaker whose
turn covers most of it. The result is written in the shape the rest of Video Studio reads
(results.channels[0].alternatives[0].words: word, punctuated_word, start, end, confidence, speaker), with utterances
(runs of one speaker) and turns for the camera switcher.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Dict, List, Optional

import numpy as np

import kit
import speaker_turns

SR = 16000
# Changes when the words a project gets change (studio_next offers transcribe_again for an older one).
ENGINE = "whisper-large-v3-turbo+pyannote-3.0/voiced-3"
# The engines of the services. A project with words of one of these, or of ENGINE, has words of this server.
# The names start with "video-studio/": a Deepgram transcript that the person made elsewhere names "deepgram-..." and
# is words that the person gave (never replaced without a yes, audit R7-09).
ENGINES = {"local": ENGINE, "deepgram": "video-studio/deepgram-nova-2", "assemblyai": "video-studio/assemblyai-universal",
           "elevenlabs": "video-studio/elevenlabs-scribe-v1"}
# Deepgram's model. nova-2, not nova-3: on 16 Dec 2026, on the 2-minute test clip, nova-3 with filler_words=true wrote
# none of the 4 "um" that the local Whisper and Tella hear (with smart_format, punctuate or neither, language en or
# multi). nova-2 with the same options wrote all 4, within 0.3 s of the local times. The ums are what remove_fillers
# cuts, so the words of a service must hold them (test_services.py holds this choice).
DEEPGRAM_MODEL = "nova-2"
def is_ours(engine) -> bool:
    """True for an engine of this server's transcribers: the local Whisper (any version) or a service of ENGINES."""
    return isinstance(engine, str) and (engine.startswith("whisper-") or engine in ENGINES.values())


def outdated(engine) -> bool:
    """True for words of an older local transcriber. Words of a service are never outdated: the service keeps its model."""
    return isinstance(engine, str) and engine.startswith("whisper-") and engine != ENGINE
PRIMER = "Umm, let me think, uh, like, hmm. Okay, so, um, here's what I, uh, mean."


def _pcm(path: str) -> np.ndarray:
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"])
    return np.frombuffer(raw, np.float32).copy()


def _speaker_of(start: float, end: float, turns: List[Dict]) -> int:
    best, best_ov = None, 0.0
    for t in turns:
        ov = min(end, t["end"]) - max(start, t["start"])
        if ov > best_ov:
            best, best_ov = t["speaker"], ov
    if best is not None:
        return best
    mid = (start + end) / 2
    near = min(turns, key=lambda t: min(abs(mid - t["start"]), abs(mid - t["end"])), default=None)
    return near["speaker"] if near else 0


def _fold_minor(turns: List[Dict], share: float = 0.08, floor_s: float = 5.0) -> List[Dict]:
    """Automatic clustering splits one voice into several when it changes (a laugh, a turn from the mic). A speaker
    with under 8 % of the talk time (or under 5 s) joins the speaker of the nearest turn of a main speaker."""
    talk: Dict[int, float] = {}
    for t in turns:
        talk[t["speaker"]] = talk.get(t["speaker"], 0.0) + t["end"] - t["start"]
    total = sum(talk.values()) or 1.0
    main = {s for s, v in talk.items() if v >= max(share * total, floor_s)} or {max(talk, key=talk.get)} if talk else set()
    anchors = [t for t in turns if t["speaker"] in main]
    out = []
    for t in turns:
        if t["speaker"] not in main:
            mid = (t["start"] + t["end"]) / 2
            near = min(anchors, key=lambda a: 0.0 if a["start"] <= mid <= a["end"] else min(abs(mid - a["start"]), abs(mid - a["end"])))
            t = {**t, "speaker": near["speaker"]}
        out.append(t)
    return out


def _trim_to_voice(words: List[Dict], audio: np.ndarray, longer_than: float = 0.6) -> None:
    """Whisper can stretch a word over the silence next to it (the last word before a long pause lasts 8 s). Each word
    longer than 0.6 s keeps only the span where the voice is: 10 ms frames louder than the clip's quiet floor + 12 dB,
    with 30 ms before and 50 ms after. A word with no voiced frame keeps its times."""
    hop = SR // 100
    n = len(audio) // hop
    if n == 0:
        return
    frames = audio[: n * hop].reshape(n, hop)
    db = 20 * np.log10(np.sqrt((frames * frames).mean(axis=1)) + 1e-9)
    voiced = db > np.percentile(db, 10) + 12
    for w in words:
        if w["end"] - w["start"] <= longer_than:
            continue
        i0, i1 = int(w["start"] * 100), min(n, int(np.ceil(w["end"] * 100)))
        idx = np.nonzero(voiced[i0:i1])[0]
        if idx.size == 0:
            continue
        w["start"] = round(max(w["start"], (i0 + idx[0]) / 100 - 0.03), 3)
        w["end"] = round(min(w["end"], (i0 + idx[-1] + 1) / 100 + 0.05), 3)


def _split_unclear(words: List[Dict], max_s: float = 1.2) -> None:
    """A word still longer than 1.2 s after the trim covers speech Whisper did not write down (cross-talk, a laugh,
    an aside). The word keeps a plausible length, and the rest becomes one token marked unclear: shown as […], not a
    pause, and a cut may go through it (smartedit.load_words leaves it out of the spans a cut must not enter)."""
    out: List[Dict] = []
    for w in words:
        dur = w["end"] - w["start"]
        if dur <= max_s:
            out.append(w)
            continue
        head = {**w, "end": round(w["start"] + min(dur, 0.25 + 0.07 * len(w["word"])), 3)}
        out.append(head)
        out.append({"word": "[unclear]", "punctuated_word": "[…]", "start": head["end"], "end": w["end"], "confidence": 0.0,
                    "speaker": w["speaker"], "unclear": True})
    words[:] = out


def _ends_sentence(w: Dict) -> bool:
    return w["punctuated_word"].endswith((".", "?", "!"))


def _smooth(words: List[Dict], max_words: int = 2, max_s: float = 0.8) -> None:
    """A run of up to 2 words (under 0.8 s; a real reply like "No, we have." is longer) given to another speaker between two runs of one speaker is a slip of the
    diarization, not a turn: it takes the speaker around it.
    Then no word stands alone inside a sentence. A turn edge can fall one word after a sentence end (a word of no length
    at the edge goes to the earlier turn), and the script then shows that word alone with the other name. A word whose
    speaker differs from each neighbour in its sentence takes the speaker of the nearer of those neighbours. A sentence of
    one word has no such neighbour, so a reply like "Right." keeps its speaker."""
    runs = []
    for i, w in enumerate(words):
        if runs and runs[-1][2] == w["speaker"]:
            runs[-1][1] = i
        else:
            runs.append([i, i, w["speaker"]])
    for k in range(1, len(runs) - 1):
        a, b, spk = runs[k]
        before, after = runs[k - 1][2], runs[k + 1][2]
        if before == after != spk and b - a + 1 <= max_words and words[b]["end"] - words[a]["start"] <= max_s:
            for i in range(a, b + 1):
                words[i]["speaker"] = before
            runs[k][2] = before
    for i, w in enumerate(words):  # one pass: a word that joins a neighbour stays with it, and no word loses its neighbour
        near = []
        if i > 0 and not _ends_sentence(words[i - 1]):
            near.append(words[i - 1])
        if i < len(words) - 1 and not _ends_sentence(w):
            near.append(words[i + 1])
        if near and all(n["speaker"] != w["speaker"] for n in near):
            w["speaker"] = min(near, key=lambda n: max(n["start"] - w["end"], w["start"] - n["end"]))["speaker"]


def _bare(shown: str) -> str:
    return re.sub(r"[^\w']+", "", shown).lower()


def _write(words: List[Dict], dur: float, engine: str, transcript_out: str, turns_out: str) -> Dict:
    """The one writer of a transcript: words, utterances (runs of one speaker) and the turns for the camera switcher."""
    utterances = []
    for w in words:
        if utterances and utterances[-1]["speaker"] == w["speaker"] and w["start"] - utterances[-1]["end"] < 1.0:
            u = utterances[-1]
            u["end"], u["transcript"] = w["end"], u["transcript"] + " " + w["punctuated_word"]
        else:
            utterances.append({"start": w["start"], "end": w["end"], "speaker": w["speaker"], "transcript": w["punctuated_word"]})
    doc = {"metadata": {"engine": engine, "duration": round(dur, 3)},
           "results": {"channels": [{"alternatives": [{"transcript": " ".join(w["punctuated_word"] for w in words), "words": words}]}],
                       "utterances": utterances}}
    json.dump(doc, open(transcript_out, "w"))
    json.dump([{"start": u["start"], "end": u["end"], "speaker": u["speaker"]} for u in utterances], open(turns_out, "w"))
    return {"words": len(words), "speakers": len({w["speaker"] for w in words}), "engine": engine}


def _numbered(speakers: List) -> Dict:
    """Speakers numbered 0, 1, ... by first appearance."""
    order: Dict = {}
    for s in speakers:
        order.setdefault(s, len(order))
    return order


def _duration(media: str) -> float:
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", media], text=True)
    return float(out.strip() or 0)


def _deepgram(media: str, names: List[str], k: str) -> List[Dict]:
    """Words from Deepgram (official SDK, DEEPGRAM_MODEL): diarize, smart_format, filler_words; the names as keywords."""
    from deepgram import DeepgramClient
    from deepgram.core.api_error import ApiError
    with open(media, "rb") as f:
        audio = f.read()
    try:
        res = DeepgramClient(api_key=k).listen.v1.media.transcribe_file(
            request=audio, model=DEEPGRAM_MODEL, language="en", diarize=True, smart_format=True, punctuate=True,
            filler_words=True, utterances=True, keywords=[f"{n}:2" for n in names[:50]] or None,
            request_options={"timeout_in_seconds": 900, "max_retries": 2})
    except ApiError as e:
        if e.status_code in (401, 403):
            raise RuntimeError("Deepgram refused the key: connect Deepgram again (connect_service)") from None
        if e.status_code == 402:
            raise RuntimeError("Deepgram says the account has no credit left") from None
        raise RuntimeError(f"Deepgram answered {e.status_code}") from None
    got = res.model_dump() if hasattr(res, "model_dump") else res
    raw = got["results"]["channels"][0]["alternatives"][0]["words"]
    order = _numbered([w.get("speaker") or 0 for w in raw])
    words = []
    for w in raw:
        shown = (w.get("punctuated_word") or w["word"]).strip()
        bare = _bare(shown)
        if not bare:
            continue
        words.append({"word": bare, "punctuated_word": shown, "start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3),
                      "confidence": round(float(w.get("confidence") or 0.0), 3), "speaker": order[w.get("speaker") or 0]})
    return words


def _assemblyai(media: str, names: List[str], k: str) -> List[Dict]:
    """Words from AssemblyAI (official SDK): speaker labels and disfluencies (the ums), times in ms."""
    import assemblyai as aai
    config = aai.TranscriptionConfig(speaker_labels=True, disfluencies=True, punctuate=True, format_text=True, language_code="en")
    t = aai.Transcriber(api_key=k, config=config).transcribe(media)
    if t.status == aai.TranscriptStatus.error:
        raise RuntimeError(f"AssemblyAI could not transcribe it: {t.error}")
    raw = t.words or []
    order = _numbered([w.speaker or "A" for w in raw])
    words = []
    for w in raw:
        shown = (w.text or "").strip()
        bare = _bare(shown)
        if not bare:
            continue
        words.append({"word": bare, "punctuated_word": shown, "start": round(w.start / 1000, 3), "end": round(w.end / 1000, 3),
                      "confidence": round(float(w.confidence or 0.0), 3), "speaker": order[w.speaker or "A"]})
    return words


def _elevenlabs(media: str, names: List[str], k: str) -> List[Dict]:
    """Words from ElevenLabs Scribe (official SDK): verbatim (the ums stay), word times, speaker labels; the names as
    key terms. A word's confidence is exp(logprob)."""
    import math
    from elevenlabs.client import ElevenLabs
    from elevenlabs.core.api_error import ApiError
    try:
        with open(media, "rb") as f:
            res = ElevenLabs(api_key=k).speech_to_text.convert(
                model_id="scribe_v1", file=f, language_code="en", diarize=True, tag_audio_events=False,
                timestamps_granularity="word", request_options={"timeout_in_seconds": 900, "max_retries": 2})
    except ApiError as e:
        if e.status_code in (401, 403):
            raise RuntimeError("ElevenLabs refused the key: connect ElevenLabs again (connect_service)") from None
        raise RuntimeError(f"ElevenLabs answered {e.status_code}") from None
    raw = [w for w in (res.words or []) if getattr(w, "type", "word") == "word"]
    order = _numbered([w.speaker_id or "speaker_0" for w in raw])
    words = []
    for w in raw:
        shown = (w.text or "").strip()
        bare = _bare(shown)
        if not bare:
            continue
        conf = math.exp(w.logprob) if getattr(w, "logprob", None) is not None else 0.0
        words.append({"word": bare, "punctuated_word": shown, "start": round(float(w.start), 3), "end": round(float(w.end), 3),
                      "confidence": round(min(1.0, conf), 3), "speaker": order[w.speaker_id or "speaker_0"]})
    return words


CLOUD = {"deepgram": _deepgram, "assemblyai": _assemblyai, "elevenlabs": _elevenlabs}


def run(media: str, transcript_out: str, turns_out: str, names: List[str], progress=lambda f: None,
        which: Optional[str] = None) -> Dict:
    """Transcribe media with the transcriber of services (or `which`). The result names the engine that made the words."""
    import services
    which = which or services.transcriber()
    if which != "local":
        k = services.key(which)
        if not k:
            raise RuntimeError(f"{services.SERVICES[which].name} is not connected: connect_service connects it")
        progress(0.1)
        words = CLOUD[which](media, names, k)
        progress(0.95)
        return _write(words, _duration(media), ENGINES[which], transcript_out, turns_out)
    return _run_local(media, transcript_out, turns_out, names, progress)


def _run_local(media: str, transcript_out: str, turns_out: str, names: List[str], progress=lambda f: None) -> Dict:
    from faster_whisper import WhisperModel
    audio = _pcm(media)
    dur = len(audio) / SR
    model = WhisperModel(kit.WHISPER, device="cpu", compute_type="int8")
    prompt = (", ".join(names) + ". " if names else "") + PRIMER
    segs, _info = model.transcribe(audio, word_timestamps=True, language="en", vad_filter=False, initial_prompt=prompt)
    raw_words = []
    for s in segs:
        raw_words.extend(s.words)
        progress(0.8 * min(1.0, s.end / max(dur, 0.1)))
    turns = _fold_minor(speaker_turns.diarize(audio, None)) if raw_words else []
    progress(0.95)
    order: Dict[int, int] = {}
    for t in turns:  # speakers numbered by first appearance
        order.setdefault(t["speaker"], len(order))
    for t in turns:
        t["speaker"] = order[t["speaker"]]
    words = []
    for w in raw_words:
        shown = w.word.strip()
        bare = re.sub(r"[^\w']+", "", shown).lower()
        if not bare:
            continue
        words.append({"word": bare, "punctuated_word": shown, "start": round(float(w.start), 3), "end": round(float(w.end), 3),
                      "confidence": round(float(w.probability), 3), "speaker": _speaker_of(w.start, w.end, turns)})
    _trim_to_voice(words, audio)
    _split_unclear(words)
    _smooth(words)
    return _write(words, dur, ENGINE, transcript_out, turns_out)
