#!/usr/bin/env python3
"""
effects.py: the timed ops of a project. Each one has "start" and "end" in master seconds, and none is destructive.

  {"op": "zoom", "start", "end", "scale": 1.05..3.5, "x": 0..1, "y": 0..1, "ease": "smooth" | "cut", "note"}
      x and y: the point of the picture that the zoom goes to.
  {"op": "blur", "start", "end", "box", "strength": 0.1..1, "note"}        the box of the picture is blurred
  {"op": "highlight", "start", "end", "box", "dim": 0.1..0.95, "note"}     the picture outside the box is darker by dim
  {"op": "text", "start", "end", "text", "preset", "x", "y", "size", "color", "box", "align", "enter", "note"}
      a text on the output frame. x and y: the centre of the text. Its look is captions.TextLook.
A box is {"x", "y", "w", "h"}: its top left corner and its size, as parts of the picture (after the crop).

One owner for each decision:
  parse            checks each field of a timed op one time. smartedit.parse_op calls it, and nothing else reads a stored op.
  picture_filter   the one ffmpeg filter of the zooms, blurs and highlights of a piece of the render.

This module imports nothing from smartedit or studio_mcp, so both can import it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import ClassVar, Dict, List, Optional, Sequence, Tuple, Union

import captions

KINDS = ("zoom", "text", "blur", "highlight", "speed", "image", "shape")
SHAPES = ("rect", "ellipse", "arrow", "line")
STROKE = (2, 40)              # of a shape: the width of its outline, in pixels on a frame 1080 wide
OPACITY = (0.1, 1.0)          # of a picture on the video
RATE = (0.25, 10.0)           # of a speed op: 2 plays its range in half the time
SILENT_OVER = 4.0             # a part that plays faster than this has no sound
MIN_SEC = 0.2                 # the shortest timed op
SCALE = (1.05, 3.5)           # of a zoom
EASES = ("smooth", "cut")
STRENGTH = (0.1, 1.0)         # of a blur
DIM = (0.1, 0.95)             # of a highlight
MIN_BOX = 0.02                # the smallest side of a box, as a part of the picture
MAX_TEXT, MAX_LINES = 200, 3  # of a text: characters and lines
ENTERS = ("none", "fade")
FADE_SEC = 0.25               # the fade in and the fade out of a text with enter "fade"
STORE_KEYS = ("op", "id", "added")  # what the project store writes on each op; these are not fields of the op


class EffectError(ValueError):
    """A timed op that cannot be used. Its sentence names the limits. smartedit.parse_op gives it as an OpsError."""


@dataclass(frozen=True)
class Box:
    """A rectangle of the picture: its top left corner (x, y) and its size (w, h), as parts of the picture."""
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class Zoom:
    """Inside [start, end) the picture shows the part of size 1/scale around the point (x, y)."""
    start: float
    end: float
    scale: float
    x: float
    y: float
    ease: str
    note: str
    op: ClassVar[str] = "zoom"


@dataclass(frozen=True)
class Blur:
    """Inside [start, end) the box of the picture is blurred."""
    start: float
    end: float
    box: Box
    strength: float
    note: str
    op: ClassVar[str] = "blur"


@dataclass(frozen=True)
class Highlight:
    """Inside [start, end) the picture outside the box is darker by dim, and the box is as before."""
    start: float
    end: float
    box: Box
    dim: float
    note: str
    op: ClassVar[str] = "highlight"


@dataclass(frozen=True)
class Text:
    """Inside [start, end) the text is on the output frame with its look. It is drawn after the picture filter."""
    start: float
    end: float
    text: str
    preset: str
    look: captions.TextLook
    enter: str
    note: str
    op: ClassVar[str] = "text"


@dataclass(frozen=True)
class Speed:
    """The master range [start, end) plays at `rate`: 2 is twice as fast (half as long), and 0.5 is half as fast.
    The sound follows with its pitch kept, and over SILENT_OVER that part has no sound."""
    start: float
    end: float
    rate: float
    note: str
    op: ClassVar[str] = "speed"


@dataclass(frozen=True)
class Image:
    """Inside [start, end) a picture file is on the output frame, in its box (parts of the output frame), over the
    video and after the zoom. opacity 1 hides the video under it. enter and exit: "fade" is FADE_SEC in or out."""
    media: str
    start: float
    end: float
    box: Box
    opacity: float
    enter: str
    exit: str
    note: str
    op: ClassVar[str] = "image"


@dataclass(frozen=True)
class Shape:
    """Inside [start, end) a shape is on the output frame, in its box (parts of the output frame): a rect or an
    ellipse that fills the box, or an arrow or a line from its top left corner to its bottom right corner (flip: from
    the bottom left to the top right). color is its outline, fill its inside (None: no fill; an arrow and a line have
    no inside). stroke is the width of the outline, in pixels on a frame 1080 wide."""
    kind: str
    start: float
    end: float
    box: Box
    color: str
    fill: Optional[str]
    stroke: float
    flip: bool
    enter: str
    exit: str
    note: str
    op: ClassVar[str] = "shape"


Timed = Union[Zoom, Blur, Highlight, Text, Speed, Image, Shape]
BURNED = (Text, Shape)   # the timed ops that libass draws, in the one ASS text of a render
BURNED_KINDS = ("text", "shape")
FIELDS: Dict[str, Tuple[str, ...]] = {
    "shape": ("kind", "start", "end", "box", "color", "fill", "stroke", "flip", "enter", "exit", "note"),
    "image": ("media", "start", "end", "box", "opacity", "enter", "exit", "note"),
    "speed": ("start", "end", "rate", "note"),
    "zoom": ("start", "end", "scale", "x", "y", "ease", "note"),
    "blur": ("start", "end", "box", "strength", "note"),
    "highlight": ("start", "end", "box", "dim", "note"),
    "text": ("start", "end", "text", "preset", *captions.TEXT_LOOK_FIELDS, "enter", "note"),
}


# ---------------------------------------------------------------- parse (one time, here)

def _number(o: Dict[str, object], key: str, where: str) -> float:
    v = o[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise EffectError(f"{where}: {o['op']} '{key}' must be a number, got {v!r}")
    return float(v)


def _between(o: Dict[str, object], key: str, limits: Tuple[float, float], where: str, unit: str) -> float:
    v = _number(o, key, where)
    if not limits[0] <= v <= limits[1]:
        raise EffectError(f"{where}: {o['op']} '{key}' must be from {limits[0]:g} to {limits[1]:g}{unit}, got {v:g}")
    return v


def _one_of(o: Dict[str, object], key: str, known: Tuple[str, ...], where: str) -> str:
    v = o[key]
    if v not in known:
        raise EffectError(f"{where}: {o['op']} '{key}' must be one of {', '.join(known)}, got {v!r}")
    return str(v)


def _range(o: Dict[str, object], where: str) -> Tuple[float, float]:
    start, end = _number(o, "start", where), _number(o, "end", where)
    if not 0 <= start < end:
        raise EffectError(f"{where}: {o['op']} needs 0 <= start < end, got {start:g}..{end:g}")
    if end - start < MIN_SEC - 1e-9:
        raise EffectError(f"{where}: a {o['op']} must be {MIN_SEC:g} s long or more, got {end - start:.3f} s; give a later end")
    return start, end


def _box(o: Dict[str, object], where: str) -> Box:
    raw = o["box"]
    if not isinstance(raw, dict):
        raise EffectError(f"{where}: {o['op']} 'box' must be {{'x', 'y', 'w', 'h'}}, each a part of the picture from 0 to 1, got {raw!r}")
    for key in ("x", "y", "w", "h"):
        if key not in raw:
            raise EffectError(f"{where}: the box of a {o['op']} needs '{key}'")
    extra = sorted(set(raw) - {"x", "y", "w", "h"})
    if extra:
        raise EffectError(f"{where}: the box of a {o['op']} has an unknown field {extra}; known: x, y, w, h")
    x, y, w, h = (_number({"op": f"{o['op']} box", **raw}, key, where) for key in ("x", "y", "w", "h"))
    if w < MIN_BOX or h < MIN_BOX:
        raise EffectError(f"{where}: the box of a {o['op']} must be at least {MIN_BOX} of the picture on each side, got {w:g} x {h:g}")
    if x < 0 or y < 0 or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
        raise EffectError(f"{where}: the box x {x:g}, y {y:g}, w {w:g}, h {h:g} leaves the picture; keep x + w and y + h at 1 or less, and x and y at 0 or more")
    return Box(x=x, y=y, w=w, h=h)


def parse(o: Dict[str, object], where: str) -> Timed:
    """The one parser of a timed op: a dict of a kind of KINDS with each field of FIELDS and no other becomes its
    typed value. A missing, unknown or bad field is an EffectError that starts with `where` and names the limits."""
    kind = o["op"]
    if kind not in KINDS:
        raise EffectError(f"{where}: {kind!r} is not a timed op; known: {', '.join(KINDS)}")
    fields = FIELDS[str(kind)]
    for key in fields:
        if key not in o:
            raise EffectError(f"{where}: {kind} needs '{key}'")
    extra = sorted(set(o) - set(fields) - set(STORE_KEYS))
    if extra:
        raise EffectError(f"{where}: {kind} has an unknown field {extra}; known: {', '.join(fields)}")
    if not isinstance(o["note"], str):
        raise EffectError(f"{where}: {kind} 'note' must be text, got {o['note']!r}")
    start, end = _range(o, where)
    note = o["note"]
    if kind == "shape":
        if not isinstance(o["flip"], bool):
            raise EffectError(f"{where}: shape 'flip' must be true or false, got {o['flip']!r}")
        try:
            color = captions._colour(o["color"], "color", where, "shape")
            fill = captions._colour(o["fill"], "fill", where, "shape") if o["fill"] is not None else None  # null: no fill
        except captions.CaptionError as exc:
            raise EffectError(str(exc)) from None
        return Shape(kind=_one_of(o, "kind", SHAPES, where), start=start, end=end, box=_box(o, where), color=color, fill=fill,
                     stroke=_between(o, "stroke", STROKE, where, ""), flip=o["flip"], enter=_one_of(o, "enter", ENTERS, where),
                     exit=_one_of(o, "exit", ENTERS, where), note=note)
    if kind == "image":
        if not isinstance(o["media"], str) or not o["media"]:
            raise EffectError(f"{where}: image 'media' must name a picture file, got {o['media']!r}")
        return Image(media=o["media"], start=start, end=end, box=_box(o, where), opacity=_between(o, "opacity", OPACITY, where, ""),
                     enter=_one_of(o, "enter", ENTERS, where), exit=_one_of(o, "exit", ENTERS, where), note=note)
    if kind == "speed":
        rate = _between(o, "rate", RATE, where, "")
        if rate == 1:
            raise EffectError(f"{where}: a speed 'rate' of 1 changes nothing; give a rate from {RATE[0]:g} to {RATE[1]:g} that is not 1, "
                              f"for example 2 for twice as fast")
        return Speed(start=start, end=end, rate=rate, note=note)
    if kind == "zoom":
        return Zoom(start=start, end=end, scale=_between(o, "scale", SCALE, where, ""), x=_between(o, "x", (0, 1), where, " of the picture"),
                    y=_between(o, "y", (0, 1), where, " of the picture"), ease=_one_of(o, "ease", EASES, where), note=note)
    if kind == "blur":
        return Blur(start=start, end=end, box=_box(o, where), strength=_between(o, "strength", STRENGTH, where, ""), note=note)
    if kind == "highlight":
        return Highlight(start=start, end=end, box=_box(o, where), dim=_between(o, "dim", DIM, where, ""), note=note)
    text = o["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise EffectError(f"{where}: text 'text' must be 1 to {MAX_TEXT} characters that a person can read, got {text!r:.60}")
    if len(text.split("\n")) > MAX_LINES:
        raise EffectError(f"{where}: a text has at most {MAX_LINES} lines, got {len(text.split(chr(10)))}; make it shorter or add a second text")
    try:
        preset = captions.text_preset_of(o["preset"], where).preset_id
        look = captions.parse_text_look(o, where)
    except captions.CaptionError as exc:
        # The same refusal, as the one type that a reader of parse catches. Its sentence stays whole.
        raise EffectError(str(exc)) from None
    return Text(start=start, end=end, text=text, preset=preset, look=look, enter=_one_of(o, "enter", ENTERS, where), note=note)


def stored(op: Timed) -> Dict[str, object]:
    """A timed op as the project stores it and as the page reads it: each field present, as parse read it."""
    if isinstance(op, Speed):
        return {"op": "speed", "start": op.start, "end": op.end, "rate": op.rate, "note": op.note}
    if isinstance(op, Shape):
        return {"op": "shape", "kind": op.kind, "start": op.start, "end": op.end,
                "box": {"x": op.box.x, "y": op.box.y, "w": op.box.w, "h": op.box.h}, "color": op.color, "fill": op.fill,
                "stroke": op.stroke, "flip": op.flip, "enter": op.enter, "exit": op.exit, "note": op.note}
    if isinstance(op, Image):
        return {"op": "image", "media": op.media, "start": op.start, "end": op.end,
                "box": {"x": op.box.x, "y": op.box.y, "w": op.box.w, "h": op.box.h}, "opacity": op.opacity, "enter": op.enter,
                "exit": op.exit, "note": op.note}
    if isinstance(op, Zoom):
        return {"op": "zoom", "start": op.start, "end": op.end, "scale": op.scale, "x": op.x, "y": op.y, "ease": op.ease, "note": op.note}
    if isinstance(op, Text):
        return {"op": "text", "start": op.start, "end": op.end, "text": op.text, "preset": op.preset, **op.look.to_dict(),
                "enter": op.enter, "note": op.note}
    box = {"x": op.box.x, "y": op.box.y, "w": op.box.w, "h": op.box.h}
    if isinstance(op, Blur):
        return {"op": "blur", "start": op.start, "end": op.end, "box": box, "strength": op.strength, "note": op.note}
    return {"op": "highlight", "start": op.start, "end": op.end, "box": box, "dim": op.dim, "note": op.note}


# ---------------------------------------------------------------- the time map of the edited video (one owner)

@dataclass(frozen=True)
class Segment:
    """One kept part of the master, [start, end) in master seconds, that plays at `rate` on the edited video. Its
    length on the edited video is (end - start) / rate."""
    start: float
    end: float
    rate: float


def intervals_minus(span, holes):
    """The parts of span (a, b) that no hole covers, in order."""
    s0, e0 = span
    out, cur = [], s0
    for hs, he in sorted(holes):
        if he <= cur or hs >= e0:
            continue
        if hs > cur:
            out.append((cur, hs))
        cur = max(cur, he)
    if cur < e0:
        out.append((cur, e0))
    return out


def time_map(duration, cuts, speeds: Sequence[Speed], fps: Optional[Fraction] = None) -> List[Segment]:
    """The segments of the edited video, in order: this is the one owner of the time of the edited video. A cut
    (start, end in master seconds, as the reader removes it) leaves a hole between two segments. A speed op gives the
    segments in its range a rate other than 1. Speed ops do not overlap. Each reader of edited time takes it from
    here: the render plan, the captions, the texts, the frame of a last render, and the editor state.
    fps: the frame rate of a render. Then the edges of a speed range are on frames, and the rate of each of its
    segments is the one that its whole count of frames makes ((end - start) * fps / frames), so the map is the
    render to the frame. With no fps the map has the rates as the ops give them."""
    def edge(t):
        if fps is None:
            return t
        return Fraction(round(t * fps)) / fps  # the frame of a master time, as smartedit._snap

    ranges = [(edge(sp.start), edge(sp.end), sp.rate) for sp in speeds]
    out: List[Segment] = []
    for a, b in intervals_minus((0 * duration, duration), cuts):
        marks = sorted({a, b} | {x for s0, e0, _ in ranges for x in (s0, e0) if a < x < b})
        for p, q in zip(marks, marks[1:]):
            rate = 1
            for s0, e0, r in ranges:
                if s0 <= p and q <= e0:
                    rate = r
            if fps is not None and rate != 1:
                frames = max(1, round((q - p) * fps / Fraction(str(rate))))
                rate = (q - p) * fps / frames
            out.append(Segment(start=p, end=q, rate=rate))
    return out


def edited_duration(segments: Sequence[Segment]):
    """The length of the edited video."""
    return sum(((g.end - g.start) / g.rate for g in segments), 0 * segments[0].start if segments else 0.0)


def to_edited(segments: Sequence[Segment], t):
    """The time on the edited video of the master time t. A master time inside a cut is the moment where the cut is,
    and a time after the last segment is the end of the edited video."""
    at = 0 * t
    for g in segments:
        if t >= g.end:
            at += (g.end - g.start) / g.rate
        elif t > g.start:
            return at + (t - g.start) / g.rate
        else:
            return at
    return at


def to_master(segments: Sequence[Segment], t):
    """The master time of the time t on the edited video. None for a time after the end of the edited video."""
    for g in segments:
        length = (g.end - g.start) / g.rate
        if t < length:
            return g.start + t * g.rate
        t -= length
    return None


# ---------------------------------------------------------------- the picture filter of a piece of the render

RAMP_SEC = 0.4   # an ease "smooth" goes to the scale in this time and back in this time, or in a third of a shorter zoom


def frame_of(t: float, fps: Fraction) -> int:
    """The frame of a master time: the same rounding as smartedit._snap, so an op starts on the frame that a cut uses."""
    return round(t * fps)


def touching(ops: Sequence[Timed], start: Fraction, end: Fraction, fps: Fraction) -> List[Timed]:
    """The ops that have a frame in the master range [start, end), in their order."""
    a, b = round(start * fps), round(end * fps)
    return [o for o in ops if frame_of(o.start, fps) < b and frame_of(o.end, fps) > a]


def _zoom_filter(zooms: Sequence[Zoom], first: int, fps: Fraction) -> str:
    """The zooms of a piece whose frame 0 is master frame `first`, as one `perspective` filter with eval=frame: for
    each frame it takes the part of the picture that shows and gives it the size of the picture, with sub-pixel
    places, so a smooth zoom does not shake. Its variable `on` counts the frames of the piece from 1. With no zoom on
    a frame the part is the whole picture, and the filter gives the frame as it was. Zooms do not overlap, so the
    scale and the point of a frame are sums in which one term at most is not 0."""
    n = "(on-1)"
    gains, xs, ys = [], [], []
    for z in zooms:
        a, b = frame_of(z.start, fps) - first, frame_of(z.end, fps) - first
        live = f"gte({n},{a})*lt({n},{b})"
        if z.ease == "cut":
            ramp = live
        else:
            r = max(1, round(min(RAMP_SEC, (z.end - z.start) / 3) * fps))
            u, v = f"clip(({n}-{a})/{r},0,1)", f"clip(({b}-{n})/{r},0,1)"
            ramp = f"{u}*{u}*(3-2*{u})*{v}*{v}*(3-2*{v})"  # smoothstep in, and smoothstep out
        gains.append(f"{z.scale - 1:.6f}*{ramp}")
        xs.append(f"{z.x:.6f}*{live}")
        ys.append(f"{z.y:.6f}*{live}")
    scale, cx, cy = f"(1+{'+'.join(gains)})", f"({'+'.join(xs)})", f"({'+'.join(ys)})"
    # The part is W/scale x H/scale around the point, moved inside the picture when the point is near an edge.
    left, top = f"clip({cx}*W-W/(2*{scale}),0,W-W/{scale})", f"clip({cy}*H-H/(2*{scale}),0,H-H/{scale})"
    right, bottom = f"({left}+W/{scale})", f"({top}+H/{scale})"
    return (f"perspective=x0='{left}':y0='{top}':x1='{right}':y1='{top}':x2='{left}':y2='{bottom}':x3='{right}':y3='{bottom}'"
            f":interpolation=cubic:sense=source:eval=frame")


BLUR_PART = 0.04      # the sigma of a blur of strength 1, as a part of the short side of the picture
BLUR_BOX_PART = 0.4   # and as a part of the short side of its box. The larger of the two is used, so a large text in a large box goes too


def _live(op: Timed, first: int, fps: Fraction) -> str:
    """An `enable` expression that is true on the frames of the piece that are in the range of the op. t is the time
    of a frame of the piece, and each edge stands half a frame before its frame, so a rounded time cannot miss it."""
    a, b = frame_of(op.start, fps) - first, frame_of(op.end, fps) - first
    return f"gte(t,{float((a - Fraction(1, 2)) / fps):.6f})*lt(t,{float((b - Fraction(1, 2)) / fps):.6f})"


def _box_crop(box: Box) -> str:
    """The crop filter that takes a box out of the picture, on even pixels (a 4:2:0 picture needs them)."""
    return (f"crop=w='max(2,2*floor(iw*{box.w:.6f}/2))':h='max(2,2*floor(ih*{box.h:.6f}/2))'"
            f":x='2*floor(iw*{box.x:.6f}/2)':y='2*floor(ih*{box.y:.6f}/2)'")


def _box_place(box: Box) -> str:
    """The x and y of an overlay filter that puts a box back where _box_crop took it."""
    return f"x='2*floor(main_w*{box.x:.6f}/2)':y='2*floor(main_h*{box.y:.6f}/2)'"


def _blur_filter(i: int, blur: Blur, first: int, fps: Fraction, w: int, h: int) -> str:
    """One blur: the box is taken out of the picture, blurred (gblur, which reads only the pixels of the box), and put
    back in the range of the op."""
    sigma = blur.strength * max(BLUR_PART * min(w, h), BLUR_BOX_PART * min(blur.box.w * w, blur.box.h * h))
    live = _live(blur, first, fps)
    return (f"split[fxb{i}a][fxb{i}b];[fxb{i}b]{_box_crop(blur.box)},gblur=sigma={sigma:.2f}:steps=2:enable='{live}'[fxb{i}c];"
            f"[fxb{i}a][fxb{i}c]overlay={_box_place(blur.box)}:enable='{live}'")


def _highlight_filter(lights: Sequence[Highlight], first: int, fps: Fraction) -> str:
    """The highlights of a piece: one copy of the picture goes dark, and the box of each highlight is put on it from
    the picture as it was. Between two edges of the ranges the set of highlights that are on does not change, so each
    such span has one lutyuv filter that is on only there, with the largest dim of that set: the picture goes dark
    one time, also when two highlights are on. Y goes to black (16) and U and V to no colour (128) by the same part."""
    edges = sorted({frame_of(t, fps) - first for o in lights for t in (o.start, o.end)})
    dark: List[str] = []
    for a, b in zip(edges, edges[1:]):
        on = [o.dim for o in lights if frame_of(o.start, fps) - first <= a and frame_of(o.end, fps) - first >= b]
        if not on:
            continue  # a gap between two highlights: nothing is dim there
        keep = 1 - max(on)
        span = f"gte(t,{float((a - Fraction(1, 2)) / fps):.6f})*lt(t,{float((b - Fraction(1, 2)) / fps):.6f})"
        dark.append(f"lutyuv=y='(val-16)*{keep:.4f}+16':u='(val-128)*{keep:.4f}+128':v='(val-128)*{keep:.4f}+128':enable='{span}'")
    graph = f"split={len(lights) + 1}[fxhd]{''.join(f'[fxhl{i}]' for i in range(len(lights)))};[fxhd]{','.join(dark)}[fxh0]"
    for i, o in enumerate(lights):
        graph += f";[fxhl{i}]{_box_crop(o.box)}[fxhc{i}];[fxh{i}][fxhc{i}]overlay={_box_place(o.box)}:enable='{_live(o, first, fps)}'"
        if i + 1 < len(lights):
            graph += f"[fxh{i + 1}]"
    return graph


def picture_filter(ops: Sequence[Timed], start: Fraction, end: Fraction, fps: Fraction, w: int, h: int) -> Optional[str]:
    """The one filter of the zooms, blurs and highlights of a piece of the render: a chain with one input and one
    output, for the picture after the crop and before it goes on the canvas. The piece shows the master range
    [start, end), its frame 0 is the frame of `start`, and its picture is w x h pixels. None when no such op touches
    the piece: the caller then adds no filter. A text is not in this filter: it is burned after the picture."""
    here = touching([o for o in ops if isinstance(o, (Zoom, Blur, Highlight))], start, end, fps)
    if not here:
        return None
    first = round(start * fps)
    chain = [_blur_filter(i, o, first, fps, w, h) for i, o in enumerate(o for o in here if isinstance(o, Blur))]
    lights = [o for o in here if isinstance(o, Highlight)]
    if lights:
        chain.append(_highlight_filter(lights, first, fps))  # after the blurs: a highlight can show a blurred part
    zooms = [o for o in here if isinstance(o, Zoom)]
    if zooms:
        chain.append(_zoom_filter(zooms, first, fps))  # last: a blur and a highlight are on the picture, so they move with the zoom
    return ",".join(chain)
