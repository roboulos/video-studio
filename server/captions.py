#!/usr/bin/env python3
"""
captions.py: the subtitles of a project. One owner for each decision:

  caption_blocks   groups the words into caption blocks. The page, the caption file and the burned export all read
                   its result, and no other code groups words into captions.
  parse_style      checks each field of a subtitle style one time. The op, the presets and the tools all go through it.
  PRESETS          the 6 looks of our own, built from the style type.

This module imports nothing from smartedit or studio_mcp, so both can import it.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, replace
from typing import Callable, ClassVar, Dict, List, Optional, Sequence, Tuple

GROUPINGS = ("chunked", "single_word")
LINES = (1, 2, 3)
PAUSE_SEC = 0.6               # a silence this long ends a block
# Words that a person says alone as a reply. With a capital after a word with no sentence end, each starts a new utterance.
REPLIES = frozenset({"yeah", "yes", "yep", "no", "nope", "okay", "ok", "right", "sure", "exactly", "totally", "true", "wow", "oh", "mhm"})
SPEAKER_PAUSE_SEC = 0.3      # a speaker change ends a block with a silence this long (or a sentence end)
SENTENCE_ENDS = (".", "?", "!")


class CaptionError(ValueError):
    """A subtitle value that cannot be used. Its sentence names the limits. smartedit.parse_op gives it as an OpsError."""


# ---------------------------------------------------------------- the style and the op (parsed once, here)

TEXT_CASES = ("as_spoken", "upper")
FONT_SIZE = (40, 200)         # pixels on a frame 1080 wide; a reader scales it with the output width
AUTO_Y = 0.88                 # the automatic position: centred, with its lower edge 12 % above the lower edge of the frame
STYLE_FIELDS = ("font_size", "position", "text_case", "color", "outline", "box", "word_highlight", "highlight_color",
                "grouping", "lines")


@dataclass(frozen=True)
class CaptionStyle:
    """The look of the subtitles. position None is automatic (see AUTO_Y); a position is the centre of the caption,
    as parts of the frame. outline and box are a colour or None (no outline, no box)."""
    font_size: float
    position: Optional[Tuple[float, float]]
    text_case: str
    color: str
    outline: Optional[str]
    box: Optional[str]
    word_highlight: bool
    highlight_color: str
    grouping: str
    lines: int

    def to_dict(self) -> Dict[str, object]:
        """The style as an op stores it and as the page reads it: each field present."""
        if self.position is None:
            position: Optional[Dict[str, float]] = None
        else:
            position = {"x": self.position[0], "y": self.position[1]}
        return {"font_size": self.font_size, "position": position, "text_case": self.text_case, "color": self.color,
                "outline": self.outline, "box": self.box, "word_highlight": self.word_highlight,
                "highlight_color": self.highlight_color, "grouping": self.grouping, "lines": self.lines}


@dataclass(frozen=True)
class Subtitles:
    """The subtitles of the project: on or off, the preset that the style started from, and the style. The latest
    one wins. The page draws it, and start_render burns it when it is on."""
    on: bool
    preset: str
    style: CaptionStyle
    note: str
    hide_fillers: bool = True   # no caption shows a filler word ("um", "uh"), also one that stays in the sound
    op: ClassVar[str] = "subtitles"


def _is_number(v: object) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _colour(v: object, key: str, where: str, what: str = "subtitles") -> str:
    """A colour as #rrggbb in small letters. what: the op that holds it, for the sentence of the refusal."""
    if not isinstance(v, str) or len(v) != 7 or v[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in v[1:]):
        raise CaptionError(f"{where}: {what} '{key}' must be a colour as #rrggbb, for example #ffffff, got {v!r}")
    return v.lower()


def _position(v: object, where: str) -> Optional[Tuple[float, float]]:
    if v is None:
        return None  # the declared value for the automatic position
    if not isinstance(v, dict):
        raise CaptionError(f"{where}: subtitles 'position' must be {{'x', 'y'}}, each from 0 to 1, or null for automatic, got {v!r}")
    for key in ("x", "y"):
        if key not in v:
            raise CaptionError(f"{where}: subtitles position needs '{key}', from 0 to 1")
        if not _is_number(v[key]) or not 0 <= v[key] <= 1:
            raise CaptionError(f"{where}: subtitles position '{key}' must be a number from 0 to 1, got {v[key]!r}")
    if set(v) != {"x", "y"}:
        raise CaptionError(f"{where}: subtitles position has an unknown field {sorted(set(v) - {'x', 'y'})}; known: x, y")
    return float(v["x"]), float(v["y"])


def parse_style(o: object, where: str) -> CaptionStyle:
    """The one parser of a subtitle style: a dict with each field of STYLE_FIELDS and no other becomes a CaptionStyle.
    A missing, unknown or bad field is a CaptionError that starts with `where` and names the limits."""
    if not isinstance(o, dict):
        raise CaptionError(f"{where}: subtitles 'style' must hold the fields {', '.join(STYLE_FIELDS)}, got {o!r}")
    for key in STYLE_FIELDS:
        if key not in o:
            raise CaptionError(f"{where}: subtitles style needs '{key}'")
    extra = sorted(set(o) - set(STYLE_FIELDS))
    if extra:
        raise CaptionError(f"{where}: subtitles style has an unknown field {extra}; known: {', '.join(STYLE_FIELDS)}")
    size = o["font_size"]
    if not _is_number(size) or not FONT_SIZE[0] <= size <= FONT_SIZE[1]:
        raise CaptionError(f"{where}: subtitles 'font_size' must be a number from {FONT_SIZE[0]} to {FONT_SIZE[1]}, got {size!r}")
    if o["text_case"] not in TEXT_CASES:
        raise CaptionError(f"{where}: subtitles 'text_case' must be one of {', '.join(TEXT_CASES)}, got {o['text_case']!r}")
    outline = _colour(o["outline"], "outline", where) if o["outline"] is not None else None  # null: no outline
    box = _colour(o["box"], "box", where) if o["box"] is not None else None                  # null: no box
    if not isinstance(o["word_highlight"], bool):
        raise CaptionError(f"{where}: subtitles 'word_highlight' must be true or false, got {o['word_highlight']!r}")
    if o["grouping"] not in GROUPINGS:
        raise CaptionError(f"{where}: subtitles 'grouping' must be one of {', '.join(GROUPINGS)}, got {o['grouping']!r}")
    if isinstance(o["lines"], bool) or o["lines"] not in LINES:
        raise CaptionError(f"{where}: subtitles 'lines' must be 1, 2 or 3, got {o['lines']!r}")
    return CaptionStyle(font_size=int(size) if float(size).is_integer() else float(size), position=_position(o["position"], where),
                        text_case=o["text_case"], color=_colour(o["color"], "color", where), outline=outline, box=box,
                        word_highlight=o["word_highlight"], highlight_color=_colour(o["highlight_color"], "highlight_color", where),
                        grouping=o["grouping"], lines=int(o["lines"]))


def parse_subtitles(o: Dict[str, object], where: str) -> Subtitles:
    """The op {"op": "subtitles", "on", "preset", "style", "hide_fillers", "note"} as its typed value.
    smartedit.parse_op calls it. An op that was stored before the field hide_fillers existed has none: it hides the
    fillers, which is the declared default."""
    for key in ("on", "preset", "style", "note"):
        if key not in o:
            raise CaptionError(f"{where}: subtitles needs '{key}'")
    if not isinstance(o["on"], bool):
        raise CaptionError(f"{where}: subtitles 'on' must be true or false, got {o['on']!r}")
    if not isinstance(o["note"], str):
        raise CaptionError(f"{where}: subtitles 'note' must be text, got {o['note']!r}")
    if "hide_fillers" in o:
        if not isinstance(o["hide_fillers"], bool):
            raise CaptionError(f"{where}: subtitles 'hide_fillers' must be true or false, got {o['hide_fillers']!r}")
        hide = o["hide_fillers"]
    else:
        hide = True  # an op from before this field: the declared default
    return Subtitles(on=o["on"], preset=preset_of(o["preset"], where).preset_id, style=parse_style(o["style"], where), note=o["note"],
                     hide_fillers=hide)


# ---------------------------------------------------------------- presets of our own

@dataclass(frozen=True)
class Preset:
    preset_id: str
    name: str
    style: CaptionStyle


_BASE = CaptionStyle(font_size=64, position=None, text_case="as_spoken", color="#ffffff", outline="#111111", box=None,
                     word_highlight=False, highlight_color="#ffd23f", grouping="chunked", lines=2)

PRESETS: Tuple[Preset, ...] = (
    Preset("plain", "Plain", _BASE),
    Preset("boxed", "Boxed", replace(_BASE, outline=None, box="#111111")),
    Preset("bold-caps", "Bold caps", replace(_BASE, text_case="upper", outline="#000000")),
    Preset("spoken-word", "Spoken word", replace(_BASE, word_highlight=True)),
    Preset("one-word", "One word", replace(_BASE, grouping="single_word", font_size=120, lines=1)),
    Preset("soft", "Soft", replace(_BASE, color="#f5f1e8", outline=None, box="#2b2b2b")),
)
DEFAULT_PRESET = "plain"


def preset_of(preset_id: object, where: str) -> Preset:
    for p in PRESETS:
        if p.preset_id == preset_id:
            return p
    raise CaptionError(f"{where}: unknown preset {preset_id!r}; known: {', '.join(p.preset_id for p in PRESETS)}")


# ---------------------------------------------------------------- a text on the picture: its look and its presets

TEXT_SIZE = (24, 300)         # pixels on a frame 1080 wide, as font_size of the subtitles
ALIGNS = ("left", "center", "right")
TEXT_LOOK_FIELDS = ("x", "y", "size", "color", "box", "align")


@dataclass(frozen=True)
class TextLook:
    """The look of a text on the picture (the op "text" of effects.py). x and y are the centre of the text, as parts
    of the output frame. size is in pixels on a frame 1080 wide. box is a colour behind the text, or None: the text
    then has a thin dark outline, so that it reads on a bright picture. align is how the lines of the text stand."""
    x: float
    y: float
    size: float
    color: str
    box: Optional[str]
    align: str

    def to_dict(self) -> Dict[str, object]:
        """The look as a text op stores its fields and as list_text_presets answers it: each field present."""
        return {"x": self.x, "y": self.y, "size": self.size, "color": self.color, "box": self.box, "align": self.align}


def parse_text_look(o: Dict[str, object], where: str) -> TextLook:
    """The one parser of the look of a text: the fields TEXT_LOOK_FIELDS of `o` (a text op, which holds other fields
    also) become a TextLook. A missing or bad field is a CaptionError that starts with `where` and names the limits."""
    for key in TEXT_LOOK_FIELDS:
        if key not in o:
            raise CaptionError(f"{where}: text needs '{key}'")
    for key in ("x", "y"):
        if not _is_number(o[key]) or not 0 <= o[key] <= 1:  # type: ignore[operator]
            raise CaptionError(f"{where}: text '{key}' must be a number from 0 to 1 (a part of the frame), got {o[key]!r}")
    size = o["size"]
    if not _is_number(size) or not TEXT_SIZE[0] <= size <= TEXT_SIZE[1]:  # type: ignore[operator]
        raise CaptionError(f"{where}: text 'size' must be a number from {TEXT_SIZE[0]} to {TEXT_SIZE[1]}, got {size!r}")
    box = _colour(o["box"], "box", where, "text") if o["box"] is not None else None  # null: no box
    if o["align"] not in ALIGNS:
        raise CaptionError(f"{where}: text 'align' must be one of {', '.join(ALIGNS)}, got {o['align']!r}")
    return TextLook(x=float(o["x"]), y=float(o["y"]), size=int(size) if float(size).is_integer() else float(size),  # type: ignore[arg-type]
                    color=_colour(o["color"], "color", where, "text"), box=box, align=str(o["align"]))


@dataclass(frozen=True)
class TextPreset:
    preset_id: str
    name: str
    style: TextLook


_TEXT_BASE = TextLook(x=0.5, y=0.5, size=96, color="#ffffff", box=None, align="center")

TEXT_PRESETS: Tuple[TextPreset, ...] = (
    TextPreset("title", "Title", replace(_TEXT_BASE, y=0.2)),
    TextPreset("lower-third", "Lower third", replace(_TEXT_BASE, x=0.36, y=0.8, size=56, color="#f5f1e8", box="#111111", align="left")),
    TextPreset("label", "Label", replace(_TEXT_BASE, y=0.62, size=40, box="#111111")),
    TextPreset("quote", "Quote", replace(_TEXT_BASE, size=84, color="#f5f1e8")),
    TextPreset("big-number", "Big number", replace(_TEXT_BASE, y=0.4, size=220, color="#ffd23f")),
    TextPreset("note", "Note", replace(_TEXT_BASE, x=0.7, y=0.1, size=36, color="#f5f1e8", align="right")),
)
DEFAULT_TEXT_PRESET = "title"


def text_preset_of(preset_id: object, where: str) -> TextPreset:
    for p in TEXT_PRESETS:
        if p.preset_id == preset_id:
            return p
    raise CaptionError(f"{where}: unknown preset {preset_id!r} for a text; known: {', '.join(p.preset_id for p in TEXT_PRESETS)}")


# ---------------------------------------------------------------- the frame and the timeline

FIT_PART = 0.9   # a caption line, and a line of a text on the picture, is at most this part of the frame width

# The width of each ASCII character of FONT in bold as libass draws it, in 1/1000 of the font size. Measured on the
# drawn text (a character 10 times between two H), and test_round6.py measures lines against it again.
GLYPH: Dict[str, int] = {
    " ": 249, "!": 298, '"': 424, "#": 498, "$": 498, "%": 796, "&": 646, "'": 213, "(": 298, ")": 298, "*": 348, "+": 522,
    ",": 249, "-": 298, ".": 249, "/": 249, "0": 498, "1": 498, "2": 498, "3": 498, "4": 498, "5": 498, "6": 498, "7": 498,
    "8": 498, "9": 498, ":": 298, ";": 298, "<": 522, "=": 522, ">": 522, "?": 547, "@": 873, "A": 646, "B": 646, "C": 646,
    "D": 646, "E": 597, "F": 547, "G": 696, "H": 646, "I": 249, "J": 498, "K": 646, "L": 547, "M": 746, "N": 646, "O": 696,
    "P": 597, "Q": 696, "R": 646, "S": 597, "T": 547, "U": 646, "V": 597, "W": 845, "X": 597, "Y": 597, "Z": 547, "[": 298,
    "]": 298, "^": 522, "_": 498, "`": 298, "a": 498, "b": 547, "c": 498, "d": 547, "e": 498, "f": 298, "g": 547, "h": 547,
    "i": 249, "j": 249, "k": 498, "l": 249, "m": 796, "n": 547, "o": 547, "p": 547, "q": 547, "r": 348, "s": 498, "t": 298,
    "u": 547, "v": 498, "w": 696, "x": 498, "y": 498, "z": 448, "|": 250, "~": 522,
}
# A character of a transcript that is not ASCII and has the width of an ASCII one, or nearly: curly quotes and dashes.
GLYPH_AS = {"’": "'", "‘": "'", "“": '"', "”": '"', "–": "_", " ": " "}
GLYPH_WIDE = 1000   # each other character (another script, a long dash, an emoji): as wide as the font size, the widest case


def font_px(size: float, w: int, h: int) -> float:
    """The pixels of a font size on a frame of w x h. This is the one owner of that rule, for the subtitles and for a
    text on the picture: a size is in pixels on a frame 1080 wide when the frame is taller than wide, and for a wide
    or square frame it follows the height against 1080. So 64 is 64 pixels on 1080 x 1920 and on 1920 x 1080."""
    return size * min(w, h) / 1080


def text_units(text: str) -> int:
    """The width of a line of text as libass draws it with FONT in bold, in 1/1000 of the font size (GLYPH). An
    accent stands on its letter and adds no width. A character that the table does not hold counts as GLYPH_WIDE."""
    import unicodedata
    total = 0
    for ch in unicodedata.normalize("NFD", text):
        if unicodedata.combining(ch):
            continue
        if ch in GLYPH:
            total += GLYPH[ch]
        elif ch in GLYPH_AS:
            total += GLYPH[GLYPH_AS[ch]]
        else:
            total += GLYPH_WIDE
    return total


def edge_units(style: CaptionStyle) -> float:
    """What the box or the outline of a caption adds on each side of its text, in 1/1000 of the font size."""
    if style.box is not None:
        return BOX_PART * 1000
    if style.outline is not None:
        return OUTLINE_PART * 1000
    return 0.0  # no box and no outline: the text alone


def line_room(w: int, h: int, style: CaptionStyle) -> int:
    """The width that one caption line may have on a frame of w x h with this look, in 1/1000 of the font size:
    FIT_PART of the frame width, less the box or the outline on each side. Each caller of caption_blocks takes the
    room from here and the measure from measure_of, so the page, the caption file and the export break the lines at
    the same words, and each line is inside the frame."""
    return max(1, math.floor(FIT_PART * w / font_px(style.font_size, w, h) * 1000 - 2 * edge_units(style)))


def block_word(words: Sequence[Dict[str, object]], block: Dict[str, object], i: int) -> str:
    """The text of word i in a caption block: its text, with a capital letter when the block lists it in "capital" (the
    first shown word of a sentence whose first word, a filler, is hidden). A block with no such word has no key."""
    text = word_text(words[i])
    if "capital" in block and i in block["capital"]:  # type: ignore[operator]
        return text[:1].upper() + text[1:]
    return text


def shown_word(w: Dict[str, object], style: CaptionStyle) -> str:
    """A word as the burned caption draws it: its text, in capitals when the look asks for them."""
    return _ass_word(word_text(w), style)


def measure_of(style: CaptionStyle) -> Callable[[str], float]:
    """The measure of a line of words for caption_blocks with this look: its drawn width, in the unit of line_room."""
    def measure(line: str) -> float:
        return text_units(_ass_word(line, style))
    return measure


def block_scale(words: Sequence[Dict[str, object]], block: Dict[str, object], style: CaptionStyle, w: int, h: int) -> float:
    """1.0 for a block whose lines fit in the room of a line. A block with a line that is wider (one word that is
    longer than a line) is drawn smaller by this part, so that it is inside the frame. The export and the page use it."""
    room = line_room(w, h, style)
    widest = max(text_units(" ".join(_ass_word(block_word(words, block, i), style) for i in line)) for line in block["lines"])  # type: ignore[union-attr]
    if widest <= room:
        return 1.0
    return math.floor(room / widest * 100) / 100


def merge_cuts(cuts: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Cuts in order, with each overlap joined and each empty one dropped."""
    out: List[Tuple[float, float]] = []
    for a, b in sorted(cuts):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


# The time of a master time on the edited video has one owner, effects.time_map with effects.to_edited. This module
# takes it as the function `to_out` (block_cues, sentence_cues, caption_part), and computes no edited time itself.

SHORT_CUE_SEC = 0.3   # a caption that a faster part makes shorter than this on the edited video is too short to read


def join_short(words: Sequence[Dict[str, object]], blocks: Sequence[Dict[str, object]], to_out: Callable[[float], float]) -> List[Dict[str, object]]:
    """The caption blocks with each block that a speed change made too short joined to the next block of its
    sentence. A block is too short when it is shorter than SHORT_CUE_SEC on the edited video (to_out) and shorter
    there than on the master, which is so in a part that plays faster. It joins the next block when that block goes
    on in the same sentence: the last word of the short block ends no sentence, and the speaker is the same. The lines
    of the two blocks follow each other. A block that is short at the speed of the video (one word at a time) stays."""
    def too_short(b: Dict[str, object]) -> bool:
        on_master = float(b["end"]) - float(b["start"])  # type: ignore[arg-type]
        on_export = to_out(float(b["end"])) - to_out(float(b["start"]))  # type: ignore[arg-type]
        return on_export < SHORT_CUE_SEC and on_export < on_master - 1e-6

    def goes_on_into(b: Dict[str, object], nxt: Dict[str, object]) -> bool:
        last, first = words[int(b["last"])], words[int(nxt["first"])]  # type: ignore[call-overload]
        return not word_text(last).endswith(SENTENCE_ENDS) and speaker_of(last) == speaker_of(first)

    out: List[Dict[str, object]] = []
    for b in blocks:
        if out and too_short(out[-1]) and goes_on_into(out[-1], b):
            prev = out[-1]  # the joined block is judged again with the next one, so a run of short blocks becomes one
            out[-1] = {"first": prev["first"], "last": b["last"], "start": prev["start"], "end": b["end"],
                       "lines": list(prev["lines"]) + list(b["lines"])}  # type: ignore[call-overload]
            capital = [i for x in (prev, b) if "capital" in x for i in x["capital"]]  # type: ignore[union-attr]
            if capital:
                out[-1]["capital"] = capital
        else:
            out.append(b)
    return out


# ---------------------------------------------------------------- the caption file

Cue = Tuple[float, float, str]   # start and end in seconds on the edited timeline, and the text (its lines split by "\n")


def _clock(sec: float, mark: str) -> str:
    """HH:MM:SS<mark>mmm, in whole milliseconds (a half goes up)."""
    ms = math.floor(sec * 1000 + 0.5)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{mark}{ms % 1000:03d}"


def srt_text(cues: Sequence[Cue]) -> str:
    """The cues as a SubRip (SRT) file: a number, 'HH:MM:SS,mmm --> HH:MM:SS,mmm', the text, a blank line."""
    return "\n".join(f"{n}\n{_clock(a, ',')} --> {_clock(b, ',')}\n{text}\n" for n, (a, b, text) in enumerate(cues, 1))


def vtt_text(cues: Sequence[Cue]) -> str:
    """The cues as a WebVTT file (W3C, https://www.w3.org/TR/webvtt1/): the line WEBVTT, then each cue with its
    identifier, 'HH:MM:SS.mmm --> HH:MM:SS.mmm' and its text. '&', '<' and '>' in the text are written as escapes."""
    def safe(text: str) -> str:
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return "WEBVTT\n\n" + "\n".join(f"{n}\n{_clock(a, '.')} --> {_clock(b, '.')}\n{safe(text)}\n" for n, (a, b, text) in enumerate(cues, 1))


FILE_FORMATS = {"srt": srt_text, "vtt": vtt_text}


def block_cues(words: Sequence[Dict[str, object]], blocks: Sequence[Dict[str, object]], to_out: Callable[[float], float]) -> List[Cue]:
    """One cue for each caption block, on the edited timeline. to_out gives the time on the export of a master time:
    the caller makes it from the one time map of the edited video (effects.time_map), so a cue follows each cut and
    each change of speed, and an intro before the video. The text keeps the case as spoken."""
    out: List[Cue] = []
    for b in blocks:
        text = "\n".join(" ".join(block_word(words, b, i) for i in line) for line in b["lines"])  # type: ignore[union-attr]
        out.append((to_out(float(b["start"])), to_out(float(b["end"])), text))  # type: ignore[arg-type]
    return out


# ---------------------------------------------------------------- the burned export (ASS, drawn by libass)

@dataclass(frozen=True)
class Font:
    """The font of the burned subtitles: its family name, the folder that holds it, and its files there."""
    folder: str
    family: str
    files: Tuple[str, ...]


# A font that each Mac has. The server's ffmpeg has no fontconfig, so libass gets these files and finds no font by
# name alone. The page draws the captions with the same family, in bold.
FONT = Font(folder="/System/Library/Fonts/Supplemental", family="Arial", files=("Arial.ttf", "Arial Bold.ttf"))
OUTLINE_PART = 0.07   # the width of the outline, as a part of the font size
BOX_PART = 0.18       # the room between the text and the edge of its box, as a part of the font size


def font_files() -> List[str]:
    """The paths of the font files. A CaptionError names the file that this computer does not have."""
    paths = [os.path.join(FONT.folder, name) for name in FONT.files]
    for p in paths:
        if not os.path.exists(p):
            raise CaptionError(f"the subtitle font {FONT.family} is not on this computer: {p} is missing, so the export cannot burn subtitles")
    return paths


@dataclass(frozen=True)
class Burn:
    """What smartedit.render burns into the frames: an ASS text with its times on the output, and the font files.
    whole: true when the ASS text holds captions, which can be in any frame, so each piece is burned. False when it
    holds only texts on the picture: then render burns the pieces that a text touches, and copies the rest."""
    ass: str
    fonts: Tuple[str, ...]
    whole: bool


def _ass_clock(sec: float) -> str:
    cs = math.floor(max(0.0, sec) * 100 + 0.5)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_colour(colour: str) -> str:
    """#rrggbb as the BBGGRR of ASS."""
    return (colour[5:7] + colour[3:5] + colour[1:3]).upper()


def _ass_number(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _ass_plain(text: str) -> str:
    """A text as ASS text. A brace or a backslash would start an ASS tag, so they are written as a bracket and a slash."""
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def _ass_word(text: str, style: CaptionStyle) -> str:
    """A word of a caption as ASS text (_ass_plain), in capitals when the look asks for them."""
    text = _ass_plain(text)
    if style.text_case == "upper":
        return text.upper()
    return text


def _shrink_tag(scale: float) -> str:
    """The ASS tag that draws the text of an event smaller by `scale` (block_scale). No tag for a text that fits."""
    if scale >= 1:
        return ""
    percent = round(scale * 100)
    return f"{{\\fscx{percent}\\fscy{percent}}}"


def caption_part(words: Sequence[Dict[str, object]], blocks: Sequence[Dict[str, object]], style: CaptionStyle, w: int, h: int,
                 to_out: Callable[[float], float]) -> "AssPart":
    """The captions as a part of an ASS file (Advanced SubStation Alpha, v4.00+) for a frame of w x h: one style and one
    Dialogue event for each block, or for each word when the look highlights the spoken word. to_out gives the output
    time of a master time. The lines are the lines of caption_blocks (WrapStyle 2: libass breaks no line itself).
    font_size becomes pixels by font_px. A block with a line wider than the room of a line (block_scale) is drawn
    smaller, so each caption is inside the frame. A box is the ASS opaque box (BorderStyle 3), and
    with a box the text has no outline."""
    size = font_px(style.font_size, w, h)
    if style.box is not None:
        border, edge, edge_colour = 3, size * BOX_PART, style.box
    elif style.outline is not None:
        border, edge, edge_colour = 1, size * OUTLINE_PART, style.outline
    else:
        border, edge, edge_colour = 1, 0.0, "#000000"  # no outline and no box: an edge of width 0 draws nothing
    if style.position is None:
        place = f"{{\\an2\\pos({round(w / 2)},{round(h * AUTO_Y)})}}"
    else:
        place = f"{{\\an5\\pos({round(w * style.position[0])},{round(h * style.position[1])})}}"
    main, lit = _ass_colour(style.color), _ass_colour(style.highlight_color)

    def said(block: Dict[str, object], active: int) -> str:
        rows = []
        for line in block["lines"]:  # type: ignore[union-attr]
            rows.append(" ".join(f"{{\\c&H{lit}&}}{_ass_word(block_word(words, block, i), style)}{{\\c&H{main}&}}" if i == active
                                 else _ass_word(block_word(words, block, i), style) for i in line))
        return _shrink_tag(block_scale(words, block, style, w, h)) + "\\N".join(rows)

    events: List[Tuple[float, float, str]] = []
    for k, b in enumerate(blocks):
        end = to_out(float(b["end"]))  # type: ignore[arg-type]
        if k + 1 < len(blocks):
            end = min(end, to_out(float(blocks[k + 1]["start"])))  # type: ignore[arg-type]
        if not style.word_highlight:
            events.append((to_out(float(b["start"])), end, said(b, -1)))  # type: ignore[arg-type]
            continue
        inside = [i for line in b["lines"] for i in line]  # type: ignore[union-attr]
        for n, i in enumerate(inside):
            until = to_out(float(words[inside[n + 1]]["start"])) if n + 1 < len(inside) else end  # type: ignore[arg-type]
            events.append((to_out(float(words[i]["start"])), until, said(b, i)))  # type: ignore[arg-type]
    styles = [f"Style: Caption,{FONT.family},{_ass_number(size)},&H00{main},&H00{main},&H00{_ass_colour(edge_colour)},&H00000000,"
              f"-1,0,0,0,100,100,0,0,{border},{_ass_number(edge)},0,2,0,0,0,1"]
    body = [f"Dialogue: 0,{_ass_clock(a)},{_ass_clock(b)},Caption,,0,0,0,,{place}{text}" for a, b, text in events
            if _ass_clock(b) != _ass_clock(a)]
    return styles, body


AssPart = Tuple[List[str], List[str]]   # the Style lines and the Dialogue lines of one part of an ASS file


def ass_document(w: int, h: int, parts: Sequence[AssPart]) -> str:
    """One ASS file for a frame of w x h from its parts, in order: the captions (caption_part), the texts on the
    picture (text_part), or the two. The burned export draws this one file."""
    head = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
            "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"]
    events = ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    return "\n".join(head + [line for p in parts for line in p[0]] + events + [line for p in parts for line in p[1]]) + "\n"


def ass_text(words: Sequence[Dict[str, object]], blocks: Sequence[Dict[str, object]], style: CaptionStyle, w: int, h: int,
             to_out: Callable[[float], float]) -> str:
    """The captions alone as an ASS file: ass_document of caption_part."""
    return ass_document(w, h, [caption_part(words, blocks, style, w, h, to_out)])


# ---------------------------------------------------------------- a text on the picture, in the same ASS file

TEXT_OUTLINE = "#111111"   # the thin outline of a text that has no box


def text_scale(text: str, look: TextLook, w: int, h: int) -> float:
    """1.0 for a text on the picture whose widest line, with its box or outline, is FIT_PART of the frame width or
    less at its size. A wider text is drawn smaller by this part, so that it is inside the frame, as block_scale does
    for a caption. The export and the page use it."""
    edge = BOX_PART if look.box is not None else OUTLINE_PART
    room = FIT_PART * w / font_px(look.size, w, h) * 1000 - 2 * edge * 1000
    widest = max(text_units(_ass_plain(line)) for line in text.split("\n"))
    if widest <= room:
        return 1.0
    return math.floor(room / widest * 100) / 100


@dataclass(frozen=True)
class Drawn:
    """A shape on the output: its kind (rect, ellipse, arrow, line), its start and end on the output timeline in
    seconds, its box as parts of the frame (x, y, w, h), the colour of its outline, its fill (None: none), the width
    of its outline in pixels on a frame 1080 wide, flip (an arrow or a line from the bottom left to the top right),
    and the length of its fade in and of its fade out in seconds (0: none)."""
    kind: str
    start: float
    end: float
    box: Tuple[float, float, float, float]
    color: str
    fill: Optional[str]
    stroke: float
    flip: bool
    fade_in: float
    fade_out: float


CURVE = 0.5523   # the control points of a Bezier curve that draws a quarter of a circle, as a part of the radius


def _path(points: Sequence[Tuple[float, float]]) -> str:
    """A closed outline of straight lines as an ASS drawing: m to the first point, then l to each other point."""
    first, rest = points[0], points[1:]
    return f"m {round(first[0])} {round(first[1])} l " + " ".join(f"{round(x)} {round(y)}" for x, y in rest)


def _oval(cx: float, cy: float, rx: float, ry: float, turn: int) -> str:
    """An ellipse as an ASS drawing of 4 Bezier curves. turn 1 and turn -1 go around in opposite ways: two outlines
    that go opposite ways make a ring, because the inner one is then a hole in the outer one."""
    kx, ky = rx * CURVE, ry * CURVE
    quarters = [((cx + rx, cy), (cx + rx, cy + ky), (cx + kx, cy + ry), (cx, cy + ry)),
                ((cx, cy + ry), (cx - kx, cy + ry), (cx - rx, cy + ky), (cx - rx, cy)),
                ((cx - rx, cy), (cx - rx, cy - ky), (cx - kx, cy - ry), (cx, cy - ry)),
                ((cx, cy - ry), (cx + kx, cy - ry), (cx + rx, cy - ky), (cx + rx, cy))]
    if turn < 0:
        quarters = [tuple(reversed(q)) for q in reversed(quarters)]
    out = f"m {round(quarters[0][0][0])} {round(quarters[0][0][1])}"
    for _, c1, c2, end in quarters:
        out += f" b {round(c1[0])} {round(c1[1])} {round(c2[0])} {round(c2[1])} {round(end[0])} {round(end[1])}"
    return out


def shape_part(shapes: Sequence[Drawn], w: int, h: int) -> AssPart:
    """The shapes as a part of an ASS file for a frame of w x h, in the ASS drawing mode (\\p1): one Dialogue event
    for the fill of a shape that has one, and one for its outline, on layer 1: over the captions and under the texts.
    The outline of a rect or an ellipse is a ring (an outer outline and an inner one that goes the opposite way), and
    an arrow or a line is one filled outline. So libass fills each drawing with one colour and draws no border of its
    own. The width of an outline follows the size rule of a text (font_px)."""
    events: List[str] = []
    for s in shapes:
        if _ass_clock(s.end) == _ass_clock(s.start):
            continue  # a shape that a cut removed whole: it has no time on the output
        x0, y0 = s.box[0] * w, s.box[1] * h
        x1, y1 = x0 + s.box[2] * w, y0 + s.box[3] * h
        t = max(1.0, font_px(s.stroke, w, h))
        t = min(t, (x1 - x0) / 2, (y1 - y0) / 2) if s.kind in ("rect", "ellipse") else t
        fills: List[Tuple[str, str]] = []   # (colour, drawing), the lowest first
        if s.kind == "rect":
            if s.fill is not None:
                fills.append((s.fill, _path([(x0 + t, y0 + t), (x1 - t, y0 + t), (x1 - t, y1 - t), (x0 + t, y1 - t)])))
            fills.append((s.color, _path([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]) + " "
                          + _path([(x0 + t, y0 + t), (x0 + t, y1 - t), (x1 - t, y1 - t), (x1 - t, y0 + t)])))
        elif s.kind == "ellipse":
            cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
            if s.fill is not None:
                fills.append((s.fill, _oval(cx, cy, rx - t, ry - t, 1)))
            fills.append((s.color, _oval(cx, cy, rx, ry, 1) + " " + _oval(cx, cy, max(0.0, rx - t), max(0.0, ry - t), -1)))
        else:
            ax, ay, bx, by = (x0, y1, x1, y0) if s.flip else (x0, y0, x1, y1)   # from a to b
            length = math.hypot(bx - ax, by - ay)
            ux, uy = (bx - ax) / length, (by - ay) / length     # along the line
            nx, ny = -uy * t / 2, ux * t / 2                    # half of its width, across it
            if s.kind == "line":
                fills.append((s.color, _path([(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)])))
            else:
                head = min(3.5 * t, 0.5 * length)               # the length of the head of the arrow, and 3 widths across
                hx, hy = bx - ux * head, by - uy * head
                fills.append((s.color, _path([(ax + nx, ay + ny), (hx + nx, hy + ny), (hx + 3 * nx, hy + 3 * ny), (bx, by),
                                              (hx - 3 * nx, hy - 3 * ny), (hx - nx, hy - ny), (ax - nx, ay - ny)])))
        fade = f"\\fad({round(s.fade_in * 1000)},{round(s.fade_out * 1000)})" if s.fade_in > 0 or s.fade_out > 0 else ""
        for colour, drawing in fills:
            events.append(f"Dialogue: 1,{_ass_clock(s.start)},{_ass_clock(s.end)},Shape,,0,0,0,,"
                          f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H{_ass_colour(colour)}&{fade}\\p1}}{drawing}{{\\p0}}")
    styles = [f"Style: Shape,{FONT.family},20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1"] if events else []
    return styles, events


def fit_text(text: str, look: TextLook, w: int, h: int, max_lines: int) -> Tuple[str, float]:
    """A text on the picture as it fits a frame of w x h: its lines, and its size. This is the one owner of how a
    text that is too wide is made to fit when it is stored (the title of a clip, add_text):
    1. A line that fits stays as it is. Each line break of the person stays a line break.
    2. A line that is wider than FIT_PART of the frame at the size breaks between words, while the text has max_lines
       lines or less. The width is the drawn width (text_units), with the box or the outline on each side.
    3. When that does not fit (more lines than max_lines, or one word wider than a line), the size goes down in
       steps of 4, to TEXT_SIZE[0] at the least, and step 2 is tried again at each size.
    At the lower limit a text that still does not fit keeps max_lines lines, and the export draws it smaller
    (text_scale), so it is inside the frame in each case."""
    edge = (BOX_PART if look.box is not None else OUTLINE_PART) * 1000

    def room(size: float) -> float:
        return FIT_PART * w / font_px(size, w, h) * 1000 - 2 * edge

    def wrap(size: float) -> List[str]:
        limit, lines = room(size), []
        for given in text.split("\n"):
            line = ""
            for word in given.split(" "):
                longer = word if not line else f"{line} {word}"
                if not line or text_units(_ass_plain(longer)) <= limit:
                    line = longer
                else:
                    lines.append(line)
                    line = word
            lines.append(line)
        return lines

    size = look.size
    while True:
        lines = wrap(size)
        if len(lines) <= max_lines and all(text_units(_ass_plain(line)) <= room(size) for line in lines):
            return "\n".join(lines), size
        if size <= TEXT_SIZE[0]:
            break
        size = max(TEXT_SIZE[0], size - 4)
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + [" ".join(lines[max_lines - 1:])]
    return "\n".join(lines), size


@dataclass(frozen=True)
class Shown:
    """A text on the output: its start and end on the output timeline in seconds, its lines (split by a line break),
    its look, and the length of its fade in and out in seconds (0: no fade)."""
    start: float
    end: float
    text: str
    look: TextLook
    fade: float


def text_part(shown: Sequence[Shown], w: int, h: int) -> AssPart:
    """The texts on the picture as a part of an ASS file for a frame of w x h: one style and one Dialogue event for
    each text, on layer 1, above the captions. size becomes pixels by font_px, as the font_size of the captions. A
    text that is wider than FIT_PART of the frame at its size is drawn smaller (text_scale). A box is the ASS opaque
    box, and with no box the text has a thin outline. x and y are the centre of the text. With more than one line and
    align left or right, the lines stand on one edge, and that edge is placed from the drawn width of the longest
    line (text_units)."""
    styles, events = [], []
    for n, t in enumerate(shown):
        if _ass_clock(t.end) == _ass_clock(t.start):
            continue  # a text that a cut removed whole: it has no time on the output
        size = font_px(t.look.size, w, h)
        if t.look.box is not None:
            border, edge, edge_colour = 3, size * BOX_PART, t.look.box
        else:
            border, edge, edge_colour = 1, size * OUTLINE_PART, TEXT_OUTLINE
        lines = [_ass_plain(line) for line in t.text.split("\n")]
        x, y = w * t.look.x, h * t.look.y
        scale = text_scale(t.text, t.look, w, h)
        half = max(text_units(line) for line in lines) * size / 1000 * scale / 2
        if t.look.align == "center" or len(lines) == 1:
            place = f"\\an5\\pos({round(x)},{round(y)})"
        elif t.look.align == "left":
            place = f"\\an4\\pos({round(x - half)},{round(y)})"
        else:
            place = f"\\an6\\pos({round(x + half)},{round(y)})"
        if t.fade > 0:
            place += f"\\fad({round(t.fade * 1000)},{round(t.fade * 1000)})"
        colour = _ass_colour(t.look.color)
        styles.append(f"Style: Text{n},{FONT.family},{_ass_number(size)},&H00{colour},&H00{colour},&H00{_ass_colour(edge_colour)},&H00000000,"
                      f"-1,0,0,0,100,100,0,0,{border},{_ass_number(edge)},0,5,0,0,0,1")
        events.append(f"Dialogue: 1,{_ass_clock(t.start)},{_ass_clock(t.end)},Text{n},,0,0,0,,{{{place}}}" + _shrink_tag(scale) + "\\N".join(lines))
    return styles, events


# ---------------------------------------------------------------- the words

def word_text(w: Dict[str, object]) -> str:
    """A word as a caption shows it: with its capital and punctuation when the transcript has them. The same rule as
    the script (studio_mcp._shown): test_the_words_of_a_caption_are_the_words_of_the_script holds the two together."""
    if "punctuated_word" in w:
        return str(w["punctuated_word"])
    return str(w["word"])


def _bare(text: str) -> str:
    """A word with no punctuation around it and in small letters, to compare two writings of one word."""
    return text.strip(".,?!…:;\"'()").lower()


def speaker_of(w: Dict[str, object]) -> int:
    """The speaker of a word. A transcript with no speaker labels has one voice, speaker 0 (studio_mcp._speaker)."""
    if "speaker" in w:
        return int(w["speaker"])  # type: ignore[call-overload]
    return 0


def _is_unclear(w: Dict[str, object]) -> bool:
    """Speech that the transcriber did not write down ("[…]"). A word with no such mark is a spoken word."""
    if "unclear" in w:
        return bool(w["unclear"])
    return False


def _middle(w: Dict[str, object]) -> float:
    return (float(w["start"]) + float(w["end"])) / 2  # type: ignore[arg-type]


def in_captions(w: Dict[str, object], cuts: Sequence[Tuple[float, float]]) -> bool:
    """True for a word that a caption can show: a spoken word whose middle is in no applied cut. The one rule for
    the blocks and for the cues of a translated track."""
    return not _is_unclear(w) and not any(a <= _middle(w) < b for a, b in cuts)


# ---------------------------------------------------------------- language tracks

_SUBTAG = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def language_tag(tag: object) -> str:
    """A BCP 47 language tag (RFC 5646) in its usual form: 2 to 8 letters, then optional subtags of 1 to 8 letters or
    digits after hyphens. The language is written small, a script of 4 letters with a capital, a region of 2 letters
    in capitals ("pt-BR", "zh-Hans"). Another shape is a CaptionError."""
    parts = tag.split("-") if isinstance(tag, str) else []
    ok = bool(parts) and 2 <= len(parts[0]) <= 8 and parts[0].isascii() and parts[0].isalpha() and all(
        1 <= len(p) <= 8 and all(c in _SUBTAG for c in p) for p in parts[1:])
    if not ok:
        raise CaptionError(f"language {tag!r} is not a BCP 47 tag; use a tag such as es, de, pt-BR or zh-Hans")
    out = [parts[0].lower()]
    for p in parts[1:]:
        if len(p) == 4 and p.isalpha():
            out.append(p.title())
        elif len(p) == 2 and p.isalpha():
            out.append(p.upper())
        else:
            out.append(p.lower())
    return "-".join(out)


def sentence_cues(words: Sequence[Dict[str, object]], sentences: Sequence[Sequence[int]], texts: Dict[int, str],
                  cuts: Sequence[Tuple[float, float]], to_out: Callable[[float], float]) -> List[Cue]:
    """One cue for each sentence that has a text in `texts` (sentence index -> translated text), with the times of
    the words of that sentence that a caption can show, on the edited timeline (to_out, as in block_cues). A sentence
    that is cut whole has no cue."""
    out: List[Cue] = []
    for k, (first, last) in enumerate(sentences):
        if k not in texts:
            continue
        shown = [i for i in range(first, last + 1) if in_captions(words[i], cuts)]
        if not shown:
            continue
        out.append((to_out(float(words[shown[0]]["start"])), to_out(float(words[shown[-1]]["end"])), texts[k]))  # type: ignore[arg-type]
    return out


def caption_blocks(words: Sequence[Dict[str, object]], cuts: Sequence[Tuple[float, float]], grouping: str, lines: int,
                   max_chars: int, measure: Callable[[str], float] = len, hidden: Sequence[int] = ()) -> List[Dict[str, object]]:
    """The caption blocks of a transcript, in master time. Each block is
    {"first": word index, "last": word index, "start": s, "end": s, "lines": [[word indices]]}.

    words: the word dicts after word fixes (studio_mcp.words_of). cuts: the applied cuts as (start, end) in master
    seconds. A word whose middle is inside a cut is in no block, and no block spans a cut. Unclear speech is in no
    block and ends the block before it.
    grouping "chunked": a block ends at a sentence end, at a pause of PAUSE_SEC or more, at a change of speaker with a
    pause of SPEAKER_PAUSE_SEC or more (the speaker of one word can be wrong: "I can see what I mean." stays one
    caption), where a new utterance starts, and when the next word does not fit in `lines` lines. A new utterance: the
    word before has no sentence end, and the next word has a capital that is no name (the same transcript writes that
    word with a small letter also), and is no part of a title (a capital word next to it in its sentence: "The Harbor."). A transcript gives one speaker to such words when two people talk at one time, or when one
    person stops and starts again, so the speaker rule alone joined "For the" and "Yeah." into one caption. A line holds words while `measure` of its text (the words with
    one space between them) is `max_chars` or less. The declared measure is the count of characters. For a frame, the
    caller gives line_room as max_chars and measure_of as measure: the drawn width, so each line is inside the frame.
    A word longer than a line has a line of its own (block_scale then draws that block smaller).
    grouping "single_word": one block for each spoken word.
    hidden: the indices of words that no caption shows (the filler words, when the subtitles hide them). A hidden word
    is in no line of a block. It does not end its block: the words before it and after it stay one caption. A hidden
    word that starts a sentence gives its capital to the next shown word: the block lists that word in "capital", and
    block_word writes it. A block with no such word has no key "capital"."""
    if grouping not in GROUPINGS:
        raise CaptionError(f"unknown grouping {grouping!r}; known: {', '.join(GROUPINGS)}")
    if lines not in LINES:
        raise CaptionError(f"lines must be 1, 2 or 3, got {lines!r}")
    if max_chars < 1:
        raise CaptionError(f"max_chars must be 1 or more, got {max_chars!r}")

    def cut_between(a: Dict[str, object], b: Dict[str, object]) -> bool:
        return any(_middle(a) < e and s < _middle(b) for s, e in cuts)

    blocks: List[Dict[str, object]] = []
    rows: List[List[int]] = []   # the lines of the open block, as word indices
    capital: List[int] = []      # the words of the open block that get a capital letter (block_word)
    last = -1                    # the index of the word before, or -1 at the start and after a skipped word

    def close() -> None:
        nonlocal rows, capital
        if rows:
            first, final = rows[0][0], rows[-1][-1]
            block: Dict[str, object] = {"first": first, "last": final, "start": round(float(words[first]["start"]), 3),  # type: ignore[arg-type]
                                        "end": round(float(words[final]["end"]), 3), "lines": rows}  # type: ignore[arg-type]
            if capital:
                block["capital"] = capital
            blocks.append(block)
        rows, capital = [], []

    skip = set(hidden)
    shown = [i for i in range(len(words)) if i not in skip]
    after = {a: b for a, b in zip(shown, shown[1:])}  # the next shown word of each shown word

    def in_title(i: int, prev: int) -> bool:
        """A capital word next to another capital word of its sentence is a part of a title ("The Harbor."): no new utterance."""
        nxt = after[i] if i in after else -1
        if prev >= 0 and word_text(words[prev])[:1].isupper() and not word_text(words[prev]).endswith(SENTENCE_ENDS):
            return True
        return nxt >= 0 and word_text(words[nxt])[:1].isupper() and not word_text(words[i]).endswith(SENTENCE_ENDS)

    starts_sentence = True       # the next word starts a sentence: a hidden first word gives its capital to the next shown word
    # The words that this transcript writes with a small first letter, bare (no punctuation). A word that it writes
    # with a capital in the middle of a line, and with a small letter in another place, is no name: it starts a new
    # utterance. A name, and "I", have a capital in each place, so they are not in this set.
    # A reply word ("Yeah.") is no name also when the transcript never writes it with a small letter.
    small = {_bare(word_text(w)) for w in words if word_text(w)[:1].islower()} | REPLIES
    hidden_start = False         # a hidden word started the sentence of the next shown word
    for i, w in enumerate(words):
        text = word_text(w)
        if i in skip:
            # A word that no caption shows (a filler): it is in no line, and it does not end its block. When it starts
            # a sentence, the next shown word starts that sentence, with a capital letter.
            hidden_start = hidden_start or starts_sentence
            starts_sentence = text.endswith(SENTENCE_ENDS)
            continue
        if hidden_start and text[:1].islower():
            capital_here = True
        else:
            capital_here = False
        hidden_start = False
        starts_sentence = text.endswith(SENTENCE_ENDS)
        if not in_captions(w, cuts):
            close()
            last = -1
            continue
        if grouping == "single_word":
            rows = [[i]]
            capital = [i] if capital_here else []
            close()
            continue
        if rows and last >= 0:
            prev = words[last]
            gap = round(float(w["start"]) - float(prev["end"]), 3)  # type: ignore[arg-type]  # in ms: 0.7 - 0.4 is 0.2999... in floats
            # A speaker change ends a block only with a pause or a sentence end: the speaker of one word can be wrong.
            if (word_text(prev).endswith(SENTENCE_ENDS) or gap >= PAUSE_SEC or (speaker_of(w) != speaker_of(prev) and gap >= SPEAKER_PAUSE_SEC)
                    or cut_between(prev, w) or (text[:1].isupper() and _bare(text) in small and not in_title(i, last))):
                close()
        if not rows:
            rows = [[i]]
        elif measure(" ".join([word_text(words[k]) for k in rows[-1]] + [text])) <= max_chars:
            rows[-1].append(i)
        elif len(rows) < lines:
            rows.append([i])
        else:
            close()
            rows = [[i]]
        if capital_here:
            capital.append(i)
        last = i
    close()
    return blocks
