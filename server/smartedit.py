#!/usr/bin/env python3
"""
smartedit.py: apply typed edit operations to a finished H.264 video without a full re-render.

Two stages, one contract:
  compile  ops.json (typed edit list, times in base-video seconds)  ->  timeline.otio (OpenTimelineIO)
  render   timeline.otio  ->  out.mp4

The renderer works for any OTIO timeline of simple clips, so an NLE export (Resolve, Premiere, auto-editor)
renders the same way. Video: each run of base-media frames is stream-copied between keyframes. Only the
partial GOPs at its edges and clips from other media are re-encoded. Audio: decoded once, edited in numpy
(cuts with 10 ms crossfades, gain ramps), encoded once.

Ops (version 1):
  {"op": "cut",     "start": s, "end": e}                      remove base time [s, e)
  {"op": "cut",     "start": s, "end": e, "state": "proposed", "reason": "False start", "note": ""}
      a cut that waits for the person: it removes nothing until it is accepted. reason: 1 to 80 characters.
      A cut with no "state" is an applied cut, and it has no reason.
  {"op": "cover",   "start": s, "end": e, "source": "camA"}    show another source's picture, keep base audio
  {"op": "duck",    "start": s, "end": e, "gain_db": -30}      lower base audio in [s, e)
  {"op": "prepend", "media": "path-or-url"}                    put a clip (picture and sound) first
  {"op": "word",    "index": i, "text": "three.", "start": s, "was": "free.", "note": ""}
      the transcript shows this text for word i; the render ignores it. start: where the word starts. was: the
      transcriber's text. A new transcript moves the op to the word that starts nearest to start (follow_word_fixes).
  {"op": "split",   "at": t, "note": ""}                       a marker at base time t; the render ignores it
  {"op": "canvas",  "ratio": "16:9", "note": ""}               the shape of the output: auto, 16:9, 16:10, 4:3, 1:1, 4:5, 9:16
  {"op": "background", "type": "blur" | "solid", "color": "#rrggbb", "padding": 0..0.2, "corners": "none" | "regular" | "round", "note": ""}
      what shows around the picture. color: for solid only. padding: the margin, as a part of the canvas's short side.
  {"op": "crop", "x": 0..1, "y": 0..1, "w": 0.1..1, "h": 0.1..1, "note": ""}   the part of the picture that shows, as parts of it
  {"op": "subtitles", "on": bool, "preset": "<id>", "style": {...}, "note": ""}   the subtitles and their look (captions.py)
      The latest one wins. render burns them only when its caller passes the captions (render's argument `burn`).
  {"op": "zoom" | "text" | "blur" | "highlight", "start": s, "end": e, ...}   the timed ops: effects.py holds their fields
The latest canvas, the latest background and the latest crop win. With no canvas op (and none of the picture ops that follow it here) the render copies the base.
Top-level "audio_media": a file that replaces the base audio on the same timeline (for example a remix).
Sources: {"camA": {"media": "gdrive:<file-id>" | path | url, "offset_sec": t0, "vf": "<ffmpeg filter chain>"}}
A source frame for base time t is media time offset_sec + t.
"""
from __future__ import annotations

import argparse
import bisect
import functools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from enum import Enum
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Callable, ClassVar, Collection, Dict, List, Optional, Sequence, Tuple, Union  # noqa: F401  (Dict also types _LOCKS)

import numpy as np
import opentimelineio as otio

HERE = os.path.dirname(os.path.abspath(__file__))
import captions  # noqa: E402  (beside this file; it imports nothing from here)
import effects   # noqa: E402  (beside this file; the timed ops zoom, text, blur and highlight; it imports nothing from here)

OPS = ("cut", "cover", "duck", "prepend", "word", "split", "canvas", "background", "crop", "subtitles", *effects.KINDS)
CANVAS_RATIOS = ("auto", "16:9", "16:10", "4:3", "1:1", "4:5", "9:16")
BACKGROUND_TYPES = ("blur", "solid")
CORNERS = {"none": Fraction(0), "regular": Fraction(2, 100), "round": Fraction(5, 100)}  # radius, as a part of the canvas's short side
MAX_PADDING = 0.2
MIN_CROP = 0.1  # the smallest side of a crop, as a part of the picture
CUT_STATES = ("applied", "proposed")  # applied: the render removes the range. proposed: it waits for the person and removes nothing
MAX_REASON = 80  # the longest reason of a proposed cut, in characters
WORD_FOLLOW_S = 0.5  # a word fix follows its word to a new transcript when the word's start moved by this much or less
SR = 48000


# ---------------------------------------------------------------- typed ops (parse once, refuse unknowns)

class OpsError(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    media: str
    offset_sec: float = 0.0
    vf: Optional[str] = None


@dataclass(frozen=True)
class Op:
    op: str
    start: float = 0.0
    end: float = 0.0
    source: Optional[str] = None
    gain_db: float = 0.0
    media: Optional[str] = None
    note: str = ""
    state: str = "applied"  # of a cut, one of CUT_STATES; parse_op is the one place that reads it from a stored op
    reason: str = ""        # of a proposed cut: why it is proposed. An applied cut has none
    words: Optional[Tuple[int, int]] = None  # of a cut that a call made from words: the first and the last word index that the call named


@dataclass(frozen=True)
class WordFix:
    """The transcript shows `text` for word `index`. The word's times stay, and the render does not read this op.
    `start` is where that word starts (base seconds) and `was` is the text that the transcriber wrote for it: when
    the transcript is made again, follow_word_fixes finds the word by its start."""
    index: int
    text: str
    note: str
    start: float
    was: str
    # A merge (merge_words): the words index to `last` show as `text`, which can hold spaces. None: one word.
    last: Optional[int] = None
    op: ClassVar[str] = "word"


@dataclass(frozen=True)
class Split:
    """A marker at base time `at`. The editor selects the part between two splits. The render does not read this op."""
    at: float
    note: str
    op: ClassVar[str] = "split"


@dataclass(frozen=True)
class Canvas:
    """The shape of the output, one of CANVAS_RATIOS. "auto" is the shape of the base."""
    ratio: str
    note: str
    op: ClassVar[str] = "canvas"


@dataclass(frozen=True)
class Background:
    """What shows around the picture, and the frame of the picture. type "blur" is a blurred copy of the picture and
    has no colour; type "solid" has one. padding is the margin, as a part of the canvas's short side."""
    type: str
    color: Optional[str]
    padding: float
    corners: str
    note: str
    op: ClassVar[str] = "background"


@dataclass(frozen=True)
class Crop:
    """The part of the picture that shows: its top left corner (x, y) and its size (w, h), as parts of the picture."""
    x: float
    y: float
    w: float
    h: float
    note: str
    op: ClassVar[str] = "crop"


AnyOp = Union[Op, WordFix, Split, Canvas, Background, Crop, captions.Subtitles, effects.Timed]


@dataclass
class EditList:
    base: str
    sources: Dict[str, Source] = field(default_factory=dict)
    audio_media: Optional[str] = None   # replaces the base audio, same timeline as the base
    words: List[Tuple[float, float]] = field(default_factory=list)  # (start, end) of spoken words, base time
    ops: List[AnyOp] = field(default_factory=list)


def parse_edit_list(raw: dict, base_dir: str = ".") -> EditList:
    if raw.get("version") != 1:
        raise OpsError(f"unsupported ops version {raw.get('version')!r}; expected 1")
    base = raw.get("base")
    if not isinstance(base, str) or not base:
        raise OpsError("'base' must name the finished video")
    def _abs(p: str) -> str:
        return p if ":" in p.split("/")[0] else os.path.normpath(os.path.join(base_dir, p))
    sources = {}
    for name, s in (raw.get("sources") or {}).items():
        sources[name] = Source(media=_abs(s["media"]), offset_sec=float(s.get("offset_sec", 0.0)), vf=s.get("vf"))
    ops = [parse_op(o, f"ops[{i}]", sources, _abs) for i, o in enumerate(raw.get("ops") or [])]
    audio_media = None
    if "audio_media" in raw:
        if not isinstance(raw["audio_media"], str) or not raw["audio_media"]:
            raise OpsError("'audio_media' must name an audio or video file")
        audio_media = _abs(raw["audio_media"])
    words: List[Tuple[float, float]] = []
    if "words" in raw:
        words = load_words(_abs(raw["words"]))
    return EditList(base=_abs(base), sources=sources, ops=ops, audio_media=audio_media, words=words)


def parse_op(o: dict, where: str, sources: Collection[str] = (), abs_path: Callable[[str], str] = str) -> AnyOp:
    """The one parser of an op: a dict of a known kind becomes its typed value, and each other dict is refused with
    an OpsError that starts with `where`. The render, the MCP tools and the editor state all read the value this
    returns. sources: the names a cover may show. abs_path: makes a media path absolute."""
    kind = o.get("op")
    if kind not in OPS:
        raise OpsError(f"{where}: unknown op {kind!r}; known: {', '.join(OPS)}")
    if kind == "word":
        return _parse_word(o, where)
    if kind == "split":
        at = _need_number(o, "at", where)
        if at <= 0:
            raise OpsError(f"{where}: split 'at' must be after 0, got {at}")
        return Split(at=at, note=_need_text(o, "note", where))
    if kind == "canvas":
        ratio = _need_text(o, "ratio", where)
        if ratio not in CANVAS_RATIOS:
            raise OpsError(f"{where}: canvas has unknown ratio {ratio!r}; known: {', '.join(CANVAS_RATIOS)}")
        return Canvas(ratio=ratio, note=_need_text(o, "note", where))
    if kind == "background":
        return _parse_background(o, where)
    if kind == "crop":
        x, y, w, h = (_need_number(o, key, where) for key in ("x", "y", "w", "h"))
        if w < MIN_CROP or h < MIN_CROP:
            raise OpsError(f"{where}: crop 'w' and 'h' must be at least {MIN_CROP} of the picture, got {w} x {h}")
        if x < 0 or y < 0 or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
            raise OpsError(f"{where}: crop x {x}, y {y}, w {w}, h {h} leaves the picture; keep x + w and y + h at 1 or less, and x and y at 0 or more")
        return Crop(x=x, y=y, w=w, h=h, note=_need_text(o, "note", where))
    if kind == "subtitles":
        try:
            return captions.parse_subtitles(o, where)
        except captions.CaptionError as exc:
            # The same refusal, as the type that each reader of parse_op catches. Its sentence stays whole.
            raise OpsError(str(exc)) from None
    if kind in effects.KINDS:
        if kind == "image" and "media" in o and isinstance(o["media"], str):
            o = dict(o, media=abs_path(o["media"]))  # the picture file of an edit list, as the media of an intro
        try:
            return effects.parse(o, where)
        except effects.EffectError as exc:
            # The same refusal, as the type that each reader of parse_op catches. Its sentence stays whole.
            raise OpsError(str(exc)) from None
    if kind == "prepend":
        if not o.get("media"):
            raise OpsError(f"{where}: prepend needs 'media'")
        return Op(op=kind, media=abs_path(o["media"]), note=o.get("note", ""))
    s, e = float(o["start"]), float(o["end"])
    if not 0 <= s < e:
        raise OpsError(f"{where}: need 0 <= start < end, got {s}..{e}")
    if kind == "cut":
        return _parse_cut(o, s, e, where)
    if kind == "cover" and o.get("source") not in sources:
        raise OpsError(f"{where}: cover source {o.get('source')!r} is not in 'sources'")
    return Op(op=kind, start=s, end=e, source=o.get("source"), gain_db=float(o.get("gain_db", -30.0)), note=o.get("note", ""))


def _parse_cut(o: dict, s: float, e: float, where: str) -> Op:
    """A cut of [s, e), applied or proposed. The state is read here and nowhere else."""
    if "note" in o:
        note = _need_text(o, "note", where)
    else:
        # A version 1 cut was written with no note. That is a cut with an empty note.
        note = ""
    if "words" in o:
        # The words that the call named, [first, last]. The script marks exactly these words: a range of 3 decimals
        # cannot say which word it means when one word ends at the time that the next one starts.
        raw = o["words"]
        if (not isinstance(raw, (list, tuple)) or len(raw) != 2 or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in raw)
                or raw[0] > raw[1]):
            raise OpsError(f"{where}: cut 'words' must be [first, last], two word indices from 0 with first <= last, got {raw!r}")
        words: Optional[Tuple[int, int]] = (raw[0], raw[1])
    else:
        words = None  # a cut that a range of time made: it names no words
    if "state" not in o:
        # The one meaning of "applied": a cut with no state key. Each cut made before a cut could wait for review is
        # stored this way, and so is each cut that the tools add or accept today.
        if "reason" in o:
            raise OpsError(f"{where}: only a proposed cut has a 'reason'; an applied cut keeps its text in 'note'")
        return Op(op="cut", start=s, end=e, note=note, state="applied", words=words)
    if o["state"] != "proposed":
        raise OpsError(f"{where}: cut has unknown state {o['state']!r}; known: proposed (a cut with no 'state' is applied)")
    reason = _need_text(o, "reason", where)
    if not reason.strip() or len(reason) > MAX_REASON:
        raise OpsError(f"{where}: the 'reason' of a proposed cut must be 1 to {MAX_REASON} characters, got {len(reason)}: {reason[:40]!r}")
    return Op(op="cut", start=s, end=e, note=note, state="proposed", reason=reason, words=words)


def applied_cuts(ops: Collection[AnyOp]) -> List[Op]:
    """The cuts that remove something, in order. The render, the cut list, the seconds and each count of cuts read
    cuts through this, so a proposed cut removes nothing in each of them."""
    return [o for o in ops if o.op == "cut" and o.state == "applied"]


def _need(o: dict, key: str, where: str) -> object:
    """A field that an op must carry. A missing one is refused: no kind added after version 1 has a silent default."""
    if key not in o:
        raise OpsError(f"{where}: {o['op']} needs '{key}'")
    return o[key]


def _need_text(o: dict, key: str, where: str) -> str:
    v = _need(o, key, where)
    if not isinstance(v, str):
        raise OpsError(f"{where}: {o['op']} '{key}' must be text, got {v!r}")
    return v


def _need_number(o: dict, key: str, where: str) -> float:
    v = _need(o, key, where)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise OpsError(f"{where}: {o['op']} '{key}' must be a number, got {v!r}")
    return float(v)


def _parse_background(o: dict, where: str) -> Background:
    kind = _need_text(o, "type", where)
    if kind not in BACKGROUND_TYPES:
        raise OpsError(f"{where}: background has unknown type {kind!r}; known: {', '.join(BACKGROUND_TYPES)}")
    color: Optional[str] = None
    if kind == "solid":
        if "color" not in o:
            raise OpsError(f"{where}: a solid background needs 'color' as #rrggbb, for example #101828")
        raw = o["color"]
        if not isinstance(raw, str) or len(raw) != 7 or raw[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in raw[1:]):
            raise OpsError(f"{where}: background 'color' must be #rrggbb, for example #101828, got {raw!r}")
        color = raw.lower()
    elif "color" in o and o["color"] is not None:
        raise OpsError(f"{where}: a blur background takes no colour, got {o['color']!r}; use type 'solid' for a colour")
    padding = _need_number(o, "padding", where)
    if not 0 <= padding <= MAX_PADDING:
        raise OpsError(f"{where}: background 'padding' must be from 0 to {MAX_PADDING} (a part of the short side), got {padding}")
    corners = _need_text(o, "corners", where)
    if corners not in CORNERS:
        raise OpsError(f"{where}: background has unknown corners {corners!r}; known: {', '.join(CORNERS)}")
    return Background(type=kind, color=color, padding=padding, corners=corners, note=_need_text(o, "note", where))


def word_target(o: dict, where: str) -> Tuple[int, str, str]:
    """What a word op asks for: (index, text, note). fix_words reads this before it knows the word, and parse_op
    reads it for a stored op, so the index and the text have one judge."""
    index, text, note = _need(o, "index", where), _need_text(o, "text", where), _need_text(o, "note", where)
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise OpsError(f"{where}: word 'index' must be a whole number from 0, got {index!r}")
    if not text:
        raise OpsError(f"{where}: word 'text' is empty; to remove a word, cut it")
    if "last" not in o and any(c.isspace() for c in text):
        raise OpsError(f"{where}: word 'text' must be one word with no space or line break, got {text!r}; fix each word with its own index")
    return index, text, note


def merge_last(o: dict, where: str, index: int) -> Optional[int]:
    """The field "last" of a word op: absent for a fix of one word, else the last word of a merge, at index or after."""
    if "last" not in o:
        return None  # absent case: a fix of one word
    last = o["last"]
    if isinstance(last, bool) or not isinstance(last, int) or last < index:
        raise OpsError(f"{where}: word 'last' must be a word index at or after 'index' {index} (give first, then last), got {last!r}")
    if any(c in "\n\r\t" for c in o["text"]) or o["text"] != " ".join(o["text"].split()):
        raise OpsError(f"{where}: the text of a merge holds words with one space between them, got {o['text']!r}")
    return last


def _parse_word(o: dict, where: str) -> WordFix:
    index, text, note = word_target(o, where)
    last = merge_last(o, where, index)
    start, was = _need_number(o, "start", where), _need_text(o, "was", where)
    if start < 0:
        raise OpsError(f"{where}: word 'start' must be a time from 0, got {start}")
    return WordFix(index=index, text=text, note=note, start=start, was=was, last=last)


def word_text(w: dict) -> str:
    """The text of a transcript word as the script shows it."""
    if "punctuated_word" in w:
        return w["punctuated_word"]
    # A transcript without punctuation has the bare word only, and the script shows that.
    return w["word"]


def follow_word_fixes(fixes: List[WordFix], words: List[dict]) -> List[Optional[WordFix]]:
    """The fixes for a transcript that was made again: one answer for each fix, in order. A fix goes to the word of
    `words` whose start is nearest to the fix's start, when that is within WORD_FOLLOW_S, and takes that word's index,
    start and text (was). None: no such word, so the fix is lost. Fixes of one old word (the same start) stay
    together. When two old words go to one new word, the nearer one keeps it and the other is lost: one new word must
    not get the text of two words."""
    claim: Dict[int, Tuple[float, float]] = {}  # index of the new word -> (distance, start of the old word that takes it)
    for start in sorted({f.start for f in fixes}):
        within = [(abs(w["start"] - start), i) for i, w in enumerate(words) if abs(w["start"] - start) <= WORD_FOLLOW_S]
        if within:
            d, i = min(within)  # the nearest word that is near enough
            if i not in claim or d < claim[i][0]:
                claim[i] = (d, start)
    home = {start: i for i, (_, start) in claim.items()}
    out: List[Optional[WordFix]] = []
    for f in fixes:
        if f.start in home:
            w = words[home[f.start]]
            moved = replace(f, index=home[f.start], start=float(w["start"]), was=word_text(w))
            if f.last is not None:  # a merge keeps its count of words
                moved = replace(moved, last=min(len(words) - 1, home[f.start] + f.last - f.index))
            out.append(moved)
        else:
            out.append(None)
    return out


def apply_word_fixes(words: List[dict], fixes: List[WordFix]) -> List[dict]:
    """The transcript's words with each fix applied in order, so the latest fix of a word wins. Only the text changes:
    'punctuated_word' is the fix as written, 'word' is its bare lowercase form (what the filler test reads)."""
    out = list(words)
    for f in fixes:
        if f.index >= len(out):
            # The transcript file is shorter than when the fix was made, and transcribe_again did not make it (that
            # tool moves each fix or removes it): this fix names a word that is not there, so it changes nothing.
            # The op stays in the list, where the person can see it and remove it.
            continue
        bare = f.text.lower().strip(".,?!")
        out[f.index] = {**out[f.index], "punctuated_word": f.text, "word": bare if bare else f.text}
        if f.last is not None:
            _merge_into(out, f.index, f.last)
    return out


def _merge_into(out: List[dict], index: int, last: int) -> None:
    """A merge: word `index` lasts to the end of word `last`, and each word after it up to `last` is marked "merged"
    (with the index that holds its text). It keeps its index and its times, so each index stays, and each reader of
    the words that shows them (the script, the search, the captions) leaves a merged word out."""
    last = min(last, len(out) - 1)
    for k in range(index, last + 1):
        out[k] = {key: v for key, v in out[k].items() if key != "merged"}  # a later fix of a word ends an older merge over it
    if last > index:
        out[index]["end"] = out[last]["end"]
    for k in range(index + 1, last + 1):
        out[k]["merged"] = index


# ---------------------------------------------------------------- the picture: canvas, background, crop

def even(x) -> int:
    """The nearest even whole number. A tie goes up (5 gives 6): a 4:2:0 picture needs even sides."""
    return 2 * math.floor(Fraction(x) / 2 + Fraction(1, 2))


def canvas_size(ratio: str, w: int, h: int) -> Tuple[int, int]:
    """The output size of a canvas ratio for a base of w x h: the long side keeps the base's pixels, and the other
    side comes from the ratio."""
    if ratio == "auto":
        return w, h
    a, b = (int(n) for n in ratio.split(":"))
    long = max(w, h)
    return (long, even(Fraction(long * b, a))) if a >= b else (even(Fraction(long * a, b)), long)


@dataclass(frozen=True)
class Picture:
    """Every frame of an output that a canvas, background or crop op shapes, in pixels: computed once, by picture_of.
    compile_timeline stores it in the timeline, and render builds its one filter from it (_picture_vf)."""
    w: int                                   # the canvas
    h: int
    crop: Tuple[float, float, float, float]  # x, y, w, h of the part of the source that shows, as parts of it
    box: Tuple[int, int, int, int]           # w, h, x, y of that part on the canvas
    radius: int                              # of its corners; 0 is square
    fill: str                                # behind it: "blur" (a blurred copy of it) or a colour "#rrggbb"

    def to_meta(self) -> dict:
        return {"w": self.w, "h": self.h, "crop": list(self.crop), "box": list(self.box), "radius": self.radius, "fill": self.fill}

    @staticmethod
    def from_meta(m) -> "Picture":
        try:
            crop, box = tuple(float(v) for v in m["crop"]), tuple(int(v) for v in m["box"])
            pic = Picture(w=int(m["w"]), h=int(m["h"]), crop=crop, box=box, radius=int(m["radius"]), fill=str(m["fill"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(f"the timeline's picture cannot be read ({exc!r}); compile the timeline again") from exc
        if len(pic.crop) != 4 or len(pic.box) != 4:
            raise RuntimeError("the timeline's picture needs 4 numbers in crop and in box; compile the timeline again")
        return pic


WHOLE = (0.0, 0.0, 1.0, 1.0)


# The frame of a project that has no background op, as (margin, radius, fill): the picture touches the canvas, its
# corners are square, and a blurred copy of it fills the rest. A clip of another shape always looked so here.
UNFRAMED = (0, 0, "blur")


def _frame(bg: Background, short: int) -> Tuple[int, int, str]:
    """The (margin, radius, fill) that a background op asks for, in pixels of a canvas with this short side."""
    margin = math.floor(Fraction(str(bg.padding)) * short + Fraction(1, 2))
    radius = math.floor(CORNERS[bg.corners] * short + Fraction(1, 2))
    if bg.type == "solid":
        return margin, radius, bg.color
    return margin, radius, "blur"


def picture_of(ops: List[AnyOp], w: int, h: int) -> Optional[Picture]:
    """The output picture that the ops ask for, for a base of w x h. None when no op changes the picture: the render
    then copies the base as it is."""
    canvases = [o for o in ops if isinstance(o, Canvas)]
    backgrounds = [o for o in ops if isinstance(o, Background)]
    if canvases:
        cw, ch = canvas_size(canvases[-1].ratio, w, h)  # the latest canvas wins
    else:
        cw, ch = w, h  # absent case: a project with no canvas op has the shape of its base, the same as "auto"
    if backgrounds:
        margin, radius, fill = _frame(backgrounds[-1], min(cw, ch))  # the latest background wins
    else:
        margin, radius, fill = UNFRAMED  # absent case: a project with no background op, see UNFRAMED
    crops = [o for o in ops if isinstance(o, Crop)]
    if crops:
        crop = (crops[-1].x, crops[-1].y, crops[-1].w, crops[-1].h)  # the latest crop wins
    else:
        crop = WHOLE  # absent case: a project with no crop op shows the whole picture
    sw, sh = Fraction(w) * Fraction(str(crop[2])), Fraction(h) * Fraction(str(crop[3]))
    k = min(Fraction(cw - 2 * margin) / sw, Fraction(ch - 2 * margin) / sh)
    fw, fh = max(2, even(sw * k)), max(2, even(sh * k))
    pic = Picture(w=cw, h=ch, crop=crop, box=(fw, fh, (cw - fw) // 2, (ch - fh) // 2), radius=min(radius, fw // 2, fh // 2), fill=fill)
    if (pic.w, pic.h) == (w, h) and pic.crop == WHOLE and pic.box == (w, h, 0, 0) and pic.radius == 0:
        return None
    return pic


def _picture_vf(pic: Picture, fps: Fraction, timed: Optional[str]) -> str:
    """The one filter of a picture, for a source that has the shape of the base: crop, the timed ops, fit inside the
    canvas less the margin, round the corners, put it on the background. timed: the filter of the zooms, blurs and
    highlights of this piece (effects.picture_filter), or None when no such op touches the piece."""
    rate = f"{fps.numerator}/{fps.denominator}"
    fw, fh, ox, oy = pic.box
    head = f"fps={rate}"
    if pic.crop != WHOLE:
        x, y, pw, ph = pic.crop
        head += f",crop=iw*{pw}:ih*{ph}:iw*{x}:ih*{y}"
    if timed is not None:
        head += f",{timed}"  # on the picture that shows, so the frame, the corners and the background stay
    fit = f"scale={fw}:{fh}:force_original_aspect_ratio=increase,crop={fw}:{fh},setsar=1"
    if pic.fill == "blur":
        graph = (f"{head},split=2[pbg0][pfg0];[pbg0]scale={pic.w}:{pic.h}:force_original_aspect_ratio=increase,crop={pic.w}:{pic.h},"
                 f"scale={max(2, pic.w // 16) // 2 * 2}:{max(2, pic.h // 16) // 2 * 2},boxblur=6:3,scale={pic.w}:{pic.h},setsar=1[pbg];"
                 f"[pfg0]{fit}[pfg]")
    else:
        graph = f"{head},{fit}[pfg];color=c=0x{pic.fill[1:]}:s={pic.w}x{pic.h}:r={rate}[pbg]"
    top = "[pfg]"
    if pic.radius > 0:
        # The mask is drawn once (geq on one frame) and repeated: geq on each frame would cost seconds per second.
        r = pic.radius
        dx, dy = f"(abs(X-(W-1)/2)-((W-1)/2-{r}))", f"(abs(Y-(H-1)/2)-((H-1)/2-{r}))"
        graph += (f";color=c=black:s={fw}x{fh}:r={rate},format=gray,trim=end_frame=1,"
                  f"geq=lum='255*if(gt({dx},0)*gt({dy},0),clip({r}+0.5-hypot({dx},{dy}),0,1),1)',loop=loop=-1:size=1[pmask];"
                  f"[pfg][pmask]alphamerge[pfgr]")
        top = "[pfgr]"
    return f"{graph};[pbg]{top}overlay={ox}:{oy},format=yuv420p,setsar=1"


def load_words(path: str) -> List[Tuple[float, float]]:
    """Word times from a Deepgram response (results.channels[0].alternatives[0].words). Refuses other shapes."""
    doc = json.load(open(path))
    try:
        ws = doc["results"]["channels"][0]["alternatives"][0]["words"]
    except (KeyError, IndexError, TypeError) as exc:
        raise OpsError(f"{path}: not a Deepgram transcript with word times") from exc
    return sorted((float(w["start"]), float(w["end"])) for w in ws if is_spoken(w))


def is_spoken(word: dict) -> bool:
    """A word a cut must not enter. A token marked unclear (speech the transcriber did not write down) may be cut."""
    return not word.get("unclear", False)


def _word_around(t: float, words: List[Tuple[float, float]]) -> Optional[Tuple[float, float]]:
    """The word that the time t falls in (not on its edge), or None when t is in no word."""
    for ws, we in words:
        if ws < t < we:
            return ws, we
    return None


def _after_word(we: float, words: List[Tuple[float, float]], pad: float) -> float:
    """A cut edge behind a word that stays: pad after the end of the word, and half of the pause to the next word at
    most. Behind a word that the next word touches, it is the end of the word."""
    later = [ws for ws, _ in words if ws >= we]
    if not later:
        return we + pad  # the last word: no next word limits the pad
    return we + min(pad, (min(later) - we) / 2)


def _before_word(ws: float, words: List[Tuple[float, float]], pad: float) -> float:
    """A cut edge in front of a word that stays: pad before the start of the word, and half of the pause from the
    word before at most."""
    earlier = [we for _, we in words if we <= ws]
    if not earlier:
        return max(0.0, ws - pad)  # the first word: only the start of the video limits the pad
    return ws - min(pad, (ws - max(earlier)) / 2)


def snap_cut(s: float, e: float, words: List[Tuple[float, float]], pad: float = 0.08) -> Tuple[float, float]:
    """The range that a cut of s to e removes: an edge that falls inside a word moves to the nearer edge of that
    word, and never farther. The start: nearer the start of its word, the cut takes the whole word. Nearer its end (or
    in the middle), the word stays and the cut starts behind it. The end of the cut: the same, mirrored. An edge
    beside a word that stays stands `pad` into the pause, and half of the pause at most. With the two edges inside
    one word nothing is cut: the result is empty. The render, each tool answer and the editor state read this one
    function, so each gives the same range."""
    first, last = _word_around(s, words), _word_around(e, words)
    if first is not None and first == last:
        return s, s
    near = 1e-6  # two distances that differ by less are the middle of the word: 10.2 in 10.0..10.4 is the middle in floats also
    if first is not None:
        ws, we = first
        s = ws if s - ws < we - s - near else _after_word(we, words, pad)
    if last is not None:
        ws, we = last
        e = we if we - e < e - ws - near else _before_word(ws, words, pad)
    return s, max(e, s)


GRID_NEAR = Fraction(1, 1000)   # a time this part of a frame from a frame is on that frame (a stored time has 3 to 6 decimals)


def frame_at_or_before(t: float, fps: Fraction) -> Fraction:
    """The time of the frame at t, or of the last frame before t."""
    return Fraction(math.floor(Fraction(t) * fps + GRID_NEAR)) / fps


def frame_at_or_after(t: float, fps: Fraction) -> Fraction:
    """The time of the frame at t, or of the first frame after t."""
    return Fraction(math.ceil(Fraction(t) * fps - GRID_NEAR)) / fps


def cut_frames(s: float, e: float, words: List[Tuple[float, float]], fps: Fraction) -> Tuple[Fraction, Fraction]:
    """The frames that a cut of s to e removes: the range of snap_cut, with each edge on the frame grid toward the
    kept side. The start goes to the frame at or before it and the end to the frame at or after it, so no frame of a
    cut word stays in the video, also between two words that touch. The edge is then less than one frame inside the
    kept word at most. The nearest frame can leave a part of a cut word. An empty range stays empty. The render, the
    burned captions and the checks all take the frames of a cut from here."""
    a, b = snap_cut(s, e, words)
    if b <= a:
        at = _snap(a, fps)
        return at, at
    return frame_at_or_before(a, fps), frame_at_or_after(b, fps)


def shrink_cut(s: float, e: float, words: List[Tuple[float, float]], pad: float = 0.08) -> Tuple[float, float]:
    """A range for a cut that takes no part of a word: an edge inside a word moves out of that word into the cut, so
    the cut gets shorter and never longer. The tools that read the sound (silences, fillers, buffers) make their
    ranges with it: a word time that lies over a quiet range must not cost the word. With the two edges inside one
    word the result is empty."""
    first, last = _word_around(s, words), _word_around(e, words)
    if first is not None and first == last:
        return s, s
    if first is not None:
        s = _after_word(first[1], words, pad)
    if last is not None:
        e = _before_word(last[0], words, pad)
    return s, max(e, s)


def clock_text(sec: float) -> str:
    sec = int(round(sec))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


# ---------------------------------------------------------------- probing

def ffprobe_json(path: str, *args: str) -> dict:
    return json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-of", "json", *args, *_media_input(path)[1:]]))


def probe(path: str) -> dict:
    d = ffprobe_json(path, "-show_format", "-show_streams")
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    fr = Fraction(v["r_frame_rate"])
    return {
        "w": int(v["width"]), "h": int(v["height"]), "fps": fr, "codec": v["codec_name"],
        "profile": v.get("profile"), "level": v.get("level"), "pix_fmt": v.get("pix_fmt"),
        "timescale": Fraction(v["time_base"]).denominator, "duration": float(d["format"]["duration"]),
        "bit_rate": int(v.get("bit_rate") or 3800000), "has_b_frames": int(v.get("has_b_frames") or 0),
        "has_audio": any(s["codec_type"] == "audio" for s in d["streams"]),
    }


def keyframes(path: str) -> List[float]:
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags",
        "-of", "csv=p=0", path,
    ], text=True)
    kfs = []
    for line in out.splitlines():
        parts = line.split(",")
        if len(parts) >= 2 and "K" in parts[1]:
            kfs.append(float(parts[0]))
    return sorted(kfs)


# ---------------------------------------------------------------- media access (gdrive:<id> resolves via OAuth helper)

_TOKEN: Optional[str] = None


def redact(text: str) -> str:
    """Remove bearer tokens and Google access tokens from any text that may reach a log, a file or a client."""
    import re
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-~+/=]+", "Bearer [redacted]", text)
    return re.sub(r"ya29\.[A-Za-z0-9._\-]+", "[redacted]", text)


def cache_root(env) -> str:
    """The folder of the media cache: <STUDIO_ROOT>/cache, so a camera that was fetched once stays through each new
    version, and a server never writes into its release folder. STUDIO_CACHE names another folder (a larger disk)."""
    if "STUDIO_CACHE" in env:
        return env["STUDIO_CACHE"]
    if "STUDIO_ROOT" in env:
        return os.path.join(env["STUDIO_ROOT"], "cache")
    return os.path.join(os.path.expanduser("~/.video-studio"), "cache")  # absent case: the studio's default root


CACHE = cache_root(os.environ)
_LOCKS: Dict[str, "threading.Lock"] = {}


_TOKEN_AT = 0.0


def _token(force: bool = False) -> str:
    """A Google access token, reused for at most 20 minutes: access tokens expire within an hour of issue,
    and the helper can hand back one that was issued earlier."""
    global _TOKEN, _TOKEN_AT
    if force or _TOKEN is None or time.time() - _TOKEN_AT > 1200:
        _TOKEN = subprocess.check_output(["npx", "tsx", os.path.join(HERE, "google_token.mts")], text=True).strip()
        _TOKEN_AT = time.time()
    return _TOKEN


def cached(media: str) -> str:
    """A local copy of a gdrive:<id> file, downloaded once (resumable), so pieces never hit Drive's rate limits.
    Other media pass through unchanged."""
    import threading
    import urllib.request
    if media.startswith(("http://", "https://")):
        return _cached_url(media)
    if not media.startswith("gdrive:"):
        return media
    fid = media[7:]
    dest = os.path.join(CACHE, "gdrive", fid)
    lock = _LOCKS.setdefault(fid, threading.Lock())
    with lock:
        if os.path.exists(dest):
            return dest
        _drive_download(fid, dest, None)
        return dest


class DriveReason(str, Enum):
    """Drive API error reasons this code acts on. Any other reason, or a body that is not a Drive error, is UNKNOWN."""
    DOWNLOAD_QUOTA_EXCEEDED = "downloadQuotaExceeded"
    CANNOT_DOWNLOAD = "cannotDownloadFile"
    INSUFFICIENT_PERMISSIONS = "insufficientFilePermissions"
    NOT_FOUND = "notFound"
    USER_RATE_LIMIT = "userRateLimitExceeded"
    RATE_LIMIT = "rateLimitExceeded"
    UNKNOWN = "unknown"


# The way forward for each reason, as one sentence that the agent can say to the person. {account} is the Google
# account that the studio uses, {raw} is the reason text as Drive sent it, {tries} is DRIVE_TRIES.
DRIVE_TRIES = 3  # more tries after a rate limit, each after a longer wait
DRIVE_SAY: Dict[DriveReason, str] = {
    DriveReason.DOWNLOAD_QUOTA_EXCEEDED: "Google Drive stopped the downloads of this file for now, because it was downloaded too many times. "
                                         "Make a copy of the file in Drive and give me the link of the copy, or give me the file from your disk.",
    DriveReason.CANNOT_DOWNLOAD: "The owner of this file does not let other people download it. "
                                 "Ask the owner to allow downloads, or give me the file from your disk.",
    DriveReason.INSUFFICIENT_PERMISSIONS: "The studio's Google account is not allowed to read this file. Share the file with {account}.",
    DriveReason.NOT_FOUND: "Google Drive finds no such file for the studio's Google account. Share the file with {account}, or give me its new link.",
    DriveReason.USER_RATE_LIMIT: "Google Drive asked to wait, and I tried {tries} times more. Wait some minutes and ask again.",
    DriveReason.RATE_LIMIT: "Google Drive asked to wait, and I tried {tries} times more. Wait some minutes and ask again.",
    DriveReason.UNKNOWN: "Google Drive refused the file with the reason \"{raw}\". Ask again later, or give me the file from your disk.",
}
_DRIVE_WAITS = (DriveReason.USER_RATE_LIMIT, DriveReason.RATE_LIMIT)
_DRIVE_SHARES = (DriveReason.INSUFFICIENT_PERMISSIONS, DriveReason.NOT_FOUND)
_wait = time.sleep  # the wait between two tries, as a name that a test can replace


class MediaRefused(RuntimeError):
    """A media file that cannot be brought to this machine. code is a short reason text ("missing", a Drive reason),
    and say is the sentence with the way forward, for the person."""

    def __init__(self, code: str, say: str):
        super().__init__(say)
        self.code = code
        self.say = say


class DriveRefused(MediaRefused):
    """Drive refused a file. reason is typed (UNKNOWN for a reason that this code does not know), and code keeps the
    reason text as Drive sent it. copy is the refusal of the copy fallback, when a used-up quota led to it."""

    def __init__(self, file_id: str, reason: DriveReason, raw: str, account: Optional[str] = None, copy: Optional["DriveRefused"] = None):
        if account is None:
            who = "the Google account that the studio uses"  # absent case: Drive did not give the address
        else:
            who = account
        say = DRIVE_SAY[reason].format(account=who, raw=raw, tries=DRIVE_TRIES)
        if copy is not None:
            say += f" I tried a copy by myself, and Drive refused it ({copy.code})."
        super().__init__(raw, say)
        self.file_id = file_id
        self.reason = reason


def drive_refusal(file_id: str, status: int, body: str) -> DriveRefused:
    """The typed refusal of a Drive error answer: its first reason that this code knows, else its first reason as
    UNKNOWN with the raw text. A body that is no Drive error is UNKNOWN with the HTTP status as its text."""
    try:
        raw = [str(e["reason"]) for e in json.loads(body)["error"]["errors"]]
    except (ValueError, KeyError, TypeError):
        raw = []  # unreadable case: not the JSON of a Drive error
    if not raw:
        return DriveRefused(file_id, DriveReason.UNKNOWN, f"HTTP {status}")
    known = {r.value: r for r in DriveReason if r is not DriveReason.UNKNOWN}
    for text in raw:
        if text in known:
            return DriveRefused(file_id, known[text], text)
    return DriveRefused(file_id, DriveReason.UNKNOWN, raw[0])


def drive_account() -> Optional[str]:
    """The address of the Google account that the studio uses, as the Drive API gives it (about, user.emailAddress).
    None when Drive does not answer: the address is never read from a file of this machine."""
    try:
        about = _drive("GET", "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)")
    except Exception:
        return None  # unreadable case: no answer from Drive
    if not isinstance(about, dict) or not isinstance(about.get("user"), dict) or not isinstance(about["user"].get("emailAddress"), str):
        return None  # absent case: an answer with no address
    return about["user"]["emailAddress"]


def _with_account(refusal: DriveRefused) -> DriveRefused:
    """The same refusal, with the studio's account in its sentence when the way forward is to share the file."""
    if refusal.reason not in _DRIVE_SHARES:
        return refusal
    return DriveRefused(refusal.file_id, refusal.reason, refusal.code, account=drive_account())


def _drive_stream(url: str, headers: Dict[str, str]):
    """Open one Drive read. The answer is a context manager with status, headers and read. It is the one place that
    reads bytes of a Drive file, so a test gives it a recorded answer."""
    import urllib.request
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)


def _drive_media_url(fid: str) -> str:
    return f"https://www.googleapis.com/drive/v3/files/{fid}?supportsAllDrives=true&alt=media"


def _total_bytes(answer, have: int) -> int:
    """The size of the whole file, from the Content-Range of a part answer or the Content-Length of a whole one. 0
    when the answer names none."""
    headers = answer.headers
    if "Content-Range" in headers and "/" in headers["Content-Range"]:
        total = headers["Content-Range"].rsplit("/", 1)[1]
        return int(total) if total.isdigit() else 0
    if "Content-Length" in headers and str(headers["Content-Length"]).isdigit():
        return have + int(headers["Content-Length"])
    return 0  # absent case: Drive sent no size


def _drive_download(fid: str, dest: str, progress: Optional[Callable[[int, int], None]]) -> None:
    """Bring the Drive file fid to dest. A download that stopped goes on from its last byte (dest + ".part"). A stale
    access token is replaced one time. A rate limit is tried again DRIVE_TRIES times, each after a longer wait. A
    used-up download quota leads to the copy fallback. Each other refusal, and a refusal of the copy, raises
    DriveRefused with its typed reason. progress(bytes here, bytes of the file) is called while the file comes."""
    import urllib.error
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    waited, new_token = 0, False
    while True:
        have = os.path.getsize(part) if os.path.exists(part) else 0
        headers = {"Authorization": f"Bearer {_token(force=new_token)}", "Range": f"bytes={have}-"}
        try:
            with _drive_stream(_drive_media_url(fid), headers) as r, open(part, "ab" if r.status == 206 else "wb") as f:
                total = _total_bytes(r, have if r.status == 206 else 0)
                while True:
                    chunk = r.read(8 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    if progress is not None:
                        progress(f.tell(), total)
            break
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")
            if exc.code == 416 and have > 0:
                break  # the part holds each byte of the file already: nothing is left to ask for
            refusal = drive_refusal(fid, exc.code, body)
            if refusal.reason is DriveReason.DOWNLOAD_QUOTA_EXCEEDED:
                try:
                    _download_via_copy(fid, part)  # the file's own quota is spent; a server-side copy has its own
                except urllib.error.HTTPError as copy_exc:
                    copy = drive_refusal(fid, copy_exc.code, copy_exc.read().decode(errors="replace"))
                    raise DriveRefused(fid, refusal.reason, refusal.code, copy=copy) from None
                break
            if refusal.reason in _DRIVE_WAITS and waited < DRIVE_TRIES:
                waited += 1
                _wait(2.0 ** waited)  # 2 s, 4 s, 8 s
                continue
            if exc.code in (401, 403) and refusal.reason is DriveReason.UNKNOWN and not new_token:
                new_token = True  # a stale access token: take a fresh one, one time, and go on
                continue
            raise _with_account(refusal) from None
        except OSError as exc:
            raise RuntimeError(f"Drive download of {fid} stopped: {redact(str(exc))}; calling again resumes it") from None
    os.replace(part, dest)


def _url_dest(url: str) -> str:
    """Where the cache keeps an http(s) media file: keyed by the URL's hash."""
    import hashlib
    return os.path.join(CACHE, "url", hashlib.sha256(url.encode()).hexdigest()[:24] + os.path.splitext(url.split("?")[0])[1][:8])


def local_copy(media: str) -> Optional[str]:
    """The path of this media on this machine, or None when it is not here: the cache file of a gdrive:<id> or of a
    link, or the file itself. It asks nothing of the network."""
    if media.startswith("gdrive:"):
        path = os.path.join(CACHE, "gdrive", media[7:])
    elif media.startswith(("http://", "https://")):
        path = _url_dest(media)
    else:
        path = media
    if not os.path.exists(path):
        return None  # absent case: not on this machine
    return path


def fetch(media: str, progress: Optional[Callable[[int, int], None]] = None) -> str:
    """Bring a media file to this machine and give its path, as cached does, with the progress in bytes for a Drive
    file. A file that is here already is not fetched again. A path with no file raises MediaRefused("missing")."""
    import threading
    here = local_copy(media)
    if here is not None:
        return here
    if media.startswith("gdrive:"):
        fid = media[7:]
        dest = os.path.join(CACHE, "gdrive", fid)
        with _LOCKS.setdefault(fid, threading.Lock()):
            if not os.path.exists(dest):
                _drive_download(fid, dest, progress)
        return dest
    if media.startswith(("http://", "https://")):
        return _cached_url(media)
    raise MediaRefused("missing", f"No file is at {media} on this machine. Give me the file from your disk.")


def read_check(media: str) -> None:
    """A short question, before a long job: can this media be read now? A file that is here: yes. A Drive file: one
    byte is asked for, and a refusal raises DriveRefused with its reason. A path with no file raises MediaRefused. It
    downloads nothing."""
    import urllib.error
    if local_copy(media) is not None:
        return
    if not media.startswith("gdrive:"):
        if media.startswith(("http://", "https://")):
            return  # a link: the fetch itself says when it cannot be read
        raise MediaRefused("missing", f"No file is at {media} on this machine. Give me the file from your disk.")
    fid = media[7:]
    for new_token in (False, True):
        try:
            with _drive_stream(_drive_media_url(fid), {"Authorization": f"Bearer {_token(force=new_token)}", "Range": "bytes=0-0"}) as r:
                r.read(1)
            return
        except urllib.error.HTTPError as exc:
            refusal = drive_refusal(fid, exc.code, exc.read().decode(errors="replace"))
            if exc.code == 401 and not new_token:
                continue  # a stale access token: one more try with a fresh one
            raise _with_account(refusal) from None
        except OSError as exc:
            raise MediaRefused("unreachable", f"Google Drive did not answer ({redact(str(exc))[:120]}). Ask again when this machine is online.") from None


def drive_file_info(fid: str) -> Dict[str, object]:
    """What Drive knows of a file, with no download: {"mime", "bytes", "duration"} (duration in seconds, None when
    Drive has none yet). A refusal raises DriveRefused with its reason."""
    import urllib.error
    url = f"https://www.googleapis.com/drive/v3/files/{fid}?supportsAllDrives=true&fields=mimeType,size,videoMediaMetadata(durationMillis)"
    try:
        meta = _drive("GET", url)
    except urllib.error.HTTPError as exc:
        raise _with_account(drive_refusal(fid, exc.code, exc.read().decode(errors="replace"))) from None
    if not isinstance(meta, dict):
        raise DriveRefused(fid, DriveReason.UNKNOWN, "an answer with no file")
    video = meta.get("videoMediaMetadata")
    if isinstance(video, dict) and str(video.get("durationMillis", "")).isdigit():
        duration: Optional[float] = int(video["durationMillis"]) / 1000.0
    else:
        duration = None  # absent case: Drive has not measured this video yet, or it is no video
    return {"mime": str(meta.get("mimeType", "")), "bytes": int(meta["size"]) if str(meta.get("size", "")).isdigit() else 0, "duration": duration}


def cover_at(covers: List[Op], t: float, fps: Fraction) -> Optional[Op]:
    """The cover op whose camera the export shows at master time t, or None when it shows the master there. It is the
    rule of compile_timeline: the covers in the order of their frame-snapped start and end, and where two overlap, the
    earlier one holds its whole range."""
    at = Fraction(t).limit_denominator(1000000)
    for start, end, op in sorted(((_snap(o.start, fps), _snap(o.end, fps), o) for o in covers), key=lambda c: (c[0], c[1])):
        if start <= at < end:
            return op
    return None


def cover_look(src: Source, info: dict) -> str:
    """The filter that gives a camera frame the shape of the master, as the render makes it for a cover clip
    (_conform_vf with the camera's own chain, or the blurred fit when it has none)."""
    return _conform_vf({"conform": "vf" if src.vf else "fit_blur", "vf": src.vf}, info)


def drive_error_reasons(body: str) -> List[DriveReason]:
    """The typed reasons of a Drive API error body (error.errors[].reason)."""
    try:
        raw = [e["reason"] for e in json.loads(body)["error"]["errors"]]
    except (ValueError, KeyError, TypeError):
        return [DriveReason.UNKNOWN]
    known = {r.value: r for r in DriveReason}
    return [known[r] if r in known else DriveReason.UNKNOWN for r in raw]


def _drive(method: str, url: str, body: Optional[dict] = None) -> Optional[dict]:
    """One Drive API call. A 204 (No Content) reply, as DELETE gives, returns None."""
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        if r.status == 204:
            return None
        return json.loads(r.read())


def _download_via_copy(fid: str, part: str) -> None:
    """Drive caps downloads per file. files.copy makes a server-side copy in the caller's Drive with its own quota:
    download that once, then delete the copy, so nothing stays in the account."""
    import urllib.request
    api = "https://www.googleapis.com/drive/v3/files"
    copy = _drive("POST", f"{api}/{fid}/copy?supportsAllDrives=true&fields=id", {"name": f"studio-cache-{fid}"})
    print(f"download quota of {fid} is spent; reading server-side copy {copy['id']}", file=sys.stderr)
    try:
        req = urllib.request.Request(f"{api}/{copy['id']}?alt=media", headers={"Authorization": f"Bearer {_token()}"})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f, length=8 << 20)
    finally:
        _drive("DELETE", f"{api}/{copy['id']}")


def _cached_url(url: str) -> str:
    """A local copy of an http(s) media file, downloaded once (resumable), keyed by the URL's hash."""
    import hashlib
    import threading
    import urllib.error
    import urllib.request
    dest = _url_dest(url)
    key = os.path.basename(dest)
    lock = _LOCKS.setdefault(key, threading.Lock())
    with lock:
        if os.path.exists(dest):
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        part = dest + ".part"
        have = os.path.getsize(part) if os.path.exists(part) else 0
        req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        try:
            with urllib.request.urlopen(req, timeout=60) as r, open(part, "ab" if r.status == 206 else "wb") as f:
                shutil.copyfileobj(r, f, length=8 << 20)
        except urllib.error.URLError as exc:
            raise RuntimeError(f"download of {redact(url)} stopped: {exc}; calling again resumes it") from None
        os.replace(part, dest)
        return dest


def _media_input(media: str) -> List[str]:
    """ffmpeg/ffprobe input args for a path, URL or gdrive:<id> (served from the local cache)."""
    return ["-i", cached(media)]


# ---------------------------------------------------------------- compile: ops -> OTIO

def _snap(t: float, fps: Fraction) -> Fraction:
    return Fraction(round(t * fps)) / fps


_intervals_minus = effects.intervals_minus   # one copy: the time map of effects.py owns it


def _rt(sec: Fraction, rate: Fraction) -> otio.opentime.RationalTime:
    return otio.opentime.RationalTime(float(sec * rate), float(rate))


def _range(start: Fraction, dur: Fraction, rate: Fraction) -> otio.opentime.TimeRange:
    return otio.opentime.TimeRange(_rt(start, rate), _rt(dur, rate))


def compile_timeline(el: EditList) -> otio.schema.Timeline:
    info = probe(el.base)
    fps = info["fps"]
    dur = _snap(info["duration"], fps)
    cuts = [cut_frames(o.start, o.end, el.words, fps) for o in applied_cuts(el.ops)]
    # The time map of this render, to the frame (effects.time_map is the one owner of edited time): each kept part of
    # the master with its rate. The clips of the two tracks are made from it, and the timeline carries it, so the
    # burn, the checks and the stored render read the same map.
    segments = effects.time_map(dur, cuts, [o for o in el.ops if isinstance(o, effects.Speed)], fps)

    def base_clip(name: str, s: Fraction, e: Fraction, meta: Optional[dict] = None, media: Optional[str] = None) -> otio.schema.Clip:
        c = otio.schema.Clip(name=name, media_reference=otio.schema.ExternalReference(target_url=media or el.base),
                             source_range=_range(s, e - s, fps))
        if meta:
            c.metadata["smartedit"] = meta
        return c

    def at_rate(c: otio.schema.Clip, seg: effects.Segment, s: Fraction, e: Fraction, unit: Fraction) -> otio.schema.Clip:
        """Mark a clip of the part s to e of a segment that does not play at rate 1: the OTIO effect LinearTimeWarp
        with the rate, and "out", its length on the edited video in units (frames for the picture, samples for the
        sound). The lengths of the clips of one segment add up to the length of the segment, to the unit."""
        if seg.rate == 1:
            return c
        def place(x: Fraction) -> int:
            return round((x - seg.start) / seg.rate * unit)
        if "smartedit" not in c.metadata:
            c.metadata["smartedit"] = {}
        c.metadata["smartedit"]["out"] = place(e) - place(s)
        c.effects.append(otio.schema.LinearTimeWarp(name="speed", time_scalar=float(seg.rate)))
        return c

    tl = otio.schema.Timeline(name=os.path.basename(el.base))
    tl.metadata["smartedit"] = {"base": el.base, "fps": str(fps), "w": info["w"], "h": info["h"],
                                "segments": json.dumps([[str(Fraction(g.start)), str(Fraction(g.end)), str(Fraction(g.rate))] for g in segments])}
    # A picture plan exists only when an op changes the picture. Its absence from the timeline is a state, "copy the
    # base as it is", which render reads as such. A plan that is present and broken raises in Picture.from_meta.
    plan = picture_of(el.ops, info["w"], info["h"])
    if plan is not None:
        tl.metadata["smartedit"]["picture"] = plan.to_meta()
    # The timed ops (zoom, text, blur, highlight) go into the timeline as the ops that effects.parse reads, in one JSON
    # text. Their absence is a state, "no timed op", which render reads as such (timed_of).
    timed = [effects.stored(o) for o in el.ops if o.op in effects.KINDS]
    if timed:
        tl.metadata["smartedit"]["timed"] = json.dumps(timed)
    vtrack = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    atrack = otio.schema.Track(name="A1", kind=otio.schema.TrackKind.Audio)

    for o in el.ops:
        if o.op == "prepend":
            pi = probe(o.media)
            pdur = _snap(pi["duration"], fps)
            ref = otio.schema.ExternalReference(target_url=o.media)
            meta = {"conform": "fit_blur", "note": o.note}
            for tr in (vtrack, atrack):
                c = otio.schema.Clip(name="prepend", media_reference=ref.clone(), source_range=_range(Fraction(0), pdur, fps))
                c.metadata["smartedit"] = dict(meta)
                tr.append(c)

    covers = sorted((_snap(o.start, fps), _snap(o.end, fps), o) for o in el.ops if o.op == "cover")
    for seg in segments:
        ks, ke = seg.start, seg.end
        cur = ks
        for cs, ce, o in covers:
            s, e = max(cs, ks), min(ce, ke)
            if s >= e or e <= cur:
                continue
            s = max(s, cur)
            if s > cur:
                vtrack.append(at_rate(base_clip("base", cur, s), seg, cur, s, fps))
            src = el.sources[o.source]
            c = otio.schema.Clip(name=f"cover:{o.source}", media_reference=otio.schema.ExternalReference(target_url=src.media),
                                 source_range=_range(Fraction(src.offset_sec).limit_denominator(100000) + s, e - s, fps))
            # master_start: the master time of the first frame of this clip, which is what a timed op is measured in.
            c.metadata["smartedit"] = {"conform": "vf" if src.vf else "fit_blur", "vf": src.vf, "note": o.note,
                                       "master_start": f"{s.numerator}/{s.denominator}"}
            vtrack.append(at_rate(c, seg, s, e, fps))
            cur = e
        if cur < ke:
            vtrack.append(at_rate(base_clip("base", cur, ke), seg, cur, ke, fps))

    ducks = sorted((_snap(o.start, fps), _snap(o.end, fps), o.gain_db) for o in el.ops if o.op == "duck")
    for seg in segments:
        ks, ke = seg.start, seg.end
        cur = ks
        for ds, de, g in ducks:
            s, e = max(ds, cur), min(de, ke)
            if s >= e:
                continue
            if s > cur:
                atrack.append(at_rate(base_clip("base", cur, s, media=el.audio_media), seg, cur, s, Fraction(SR)))
            atrack.append(at_rate(base_clip("duck", s, e, {"gain_db": g}, media=el.audio_media), seg, s, e, Fraction(SR)))
            cur = e
        if cur < ke:
            atrack.append(at_rate(base_clip("base", cur, ke, media=el.audio_media), seg, cur, ke, Fraction(SR)))

    tl.tracks.append(vtrack)
    tl.tracks.append(atrack)
    return tl


# ---------------------------------------------------------------- render: OTIO -> mp4

def _sec(rt: otio.opentime.RationalTime) -> float:
    return rt.to_seconds()


@functools.lru_cache(maxsize=1)
def has_videotoolbox() -> bool:
    return "h264_videotoolbox" in subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout


def h264(bitrate: str) -> List[str]:
    """The H.264 encoder for this computer at a bitrate: the hardware one when ffmpeg has it, else libx264."""
    if has_videotoolbox():
        return ["-c:v", "h264_videotoolbox", "-b:v", bitrate]
    return ["-c:v", "libx264", "-preset", "veryfast", "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate]


def _level(pic: Optional[Picture]) -> str:
    """The H.264 level of the encoded pieces. With no picture plan they join copied GOPs of the base, so they keep
    the level they always had. A canvas larger than level 4.0 holds (2 097 152 pixels, as 1:1 of a 1080p base is)
    takes 5.1."""
    return "4.0" if pic is None or pic.w * pic.h <= 2097152 else "5.1"


def _enc_args(info: dict, level: str) -> List[str]:
    """Match the base stream so copied and re-encoded GOPs share one decoder configuration."""
    fps = info["fps"]
    gop = 12
    kbps = max(1500, int(info["bit_rate"] / 1000 * 1.6))
    if has_videotoolbox():
        enc = ["-c:v", "h264_videotoolbox", "-b:v", f"{kbps}k", "-profile:v", "high", "-level", level, "-bf", "0"]
    else:
        enc = ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high", "-level", level, "-bf", "0"]
    return [*enc, "-g", str(gop), "-pix_fmt", "yuv420p", "-r", f"{fps.numerator}/{fps.denominator}",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
            "-video_track_timescale", str(info["timescale"]), "-an"]


def _conform_vf(meta: dict, info: dict) -> str:
    w, h, fps = info["w"], info["h"], info["fps"]
    tail = f"fps={fps.numerator}/{fps.denominator},format=yuv420p,setsar=1"
    if meta.get("conform") == "vf" and meta.get("vf"):
        return f"{meta['vf']},{tail}"
    # Fit the whole picture, fill the rest with a blurred, scaled copy of itself (works for any aspect ratio).
    return (f"split=2[bg][fg];[bg]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
            f"scale={max(2, w // 16) // 2 * 2}:{max(2, h // 16) // 2 * 2},boxblur=6:3,scale={w}:{h}[bgb];"
            f"[fg]scale={w}:{h}:force_original_aspect_ratio=decrease[fgs];[bgb][fgs]overlay=(W-w)/2:(H-h)/2,{tail}")


def has_subtitles_filter() -> bool:
    """True when the ffmpeg on PATH has the filter `subtitles` (libass), which burns captions. Asked each time: the
    studio's own ffmpeg can come first on PATH after the server started."""
    listing = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    return any(line.split()[1:2] == ["subtitles"] for line in listing.splitlines())


BURN_ASS, BURN_FONTS = "captions.ass", "fonts"   # in the work folder of a render that burns subtitles


def _burn_setup(burn: captions.Burn, work: str) -> None:
    """Put the ASS text and the font files in the work folder. Each piece is encoded with that folder as its working
    directory, so the filter names both by a plain relative name, and no path needs an escape in the filter graph."""
    with open(os.path.join(work, BURN_ASS), "w", encoding="utf-8") as f:
        f.write(burn.ass)
    os.makedirs(os.path.join(work, BURN_FONTS), exist_ok=True)
    for path in burn.fonts:
        shutil.copy(path, os.path.join(work, BURN_FONTS, os.path.basename(path)))


def _burn_vf(at: Fraction) -> str:
    """The tail of a piece's filter that burns the captions: the piece starts at `at` seconds of the output, so its
    frames take that time for libass, and then start at 0 again for the join."""
    return f"setpts=PTS+{float(at):.6f}/TB,subtitles=filename={BURN_ASS}:fontsdir={BURN_FONTS},setpts=PTS-STARTPTS"


@dataclass(frozen=True)
class Laid:
    """A picture file on one piece of the render: its place and size on the output frame in pixels, its opacity, the
    times of the piece (seconds from its first frame) between which it shows, and the length of its fade in and out
    (0: none). A time can lie before the piece or after it: the picture then is on from its first frame, or to its last."""
    path: str
    x: int
    y: int
    w: int
    h: int
    opacity: float
    t_in: float
    t_out: float
    fade_in: float
    fade_out: float


STOPPED: set = set()  # the work folders of renders that a person stopped (studio_mcp.cancel_job)


class Stopped(RuntimeError):
    """A person stopped this render: its pieces start no more ffmpeg."""


def _check_stopped(path: str) -> None:
    if any(path.startswith(w) for w in STOPPED):
        raise Stopped(f"the render of {os.path.basename(path)} was stopped")


def window_errors(path: str, windows: Sequence[Tuple[float, float]]) -> List[str]:
    """The decode errors of a file in each window (start, end) in seconds, as ffmpeg names them. An input seek starts at
    the keyframe before the start, so a window decodes from a frame that stands alone, as a player does after a seek."""
    errors: List[str] = []
    for a, b in windows:
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-i", path, "-t", f"{max(0.04, b - a):.3f}", "-f", "null", "-"],
                           capture_output=True, text=True)
        said = r.stderr.strip()
        if r.returncode != 0 or said:
            errors += [f"{a:.1f}-{b:.1f} s: {line}" for line in (said.splitlines() or [f"exit {r.returncode}"])[:3]]
    return errors


def join_windows(joins: Sequence[float], end: float, pad: float = 1.0) -> List[Tuple[float, float]]:
    """The windows that the check of an export decodes: pad seconds on each side of each join, and the last pad seconds
    of the file, merged where they touch, inside [0, end]."""
    spans = sorted([(max(0.0, j - pad), min(end, j + pad)) for j in joins] + [(max(0.0, end - pad), end)])
    merged: List[Tuple[float, float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return [(round(a, 3), round(b, 3)) for a, b in merged]


def _encode_piece(media: str, start: float, frames: int, vf: str, info: dict, out: str, level: str,
                  burn_vf: Optional[str] = None, cwd: Optional[str] = None, laid: Sequence[Laid] = ()) -> None:
    # tpad clones the last frame so a source that ends early, or a variable-rate source, still gives exactly
    # `frames` frames: a short piece would shift every later frame against the sound.
    tail = "" if burn_vf is None else f",{burn_vf}"  # burned captions come last, over the finished picture
    fps = info["fps"]
    graph = f"[0:v]setpts=PTS-STARTPTS,{vf},tpad=stop_mode=clone:stop=-1"
    inputs: List[str] = []
    for k, p in enumerate(laid):
        # Each picture is one more input, a still that repeats at the frame rate. It gets its size, its opacity and
        # its fades on its own alpha, and overlay puts it on the picture between its two times (the timeline option
        # enable). The pictures come after the picture filter (so after a zoom) and before the burned text.
        inputs += ["-loop", "1", "-framerate", f"{fps.numerator}/{fps.denominator}", "-i", p.path]
        look = f"scale={p.w}:{p.h},format=rgba,colorchannelmixer=aa={p.opacity:.4f}"
        if p.fade_in > 0:
            look += f",fade=t=in:st={p.t_in:.6f}:d={p.fade_in:.3f}:alpha=1"
        if p.fade_out > 0:
            look += f",fade=t=out:st={p.t_out - p.fade_out:.6f}:d={p.fade_out:.3f}:alpha=1"
        graph += f"[pv{k}];[{k + 1}:v]{look}[pi{k}];[pv{k}][pi{k}]overlay={p.x}:{p.y}:enable='gte(t,{p.t_in:.6f})*lt(t,{p.t_out:.6f})',format=yuv420p"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.6f}", *_media_input(media), *inputs,
           "-frames:v", str(frames), "-filter_complex", f"{graph}{tail}[v]",
           "-map", "[v]", *_enc_args(info, level), out]
    last = ""
    for attempt in range(4):
        _check_stopped(out)
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
        if r.returncode == 0:
            break
        _check_stopped(out)  # a killed ffmpeg is no fault to try again
        last = redact(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else f"exit {r.returncode}")
        time.sleep(2 * (attempt + 1) ** 2)
    else:
        # The command line holds an OAuth header for Drive media: it never goes into an error.
        raise RuntimeError(f"encoding piece {os.path.basename(out)} from {redact(media)} at {start:.2f}s failed 4 times: {last}")
    got = int(json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",
                                                  "-show_entries", "stream=nb_read_packets", "-of", "json", out]))["streams"][0]["nb_read_packets"])
    if got != frames:
        raise RuntimeError(f"piece {os.path.basename(out)} has {got} frames, expected {frames}")


def segments_of(tl: otio.schema.Timeline) -> List[effects.Segment]:
    """The time map that compile_timeline wrote into a timeline: each kept part of the master with its rate, to the
    frame, in master seconds (as floats). The burn, the checks and the stored render of the caller read it."""
    meta = tl.metadata["smartedit"]
    if "segments" not in meta:
        raise RuntimeError("the timeline has no time map (it was compiled before the time map existed); compile the timeline again")
    return [effects.Segment(start=float(Fraction(a)), end=float(Fraction(b)), rate=float(Fraction(r))) for a, b, r in json.loads(meta["segments"])]


def atempo_chain(rate: float) -> str:
    """The ffmpeg audio filter that plays a sound at `rate` with its pitch kept: atempo, which takes 0.5 to 2 in one
    step with good sound, so a rate outside that is a chain of steps (4 is 2 and 2, 0.25 is 0.5 and 0.5)."""
    steps = []
    while rate > 2.0:
        steps.append(2.0)
        rate /= 2.0
    while rate < 0.5:
        steps.append(0.5)
        rate /= 0.5
    steps.append(rate)
    return ",".join(f"atempo={step:.6f}" for step in steps)


def _sound_at_rate(seg: np.ndarray, n_out: int) -> np.ndarray:
    """The samples of a part of the sound at another speed: n_out samples long, with the pitch kept (atempo_chain).
    A part that plays faster than effects.SILENT_OVER is silent: speech at that speed is noise."""
    if n_out < 1 or len(seg) == 0:
        return np.zeros((max(0, n_out), 2), np.float32)
    rate = len(seg) / n_out
    if rate > effects.SILENT_OVER:
        return np.zeros((n_out, 2), np.float32)
    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                          "-af", atempo_chain(rate), "-f", "f32le", "-"], input=seg.astype(np.float32).tobytes(),
                         capture_output=True, check=True).stdout
    out = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)[:n_out].copy()
    if len(out) < n_out:
        out = np.vstack([out, np.zeros((n_out - len(out), 2), np.float32)])  # atempo gives some samples less or more: the length is exact
    return out


def timed_of(meta) -> List[effects.Timed]:
    """The timed ops of a timeline (compile_timeline wrote them), typed by their one parser."""
    if "timed" not in meta:
        return []  # absent case: a timeline with no timed op, as each timeline made before the timed ops existed
    return [effects.parse(o, f"timeline op {i}") for i, o in enumerate(json.loads(meta["timed"]))]


def _master_start(m, on_base: bool, s: Fraction) -> Optional[Fraction]:
    """The master time of the first frame of a clip that starts at source time s. None for a clip that is not on the
    master's timeline: no timed op is on it."""
    if on_base:
        return s
    if "master_start" in m:
        return Fraction(m["master_start"])  # a camera clip: compile_timeline wrote where it is on the master
    return None  # an intro, or a camera clip of a timeline that was compiled before the timed ops existed


def _runs(s: Fraction, e: Fraction, spans: List[Tuple[Fraction, Fraction]]) -> List[Tuple[Fraction, Fraction, bool]]:
    """[s, e) in parts, in order. True marks a part that a span covers, and False a part that no span touches."""
    free = _intervals_minus((s, e), spans)
    held = _intervals_minus((s, e), free)
    return sorted([(a, b, False) for a, b in free] + [(a, b, True) for a, b in held])


def render(tl: otio.schema.Timeline, out_path: str, work: Optional[str] = None, log=print, parallel: int = 4,
           progress=None, burn: Optional[captions.Burn] = None, mp3_path: Optional[str] = None) -> dict:
    """progress(fraction, phase), when given, hears each step: pieces, audio, join.
    burn: captions and texts to draw into the frames (an ASS text with its times on the output). None burns nothing,
    and base runs are then copied as before. With a burn, a piece is encoded one time: the picture filter first when
    a picture plan or a timed op is on it, then the burn, in the same ffmpeg run. A burn with captions (burn.whole)
    is on each piece. A burn with texts only is on the pieces that a text touches.
    The timed ops of the timeline (zoom, blur, highlight) are in the picture filter of the pieces that they touch."""
    meta = tl.metadata["smartedit"]
    base = meta["base"]
    info = probe(base)
    fps = info["fps"]
    if info["codec"] != "h264" or info["has_b_frames"]:
        raise RuntimeError("stream copy needs an H.264 base without B-frames; re-encode the base once first")
    kfs = keyframes(base)
    own_tmp = work is None
    work = os.path.abspath(work or tempfile.mkdtemp(prefix="smartedit-"))
    os.makedirs(work, exist_ok=True)
    vtrack = next(t for t in tl.tracks if t.kind == otio.schema.TrackKind.Video)
    atrack = next(t for t in tl.tracks if t.kind == otio.schema.TrackKind.Audio)

    # A picture plan (a canvas, background or crop op made it) shapes every frame, so every piece is encoded through
    # its one filter and nothing is copied. With no plan, base runs are copied as they always were.
    pic = Picture.from_meta(meta["picture"]) if "picture" in meta else None
    level = _level(pic)

    if burn is not None:
        _burn_setup(burn, work)

    base_v = os.path.join(work, "base-video.mp4")
    # The copy of the base video stream, for the runs that are copied: no run is copied with a picture plan, or with
    # a burn that holds captions.
    if pic is None and (burn is None or not burn.whole) and not os.path.exists(base_v):
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", base, "-map", "0:v:0", "-c", "copy", base_v], check=True)

    lines, stats = [], {"copied_sec": 0.0, "encoded_sec": 0.0, "pieces": 0}
    jobs = []
    out_frames = [0]  # the frames of the output before the next piece or copied run: where it starts on the output,
    #                   which is the time that its captions need.

    # The timed ops. A zoom, a blur or a highlight is in the picture filter of each piece that it touches
    # (effects.picture_filter). The size of the picture that they change is the part that the crop shows.
    all_timed = timed_of(meta)
    timed = [o for o in all_timed if not isinstance(o, effects.BURNED)]
    part = WHOLE if pic is None else pic.crop
    part_w, part_h = max(2, round(info["w"] * part[2])), max(2, round(info["h"] * part[3]))
    # A text is in the burn (the ASS text of the caller), and render burns it only when the caller passes one. With a
    # burn that holds captions, each piece is burned. With a burn that holds only texts, the pieces that a text touches.
    burn_all = burn is not None and burn.whole
    texts = [o for o in all_timed if isinstance(o, effects.BURNED)] if burn is not None else []  # the texts and the shapes
    spans = [(_snap(o.start, fps), _snap(o.end, fps)) for o in timed + texts]  # the master ranges that must be encoded

    def burned(at: Optional[Fraction], frames: int) -> bool:
        """True for a piece that takes the burn: each piece with captions, else a piece that a text touches."""
        if burn_all:
            return True
        if at is None:
            return False  # an intro: no text is on it
        return bool(effects.touching(texts, at, at + Fraction(frames) / fps, fps))

    def timed_vf(at: Optional[Fraction], frames: int) -> Optional[str]:
        """The filter of the timed ops of a piece that starts at master time `at`. None: no such op is on it."""
        if at is None:
            return None  # the piece is not on the master's timeline (an intro)
        return effects.picture_filter(timed, at, at + Fraction(frames) / fps, fps, part_w, part_h)

    images = [o for o in all_timed if isinstance(o, effects.Image)]
    out_w, out_h = (info["w"], info["h"]) if pic is None else (pic.w, pic.h)

    def laid_on(at: Optional[Fraction], frames: int, out_n: int) -> List[Laid]:
        """The pictures (image ops) on a piece that shows `frames` frames of the master from `at`, and that is out_n
        frames long on the output. A picture keeps its master times, so in a faster piece it is on for a shorter time."""
        if at is None or frames < 1:
            return []  # an intro: no picture is on it
        per = Fraction(out_n, frames)  # the seconds of the piece for one second of the master
        found = []
        for o in effects.touching(images, at, at + Fraction(frames) / fps, fps):
            found.append(Laid(path=cached(o.media), x=round(o.box.x * out_w), y=round(o.box.y * out_h),
                              w=max(2, round(o.box.w * out_w)), h=max(2, round(o.box.h * out_h)), opacity=o.opacity,
                              t_in=float((_snap(o.start, fps) - at) * per), t_out=float((_snap(o.end, fps) - at) * per),
                              fade_in=effects.FADE_SEC if o.enter == "fade" else 0.0,
                              fade_out=effects.FADE_SEC if o.exit == "fade" else 0.0))
        return found

    joins: List[float] = []  # the output time of each place where one part of the concat list meets the next

    def joined() -> None:
        if out_frames[0] > 0:
            joins.append(float(Fraction(out_frames[0]) / fps))

    def enc(media, s, frames, vf, burn_it, laid=()):
        joined()
        p = os.path.join(work, f"p{stats['pieces']:04d}.mp4")
        stats["pieces"] += 1
        # The time of the piece on the output, for the burn. None: this piece takes no burn.
        jobs.append((media, s, frames, vf, p, Fraction(out_frames[0]) / fps if burn_it else None, tuple(laid)))
        out_frames[0] += frames
        lines.append(f"file '{p}'")
        stats["encoded_sec"] += frames / float(fps)

    def base_run(s: Fraction, e: Fraction) -> None:
        """A run of the base that no op changes: copy [k0, k1) between keyframes, encode the partial GOPs at the edges."""
        i0 = bisect.bisect_left(kfs, float(s) - 1e-4)
        k0 = kfs[i0] if i0 < len(kfs) else float(e)
        i1 = bisect.bisect_right(kfs, float(e) + 1e-4) - 1
        k1 = kfs[i1] if i1 >= 0 else float(s)
        if k1 <= k0:
            enc(base, float(s), int(round((e - s) * fps)), "null", False)
            return
        head = int(round((k0 - float(s)) * fps))
        tail = int(round((float(e) - k1) * fps))
        if head > 0:
            enc(base, float(s), head, "null", False)
        joined()
        lines.extend([f"file '{base_v}'", f"inpoint {k0:.6f}", f"outpoint {k1:.6f}"])
        stats["copied_sec"] += k1 - k0
        out_frames[0] += int(round((k1 - k0) * fps))
        if tail > 0:
            enc(base, k1, tail, "null", False)

    for clip in vtrack.find_clips():
        r = clip.source_range
        s, e = Fraction(_sec(r.start_time)).limit_denominator(1000000), Fraction(_sec(r.end_time_exclusive())).limit_denominator(1000000)
        m = clip.metadata.get("smartedit", {})
        media = clip.media_reference.target_url
        frames = int(round((e - s) * fps))
        # A clip of the base as it is has no "conform" in its metadata: compile_timeline writes that key only on an
        # intro and on a camera clip, which first take the shape of the base.
        on_base = media == base and "conform" not in m
        at = _master_start(m, on_base, s)
        if "out" in m:
            # A clip that does not play at rate 1 (a speed op, compile_timeline wrote its length "out" in frames). It
            # is encoded whole. Its picture filter works on the frames of the master, so each timed op stays on its
            # footage. Then setpts gives each frame its time on the edited video, and fps makes the frame rate even:
            # it drops frames of a faster part and repeats frames of a slower one.
            out_n = int(m["out"])
            if out_n < 1:
                continue  # a part so short and so fast that it has no frame on the edited video
            if pic is not None:
                shaped = "" if on_base else f"{_conform_vf(m, info)},"
                vf = shaped + _picture_vf(pic, fps, timed_vf(at, frames))
            else:
                look = timed_vf(at, frames)
                first = "null" if on_base else _conform_vf(m, info)
                vf = first if look is None else f"{first},{look}"
            enc(media, float(s), out_n, f"{vf},setpts=PTS*{out_n}/{frames},fps={fps.numerator}/{fps.denominator}", burned(at, frames),
                laid_on(at, frames, out_n))
            continue
        if pic is not None:
            # A clip of another shape (an intro, a camera) first takes the shape of the base, as it does with no plan.
            shaped = "" if on_base else f"{_conform_vf(m, info)},"
            enc(media, float(s), frames, shaped + _picture_vf(pic, fps, timed_vf(at, frames)), burned(at, frames), laid_on(at, frames, frames))
            continue
        if not on_base:
            look = timed_vf(at, frames)
            enc(media, float(s), frames, _conform_vf(m, info) if look is None else f"{_conform_vf(m, info)},{look}", burned(at, frames),
                laid_on(at, frames, frames))
            continue
        if burn_all:
            # Burned captions can be in any frame, so a base run is encoded whole, one time, and nothing is copied.
            look = timed_vf(at, frames)
            enc(base, float(s), frames, "null" if look is None else look, True, laid_on(at, frames, frames))
            continue
        # A base run with no picture plan and no captions: each part that a timed op touches is encoded with its
        # filter (and with the burn, when a text is on it), and each other part is copied as it always was.
        for a, b, touched in _runs(s, e, spans):
            if not touched:
                base_run(a, b)
                continue
            n = int(round((b - a) * fps))
            look = timed_vf(a, n)
            enc(base, float(a), n, "null" if look is None else look, burned(a, n), laid_on(a, n, n))

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        def made(m, s, n, vf, p, at, laid) -> List[str]:
            """Encode one piece, then decode it whole: its own check runs here, beside the pieces that still encode."""
            if at is None:  # this piece takes no burn
                _encode_piece(m, s, n, vf, info, p, level, None, None, laid)
            else:
                _encode_piece(m, s, n, vf, info, p, level, _burn_vf(at), work, laid)
            return [f"{os.path.basename(p)}: {e}" for e in window_errors(p, [(0.0, n / float(fps) + 1.0)])]

        def piece(m, s, n, vf, p, at, laid):
            return pool.submit(made, m, s, n, vf, p, at, laid)
        futures = [piece(*job) for job in jobs]
        piece_errors: List[str] = []
        try:
            for i, fut in enumerate(futures):
                piece_errors += fut.result()
                if (i + 1) % 10 == 0:
                    log(f"encoded {i + 1}/{len(jobs)} pieces")
                if progress:
                    progress(0.05 + 0.55 * (i + 1) / max(1, len(jobs)), f"Encoding the edited moments: {i + 1} of {len(jobs)}")
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)  # a stop or a fault: the pieces that wait do not start
            raise

    listing = os.path.join(work, "concat.txt")
    with open(listing, "w") as f:
        f.write("ffconcat version 1.0\n" + "\n".join(lines) + "\n")

    # Audio: decode each media once, cut/gain in numpy with 10 ms crossfades, encode once.
    pcm_cache: Dict[str, np.ndarray] = {}

    def pcm(media: str) -> np.ndarray:
        if media not in pcm_cache:
            raw = subprocess.check_output(["ffmpeg", "-hide_banner", "-loglevel", "error", *_media_input(media),
                                           "-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"])
            pcm_cache[media] = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)
        return pcm_cache[media]

    if progress:
        progress(0.62, "Reading the sound")
    xf = int(0.010 * SR)
    ramp = int(0.030 * SR)
    # The video is the master of time: each part of the sound has the length of the frames of its part of the video,
    # and a join keeps that length. At a join, the 10 ms of the source after the end of the part before (its tail)
    # fade out under the first 10 ms of the next part, which fade in. An earlier join laid the next part over the last
    # 10 ms of the part before, so the sound was 10 ms shorter than the picture for each join.
    pieces: List[np.ndarray] = []
    tails: List[np.ndarray] = []   # for each piece, the samples of its source after its end, xf long (silence where the source ends)
    for clip in atrack.find_clips():
        r = clip.source_range
        src = pcm(clip.media_reference.target_url)
        a = int(round(_sec(r.start_time) * SR))
        b = a + int(round(_sec(r.duration) * SR))
        seg = src[a:b].copy()
        if len(seg) < b - a:
            seg = np.vstack([seg, np.zeros((b - a - len(seg), 2), np.float32)])
        tail = src[b:b + xf]
        if len(tail) < xf:
            tail = np.vstack([tail, np.zeros((xf - len(tail), 2), np.float32)])
        tails.append(tail)
        g_db = clip.metadata.get("smartedit", {}).get("gain_db")
        if g_db is not None and len(seg):
            g = 10 ** (g_db / 20.0)
            env = np.full(len(seg), g, np.float32)
            n = min(ramp, len(seg) // 2)
            env[:n] = np.linspace(1.0, g, n)
            env[len(seg) - n:] = np.linspace(g, 1.0, n)
            seg *= env[:, None]
        if "out" in clip.metadata.get("smartedit", {}):
            # A part that does not play at rate 1: its sound gets the length that compile_timeline wrote, in samples.
            seg = _sound_at_rate(seg, int(clip.metadata["smartedit"]["out"]))
        pieces.append(seg)
    for tail, seg in zip(tails, pieces[1:]):
        n = min(xf, len(seg))
        if n > 0:
            w = np.linspace(0, 1, n, dtype=np.float32)[:, None]
            seg[:n] = tail[:n] * (1 - w) + seg[:n] * w  # the same samples on each side (two parts that touch) stay as they are
    out_pcm = np.vstack(pieces) if pieces else np.zeros((0, 2), np.float32)
    audio = os.path.join(work, "audio.m4a")
    if progress:
        progress(0.75, "Encoding the sound" + (" and the MP3" if mp3_path else ""))
    # The AAC of the video and the MP3 (when asked) come from the same mixed samples, at the same time: the MP3 of an
    # episode took 12 s more when it was made after the video, from the video's sound. The AAC is ffmpeg's own encoder:
    # AudioToolbox (aac_at) took half the time but pads the end by up to one AAC frame (17.3 ms of drift on a 5-minute
    # export against 0.3 ms), and the check of an export holds picture and sound to 40 ms. Its "fast" coder took 12.4 s
    # for the sound of an episode against 30.0 s for the default, with the same sample count.
    raw = out_pcm.astype(np.float32).tobytes()
    pcm_in = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-"]
    encodes = [pcm_in + ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "192k", audio]]
    if mp3_path:
        encodes.append(pcm_in + ["-c:a", "libmp3lame", "-b:a", "192k", mp3_path + ".part.mp3"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        for fut in [pool.submit(subprocess.run, cmd, input=raw, check=True) for cmd in encodes]:
            fut.result()
    if mp3_path:
        os.replace(mp3_path + ".part.mp3", mp3_path)
        stats["mp3"] = mp3_path

    if progress:
        progress(0.86, "Joining the pieces")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", listing,
                    "-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", out_path], check=True)
    stats["audio_sec"] = len(out_pcm) / SR
    stats["video_sec"] = float(Fraction(out_frames[0]) / fps)  # each frame of the output: the pieces and the copied runs

    # The check of the file. Each encoded piece was decoded whole as it was made. A copied run is the bytes of the base,
    # which decoded at the import. So a fault can be only where two parts meet: decode a window around each join and
    # at the end, not the whole file (on a 31-minute episode the whole decode took 289 s, proof/speed.json).
    windows = join_windows(joins, stats["video_sec"])
    join_errors: List[str] = []
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        futures = [pool.submit(window_errors, out_path, [w]) for w in windows]
        for i, fut in enumerate(futures):
            join_errors += fut.result()
            if progress:
                progress(0.88 + 0.10 * (i + 1) / max(1, len(futures)), f"Checking the joins: {i + 1} of {len(futures)}")
    stats["decode_errors"] = (piece_errors + join_errors)[:5]
    stats["checked"] = {"pieces": len(jobs), "joins": len(joins), "windows": len(windows),
                        "seconds": round(sum(b - a for a, b in windows) + stats["encoded_sec"], 3)}
    if own_tmp:
        shutil.rmtree(work, ignore_errors=True)
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compile", help="ops.json -> timeline.otio")
    c.add_argument("ops")
    c.add_argument("otio")
    r = sub.add_parser("render", help="timeline.otio -> out.mp4")
    r.add_argument("otio")
    r.add_argument("out")
    r.add_argument("--work", default=None, help="keep intermediate pieces here")
    a = sub.add_parser("apply", help="ops.json -> timeline.otio + out.mp4")
    a.add_argument("ops")
    a.add_argument("out")
    a.add_argument("--work", default=None)
    args = ap.parse_args()
    if args.cmd in ("compile", "apply"):
        el = parse_edit_list(json.load(open(args.ops)), base_dir=os.path.dirname(os.path.abspath(args.ops)))
        tl = compile_timeline(el)
        otio_path = args.otio if args.cmd == "compile" else os.path.splitext(args.out)[0] + ".otio"
        otio.adapters.write_to_file(tl, otio_path)
        print(f"timeline: {otio_path}")
        if args.cmd == "compile":
            return
    else:
        tl = otio.adapters.read_from_file(args.otio)
    stats = render(tl, args.out, work=args.work)
    print(json.dumps({"out": args.out, **stats}, indent=2))


if __name__ == "__main__":
    main()
