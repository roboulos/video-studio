"""
words_check.py: a second opinion on the doubtful words of a transcript, on this computer.

The transcriber gives each word a confidence, and a wrong word of the subtitles is nearly always one with a low
confidence (round 9: one word written as two). The agent cannot listen. So for each doubtful word the local
Whisper (kit.WHISPER, the code path of transcribe.run) hears again a short window of the project's own sound: the
sentence of the word, with 0.5 s on each side and 8 s at most. Its words are aligned to the transcript's words by
time, and where the two differ the answer proposes the words to write. Nothing here writes into a project: the agent
applies a proposal with fix_words or merge_words.

windows: the windows to hear. opinions: the alignment and the proposals, with any `hear(start, end)` that returns words
with times (a test gives a stand-in). hearer: the `hear` of a faster-whisper model on the samples of the sound.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

SR = 16000          # the samples a second of the sound that the model takes (transcribe.SR)
SIDE_S = 0.5        # the sound before and after a sentence that a window holds
WINDOW_MAX_S = 8.0  # the longest window: the model hears a short part well, and a long sentence gets a window around the word
SENTENCE_ENDS = (".", "?", "!", ",", ";", ":")

Heard = Dict[str, object]           # {"text", "start", "end", "confidence"}: a word that the second transcriber heard
Hear = Callable[[float, float], List[Heard]]
# The words of each span (start, end) in master seconds, for all spans in one call, with a progress of 0 to 1.
HearMany = Callable[[List[Tuple[float, float]], Callable[[float], None]], List[List[Heard]]]
BATCH = 8           # the parts that the model hears in one batch (faster-whisper BatchedInferencePipeline)
CHUNK_S = 29.0     # the longest part that the model hears: Whisper hears 30 s at most, and pads a shorter part to 30 s


@dataclass
class Window:
    """A part of the sound to hear again, in master seconds, and the doubtful word indices that it is for."""
    indices: List[int] = field(default_factory=list)
    start: float = 0.0
    end: float = 0.0


def _text(w: Dict[str, object]) -> str:
    return str(w["punctuated_word"] if "punctuated_word" in w else w["word"])


def _bare(text: str) -> str:
    """The letters, digits and apostrophes of a text, small: two texts with the same bare form are the same words."""
    return "".join(ch for ch in text.lower().replace("’", "'") if ch.isalnum() or ch == "'")


def windows(words: Sequence[Dict[str, object]], sentences: Sequence[Sequence[int]], indices: Sequence[int]) -> List[Window]:
    """One window for each sentence that holds a doubtful word: the sentence with SIDE_S on each side. A sentence
    longer than WINDOW_MAX_S gets a window of WINDOW_MAX_S around its doubtful word, and a later doubtful word that is
    inside that window (SIDE_S from its edges) shares it."""
    out: List[Window] = []
    for first, last in sentences:
        inside = [i for i in indices if first <= i <= last]
        if not inside:
            continue
        a = max(0.0, round(float(words[first]["start"]) - SIDE_S, 3))
        b = round(float(words[last]["end"]) + SIDE_S, 3)
        if b - a <= WINDOW_MAX_S:
            out.append(Window(list(inside), a, b))
            continue
        for i in inside:
            ws, we = float(words[i]["start"]), float(words[i]["end"])
            if out and out[-1].indices and first <= out[-1].indices[0] and out[-1].start + SIDE_S <= ws and we <= out[-1].end - SIDE_S:
                out[-1].indices.append(i)
                continue
            mid = (ws + we) / 2
            lo = max(0.0, mid - WINDOW_MAX_S / 2)
            out.append(Window([i], round(lo, 3), round(lo + WINDOW_MAX_S, 3)))
    return out


def _linked(a0: float, a1: float, b0: float, b1: float) -> bool:
    """Two words are the same sound when their overlap is at least half of the shorter one."""
    shorter = round(min(a1 - a0, b1 - b0), 3)  # in ms: 1067.63 - 1067.59 is 0.0399... in floats
    return shorter > 0 and round(min(a1, b1) - max(a0, b0), 3) >= round(shorter / 2, 3)


def _proposal_text(words: Sequence[Dict[str, object]], heard: List[Heard], first: int, last: int, starts: set, at_window_start: bool) -> str:
    """The words to write over the words first to last: the heard words, with the sentence end of the last word that
    they replace, and a capital when the first one starts a sentence."""
    parts = [str(h["text"]) for h in heard]
    end_mark = ""
    old_last = _text(words[last])
    while old_last and not old_last[-1].isalnum() and old_last[-1] != "'":
        end_mark = old_last[-1] + end_mark
        old_last = old_last[:-1]
    parts[-1] = parts[-1].rstrip(".,?!;:") + end_mark
    head = parts[0]
    if first in starts:
        parts[0] = head[:1].upper() + head[1:]
    elif at_window_start and head[:1].isupper() and _text(words[first])[:1].islower():
        parts[0] = head[:1].lower() + head[1:]  # the model wrote a capital because its window starts there
    return " ".join(parts)


def opinions(words: Sequence[Dict[str, object]], sentences: Sequence[Sequence[int]], indices: Sequence[int], hear: Optional[Hear] = None,
             progress: Callable[[float], None] = lambda f: None, hear_many: Optional[HearMany] = None) -> List[Dict[str, object]]:
    """For each word of `indices`: {"index", "text", "confidence", "second", "second_confidence", "agree", "proposal"}.
    second: the words that `hear` heard at the time of the word (one word, a few, or "" when it heard none there).
    agree: the two have the same letters. proposal: {"first", "last", "text"} when they differ and the second
    transcriber heard words: the transcript's words first to last are the same sound as the heard words, so one heard
    word for two written words gives first < last ("Sun" "Flowers" -> "sunflowers")."""
    starts = {first for first, _ in sentences}
    wins = windows(words, sentences, indices)
    if hear_many is None:
        if hear is None:
            raise ValueError("opinions needs hear or hear_many")
        heard_all = [hear(win.start, win.end) for win in wins]
    else:
        # The windows go to the model in one batched call. The alignment below is the same.
        heard_all = hear_many([(win.start, win.end) for win in wins], lambda f: progress(0.95 * f))
    out: Dict[int, Dict[str, object]] = {}
    for k, win in enumerate(wins):
        heard = [h for h in heard_all[k] if _bare(str(h["text"]))]
        # The transcript words of the window: the words of the sentence of its doubtful words. A proposal never
        # reaches into the sentence before or after, also when the model heard those words with loose times.
        # The bounds are sentence ends, not speaker changes: the speaker of one word can be wrong.
        def inside(i: int) -> bool:
            return 0 <= i < len(words) and win.start <= (float(words[i]["start"]) + float(words[i]["end"])) / 2 <= win.end
        a, b = win.indices[0], win.indices[-1]
        while inside(a - 1) and not _text(words[a - 1]).endswith((".", "?", "!")):
            a -= 1
        while inside(b + 1) and not _text(words[b]).endswith((".", "?", "!")):
            b += 1
        mine = [i for i in range(a, b + 1) if inside(i)]
        # The groups of one sound: each transcript word joins the one heard word that is the same sound (a small
        # union-find). One heard word can take some transcript words ("Sun" "Flowers" -> "sunflowers").
        parent: Dict[object, object] = {("t", i): ("t", i) for i in mine}
        parent.update({("h", j): ("h", j) for j in range(len(heard))})

        def root(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i in mine:
            t0, t1 = float(words[i]["start"]), float(words[i]["end"])
            near = [j for j, h in enumerate(heard) if _linked(t0, t1, float(h["start"]), float(h["end"]))]
            if near:
                # The best of them: the same text first, then the largest overlap, then the nearest middle. A short
                # word between two heard words ("had" before a long word) takes its own word, not its neighbour.
                def score(j: int) -> tuple:
                    h0, h1 = float(heard[j]["start"]), float(heard[j]["end"])
                    return (_bare(str(heard[j]["text"])) == _bare(_text(words[i])), round(min(t1, h1) - max(t0, h0), 3),
                            -abs((t0 + t1) / 2 - (h0 + h1) / 2))
                parent[root(("h", max(near, key=score)))] = root(("t", i))
        chosen = {j for j in range(len(heard)) if root(("h", j)) != ("h", j) or any(root(("t", i)) == ("h", j) for i in mine)}
        for j, h in enumerate(heard):
            # A heard word that no transcript word took: two heard words for one written word ("any" "way" for
            # "anyway"). It joins the transcript word that it overlaps most, when the two are the same sound.
            if j in chosen:
                continue
            h0, h1 = float(h["start"]), float(h["end"])
            near = [i for i in mine if _linked(float(words[i]["start"]), float(words[i]["end"]), h0, h1)]
            if near:
                best = max(near, key=lambda i: min(float(words[i]["end"]), h1) - max(float(words[i]["start"]), h0))
                parent[root(("h", j))] = root(("t", best))
        for i in win.indices:
            r = root(("t", i))
            group_t = [m for m in mine if root(("t", m)) == r]
            group_h = [heard[j] for j in range(len(heard)) if root(("h", j)) == r]
            first, last = min(group_t), max(group_t)
            said = " ".join(_text(words[m]) for m in range(first, last + 1))
            second = " ".join(str(h["text"]) for h in group_h)
            # The same letters agree ("anyway" and "any way"), but not one heard word for some written words: a
            # caption shows the written words, so two words for one ("Sun" "Flowers") need a merge.
            agree = bool(group_h) and _bare(said) == _bare(second) and len(group_h) >= last - first + 1
            proposal: Optional[Dict[str, object]] = None
            if group_h and not agree:
                at_start = heard.index(group_h[0]) == 0
                proposal = {"first": first, "last": last, "text": _proposal_text(words, group_h, first, last, starts, at_start)}
            w = words[i]
            out[i] = {"index": i, "text": _text(w), "confidence": w["confidence"] if "confidence" in w else None,
                      "second": second, "second_confidence": round(min(float(h["confidence"]) for h in group_h), 3) if group_h else None,
                      "agree": agree, "proposal": proposal}
        progress((k + 1) / max(1, len(wins)))
    return [out[i] for i in indices if i in out]


def hearer(model, audio: np.ndarray, names: Sequence[str]) -> Hear:
    """The `hear` of a faster-whisper model: it hears the samples start to end of `audio` (16 kHz mono), with word
    times, and gives the words in master seconds. The prompt holds the names of the speakers and the primer of
    transcribe.run, so a name and a filler are written as the first transcript writes them."""
    import transcribe
    prompt = (", ".join(names) + ". " if names else "") + transcribe.PRIMER

    def hear(start: float, end: float) -> List[Heard]:
        piece = audio[max(0, int(round(start * SR))):max(0, int(round(end * SR)))]
        if len(piece) == 0:
            return []
        segs, _info = model.transcribe(piece, word_timestamps=True, language="en", vad_filter=False,
                                       condition_on_previous_text=False, initial_prompt=prompt)
        out: List[Heard] = []
        for s in segs:
            for w in s.words:
                text = w.word.strip()
                if text:
                    out.append({"text": text, "start": round(start + float(w.start), 3), "end": round(start + float(w.end), 3),
                                "confidence": round(float(w.probability), 3)})
        return out
    return hear


def chunks(spans: Sequence[Tuple[float, float]], longest: float = CHUNK_S) -> List[Tuple[float, float]]:
    """The parts of the sound that the model hears for `spans`: the spans in time order, joined while the join is
    `longest` seconds or less. Whisper pads each part that it hears to 30 s, so a part of 30 s costs as much as one of
    3 s: 188 windows of one episode fit in fewer parts (round 10: 4.5 s a word, one window at a time)."""
    # The parts do not overlap: faster-whisper asserts that their sum is not longer than the sound (the every-word
    # check of a 31 min episode failed there). A part starts where the one before it ends, which is the end of a
    # window: 0.5 s after a sentence end, in a pause.
    out: List[Tuple[float, float]] = []
    for a, b in sorted(spans):
        if out and max(out[-1][1], b) - out[-1][0] <= longest:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        elif out and b <= out[-1][1]:
            continue
        else:
            out.append((max(a, out[-1][1]) if out else a, b))
    return out


def batched_hearer(pipeline, audio: np.ndarray, names: Sequence[str], batch_size: int = BATCH) -> HearMany:
    """The `hear_many` of a faster-whisper BatchedInferencePipeline: one transcribe call with clip_timestamps, the
    parts of `chunks`, `batch_size` parts at a time. The words come in seconds of the whole sound. A word goes to each
    span that holds its middle, as the window of round 9 held only its own sound.
    Measured on her episode (mini, 11 Dec 2026): 188 doubtful words in 204.9 s (round 10: 855.3 s). The plain
    WhisperModel.transcribe with the same parts took 325.5 s. A check of every word (6938) gave 2608 proposals
    (plain model: 2879): opinions() aligns by time, and that is not exact enough for sure words. So the default
    check hears the doubtful words only."""
    import bisect
    import transcribe
    prompt = (", ".join(names) + ". " if names else "") + transcribe.PRIMER

    def hear_many(spans: List[Tuple[float, float]], progress: Callable[[float], None] = lambda f: None) -> List[List[Heard]]:
        out: List[List[Heard]] = [[] for _ in spans]
        if not spans:
            return out
        parts = chunks(spans)
        total = sum(b - a for a, b in parts) or 1.0
        order = sorted(range(len(spans)), key=lambda k: spans[k][0])
        starts = [spans[k][0] for k in order]
        longest = max(b - a for a, b in spans)
        segs, _info = pipeline.transcribe(audio, clip_timestamps=[{"start": a, "end": b} for a, b in parts], batch_size=batch_size,
                                          word_timestamps=True, language="en", initial_prompt=prompt, without_timestamps=True)
        done = 0.0
        for s in segs:
            for w in s.words or []:
                text = w.word.strip()
                if not text:
                    continue
                mid = (float(w.start) + float(w.end)) / 2
                # The spans that can hold the middle start at most `longest` seconds before it.
                for n in range(bisect.bisect_left(starts, mid - longest), bisect.bisect_right(starts, mid)):
                    a, b = spans[order[n]]
                    if a <= mid <= b:
                        out[order[n]].append({"text": text, "start": round(float(w.start), 3), "end": round(float(w.end), 3),
                                              "confidence": round(float(w.probability), 3)})
            done = sum(min(b, float(s.end)) - a for a, b in parts if a < float(s.end))
            progress(min(1.0, done / total))
        return out
    hear_many.batched = True  # type: ignore[attr-defined]
    return hear_many
