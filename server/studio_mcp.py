#!/usr/bin/env python3
"""
studio_mcp.py: an MCP server that edits multi-camera talk recordings, shaped like Tella's editing tools but
working on our own files. Official MCP Python SDK (MCPServer, v2), stdio transport.

A project holds: a master video (the synced, switched render), its camera sources, a word transcript
(made by a connected service, Deepgram, ElevenLabs or AssemblyAI, else by Whisper on the person's computer as a backup; master time; a word can be wrong) and an ordered list of typed edit ops. Nothing is
destructive: ops are added and removed, and each render compiles the current op list (smartedit.py) into a new file.

Times: every tool takes milliseconds and says which timeline they are on. "master" is the master video.
"last_render" is the newest render, which is what a person watching it gives notes against.
"""
from __future__ import annotations

import hashlib
import json
import math
import typing
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Literal, Optional, Tuple, TypedDict

import anyio
from typing import Annotated

from mcp.server.caching import CacheHint
from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.resolve import Elicit, Resolve
from mcp_types.version import is_version_at_least
from mcp_types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("STUDIO_ROOT", os.path.expanduser("~/.video-studio"))
PROJECTS = os.path.join(ROOT, "projects")
sys.path.insert(0, HERE)
import kit
import quiet  # noqa: E402
import services  # noqa: E402
import logging  # noqa: E402
# The service SDKs log each HTTP request at INFO through httpx. The URL holds the keyterms (names of people), and stderr
# is the host's log: keep only warnings.
logging.getLogger("httpx").setLevel(logging.WARNING)
import smartedit as se  # noqa: E402

FILLERS = {"uh", "um", "uhm", "umm", "er", "erm", "ah", "hmm", "mm", "mhm"}
Timeline = Literal["master", "last_render"]

# Tools and resources are declared here and registered at the end of the module, where the server is built with its
# extensions (MCP Apps for the editor, Skills for the guides): extensions are fixed when MCPServer is constructed.
_DEFERRED: List[tuple] = []


def tool(**kwargs: Any):
    def deco(fn):
        _DEFERRED.append(("tool", fn, kwargs))
        return fn
    return deco


def resource(uri: str, **kwargs: Any):
    def deco(fn):
        _DEFERRED.append(("resource", fn, {"uri": uri, **kwargs}))
        return fn
    return deco


from mcp.server.apps import Apps, ResourceCsp, client_supports_apps  # noqa: E402
from skills_ext import Skills  # noqa: E402

apps = Apps()

READ = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
ADD = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
UNDO = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)


class CutMade(BaseModel):
    op_id: str
    start_ms: int = Field(description="the start that was asked, on the master")
    end_ms: int = Field(description="the end that was asked, on the master")
    real_start_ms: int = Field(description="the start of what the render removes: an edge inside a word moved to the nearer edge of that word")
    real_end_ms: int = Field(description="the end of what the render removes")


class OpsAdded(BaseModel):
    op_ids: List[str] = Field(description="ids of the ops (an op already present keeps its id: adding is idempotent)")
    count: int = 0
    seconds: float = 0.0
    note: str = ""
    cuts: List[CutMade] = Field([], description="for cut and cut_by_transcript: each cut with the range that was asked and the range that the render removes")
    real_start_ms: Optional[int] = Field(None, description="for a call that made one cut: the start of what the render removes. null when the call made more than one cut (read cuts), or no cut")
    real_end_ms: Optional[int] = Field(None, description="for a call that made one cut: the end of what the render removes")


class ProjectRow(BaseModel):
    id: str
    name: str
    ops: int
    renders: int
    status: Literal["ready", "working", "failed"] = "ready"
    step: str = Field("", description="what is happening to the video now, or why it failed")
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    created: str = ""
    clip_of: Optional[str] = Field(None, description="for a clip: the id of the project that it is a part of (list_clips gives its range). null for a whole video")
    cameras: List[Dict[str, Any]] = Field([], description="each camera: id, person, and local (true when its file is on this machine; fetch_cameras brings it)")


class Created(BaseModel):
    id: str
    words: int


class Removed(BaseModel):
    removed: str
    ops: int


class RemovedMany(BaseModel):
    removed: List[str] = Field(description="ids of the proposed cuts that were removed")
    count: int


class RenderState(BaseModel):
    render_id: str
    status: Literal["working", "completed", "failed"]
    files: Dict[str, str] = {}
    seconds: float = 0.0
    stats: Dict[str, float] = {}
    checks: Dict[str, Any] = {}
    error: str = ""
    poll_after_ms: int = 15000


class StudioError(ToolError, ValueError):
    """A refusal the agent must read: the SDK sends a ToolError's text to the model, and any other exception only as
    "Error executing tool <name>" (mcp.server.mcpserver.exceptions). ValueError stays for callers that catch it."""


# ------------------------------------------------------------------ project store

def _path(pid: str, *parts: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", pid):
        raise StudioError(f"project id {pid!r} must be lowercase letters, digits and dashes")
    return os.path.join(PROJECTS, pid, *parts)


def load(pid: str) -> Dict[str, Any]:
    p = _path(pid, "project.json")
    if not os.path.exists(p):
        raise StudioError(f"no project {pid!r}; list_projects shows the ones that exist")
    return json.load(open(p))


def _write(proj: Dict[str, Any]) -> None:
    p = _path(proj["id"], "project.json")
    tmp = p + ".tmp"
    json.dump(proj, open(tmp, "w"), indent=1)
    os.replace(tmp, p)


def _create(proj: Dict[str, Any]) -> None:
    """Write a new project. Every later change goes through update()."""
    if os.path.exists(_path(proj["id"], "project.json")):
        raise StudioError(f"project {proj['id']!r} exists already")
    os.makedirs(_path(proj["id"]), exist_ok=True)
    _write(proj)


def update(project_id: str, change):
    """The one way to change a saved project: under an exclusive lock, read it fresh, apply change(proj), write it.
    Several processes (Claude Desktop, Claude Code, Snappy) and long jobs (an export, an import) write the same file,
    so a copy read earlier must never be written back: it would undo what others wrote meanwhile."""
    import fcntl
    os.makedirs(_path(project_id), exist_ok=True)
    with open(_path(project_id, ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            proj = load(project_id)
            out = change(proj)
            _write(proj)
            return out
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _proj_abs(project_id: str, p: str) -> str:
    """A path stored in a project's ops: project-local names resolve inside the project folder; others as _abs."""
    if p and "/" not in p and "://" not in p and not p.startswith("gdrive:"):
        return _path(project_id, p)
    return _abs(p)


def _abs(p: str) -> str:
    """A project path, made absolute against the studio root. gdrive:<id> and URLs (any scheme://) pass through."""
    if p.startswith("gdrive:") or "://" in p or os.path.isabs(p):
        return p
    return os.path.abspath(os.path.join(ROOT, p))


def words_of(proj) -> List[Dict[str, Any]]:
    """The transcript's words; a project whose transcription has not run (or was skipped) has none."""
    if not proj.get("transcript"):
        return []
    return se.apply_word_fixes(_heard_words(proj), _word_fixes(proj))


def _word_fixes(proj) -> List[se.AnyOp]:
    """The word fixes that a project shows, in the order that they apply (the latest fix of a word wins). A word fix
    belongs to the words, and a clip has the words of its parent: so a fix has one home, the video, and a clip reads
    the fixes of its parent. A clip that 0.12.x made can hold copies of word ops: they are read after the parent's,
    as that clip showed them, until the next fix_words moves them to the video (_gather_word_ops)."""
    own = _ops_of(proj, "word")
    clip = _clip_of(proj)
    if clip is None:
        return own
    return _ops_of(load(clip["of"]), "word") + own


def _gather_word_ops(home_id: str) -> int:
    """Move each word op that a clip of a video holds (a copy from 0.12.x) to the video, which is the one home of a
    word fix. The rule for two fixes of one word: the one that was added later wins. So a copy goes to the end of the
    video's ops, where it wins, but not when the video holds a fix of that word that was added at the same time or
    later: that copy is dropped. Returns the count of ops that left a clip."""
    def added(o: Dict[str, Any]) -> str:
        return o["added"] if "added" in o else ""  # an op with no time of its own is the oldest

    left: List[Dict[str, Any]] = []
    for c in _clips(home_id):
        if not any(o["op"] == "word" for o in c["ops"]):
            continue

        def take(p):
            mine = [o for o in p["ops"] if o["op"] == "word"]
            p["ops"] = [o for o in p["ops"] if o["op"] != "word"]
            return mine
        left += update(c["id"], take)
    if left:
        def give(p):
            for o in sorted(left, key=added):
                if any(x["op"] == "word" and x["index"] == o["index"] and added(x) >= added(o) for x in p["ops"]):
                    continue  # the video has a fix of this word that is as new or newer
                p["ops"] = [x for x in p["ops"] if x["id"] != o["id"]] + [o]
        update(home_id, give)
    return len(left)


def _heard_words(proj) -> List[Dict[str, Any]]:
    """The words of a project that has a transcript, as the transcriber wrote them: no fix of fix_words is on them."""
    doc = json.load(open(_abs(proj["transcript"])))
    return doc["results"]["channels"][0]["alternatives"][0]["words"]


def _typed(op: Dict[str, Any], where: str) -> se.AnyOp:
    """An op as smartedit parses it (the one parser of ops). Its refusal reaches the agent as a StudioError."""
    try:
        return se.parse_op(op, where)
    except se.OpsError as exc:
        raise StudioError(str(exc)) from None


def _ops_of(proj, kind: str) -> List[se.AnyOp]:
    """The project's ops of one of the kinds that need no camera or media to parse (word, split, canvas, background,
    crop), typed and in the order they were added."""
    return [_typed(o, f"op {o['id']}") for o in proj["ops"] if o["op"] == kind]


def _speaker(w: Dict[str, Any]) -> int:
    """The speaker of a word. A transcript with no speaker labels has one voice, and that voice is speaker 0."""
    return w["speaker"] if "speaker" in w else 0


def _shown(w: Dict[str, Any]) -> str:
    """A word as the script shows it: with its capital and punctuation when the transcript has them."""
    return w["punctuated_word"] if "punctuated_word" in w else w["word"]


def _sentences(ws: List[Dict[str, Any]]) -> List[List[int]]:
    """The sentences of a transcript, each as [first word index, last word index]. A sentence ends after a word that
    ends with '.', '?' or '!', and where the speaker changes. This is the one owner of sentence breaks:
    get_transcript prints these groups, and the editor draws them (editor_state "sentences")."""
    out: List[List[int]] = []
    for i, w in enumerate(ws):
        if i > 0 and _speaker(w) == _speaker(ws[i - 1]) and not _shown(ws[i - 1]).endswith((".", "?", "!")):
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def _cuts_in(proj, state: str) -> List[Dict[str, Any]]:
    """The project's stored cuts in one state of smartedit.CUT_STATES, in the order they were added. parse_op reads
    the state: this compares it and does not read the stored key."""
    return [o for o in proj["ops"] if o["op"] == "cut" and _typed(o, f"op {o['id']}").state == state]


def _applied_cuts(proj) -> List[Dict[str, Any]]:
    """The project's cuts that remove something. Each place of this server that asks what is cut reads this, so a
    proposed cut (it waits for the person) removes nothing in the script marks, the splits, the seconds and the counts."""
    return _cuts_in(proj, "applied")


# ------------------------------------------------------------------ a clip: a project that is one part of another project's video

CLIP_KEYS = ("of", "start", "end", "title")
CLIP_WORD_KEYS = ("first_word", "last_word")   # the word range of a clip (round 9); a clip of 0.13 and before has none


def _clip_of(proj) -> Optional[Dict[str, Any]]:
    """The field "clip" of a project: {"of": the parent's id, "start": s, "end": s, "title": text or None}, in master
    seconds of the parent's media. None for a project that is no clip. A clip shares the media and the transcript of
    its parent by their paths, and has its own ops and renders. A clip that create_clip made in round 9 or later also
    holds "first_word" and "last_word": the indices of the words that it was made of (_in_part reads them)."""
    if "clip" not in proj:
        return None  # absent case: a project that is a whole video
    stored = proj["clip"]
    clip = stored
    if isinstance(stored, dict) and any(k in stored for k in CLIP_WORD_KEYS):
        if (not all(k in stored for k in CLIP_WORD_KEYS)
                or any(isinstance(stored[k], bool) or not isinstance(stored[k], int) or stored[k] < 0 for k in CLIP_WORD_KEYS)
                or stored["first_word"] > stored["last_word"]):
            raise StudioError(f"the clip field of {proj['id']} cannot be read: first_word and last_word must be word indices, first to last; "
                              f"delete_project removes this clip, and create_clip makes it again")
        clip = {k: v for k, v in stored.items() if k not in CLIP_WORD_KEYS}
    if (not isinstance(clip, dict) or set(clip) != set(CLIP_KEYS) or not isinstance(clip["of"], str)
            or any(isinstance(clip[k], bool) or not isinstance(clip[k], (int, float)) for k in ("start", "end"))
            or not 0 <= clip["start"] < clip["end"] or not (clip["title"] is None or isinstance(clip["title"], str))):
        raise StudioError(f"the clip field of {proj['id']} cannot be read: it must hold of, start, end and title, with 0 <= start < end; "
                          f"delete_project removes this clip, and create_clip makes it again")
    return stored


def _range(proj) -> Tuple[float, float]:
    """The part of the master that a project is, in master seconds. This is the one owner of that range: each reader
    of words, cuts, sound and frames that must stay inside a clip takes it from here."""
    clip = _clip_of(proj)
    if clip is None:
        return 0.0, _duration(proj)  # a project that is no clip: the whole video
    return float(clip["start"]), float(clip["end"])


def _outside(proj) -> List[Tuple[float, float]]:
    """The parts of the master that a clip does not have: before its start and after its end. The render removes them,
    and each reader of the cuts counts them as cut. They are no ops: list_ops does not show them and remove_op cannot
    take them. A project that is no clip has none."""
    clip = _clip_of(proj)
    if clip is None:
        return []
    out, dur = [], _duration(proj)
    if clip["start"] > 0:
        out.append((0.0, float(clip["start"])))
    if clip["end"] < dur:
        out.append((float(clip["end"]), dur))
    return out


def _in_part(proj, ws: List[Dict[str, Any]]) -> List[int]:
    """The indices of the words that a project has: each word for a whole video, and for a clip the words that start
    inside its range. The indices are the parent's, so each tool that takes a word index takes the same number."""
    clip = _clip_of(proj)
    if clip is None:
        return list(range(len(ws)))
    if "first_word" in clip:
        # The words that the clip was made of, by index: a start on the frame grid can be some ms after its first word.
        return list(range(clip["first_word"], min(clip["last_word"], len(ws) - 1) + 1))
    lo, hi = _range(proj)  # a clip of 0.13 and before: its words by time
    return [i for i, w in enumerate(ws) if lo <= w["start"] < hi]


def _words_in_part(proj, ws: List[Dict[str, Any]], indices: List[int]) -> None:
    """Refuse word indices that a clip does not have, with the indices that it has. A whole video has each word."""
    if _clip_of(proj) is None:
        return
    has = _in_part(proj, ws)
    lo, hi = _range(proj)
    gone = [i for i in indices if i not in has]
    if gone:
        words = f"the words {has[0]} to {has[-1]}" if has else "no words"
        raise StudioError(f"word {gone[0]} is outside this clip, which is {round(lo * 1000)} to {round(hi * 1000)} ms on the master and has "
                          f"{words}: give indices from get_transcript of this clip")


def _follow_word_fixes(p, words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Move each word op of project p to its word in `words` (a transcript that was made again), in place:
    smartedit.follow_word_fixes says where each one goes. An op keeps its id. An op with no word is removed. Returns
    the removed ones, each as {op_id, index, text, was, start}, with the values it had before."""
    stored = [o for o in p["ops"] if o["op"] == "word"]
    moved = se.follow_word_fixes([_typed(o, f"op {o['id']}") for o in stored], words)
    lost = []
    for o, fix in zip(stored, moved):
        if fix is None:
            lost.append({"op_id": o["id"], "index": o["index"], "text": o["text"], "was": o["was"], "start": o["start"]})
        else:
            o.update(index=fix.index, start=fix.start, was=fix.was)
    gone = {row["op_id"] for row in lost}
    p["ops"] = [o for o in p["ops"] if o["id"] not in gone]
    return lost


def _with_state(o: Dict[str, Any]) -> Dict[str, Any]:
    """A stored op as list_ops and the editor state answer it. A cut carries the state that parse_op read (a stored
    applied cut has no state key), and a proposed cut its reason. An op of another kind is given as it is stored."""
    if o["op"] != "cut":
        return o
    cut = _typed(o, f"op {o['id']}")
    if cut.state == "proposed":
        return dict(o, state=cut.state, reason=cut.reason)
    return dict(o, state=cut.state)


def _render_op_ids(proj) -> List[str]:
    """The ids of the ops that a render reads, in order: each op but a proposed cut. A render stores this list, and
    studio_next compares it, so a proposal that is accepted after a render (it keeps its id) reads as a new edit."""
    waits = {o["id"] for o in _cuts_in(proj, "proposed")}
    return [o["id"] for o in proj["ops"] if o["id"] not in waits]


def _ops_digest(proj) -> str:
    """One text for the content of the ops that a render reads (each op but a proposed cut), in order. update_op
    changes an op and keeps its id, so the ids alone do not show each change: this does."""
    reads = set(_render_op_ids(proj))
    body = [{k: v for k, v in o.items() if k != "added"} for o in proj["ops"] if o["id"] in reads]
    clip = _clip_of(proj)
    if clip is not None and proj.get("transcript"):
        # A clip shows the word fixes of its parent (_word_fixes): a fix of one of its words changes its captions, so
        # it is a part of what the render reads. A clip with no such fix has the digest that it had before.
        has = set(_in_part(proj, _heard_words(proj)))
        fixes = [[o["index"], o["text"]] for o in load(clip["of"])["ops"] if o["op"] == "word" and o["index"] in has]
        if fixes:
            body.append({"word_fixes_of_the_video": fixes})
    return hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def _unchanged_since_render(proj) -> bool:
    """True when the newest render of a project shows its ops as they are now. A project with no render is changed."""
    if not proj["renders"]:
        return False
    last = proj["renders"][-1]
    if "digest" in last:
        return last["digest"] == _ops_digest(proj)
    return last["ops"] == _render_op_ids(proj)  # a render from before the digest existed holds the ids of its ops only


def _op_id(op: Dict[str, Any]) -> str:
    """Same op content gives the same id, so adding an op twice is a no-op (idempotent)."""
    body = {k: op[k] for k in sorted(op) if k not in ("id", "note", "added")}
    return "op_" + hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()[:10]


def add_ops(proj, ops: List[Dict[str, Any]]) -> List[str]:
    for op in ops:
        op["id"] = _op_id(op)
        op["added"] = time.strftime("%Y-%m-%dT%H:%M:%S")

    def apply(p):
        have = {o["id"] for o in p["ops"]}
        for op in ops:
            if op["id"] not in have:
                p["ops"].append(op)
                have.add(op["id"])
        return [op["id"] for op in ops]
    return update(proj["id"], apply)


# The kinds of which a project holds one op: the shape, the background, the crop and the subtitles are each one state
# of the video. A control on the page sets that state many times (each step of a slider), and it stays one edit.
ONE_OF_A_KIND = ("canvas", "background", "crop", "subtitles")


def set_one(proj, op: Dict[str, Any]) -> str:
    """Store the one op of its kind (ONE_OF_A_KIND) and give its id. A project with an op of that kind gets the new
    values in that op: the same id, the same place in the list. A project with none gets the op at the end. A
    project from before this rule can hold more than one op of the kind: the last one was in force, so it takes the
    new values, and the others go. remove_op takes the kind away."""
    def apply(p):
        same = [o for o in p["ops"] if o["op"] == op["op"]]
        if not same:
            new = dict(op, id=_op_id(op), added=time.strftime("%Y-%m-%dT%H:%M:%S"))  # the first op of this kind
            p["ops"].append(new)
            return new["id"]
        kept = same[-1]
        new = dict(op, id=kept["id"])
        if "added" in kept:
            new["added"] = kept["added"]  # the time that the edit was made first stays
        p["ops"] = [new if o is kept else o for o in p["ops"] if o["op"] != op["op"] or o is kept]
        return kept["id"]
    return update(proj["id"], apply)


def set_ops(proj, ops: List[Dict[str, Any]]) -> List[str]:
    """Add ops of a kind where the latest one wins and each op is a thing of its own (the text of a word). An op that
    is present already moves to the end with the same id, so asking for an earlier value again makes it the latest."""
    by_id = {}
    for op in ops:
        op["id"] = _op_id(op)
        op["added"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        by_id[op["id"]] = op

    def apply(p):
        p["ops"] = [o for o in p["ops"] if o["id"] not in by_id] + list(by_id.values())
        return [op["id"] for op in ops]
    return update(proj["id"], apply)


# ------------------------------------------------------------------ timelines

def _kept(proj) -> List[List[float]]:
    """Kept master intervals of the newest render, in order, after its prepend offset."""
    if not proj["renders"]:
        return []
    return proj["renders"][-1]["kept"]


def to_master(proj, t_ms: float, timeline: Timeline) -> float:
    t = t_ms / 1000.0
    if timeline == "master":
        return t
    r = proj["renders"][-1] if proj["renders"] else None
    if r is None:
        raise StudioError("timeline 'last_render' needs a render; use timeline 'master' or call render first")
    t -= r["prepend_sec"]
    if t < 0:
        raise StudioError(f"{t_ms} ms is inside the intro of the last render")
    at = se.effects.to_master(_render_segments(r), t)  # the one time map, as that render made it
    if at is None:
        raise StudioError(f"{t_ms} ms is past the end of the last render")
    return at


def _render_segments(rec: Dict[str, Any]) -> List[se.effects.Segment]:
    """The time map of a stored render: its "segments" ([start, end, rate] in master seconds). A render from before
    the time map holds only "kept", the parts that no cut removed: each one is a segment at rate 1."""
    if "segments" in rec:
        return [se.effects.Segment(start=a, end=b, rate=rate) for a, b, rate in rec["segments"]]
    return [se.effects.Segment(start=a, end=b, rate=1) for a, b in rec["kept"]]


def _time_map(proj) -> List[se.effects.Segment]:
    """The time map of the edited video of a project as its ops are now (effects.time_map is the one owner): each cut
    as the render removes it (_caption_cuts, with the parts outside a clip), and each speed op. The caption file, the
    seconds that the tools report and the editor state ("segments") all read this."""
    return se.effects.time_map(_duration(proj), _caption_cuts(proj), _ops_of(proj, "speed"))


def _segments_view(proj) -> Dict[str, Any]:
    """The fields "segments" and "duration_edited" of editor_state. A project whose video is not prepared yet has no
    length: it has no segment, and its edited length is 0."""
    known = "shape" in proj and "duration" in proj["shape"]
    if not known and not os.path.exists(_abs(proj["master"])):
        return {"segments": [], "duration_edited": 0.0}
    segments = _time_map(proj)
    return {"segments": [{"start": g.start, "end": g.end, "rate": g.rate} for g in segments],
            "duration_edited": round(se.effects.edited_duration(segments), 3)}


def _to_export(project_id: str, proj):
    """The function that gives the time on the export of a master time: the time map, after the intro."""
    segments, offset = _time_map(proj), _intro_sec(project_id, proj)
    return lambda t: offset + se.effects.to_edited(segments, t)


# ------------------------------------------------------------------ tools

@tool(annotations=READ, structured_output=True)
def list_projects() -> List[ProjectRow]:
    """List projects: id, name, op count, render count."""
    out = []
    if os.path.isdir(PROJECTS):
        for pid in sorted(os.listdir(PROJECTS)):
            if os.path.exists(os.path.join(PROJECTS, pid, "project.json")):
                p = load(pid)
                pipe = p.get("pipeline") or []
                failed = next((s for s in pipe if s["status"] == "failed"), None)
                active = next((s for s in pipe if s["status"] in ("working", "pending") and not s.get("background")), None)
                status = "failed" if failed else ("working" if active else "ready")
                step = (failed or active or {}).get("detail") or (failed or active or {}).get("label", "")
                shape = p.get("shape") or {}
                if "clip" in p and isinstance(p["clip"], dict) and "of" in p["clip"]:
                    parent = str(p["clip"]["of"])  # a clip: the row names the project that it is a part of
                else:
                    parent = None                  # a whole video
                out.append(ProjectRow(id=pid, name=p["name"], ops=len(p["ops"]), renders=len(p["renders"]), status=status, step=step,
                                      duration_sec=shape.get("duration", 0.0), width=shape.get("w", 0), height=shape.get("h", 0),
                                      created=p.get("created", ""), clip_of=parent, cameras=_camera_rows(p)))
        out.sort(key=lambda r: r.created, reverse=True)
    return out


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False), structured_output=True)
def create_project(project_id: str, name: str, master: str, transcript: str, cameras: List[Dict[str, Any]],
                   audio_media: Optional[str] = None, master_edl: Optional[str] = None,
                   split_media: Optional[str] = None) -> Created:
    """Create a project from a finished master video.
    cameras: [{"id": "A", "person": "Host", "media": path|gdrive:<id>, "offset_sec": source time at master 0,
               "vf": ffmpeg chain that frames this camera like the master}]
    A video with one picture has no cameras: give an empty list. Cameras that are given need an id each, and no id
    two times. The project gets its date, and its size and length from the master when that file is on this computer
    (list_projects shows them). With a master that comes later, the size and the length are read when it is there.
    transcript: a JSON with word times on the master, in the shape transcribe.py writes
    (results.channels[0].alternatives[0].words: word, punctuated_word, start, end, confidence, speaker).
    audio_media: optional audio that replaces the master's.
    master_edl: the camera EDL the master was rendered from (needed by apply_camera_plan and the editor's camera track).
    split_media: a split-screen render of the master (cameras stacked top to bottom), the preview's fallback source."""
    if os.path.exists(_path(project_id, "project.json")):
        raise StudioError(f"project {project_id!r} exists")
    for k, c in enumerate(cameras):
        if "id" not in c or not c["id"]:
            raise StudioError(f"cameras[{k}] needs an 'id', for example \"A\"; for a video with one picture give no cameras: []")
    ids = [c["id"] for c in cameras]
    twice = [i for i in ids if ids.count(i) > 1]
    if twice:
        raise StudioError(f"the camera id {twice[0]!r} is there {ids.count(twice[0])} times: give each camera its own id")
    proj = {"id": project_id, "name": name, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "master": master, "transcript": transcript,
            "cameras": cameras, "audio_media": audio_media, "master_edl": master_edl, "split_media": split_media, "ops": [], "renders": []}
    local = _abs(master)
    if os.path.exists(local):
        # The size and the length of the video, read one time from the master. A master that is not on this computer yet
        # (a link, a file that comes later) has no shape here: _size and _duration read it when the file is there.
        m = se.probe(local)
        proj["shape"] = {"w": m["w"], "h": m["h"], "duration": round(m["duration"], 3)}
    os.makedirs(_path(project_id, "renders"), exist_ok=True)
    _create(proj)
    return Created(id=project_id, words=len(words_of(proj)))


@tool(annotations=READ)
def get_transcript(project_id: str, start_ms: int = 0, end_ms: Optional[int] = None,
                   timeline: Timeline = "master") -> str:
    """The words, one sentence per line: '[mm:ss.s] S<speaker>: <index>:<word> ...'. A speaker who has a name is
    written with that name ('[00:08.2] Host: ...'), as the page shows it, and S<speaker> stands only for a speaker
    with no name (name_speaker takes that number). Indices are stable and go to cut_by_transcript and propose_cuts. Times shown are master time. Words already cut by an op are marked with a
    leading '~'. A word of a proposed cut (it waits for the person and removes nothing) is marked with a leading '?',
    and its line ends with '(proposed <op id>: <reason>)' for each proposal on it: accept_ops or decline_ops takes
    that op id. A word that fix_words corrected shows its corrected text.
    The words come from a connected service (Deepgram, ElevenLabs or AssemblyAI) or from Whisper on the person's computer
    as a backup (list_services), and
    can be wrong: when they do not match the sound, transcribe_again makes
    them again. A doubtful word (the transcriber's confidence is under 0.6 and no fix_words covers it) is marked with
    a leading '!': list_doubtful_words lists these words, and check_words gives a second opinion on them.
    A clip gives only the words of its part, with the indices of the video that it comes from.
    A long video: one answer holds 600 lines at most. When more words follow, the last line is
    '(more: <count> words follow, from word <index>. Call get_transcript again with start_ms=<ms> ...)'. Call again
    with that start_ms until an answer has no such line: only then you have read the whole video. start_ms and
    end_ms also read one window of some minutes.
    The times shown are master times also where a speed op (add_speed) makes a part faster or slower: speed changes
    the time on the edited video, and not the master time of a word. The subtitles and the caption file follow the speed."""
    proj = load(project_id)
    s = to_master(proj, start_ms, timeline)
    e = to_master(proj, end_ms, timeline) if end_ms is not None else 1e12
    ws = words_of(proj)
    part = set(_in_part(proj, ws))  # a clip has only the words of its part
    gone = {i for o in _applied_cuts(proj) for i in _words_of_cut(o, ws)}
    asked_at: Dict[int, List[Dict[str, Any]]] = {}
    for o in _cuts_in(proj, "proposed"):
        for i in _words_of_cut(o, ws):
            asked_at.setdefault(i, []).append(o)
    names = _speaker_names(proj, ws)
    doubtful = set(_doubtful(proj, ws))
    lines = []
    starts: List[Tuple[int, int]] = []  # for each line: the index of its first word, and the count of its words
    for first, last in _sentences(ws):
        # The words of the sentence that the asked window holds. A sentence with none of them prints no line.
        inside = [i for i in range(first, last + 1) if i in part and s <= ws[i]["start"] < e and "merged" not in ws[i]]  # a merged word shows in its first word
        if not inside:
            continue
        parts, line_asked = [], []
        for i in inside:
            w = ws[i]
            asked = asked_at[i] if i in asked_at else []
            if i in gone:
                mark = "~"  # the word is gone already: a proposal over it changes nothing for this word
            elif asked:
                mark = "?"
                line_asked += [o for o in asked if o not in line_asked]
            elif i in doubtful:
                mark = "!"  # the transcriber was not sure of this word
            else:
                mark = ""
            parts.append(f"{mark}{i}:{_shown(w)}")
        lines.append(_script_line(ws[inside[0]]["start"], _speaker_text(names, _speaker(ws[inside[0]])), parts, line_asked))
        starts.append((inside[0], len(inside)))
    if len(lines) <= TRANSCRIPT_LINES:
        return "\n".join(lines)
    # More lines than one answer holds: the last line says how many words follow and where the next call starts, so
    # an agent never takes a part of a long video for the whole.
    nxt = starts[TRANSCRIPT_LINES][0]
    left = sum(count for _, count in starts[TRANSCRIPT_LINES:])
    at_ms = math.floor(ws[nxt]["start"] * 1000)
    return "\n".join(lines[:TRANSCRIPT_LINES] + [
        f'(more: {left} words follow, from word {nxt}. Call get_transcript again with start_ms={at_ms} and timeline "master" to read on.)'])


TRANSCRIPT_LINES = 600   # the lines of words that one answer of get_transcript holds at most


def _words_of_cut(o: Dict[str, Any], ws: List[Dict[str, Any]]) -> List[int]:
    """The word indices that a stored cut is about, for the marks of the script. A cut that a call made from words
    holds them ("words": [first, last]), and these are the words. A cut by time holds none: a word is in it when the
    middle of the word is in its range, which is the rule of the captions. The start of a word is no safe sign: a
    range has 3 decimals, and a word can start some millionths of a second before the range ends."""
    if "words" in o:
        first, last = o["words"]
        return [i for i in range(first, last + 1) if i < len(ws)]
    return [i for i, w in enumerate(ws) if o["start"] <= (w["start"] + w["end"]) / 2 < o["end"]]


def _forget_cut_words(p: Dict[str, Any]) -> None:
    """Take the field "words" from each cut of a project, in place. A transcript that was made again has other word
    indices, so the indices that a call named mean other words. The range of each cut stays, and the marks of the
    script then come from the range."""
    for o in p["ops"]:
        if o["op"] == "cut" and "words" in o:
            del o["words"]


def _script_line(t: float, who: str, parts: List[str], proposed: List[Dict[str, Any]]) -> str:
    """One line of get_transcript: its time, its speaker (_speaker_text: the name, or S<number> with no name), its
    words, then each proposed cut that marks a word of it."""
    return f"[{int(t // 60):02d}:{t % 60:04.1f}] {who}: " + " ".join(parts + [f"(proposed {o['id']}: {o['reason']})" for o in proposed])


@tool(annotations=ADD, structured_output=True)
def cut(project_id: str, ranges: List[Dict[str, int]], timeline: Timeline, note: str = "") -> OpsAdded:
    """Cut time ranges ([{"start_ms","end_ms"}]). An edge that falls inside a spoken word moves to the nearer edge of
    that word at render, and never farther: nearer the start of the word, the cut takes the whole word, and nearer its
    end, the word stays. The answer gives what the render removes: real_start_ms and real_end_ms for one range, cuts
    (each asked range with its real range) for each range, seconds, and the note in words. Tell the person the real
    range. A range that starts at or after the end of the video is refused with the length of the video. A range that
    crosses the end stops at the end, and the note says so. A range with its two edges inside one word removes
    nothing and is refused: cut whole words with cut_by_transcript."""
    proj = load(project_id)
    ops = [{"op": "cut", "start": round(to_master(proj, r["start_ms"], timeline), 3),
            "end": round(to_master(proj, r["end_ms"], timeline), 3), "note": note} for r in ranges]
    stopped = []
    for o in ops:
        if o["end"] <= o["start"]:
            raise StudioError(f"empty or reversed range {o['start']}..{o['end']} s")
        o["start"], o["end"], said = _in_video(proj, o["start"], o["end"])
        if said:
            stopped.append(said)
    spans = _spoken_spans(proj)
    seconds, moved = _what_cuts_remove(ops, spans)
    ids = add_ops(proj, ops)
    made, said = _cuts_made(ops, ids, spans)
    return OpsAdded(op_ids=ids, count=len(ids), seconds=round(seconds, 2), note="; ".join(stopped + moved + [said]), **made)


def _real_range(o: Dict[str, Any], spans: List[Tuple[float, float]]) -> Tuple[float, float]:
    """The range that the render removes for a cut op, in master seconds: smartedit.snap_cut, the function that the
    render uses. The answer of cut, list_ops and the editor state all take the range from here."""
    a, b = se.snap_cut(o["start"], o["end"], spans)
    return round(a, 3), round(b, 3)


def _cuts_made(ops: List[Dict[str, Any]], ids: List[str], spans: List[Tuple[float, float]]) -> Tuple[Dict[str, Any], str]:
    """What cut and cut_by_transcript answer about their cuts: the fields cuts, real_start_ms and real_end_ms of
    OpsAdded, and one sentence that says in words what the render removes."""
    rows, told = [], []
    for o, op_id in zip(ops, ids):
        a, b = _real_range(o, spans)
        rows.append(CutMade(op_id=op_id, start_ms=round(o["start"] * 1000), end_ms=round(o["end"] * 1000),
                            real_start_ms=round(a * 1000), real_end_ms=round(b * 1000)))
        told.append(f"{_span_text(a, b)} ({b - a:.2f} s)")
    made: Dict[str, Any] = {"cuts": rows}
    if len(rows) == 1:
        made.update(real_start_ms=rows[0].real_start_ms, real_end_ms=rows[0].real_end_ms)
    return made, "the render removes " + ", ".join(told)


def _duration(proj) -> float:
    """The master's length in seconds: the import wrote it in shape; a project made another way has its file probed."""
    if "shape" in proj and "duration" in proj["shape"]:
        return float(proj["shape"]["duration"])
    master = _abs(proj["master"])
    if not os.path.exists(master):
        raise StudioError("the video is still being prepared: wait for the import to finish")
    return se.probe(master)["duration"]


def _in_video(proj, start: float, end: float) -> Tuple[float, float, str]:
    """A range of master seconds, held inside the video. This is the one owner of the rule for a time after the end:
    a range that starts at the end or after it is refused with the length of the video, and a range that crosses the
    end stops at the end. Returns the start, the end, and a sentence that says so when the end moved (else "").
    In a clip the range is held inside the clip (_range): a time outside it is refused with the range of the clip,
    and a range that crosses an edge of the clip stops at that edge."""
    if _clip_of(proj) is not None:
        lo, hi = _range(proj)
        if start >= hi or end < lo or (end == lo and start < lo):
            what = f"{_clock(start)} is" if end == start else f"{_span_text(start, end)} is"
            raise StudioError(f"{what} outside this clip, which is {_span_text(lo, hi)} of the video ({round(lo * 1000)} to {round(hi * 1000)} ms "
                              f"on the master): give a time inside the clip")
        if start < lo or end > hi:
            return max(start, lo), min(end, hi), f"{_span_text(start, end)} crossed an edge of the clip ({_span_text(lo, hi)}) and stops there"
        return start, end, ""
    dur = round(_duration(proj), 3)
    if start >= dur:
        what = f"{_clock(start)} is" if end == start else f"{_span_text(start, end)} starts"
        raise StudioError(f"{what} at or after the end of the video, which is {dur:.2f} s long: give a time before {dur:.2f} s")
    if end > dur:
        return start, dur, f"{_span_text(start, end)} crossed the end of the video ({dur:.2f} s) and stops there"
    return start, end, ""


def _size(proj) -> Tuple[int, int]:
    """The master's width and height in pixels: the import wrote them in shape; else the file is probed."""
    if "shape" in proj and "w" in proj["shape"] and "h" in proj["shape"]:
        return int(proj["shape"]["w"]), int(proj["shape"]["h"])
    master = _abs(proj["master"])
    if not os.path.exists(master):
        raise StudioError("the video is still being prepared: wait for the import to finish")
    info = se.probe(master)
    return info["w"], info["h"]


@tool(annotations=ADD, structured_output=True)
def set_canvas(project_id: str, ratio: str, note: str = "") -> OpsAdded:
    """Set the shape of the exported video: "auto" (the shape of the source), "16:9", "16:10", "4:3", "1:1", "4:5" or
    "9:16". The long side keeps the source's pixels. The whole picture stays in view. What fills the space around it
    is the background: a blurred copy of the picture, until set_background chooses another. The project holds one
    canvas: a new call replaces its value and keeps its op id, and remove_op takes it away. The next start_render makes it."""
    proj = load(project_id)
    op = {"op": "canvas", "ratio": ratio, "note": note}
    canvas = _typed(op, "set_canvas")
    w, h = se.canvas_size(canvas.ratio, *_size(proj))
    ids = [set_one(proj, op)]
    return OpsAdded(op_ids=ids, count=1, note=f"the next render is {w} x {h} pixels")


@tool(annotations=ADD, structured_output=True)
def set_background(project_id: str, type: str, color: Optional[str] = None, padding: float = 0.04, corners: str = "regular",
                   note: str = "") -> OpsAdded:
    """Put the picture in a frame on a background. type "solid" needs color as "#rrggbb" (a dark one: "#101828").
    type "blur" is a blurred copy of the picture and takes no color. padding is the margin around the picture, from 0
    to 0.2 of the short side. corners: "none", "regular" or "round". The project holds one background: a new call
    replaces its values and keeps its op id, so each step of a control is the same edit. The next start_render makes
    it. remove_op takes the background away."""
    proj = load(project_id)
    op = {"op": "background", "type": type, "padding": padding, "corners": corners, "note": note}
    if color is not None:
        op["color"] = color
    bg = _typed(op, "set_background")
    op["padding"] = bg.padding  # as the parser read it, so 0 and 0.0 are one op
    if bg.color is not None:
        op["color"] = bg.color  # as the parser wrote it (lowercase), so one colour is one op
    ids = [set_one(proj, op)]
    return OpsAdded(op_ids=ids, count=1, note=f"{bg.type} background, padding {bg.padding}, corners {bg.corners}")


@tool(annotations=ADD, structured_output=True)
def set_crop(project_id: str, x: float, y: float, w: float, h: float, note: str = "") -> OpsAdded:
    """Show only a part of the picture. x, y is the top left corner of the part and w, h its size, each as a part of
    the source picture from 0 to 1: the middle half is x 0.25, y 0.25, w 0.5, h 0.5. The part then fills the canvas as
    far as its shape allows, and the background fills the rest. Refused when the box leaves the picture or a side is
    under 0.1. The project holds one crop: a new call replaces its values and keeps its op id, and remove_op takes it
    away. x 0, y 0, w 1, h 1 shows the whole picture again.
    Look first: get_frame with edited false shows the source picture that x, y, w, h measure. Look again after the
    crop: get_frame with edited true shows the result."""
    proj = load(project_id)
    op = {"op": "crop", "x": x, "y": y, "w": w, "h": h, "note": note}
    crop = _typed(op, "set_crop")
    op.update(x=crop.x, y=crop.y, w=crop.w, h=crop.h)  # as the parser read them, so 0 and 0.0 are one op
    mw, mh = _size(proj)
    ids = [set_one(proj, op)]
    return OpsAdded(op_ids=ids, count=1, note=f"the part is {round(mw * crop.w)} x {round(mh * crop.h)} pixels of the source")


@tool(annotations=ADD, structured_output=True)
def split(project_id: str, at_ms: int, timeline: Timeline, note: str = "") -> OpsAdded:
    """Split the timeline at a moment. A split removes nothing and no render reads it: it is a marker, and the editor
    selects the part between two splits (then cut gives that part's range, or set_camera). Refused at the start, at
    the end, inside a cut, and within 50 ms of another split."""
    proj = load(project_id)
    op = {"op": "split", "at": round(to_master(proj, at_ms, timeline), 3), "note": note}
    at = op["at"]
    begin, dur = _range(proj)  # the whole video, or the part that a clip is
    if at <= begin:
        raise StudioError(f"a split must be after the start of the video; {at} s is not" if begin == 0
                          else f"a split must be after the start of this clip ({begin:.2f} s on the master); {at} s is not")
    if at >= dur:
        raise StudioError(f"a split must be before the end of the video ({dur:.2f} s); {at} s is not")
    mark = _typed(op, "split")
    spans = _spoken_spans(proj)
    for o in _applied_cuts(proj):
        a, b = se.snap_cut(o["start"], o["end"], spans)
        if a < mark.at < b:
            raise StudioError(f"{mark.at} s is inside a cut ({_span_text(a, b)}, op {o['id']}): split outside it, or remove_op that cut first")
    for other in _ops_of(proj, "split"):
        gap_ms = round(abs(other.at - mark.at) * 1000)
        if 0 < gap_ms < 50:
            raise StudioError(f"a split exists at {other.at} s, less than 50 ms from {mark.at} s: use that one")
    ids = add_ops(proj, [op])
    return OpsAdded(op_ids=ids, count=1, note=f"split at {_span_text(mark.at, mark.at).split('-')[0]}")


def _run_range(proj, ws: List[Dict[str, Any]], run: List[int]) -> Tuple[float, float]:
    """The range that removes a run of words that follow each other: each edge halfway into the pause beside the run.
    A run that holds the first word of the video (of a clip: of its part) starts at the start of the video (of the
    clip), and a run that holds the last word ends at its end: no piece of some tenths of a second stays there."""
    a, b = ws[run[0]], ws[run[-1]]
    has = _in_part(proj, ws)
    begin, finish = _range(proj)
    if run[0] == has[0]:
        start = begin
    else:
        prev_end = ws[run[0] - 1]["end"]
        start = max(prev_end, a["start"] - (a["start"] - prev_end) / 2)
    if run[-1] == has[-1]:
        end = finish
    else:
        next_start = ws[run[-1] + 1]["start"]
        end = min(next_start, b["end"] + (next_start - b["end"]) / 2)
    return round(start, 3), round(end, 3)


def _reach_text(proj, ops: List[Dict[str, Any]]) -> List[str]:
    """What the note of a word cut says when a cut reaches the start or the end of the video (of a clip: of the clip)."""
    begin, finish = _range(proj)
    what = "clip" if _clip_of(proj) is not None else "video"
    told = []
    if any(o["start"] <= begin for o in ops):
        told.append(f"the cut of the first word starts at the start of the {what}")
    if any(o["end"] >= round(finish, 3) for o in ops):
        told.append(f"the cut of the last word ends at the end of the {what}")
    return told


@tool(annotations=ADD, structured_output=True)
def cut_by_transcript(project_id: str, word_indices: List[int], note: str = "") -> OpsAdded:
    """Cut words by index (from get_transcript). Consecutive indices become one cut, edges halfway into the pauses.
    A cut that holds the first word starts at the start of the video, and one that holds the last word ends at its
    end (in a clip: at the edges of the clip), and the note says so. Between two words that touch, the edge is the
    edge of the word, and the render puts it on the frame toward the kept side, so no frame of a cut word stays.
    The answer gives what the render removes: real_start_ms and real_end_ms for one cut, and cuts for each."""
    proj = load(project_id)
    ws = words_of(proj)
    idx = sorted(set(word_indices))
    if not idx or idx[0] < 0 or idx[-1] >= len(ws):
        raise StudioError(f"word indices must be in 0..{len(ws) - 1}")
    _words_in_part(proj, ws, idx)
    runs, run = [], [idx[0]]
    for i in idx[1:]:
        if i == run[-1] + 1:
            run.append(i)
        else:
            runs.append(run)
            run = [i]
    runs.append(run)
    ops = []
    for r in runs:
        start, end = _run_range(proj, ws, r)
        ops.append({"op": "cut", "start": start, "end": end, "note": note or "cut words"})
    spans = _spoken_spans(proj)
    moved = _moved_text(ops, spans)
    ids = add_ops(proj, ops)
    made, said = _cuts_made(ops, ids, spans)
    seconds = sum(c.real_end_ms - c.real_start_ms for c in made["cuts"]) / 1000.0  # what the render removes
    return OpsAdded(op_ids=ids, count=len(ids), seconds=round(seconds, 3), note="; ".join(_reach_text(proj, ops) + moved + [said]), **made)


@tool(annotations=ADD, structured_output=True)
def fix_words(project_id: str, words: List[Dict[str, Any]], note: str = "") -> OpsAdded:
    """Correct the text of words the transcriber wrote wrongly: [{"index", "text"}], indices from get_transcript.
    get_transcript and the editor then show the new text. The word's times, the cuts and the sound stay. One word
    stays one word (no space); punctuation is part of the text ("three."). The latest fix of a word wins. A fix
    follows its word when transcribe_again makes the words again.
    A fix belongs to the words, so it has one home: the video. A clip has the words of its video: a fix that you make
    in a clip is stored in the video, and a fix in the video shows in each clip that has the word. One call fixes the
    word for the video and each of its clips, and the note names the video. A clip whose export is older than the fix
    is exported again by export_clips. remove_op takes a fix away, on the video. find_words finds each place of a word."""
    proj = load(project_id)
    n = len(words_of(proj))
    if n == 0:
        raise StudioError("this video has no words to fix; transcribe_again finds its words")
    if not words:
        raise StudioError("words is empty: give one {'index', 'text'} for each word to fix")
    heard = _heard_words(proj)
    ops, told = [], []
    for k, w in enumerate(words):
        where = f"words[{k}]"
        asked = {"op": "word", **{key: w[key] for key in ("index", "text") if key in w}, "note": note}
        try:
            index, text, _ = se.word_target(asked, where)
        except se.OpsError as exc:
            raise StudioError(str(exc)) from None
        if index >= n:
            raise StudioError(f"{where}: word index {index} is out of 0..{n - 1}; get_transcript shows the indices")
        _words_in_part(proj, heard, [index])  # in a clip: only the words of its part
        # start and was name the word itself, so the fix can follow it to a new transcript (transcribe_again).
        # was is the transcriber's text, also when the word has a fix already: the same fix has the same id.
        op = {**asked, "start": float(heard[index]["start"]), "was": se.word_text(heard[index])}
        _typed(op, where)
        ops.append(op)
        told.append(f"word {index} is now {text!r}")
    # The one home of a word fix is the video: a clip writes its fix there, and each copy that a clip of 0.12.x holds
    # moves there first, so that the new fix is the latest one.
    clip = _clip_of(proj)
    home_id = project_id if clip is None else clip["of"]
    _gather_word_ops(home_id)
    ids = set_ops({"id": home_id}, ops)
    if clip is not None:
        told.append(f"the fix is stored in {home_id}, the video that this clip is a part of, so the video and each of its clips show it")
    elif _clips(home_id):
        told.append("each clip of this video that has the word shows the fix: export_clips renders those clips again")
    return OpsAdded(op_ids=ids, count=len(ids), note="; ".join(told))


# ------------------------------------------------------------------ find a word

FIND_MAX = 50   # the matches that one answer of find_words holds at most


class WordMatch(TypedDict):
    index: int
    last_index: int
    start_ms: int
    text: str
    sentence: str


class WordsFound(TypedDict):
    count: int
    matches: List[WordMatch]


def _bare_word(text: str) -> str:
    """A word as a search compares it: small letters, and only its letters, its digits and its apostrophe. This is
    the rule of the page's search (findPhrase in ui/src/model.ts). A curly apostrophe counts as a straight one, so
    "we're" finds the word however the transcript writes it."""
    return "".join(ch for ch in text.lower().replace("’", "'").replace("‘", "'") if ch.isalnum() or ch == "'")


@tool(annotations=READ, structured_output=True)
def find_words(project_id: str, query: str) -> WordsFound:
    """Find each place where a word or a phrase is said: the words of the query in their order, with no regard to
    case and punctuation, over the words as the script shows them (a word that fix_words corrected has its new text).
    The last word of the query can be the start of a word ("ed" finds "Eddie"). Use it to find each place of a wrong
    name before fix_words, and to find a moment that the person names by its words.
    Returns count (each place) and matches, 50 at most: for each one the index of its first word and of its last
    word (fix_words, cut_by_transcript and create_clip take them), start_ms on the master, its text, and its
    sentence. A clip gives only the places in its part. Refused: a query with no letter and no digit."""
    proj = load(project_id)
    ws = words_of(proj)
    want = [bare for bare in (_bare_word(part) for part in query.split()) if bare]
    if not want:
        raise StudioError(f"the query {query!r} has no letter and no digit: give a word or a phrase, for example a name")
    # Each word of a video, and the words of the part of a clip. A word that merge_words wrote as some words is some
    # words of the search, each with its index, and a word that a merge took into another one is in none.
    has, said = [], []
    for i in _in_part(proj, ws):
        if "merged" in ws[i]:
            continue
        for part in _shown(ws[i]).split():
            has.append(i)
            said.append(_bare_word(part))
    sentences = _sentences(ws)
    last = len(want) - 1
    matches: List[WordMatch] = []
    count = 0
    for k in range(len(said) - last):
        if all(said[k + j] == want[j] for j in range(last)) and said[k + last].startswith(want[last]):
            count += 1
            if len(matches) < FIND_MAX:
                first_i, last_i = has[k], has[k + last]
                a, b = next(pair for pair in sentences if pair[0] <= first_i <= pair[1])
                matches.append({"index": first_i, "last_index": last_i, "start_ms": round(ws[first_i]["start"] * 1000),
                                "text": " ".join(_shown(ws[i]) for i in range(first_i, last_i + 1)),
                                "sentence": " ".join(_shown(ws[i]) for i in range(a, b + 1))})
    return {"count": count, "matches": matches}


# ------------------------------------------------------------------ doubtful words: the words that the transcriber was not sure of

DOUBT_BELOW = 0.6   # a spoken word with a confidence under this is doubtful (round 9: each wrong word of her episode was under it)


class DoubtfulWord(TypedDict):
    index: int
    text: str
    confidence: Optional[float]
    start_ms: int
    sentence: str
    second: Optional[str]                  # what the second transcriber heard there, null before a check
    proposal: Optional[Dict[str, Any]]     # {"first", "last", "text"} of that check, or null


class DoubtfulWords(TypedDict):
    count: int
    words: List[DoubtfulWord]


def _read_by_person(proj) -> set:
    """The indices of the words that a word op covers: a person (or an agent for the person) has read them."""
    read: set = set()
    for f in _word_fixes(proj):
        read.update(range(f.index, (f.index if f.last is None else f.last) + 1))
    return read


def _second_opinions(proj) -> Dict[int, Dict[str, Any]]:
    """The stored result of the last check of each word (check_words, the import's step "check"), by word index:
    {"index", "second", "second_confidence", "agree", "proposal"}. It has one home, the video: a clip reads the one of
    its video, as it reads its words. A project that was never checked has none."""
    clip = _clip_of(proj)
    home = proj if clip is None else load(clip["of"])
    rec = home.get("word_check")
    if not isinstance(rec, dict):
        return {}
    return {int(r["index"]): r for r in rec.get("words", []) if isinstance(r, dict) and isinstance(r.get("index"), int)}


def _low(w: Dict[str, Any]) -> bool:
    return "confidence" in w and w["confidence"] is not None and float(w["confidence"]) < DOUBT_BELOW


def _doubtful(proj, ws: List[Dict[str, Any]]) -> List[int]:
    """The one owner of the doubtful words of a project (of a clip: its part only), in order: each spoken word that
    no word op covers, and whose confidence is under DOUBT_BELOW or whose stored second opinion proposes other words
    (round 10: 'king' and 'every suite' were wrong at a confidence of 0.6 or more). A word with no confidence and no
    second opinion is not doubtful."""
    read = _read_by_person(proj)
    second = _second_opinions(proj)
    return [i for i in _in_part(proj, ws) if i not in read and se.is_spoken(ws[i])
            and (_low(ws[i]) or (i in second and second[i].get("proposal") is not None))]


def _store_word_check(home_id: str, rows: List[Dict[str, Any]], asked: List[int], seconds: float) -> None:
    """Keep the result of a check in the video: the rows of the words that it heard replace their older rows. Only a
    row that a page or a tool needs is kept: a proposal, or a word under DOUBT_BELOW."""
    keep_keys = ("index", "second", "second_confidence", "agree", "proposal")

    def apply(p):
        old = p.get("word_check") if isinstance(p.get("word_check"), dict) else {}
        heard = set(asked)
        kept = [r for r in old.get("words", []) if isinstance(r, dict) and r.get("index") not in heard]
        new = [{k: r[k] for k in keep_keys} for r in rows if r["proposal"] is not None
               or (r["confidence"] is not None and float(r["confidence"]) < DOUBT_BELOW)]
        p["word_check"] = {"heard": len(heard), "seconds": round(seconds, 1), "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                           "words": sorted(kept + new, key=lambda r: r["index"])}
    update(home_id, apply)


def _sentence_of(ws: List[Dict[str, Any]], sentences: List[List[int]], i: int) -> str:
    a, b = next(pair for pair in sentences if pair[0] <= i <= pair[1])
    return " ".join(_shown(ws[k]) for k in range(a, b + 1))


@tool(annotations=READ, structured_output=True)
def list_doubtful_words(project_id: str, limit: int = 100) -> DoubtfulWords:
    """The words that the transcriber was not sure of, that no fix_words (or merge_words) covers: each spoken word with
    a confidence under 0.6, and each word where the stored second opinion (check_words, or the import's check) heard
    other words. A wrong word of the subtitles is nearly always one of these. The person fixes them in the editor
    (Check words), or the agent does: fix_words applies a correction, and mark_words_read keeps a word as written.
    Returns count (each doubtful word) and words, `limit` at most: for each one its index, its text, its confidence,
    start_ms on the master, its sentence, second (what the second transcriber heard, null before a check) and proposal.
    A clip gives the words of its part only. get_transcript marks the same words with a leading '!'."""
    proj = load(project_id)
    ws = words_of(proj)
    found = _doubtful(proj, ws)
    sentences = _sentences(ws)
    second = _second_opinions(proj)
    rows: List[DoubtfulWord] = [{"index": i, "text": _shown(ws[i]),
                                 "confidence": round(float(ws[i]["confidence"]), 3) if ws[i].get("confidence") is not None else None,
                                 "start_ms": round(ws[i]["start"] * 1000), "sentence": _sentence_of(ws, sentences, i),
                                 "second": second[i]["second"] if i in second else None,
                                 "proposal": second[i]["proposal"] if i in second else None}
                                for i in found[:max(0, limit)]]
    return {"count": len(found), "words": rows}


@tool(annotations=ADD, structured_output=True)
def mark_words_read(project_id: str, indices: List[int]) -> OpsAdded:
    """Keep the words of `indices` as they are written: a person read them and they are right. Each one is then not
    doubtful (list_doubtful_words, the '!' of get_transcript, the editor's Check words). It is fix_words with each
    word's own text, one word op for each word: remove_op takes it back. A word that a word op covers already is read,
    and is left as it is."""
    proj = load(project_id)
    ws = words_of(proj)
    if not ws:
        raise StudioError("this video has no words; transcribe_again finds its words")
    bad = [i for i in indices if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(ws)]
    if bad or not indices:
        raise StudioError(f"indices must be word indices from 0 to {len(ws) - 1} (get_transcript shows them), got {bad[0] if bad else indices!r}")
    read = _read_by_person(proj)
    todo = [{"index": i, "text": _shown(ws[i])} for i in sorted(set(indices)) if i not in read]
    if not todo:
        return OpsAdded(op_ids=[], count=0, note="each of these words is read already")
    return fix_words(project_id, todo, note="Marked as right in the editor")


@tool(annotations=ADD, structured_output=True)
def merge_words(project_id: str, first: int, last: int, text: str, note: str = "") -> OpsAdded:
    """Write `text` over the words first to last (indices from get_transcript): the transcriber split one word into
    two ("Sun" "Flowers" for "sunflowers": merge_words(i, i + 1, "sunflowers")), or heard one word where some
    were said (merge_words(i, i, "to catch you.") writes 3 words over 1). text holds words with one space between
    them, with their punctuation. Word `first` then shows the text and lasts to the end of word `last`; the words
    after it up to `last` keep their indices and show nowhere (the script, find_words, the captions). The sound and
    the cuts stay. It is a word op, as fix_words makes, with one home, the video: remove_op takes it back."""
    proj = load(project_id)
    heard = _heard_words(proj) if proj.get("transcript") else []
    n = len(heard)
    if n == 0:
        raise StudioError("this video has no words to merge; transcribe_again finds its words")
    for value in (first, last):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
            raise StudioError(f"first and last must be word indices from 0 to {n - 1} (get_transcript shows them), got {value!r}")
    _words_in_part(proj, heard, [first, last])
    op = {"op": "word", "index": first, "last": last, "text": " ".join(str(text).split()), "note": note,
          "start": float(heard[first]["start"]), "was": " ".join(se.word_text(heard[k]) for k in range(first, last + 1))}
    _typed(op, "merge_words")
    clip = _clip_of(proj)
    home_id = project_id if clip is None else clip["of"]
    _gather_word_ops(home_id)
    ids = set_ops({"id": home_id}, [op])
    told = [f"words {first} to {last} are now {op['text']!r}"]
    if clip is not None:
        told.append(f"the merge is stored in {home_id}, the video that this clip is a part of")
    return OpsAdded(op_ids=ids, count=len(ids), note="; ".join(told))


def _second_transcriber(proj, progress) -> "words_check.HearMany":
    """The `hear_many` of check_words: the local Whisper of kit.py (one model load for the whole job), as
    transcribe.run loads it, on the samples of the project's own sound, with the names of its speakers in the prompt.
    All windows go in one call of faster-whisper's BatchedInferencePipeline, packed in parts of 29 s at most
    (words_check.batched_hearer)."""
    import kit
    import transcribe
    import words_check
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    if not os.path.exists(os.path.join(kit.WHISPER, "model.bin")):
        raise StudioError("check_words uses the local Whisper (1622 MB), and it is not on your computer because a service transcribes "
                          "(list_services). The words of a service carry its own confidence: list_doubtful_words lists the low ones")
    progress(0.02, "Reading the sound")
    audio = transcribe._pcm(_audio_of(proj))
    progress(0.05, "Loading the transcriber")
    model = WhisperModel(kit.WHISPER, device="cpu", compute_type="int8", cpu_threads=max(1, min(8, os.cpu_count() or 4)))
    names = sorted(set(_speaker_names(proj, words_of(proj)).values()))
    return words_check.batched_hearer(BatchedInferencePipeline(model), audio, names)


def _run_word_check(project_id: str, asked: List[int], progress, report_all: bool = False) -> Dict[str, Any]:
    """Hear the words of `asked` again, keep the result in the video (_store_word_check), and give the result of
    check_words. The rows given: each word of `asked` when report_all, else each word that is doubtful after the check
    (under DOUBT_BELOW, or with a proposal)."""
    import words_check
    proj = load(project_id)
    ws = words_of(proj)
    t0 = time.time()
    rows: List[Dict[str, Any]] = []
    if asked:
        try:
            got = _second_transcriber(proj, progress)
            spread = lambda f: progress(0.1 + 0.89 * f, "Hearing the words again")  # noqa: E731
            if getattr(got, "batched", False):
                rows = words_check.opinions(ws, _sentences(ws), asked, progress=spread, hear_many=got)
            else:
                rows = words_check.opinions(ws, _sentences(ws), asked, got, spread)
        except StudioError:
            raise
        except Exception as exc:
            raise RuntimeError(f"check_words stopped while it heard the words again ({se.redact(str(exc))[:200]}): call check_words again") from None
    seconds = time.time() - t0
    clip = _clip_of(proj)
    _store_word_check(project_id if clip is None else clip["of"], rows, asked, seconds)
    shown = rows if report_all else [r for r in rows if r["proposal"] is not None or (r["confidence"] is not None and float(r["confidence"]) < DOUBT_BELOW)]
    proposals = {(p["first"], p["last"], p["text"]) for r in shown if (p := r["proposal"]) is not None}
    return {"count": len(shown), "heard": len(asked), "proposals": len(proposals), "agree": sum(1 for r in shown if r["agree"]),
            "seconds": round(seconds, 1), "words": shown}


def _spoken_in_part(proj, ws: List[Dict[str, Any]]) -> List[int]:
    return [i for i in _in_part(proj, ws) if se.is_spoken(ws[i])]


@tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False), structured_output=True)
def check_words(project_id: str, indices: Optional[List[int]] = None, every_word: Optional[bool] = None) -> JobState:
    """A second opinion on words: the local Whisper hears again the sentence of each word (8 s at most, with 0.5 s
    on each side), all windows in one batched pass, and its words are compared by time. The words: those of
    `indices`; else each spoken word when every_word is true; else the doubtful words (list_doubtful_words). Use
    every_word only on a short part: the comparison by time is not exact, and on a whole episode it proposed other
    words for about 4 of 10 sure words. The import checks the doubtful words already. A job: poll
    get_job. Its result: heard (the words heard), count (the rows given), proposals (the count of different
    proposals), agree, seconds, and words: a row for each word of `indices`, else for each word that is doubtful after
    the check: {"index", "text", "confidence", "second": what Whisper heard at that time (one word, a few, or ""),
    "second_confidence", "agree", "proposal": {"first", "last", "text"} or null}. The result is kept in the video:
    a word where the second transcriber proposes other words is doubtful, also when the first one was sure of it, and
    the editor shows it to the person (Check words). The job changes no op. Read each proposal in its sentence: apply
    one that the context supports with fix_words (first == last, one word) or merge_words (first < last, or more words
    than first to last), and keep a word that is right with mark_words_read. A name, a place or a number that the two
    transcribers do not agree on is a question for the person."""
    proj = load(project_id)
    ws = words_of(proj)
    if not ws:
        raise StudioError("this video has no words to check; transcribe_again finds its words")
    if indices is not None:
        bad = [i for i in indices if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(ws)]
        if bad:
            raise StudioError(f"indices must be word indices from 0 to {len(ws) - 1} (get_transcript shows them), got {bad[0]!r}")
        _words_in_part(proj, ws, list(indices))
        asked = sorted(set(indices))
    elif every_word:
        asked = _spoken_in_part(proj, ws)
    else:
        asked = _doubtful(proj, ws)

    def work(job_id: str, progress) -> Dict[str, Any]:
        return _run_word_check(project_id, asked, progress, report_all=indices is not None)
    return _start_job(project_id, "transcribe", work)


def _doubtful_view(proj, ws: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    second = _second_opinions(proj)
    return [{"index": i, "confidence": round(float(ws[i]["confidence"]), 3) if ws[i].get("confidence") is not None else None,
             "second": second[i]["second"] if i in second else None, "proposal": second[i]["proposal"] if i in second else None}
            for i in _doubtful(proj, ws)]


def _check_sentence(got: Dict[str, Any]) -> str:
    n = got["count"]
    h = got["heard"]
    if h == 0:
        return "No doubtful word to hear again"
    return f"{h} word{'s' if h != 1 else ''} heard again in {got['seconds']:g} s: {n} doubtful word{'s' if n != 1 else ''}"


def _import_check(pid: str, on: Any) -> str:
    """The import's step "check" (importer.run): hear the doubtful words of the new video again and keep the result,
    so the editor shows the second opinion of each one at once. Its sentence is the detail of the step. Not each
    word: on her episode a check of each word proposed other words for 2608 of 6938 words (words_check.batched_hearer)."""
    proj = load(pid)
    ws = words_of(proj)
    return _check_sentence(_run_word_check(pid, _doubtful(proj, ws), lambda f, text="": on(f)))


def _import_fillers(pid: str) -> int:
    """The import's count of fillers that can go: the fillers that remove_fillers cuts (its plan), so the count that
    setup_video offers is the count that the cut removes."""
    return sum(1 for f in _filler_plan(load(pid))[0] if f["will_cut"])


def _doubtful_in_export(proj) -> int:
    """The doubtful words that an export of the project shows: the doubtful words that no applied cut removes."""
    ws = words_of(proj)
    gone = {i for o in _applied_cuts(proj) for i in _words_of_cut(o, ws)}
    return sum(1 for i in _doubtful(proj, ws) if i not in gone)


# ------------------------------------------------------------------ cuts that follow the sound

Mode = Literal["natural", "fast", "faster"]
# For each mode: the shortest quiet range that it takes, and what it leaves of that range, in ms.
SILENCE_MODES: Dict[str, Tuple[int, int]] = {"natural": (800, 400), "fast": (500, 250), "faster": (300, 150)}
MIN_CUT_S = 0.05    # a cut shorter than this is not added
COVERED = 0.5       # a range counts as cut already when the cut ops overlap this share of it, or more


class TimeRange(TypedDict):
    start_ms: int
    end_ms: int


class Silences(TypedDict):
    mode: str
    count: int
    seconds: float
    ranges: List[TimeRange]


def _master_step(proj) -> Optional[Dict[str, Any]]:
    """The pipeline step that makes the master of this project (for a clip: of its video), while it is pending or
    working; None when no step makes it now."""
    owner = proj
    if isinstance(proj.get("clip"), dict) and proj["clip"].get("of"):
        try:
            owner = load(str(proj["clip"]["of"]))
        except Exception:
            return None
    return next((s for s in owner.get("pipeline") or [] if s["id"] == "master" and s["status"] in ("pending", "working")), None)


def _wait_for_master(proj, progress) -> None:
    """An export of a talk on cameras that starts before its full-quality copy exists waits for it, and says how far
    it is. The copy failing stops the export with its reason. The project is read again at each look: the import writes
    the step's state, and a copy read once never changes (a wait on it never ended)."""
    master = _abs(proj["master"])
    while not os.path.exists(master):
        proj = load(proj["id"])  # a project that is gone raises here, and the export stops
        st = _master_step(proj)
        if st is None:
            if os.path.exists(master):
                return
            owner = load(str(proj["clip"]["of"])) if isinstance(proj.get("clip"), dict) and proj["clip"].get("of") else proj
            failed = next((s for s in owner.get("pipeline") or [] if s["id"] == "master" and s["status"] == "failed"), None)
            raise RuntimeError("the full-quality copy could not be made: " + (failed["detail"] if failed else "it is missing") + ". Import the cameras again")
        if progress:
            progress(0.0, f"Waiting for the full-quality copy: {round(float(st.get('progress') or 0) * 100)} %")
        time.sleep(1.0)


def _audio_of(proj) -> str:
    """The file that holds the project's sound: the episode audio when the project has one, and the master when not."""
    media = proj["master"]
    if "audio_media" in proj and proj["audio_media"]:
        media = proj["audio_media"]
    return se.cached(_abs(media))


def _quiet(proj) -> List[Tuple[float, float]]:
    """Each quiet range of the project's sound, in master time. quiet.py measures it one time and keeps it in the
    project's quiet.json. The silence, filler and buffer tools read the sound here and in no other place."""
    audio = _audio_of(proj)
    if not os.path.exists(audio):
        raise StudioError("the video is still being prepared: wait for the import to finish")
    clip = _clip_of(proj)
    # A clip has the sound of its parent, so the parent's quiet.json is the one store, and the sound is measured one time.
    home = proj["id"] if clip is None else clip["of"]
    try:
        found = quiet.project_quiet(audio, _path(home, "quiet.json"))
    except quiet.QuietError as exc:
        raise StudioError(f"the sound of this video cannot be measured: {exc}") from None
    if clip is None:
        return found
    lo, hi = _range(proj)
    return [(max(a, lo), min(b, hi)) for a, b in found if a < hi and b > lo]  # the quiet of the clip's part only


def _applied_spans(proj) -> List[Tuple[float, float]]:
    """The (start, end) of each part that the export does not have, in master seconds: each cut that removes
    something, and for a clip the two parts outside its range. _applied_cuts is the one reader of the cut ops: a
    proposed cut waits for the person and is not in it."""
    return [(o["start"], o["end"]) for o in _applied_cuts(proj)] + _outside(proj)


def _is_covered(a: float, b: float, cuts: List[Tuple[float, float]]) -> bool:
    """A range is cut already when the cut ops overlap COVERED of it, or more."""
    return sum(max(0.0, min(b, e) - max(a, s)) for s, e in cuts) >= COVERED * (b - a) - 1e-9


def _new_cuts(proj, ranges: List[Tuple[float, float]], note: str) -> Tuple[List[Dict[str, Any]], float]:
    """The cut ops for ranges that the sound gave (a silence, a filler, a buffer), and the seconds that the render
    removes for them. Such a cut takes no part of a word: an edge inside a word time moves out of that word into the
    cut (smartedit.shrink_cut), and the op holds that range, so the render finds no edge inside a word and removes
    the range as it is stored. A range of which less than MIN_CUT_S goes is left out."""
    spans = _spoken_spans(proj)
    ops, seconds = [], 0.0
    for a, b in ranges:
        real_a, real_b = se.shrink_cut(a, b, spans)
        real_a, real_b = round(real_a, 3), round(real_b, 3)
        if real_b - real_a < MIN_CUT_S:
            continue
        ops.append({"op": "cut", "start": real_a, "end": real_b, "note": note})
        seconds += real_b - real_a
    return ops, round(seconds, 2)


def _as_ranges(ops: List[Dict[str, Any]]) -> List[TimeRange]:
    return [{"start_ms": int(round(o["start"] * 1000)), "end_ms": int(round(o["end"] * 1000))} for o in ops]


def _silence_cuts(proj, mode: str) -> Tuple[List[Dict[str, Any]], float, int]:
    """The cuts of one mode: the middle of each quiet range of the mode's length or more that no cut covers yet.
    Returns the ops, the seconds that they remove, and the count of silences that a word time lies over, so that the
    render would remove nothing there."""
    if mode not in SILENCE_MODES:
        raise StudioError(f"unknown mode {mode!r}: use natural, fast or faster")
    min_ms, keep_ms = SILENCE_MODES[mode]
    have = _applied_spans(proj)
    half = keep_ms / 2000.0
    spans = _spoken_spans(proj)
    ranges = []
    for a, b in _quiet(proj):
        if (b - a) * 1000 < min_ms - 1e-6 or _is_covered(a, b, have):
            continue
        # The cut that this silence would get (out of each word). When a cut covers that range already, the silence is cut.
        would_a, would_b = se.shrink_cut(a + half, b - half, spans)
        if would_b - would_a >= MIN_CUT_S and _is_covered(would_a, would_b, have):
            continue
        ranges.append((a + half, b - half))
    ops, seconds = _new_cuts(proj, ranges, "silence")
    return ops, seconds, len(ranges) - len(ops)


@tool(annotations=READ, structured_output=True)
def get_silences(project_id: str, mode: Mode = "natural") -> Silences:
    """Read the silences that remove_silences would cut, and cut nothing. It reads the sound, not the gaps between
    word times: a silence is a stretch where the audio is quiet. natural takes 800 ms or more, fast 500 ms, faster 300 ms.
    Returns the count, the seconds saved and each range in master time. Call it first when the person asks
    "how much would that save", and say the count and the seconds before you cut."""
    ops, seconds, _under_words = _silence_cuts(load(project_id), mode)
    return {"mode": mode, "count": len(ops), "seconds": seconds, "ranges": _as_ranges(ops)}


@tool(annotations=ADD, structured_output=True)
def remove_silences(project_id: str, mode: Mode = "natural") -> OpsAdded:
    """Shorten the silences in the sound: exactly the ranges that get_silences reports for the same mode. It reads
    the audio, not word times. natural leaves 400 ms of each silence of 800 ms or more, fast leaves 250 ms of 500 ms
    or more, faster leaves 150 ms of 300 ms or more. The note says the count and the seconds.
    Call get_silences first when the person wants the count before the cut."""
    proj = load(project_id)
    ops, seconds, under_words = _silence_cuts(proj, mode)
    kept = ""
    if under_words:
        kept = (f" {under_words} silence{'s' if under_words != 1 else ''} of the sound lie{'s' if under_words == 1 else ''} under a word time,"
                " and the render keeps each cut out of a word, so nothing is cut there. transcribe_again measures the word times again.")
    if not ops:
        return OpsAdded(op_ids=[], note=f"No silence of {SILENCE_MODES[mode][0]} ms or more can be cut, so nothing is cut.{kept}")
    ids = add_ops(proj, ops)
    return OpsAdded(op_ids=ids, count=len(ids), seconds=seconds,
                    note=f"{len(ids)} silence{'s' if len(ids) != 1 else ''} cut: the video is {seconds:.1f} s shorter.{kept}")


FILLER_REACH_S = 0.4      # an edge of a filler moves this far at most, to the place where the sound starts or stops
FILLER_TOUCH_S = 0.03     # a quiet range touches an edge of a filler when it is this near
FILLER_SIDE_MS = 60       # quiet of this length on each side: the filler stands alone
FILLER_PAUSE_MS = 300     # a quiet range of this length that touches the filler is its pause, and goes with it
FILLER_KEEP_MS = SILENCE_MODES["fast"][1]    # what stays of that pause


class Filler(TypedDict):
    index: int
    text: str
    start_ms: int
    end_ms: int
    will_cut: bool
    reason: str


class Fillers(TypedDict):
    found: int
    will_cut: int
    seconds: float
    fillers: List[Filler]
    note: str


FILLERS_NOTE = ("This counts only the fillers that the transcript wrote down as words. A filler that the transcriber did not write "
                "is not in the count: when the person still hears one, find its time with get_transcript and cut it with cut. "
                "A filler that stays in the sound has no caption while the subtitles hide the fillers (set_subtitles hide_fillers).")


def _is_filler(word: Dict[str, Any]) -> bool:
    return word["word"].lower().strip(".,?!") in FILLERS


def _filler_sound(a0: float, b0: float, lo: float, hi: float, quiet_ranges: List[Tuple[float, float]]) -> Tuple[float, float]:
    """The edges of a filler in the sound. The word times are a guess of the transcriber, so each edge moves to the
    nearest place where quiet and sound meet, FILLER_REACH_S away at most. An edge that would pass lo or hi (the
    middle of the word before and of the word after) stays at its word time."""
    a, b = a0, b0
    inside_a = [(qs, qe) for qs, qe in quiet_ranges if qs <= a0 < qe]
    before_a = [qe for qs, qe in quiet_ranges if qe <= a0]
    if inside_a and inside_a[0][1] < b0:
        a = inside_a[0][1]              # the word time starts in quiet: the sound starts where that quiet ends
    elif not inside_a and before_a:
        a = before_a[-1]                # the word time starts in sound: the sound starts where the last quiet ended
    inside_b = [(qs, qe) for qs, qe in quiet_ranges if qs < b0 <= qe]
    after_b = [qs for qs, qe in quiet_ranges if qs >= b0]
    if inside_b and inside_b[0][0] > a0:
        b = inside_b[0][0]
    elif not inside_b and after_b:
        b = after_b[0]
    if abs(a - a0) > FILLER_REACH_S or a < lo:
        a = a0
    if abs(b - b0) > FILLER_REACH_S or b > hi:
        b = b0
    return a, b


def _filler_cut(a: float, b: float, quiet_ranges: List[Tuple[float, float]]) -> Tuple[Optional[Tuple[float, float]], str]:
    """The range to cut for a filler whose sound is a..b, and the reason in words. No range: the filler stays."""
    before = [(qs, qe) for qs, qe in quiet_ranges if abs(qe - a) <= FILLER_TOUCH_S or qs <= a < qe]
    after = [(qs, qe) for qs, qe in quiet_ranges if abs(qs - b) <= FILLER_TOUCH_S or qs < b <= qe]
    before.sort(key=lambda q: q[1] - q[0])    # the longest quiet range that touches the edge is the last one
    after.sort(key=lambda q: q[1] - q[0])
    ms_before = max([0] + [int(round((qe - qs) * 1000)) for qs, qe in before])
    ms_after = max([0] + [int(round((qe - qs) * 1000)) for qs, qe in after])
    keep = FILLER_KEEP_MS / 1000.0
    if ms_before >= FILLER_PAUSE_MS and ms_after >= FILLER_PAUSE_MS:
        return (before[-1][0] + keep / 2, after[-1][1] - keep / 2), f"a pause on each side ({ms_before} ms and {ms_after} ms): {FILLER_KEEP_MS} ms of them stay"
    if ms_after >= FILLER_PAUSE_MS:
        return (a, after[-1][1] - keep), f"a pause of {ms_after} ms after it goes with it, less {FILLER_KEEP_MS} ms"
    if ms_before >= FILLER_PAUSE_MS:
        return (before[-1][0] + keep, b), f"a pause of {ms_before} ms before it goes with it, less {FILLER_KEEP_MS} ms"
    if ms_before >= FILLER_SIDE_MS and ms_after >= FILLER_SIDE_MS:
        return (a, b), f"it stands alone: {ms_before} ms of quiet before it and {ms_after} ms after it"
    return None, (f"it runs into the words beside it: {ms_before} ms of quiet before it and {ms_after} ms after it, "
                  f"and a filler needs {FILLER_SIDE_MS} ms on each side or a pause of {FILLER_PAUSE_MS} ms on one side")


def _filler_plan(proj) -> Tuple[List[Filler], List[Dict[str, Any]], float]:
    """Each filler word of the transcript with what the sound says about it, the cut ops for those that can go, and
    the seconds that those cuts remove."""
    ws = words_of(proj)
    picks = [i for i in _in_part(proj, ws) if _is_filler(ws[i])]  # a clip has the fillers of its part only
    if not picks:
        return [], [], 0.0
    quiet_ranges = _quiet(proj)
    have = _applied_spans(proj)
    begin, length = _range(proj)
    rows: List[Filler] = []
    ops: List[Dict[str, Any]] = []
    total = 0.0
    for i in picks:
        w = ws[i]
        a0, b0 = float(w["start"]), float(w["end"])
        # The cut stays out of the word before and the word after, and an edge never moves past the middle of one.
        floor, lo = begin, begin
        if i > 0:
            floor, lo = min(float(ws[i - 1]["end"]), a0), (float(ws[i - 1]["start"]) + float(ws[i - 1]["end"])) / 2
        ceiling, hi = length, length
        if i + 1 < len(ws):
            ceiling, hi = max(float(ws[i + 1]["start"]), b0), (float(ws[i + 1]["start"]) + float(ws[i + 1]["end"])) / 2
        a, b = _filler_sound(a0, b0, lo, hi, quiet_ranges)
        row: Filler = {"index": i, "text": w["word"], "start_ms": int(round(a * 1000)), "end_ms": int(round(b * 1000)),
                       "will_cut": False, "reason": ""}
        rows.append(row)
        if _is_covered(a0, b0, have):
            row["reason"] = "a cut covers it already"
            continue
        span, row["reason"] = _filler_cut(a, b, quiet_ranges)
        if span is None:
            continue
        # The render does not let a cut edge stand inside a word, so the cut holds the whole word time of the filler.
        start, end = max(min(span[0], a0), floor), min(max(span[1], b0), ceiling)
        new, seconds = _new_cuts(proj, [(start, end)], "filler")
        if not new:
            row["reason"] = "the words beside it leave no room for a cut"
            continue
        row["start_ms"], row["end_ms"] = _as_ranges(new)[0]["start_ms"], _as_ranges(new)[0]["end_ms"]
        row["will_cut"] = True
        ops.extend(new)
        total += seconds
    return rows, ops, round(total, 2)


@tool(annotations=READ, structured_output=True)
def find_fillers(project_id: str) -> Fillers:
    """Read the filler words (um, uh, hmm ...) and what remove_fillers would do with each, and cut nothing. It reads
    the sound around each filler, not the gaps between word times. Returns found, will_cut, the seconds saved, and for
    each filler its word index, its range in master time (the cut, when will_cut is true) and the reason in words.
    Call it first when the person asks "how many fillers" or "how much would that save".
    The count holds only the fillers that the transcript wrote down as words, and the note of the answer says so: a
    filler that the transcriber did not write is not found. A filler that must stay in the sound has no caption while
    the subtitles hide the fillers (set_subtitles hide_fillers, true from the first call)."""
    rows, ops, seconds = _filler_plan(load(project_id))
    return {"found": len(rows), "will_cut": len(ops), "seconds": seconds, "fillers": rows, "note": FILLERS_NOTE}


@tool(annotations=ADD, structured_output=True)
def remove_fillers(project_id: str) -> OpsAdded:
    """Cut the filler words that the sound lets go: exactly the will_cut ranges of find_fillers. A filler goes when
    the audio is quiet on each side of it, or when a pause touches it. Then the pause goes with it, less 250 ms.
    A filler said straight into a word stays: a cut there would join two words in the middle of the voice.
    The note says how many of the fillers were cut and why each other one stays."""
    proj = load(project_id)
    rows, ops, seconds = _filler_plan(proj)
    if not rows:
        return OpsAdded(op_ids=[], note="No filler word is in the transcript, so nothing is cut.")
    note = f"{len(ops)} of {len(rows)} filler{'s' if len(rows) != 1 else ''} cut."
    stays = [f"{r['text']!r} at {_span_text(r['start_ms'] / 1000, r['end_ms'] / 1000).split('-')[0]}: {r['reason']}" for r in rows if not r["will_cut"]]
    if stays:
        note += " These stay: " + "; ".join(stays) + "."
    ids = add_ops(proj, ops)
    return OpsAdded(op_ids=ids, count=len(ids), seconds=seconds, note=note)


BUFFER_MIN_S = 1.0     # the time before the first word or after the last one is a buffer when it is longer than this
BUFFER_KEEP_S = 0.3    # what stays of a buffer beside the word


class Buffers(TypedDict):
    count: int
    seconds: float
    ranges: List[TimeRange]


def _buffer_cuts(proj) -> Tuple[List[Dict[str, Any]], float]:
    """The cuts for the dead time before the first spoken word and after the last one, where no cut covers it yet."""
    begin, end = _range(proj)  # the whole video, or the part that a clip is
    spans = [(a, b) for a, b in _spoken_spans(proj) if begin <= a < end]
    if not spans:
        raise StudioError("this video has no words, so the start and the end of the speech are not known; transcribe_again finds its words")
    first, last = min(a for a, b in spans), max(b for a, b in spans)
    have = _applied_spans(proj)
    ranges = []
    if first - begin > BUFFER_MIN_S and not _is_covered(begin, first - BUFFER_KEEP_S, have):
        ranges.append((begin, first - BUFFER_KEEP_S))
    if end - last > BUFFER_MIN_S and not _is_covered(last + BUFFER_KEEP_S, end, have):
        ranges.append((last + BUFFER_KEEP_S, end))
    return _new_cuts(proj, ranges, "buffer")


@tool(annotations=READ, structured_output=True)
def get_buffers(project_id: str) -> Buffers:
    """Read the buffers that remove_buffers would cut, and cut nothing. A buffer is the dead time before the first
    spoken word or after the last one, when it is longer than 1 s. Returns the count, the seconds saved and each range
    in master time. Call it first when the person asks "how much would that save". A count of 0 means no buffers."""
    ops, seconds = _buffer_cuts(load(project_id))
    return {"count": len(ops), "seconds": seconds, "ranges": _as_ranges(ops)}


@tool(annotations=ADD, structured_output=True)
def remove_buffers(project_id: str) -> OpsAdded:
    """Cut the dead time before the first spoken word and after the last one: exactly the ranges of get_buffers.
    0.3 s stay beside each word, so the video does not start or end in the middle of a breath.
    The note says the count and the seconds, or "No buffers" when the video starts and ends on its words."""
    proj = load(project_id)
    ops, seconds = _buffer_cuts(proj)
    if not ops:
        return OpsAdded(op_ids=[], note="No buffers: the video starts and ends within 1 s of its words, or a cut covers the rest.")
    ids = add_ops(proj, ops)
    return OpsAdded(op_ids=ids, count=len(ids), seconds=seconds,
                    note=f"{len(ids)} buffer{'s' if len(ids) != 1 else ''} cut: the video is {seconds:.1f} s shorter.")


@tool(annotations=ADD, structured_output=True)
def set_camera(project_id: str, start_ms: int, end_ms: int, camera: str, timeline: Timeline, note: str = "") -> OpsAdded:
    """Show camera <camera> (an id from the project's cameras) over a time range, keeping the sound. Look first with
    get_filmstrip: it shows who is on the picture in that range. A range that starts at or after the end of the video
    is refused with the length of the video. A range that crosses the end stops at the end, and the note says so."""
    proj = load(project_id)
    if camera not in {c["id"] for c in proj["cameras"]}:
        raise StudioError(f"unknown camera {camera!r}; cameras: {[c['id'] for c in proj['cameras']]}")
    start, end = round(to_master(proj, start_ms, timeline), 3), round(to_master(proj, end_ms, timeline), 3)
    if end <= start:
        raise StudioError(f"empty or reversed range {start}..{end} s: give an end after the start")
    start, end, said = _in_video(proj, start, end)
    op = {"op": "cover", "start": start, "end": end, "source": camera, "note": note}
    ids = add_ops(proj, [op])
    return OpsAdded(op_ids=ids, count=1, seconds=round(op["end"] - op["start"], 3), note=said)


@tool(annotations=ADD, structured_output=True)
def apply_camera_plan(project_id: str, plan: str, min_span_ms: int = 500) -> OpsAdded:
    """Show, per moment, the camera a speaker-turn plan picks (speaker_turns.py output), where the master shows
    another one. The plan and the master's own EDL (master_edl in the project) are compared; only differences become ops."""
    proj = load(project_id)
    from reswitch import cam_runs
    if not proj.get("master_edl"):
        raise StudioError("this project has no master_edl; create it with master_edl to compare camera plans")
    old = json.load(open(_abs(proj["master_edl"])))
    new = json.load(open(_abs(plan)))
    runs = [r for r in cam_runs(old["segments"], new["segments"], old["common_duration_sec"]) if (r[1] - r[0]) * 1000 >= min_span_ms]
    ops = [{"op": "cover", "start": round(s, 3), "end": round(e, 3), "source": c, "note": "speaker plan"} for s, e, c in runs]
    ids = add_ops(proj, ops)
    return OpsAdded(op_ids=ids, count=len(ids), seconds=round(sum(e - s for s, e, _ in runs), 1))


@tool(annotations=ADD, structured_output=True)
def add_intro(project_id: str, media: str, loudness_lufs: float = -16.0) -> OpsAdded:
    """Put a clip first. Its loudness is matched to loudness_lufs; a different shape is fitted on a blurred fill."""
    proj = load(project_id)
    src = _abs(media)
    out = _path(project_id, "intro-normalized.mp4")
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-c:v", "copy",
                    "-af", f"loudnorm=I={loudness_lufs}:TP=-1.5:LRA=11", "-ar", "48000", "-c:a", "aac", "-b:a", "192k", out], check=True)
    proj["ops"] = [o for o in proj["ops"] if o["op"] != "prepend"]
    ids = add_ops(proj, [{"op": "prepend", "media": os.path.basename(out), "note": f"intro from {os.path.basename(src)}"}])
    return OpsAdded(op_ids=ids, count=1)


@tool(annotations=READ)
def list_ops(project_id: str, kind: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every op in order, with its id (remove_op takes it). A cut has a state: 'applied' (the render removes it) or
    'proposed' (it waits for the person, removes nothing, and has a reason; accept_ops and decline_ops take its id).
    An applied cut has start and end (the range that was asked) and real: [start, end] in seconds, the range that the
    render removes (an edge inside a word moves to the nearer edge of that word). Tell the person the real range.
    kind: give one kind to get only its ops, for example "zoom", "text", "blur" or "highlight" (update_op takes
    their ids), or "cut". Leave it out for each op. An unknown kind is refused with the kinds that exist."""
    if kind is not None and kind not in se.OPS:
        raise StudioError(f"unknown kind {kind!r}; known: {', '.join(se.OPS)}. Leave kind out to get each op")
    proj = load(project_id)
    # _ops_view is the one view of the ops, for the agent and for the page: an applied cut carries "real".
    return _ops_view([o for o in proj["ops"] if kind is None or o["op"] == kind], _spoken_spans(proj))


@tool(annotations=UNDO, structured_output=True)
def remove_op(project_id: str, op_id: str) -> Removed:
    """Undo one op. For the canvas, the background, the crop and the subtitles, which are one op each, it takes that
    state away: the video has its own shape again, no frame, the whole picture, or no subtitles."""
    def apply(p):
        found = [o for o in p["ops"] if o["id"] == op_id]
        if not found:
            clip = _clip_of(p)
            if clip is not None and any(o["id"] == op_id and o["op"] == "word" for o in load(clip["of"])["ops"]):
                # A word fix has one home, the video: it is removed there, for the video and each of its clips.
                raise StudioError(f"op {op_id} is a word fix of {clip['of']}, the video that this clip is a part of: call remove_op on {clip['of']}")
            raise StudioError(f"no op {op_id!r}: list_ops gives the ids")
        kind = found[0]["op"]
        if kind in ONE_OF_A_KIND:
            # One state of the video: a project from before the rule of one op can hold more of the kind, and each goes.
            p["ops"] = [o for o in p["ops"] if o["op"] != kind]
        else:
            p["ops"] = [o for o in p["ops"] if o["id"] != op_id]
        return len(p["ops"])
    return Removed(removed=op_id, ops=update(project_id, apply))


# ------------------------------------------------------------------ the timed ops: zoom, text, blur, highlight (effects.py owns their fields and their filter)

def _timed_ops(proj) -> List[se.effects.Timed]:
    """The project's timed ops, typed and in the order they were added."""
    return [_typed(o, f"op {o['id']}") for o in proj["ops"] if o["op"] in se.effects.KINDS]


def _timed_range(proj, start_ms: float, end_ms: float, timeline: Timeline) -> Tuple[float, float, str]:
    """The range of a timed op in master seconds, held inside the video: a reversed range is refused here, and
    _in_video owns the rule for a time at or after the end. Returns the start, the end, and what _in_video said."""
    start, end = round(to_master(proj, start_ms, timeline), 3), round(to_master(proj, end_ms, timeline), 3)
    if end <= start:
        raise StudioError(f"empty or reversed range {start}..{end} s: give an end_ms that is after the start_ms")
    return _in_video(proj, start, end)


def _no_zoom_in_the_way(ops: List[Dict[str, Any]], zoom: se.effects.Zoom, own_id: str) -> None:
    """Refuse a zoom that overlaps another zoom in time, with the id of that one, and the same for a speed op and
    another speed op. own_id: the id of the op itself, which is not in its own way. One frame shows one zoom, and one
    moment plays at one rate, so two of a kind on one moment have no meaning."""
    kind = zoom.op
    for o in ops:
        if o["op"] != kind or o["id"] == own_id:
            continue
        other = _typed(o, f"op {o['id']}")
        if other.start < zoom.end and zoom.start < other.end:
            raise StudioError(f"the {kind} {o['id']} is on {_span_text(other.start, other.end)}, which overlaps {_span_text(zoom.start, zoom.end)}: "
                              f"give a range outside it, change that one with update_op, or take it away with remove_op")


def _add_timed(proj, op: Dict[str, Any], tool_name: str, said: str) -> OpsAdded:
    """Store one timed op that a tool built. effects.parse judges it, and the op is stored as the parser read it
    (each field present), so one op has one id. said: what _in_video said about its range."""
    typed = _typed(op, tool_name)
    as_stored = se.effects.stored(typed)
    if isinstance(typed, (se.effects.Zoom, se.effects.Speed)):
        _no_zoom_in_the_way(proj["ops"], typed, _op_id(as_stored))
    ids = add_ops(proj, [as_stored])
    what = f"{typed.op} on {_span_text(typed.start, typed.end)}; the next start_render makes it, and remove_op takes it back"
    return OpsAdded(op_ids=ids, count=1, seconds=round(typed.end - typed.start, 3), note="; ".join([what] + ([said] if said else [])))


@tool(annotations=ADD, structured_output=True)
def add_speed(project_id: str, start_ms: int, end_ms: int, rate: float, timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Make a part of the video faster or slower: from start_ms to end_ms the video plays at rate, from 0.25 to 10.
    2 is twice as fast, so that part is half as long, and 0.5 is half as fast. Use it for a part where nothing is said
    (a person looks for a file, a page loads), and slow a part that goes too fast to follow. The sound follows with
    its pitch kept. Over 4 times the sound of that part is silent: at that speed there is no sound that a person can use.
    Each other edit keeps its master times and stays on its footage: a cut inside the range works, and a zoom, a
    blur, a highlight, a text, a picture and a shape in the range are shorter or longer with it. The subtitles and
    the caption file follow. The times of get_transcript stay master times.
    Refused: a rate of 1 (it changes nothing), a reversed range, a range under 0.2 s, a range that starts at or after
    the end of the video, and a speed op that overlaps another speed op (the refusal names it). A range that crosses
    the end stops at the end. update_op changes it, and remove_op takes it away."""
    proj = load(project_id)
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    typed = _typed({"op": "speed", "start": start, "end": end, "rate": rate, "note": note}, "add_speed")
    told = f"that part plays at {typed.rate:g}x and is {(end - start) / typed.rate:.2f} s long on the edited video, where it was {end - start:.2f} s"
    if typed.rate > se.effects.SILENT_OVER:
        told += ", and it has no sound (faster than 4x)"
    return _add_timed(proj, se.effects.stored(typed), "add_speed", "; ".join(part for part in (told, said) if part))


PICTURE_CODECS = {"png": ".png", "mjpeg": ".jpg", "webp": ".webp"}   # the codec of a picture file that add_image takes, and the ending of its copy
VIDEO_ENDINGS = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi")


def _picture_into_project(project_id: str, media: str) -> Tuple[str, int, int]:
    """Bring the picture file of add_image into the project folder, as add_intro brings its clip, and give the name
    that the op stores (a name inside the project folder) with the width and the height of the picture. media: a file
    path, an http(s) link, or upload:<id> (the editor's upload). The file must be a PNG, a JPEG or a WebP."""
    if media.startswith("upload:"):
        name = media[7:]
        local = os.path.join(PROJECTS, "_uploads", name)
        if not name or os.path.basename(name) != name or not os.path.exists(local):
            raise StudioError("the upload is not on the server any more: upload the picture again")
    elif media.startswith(("http://", "https://")):
        try:
            local = se.cached(media)
        except RuntimeError as exc:
            raise StudioError(f"the picture at that link cannot be read ({se.redact(str(exc))[:160]}): give a link to a PNG, a JPEG or a WebP, or a file path") from None
    else:
        local = _abs(media)
    if not os.path.isfile(local):
        raise StudioError(f"no file is at {media!r}: give the path of a picture file on this machine, a link, or upload:<id>")
    if os.path.splitext(media.split("?")[0])[1].lower() in VIDEO_ENDINGS:
        raise StudioError("a video on top of the video is not built yet: add_image takes a picture (a PNG, a JPEG or a WebP)")
    done = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height",
                           "-of", "json", local], capture_output=True, text=True)
    streams = json.loads(done.stdout)["streams"] if done.returncode == 0 and done.stdout.strip() else []
    if not streams or streams[0]["codec_name"] not in PICTURE_CODECS:
        found = streams[0]["codec_name"] if streams else "no picture"
        raise StudioError(f"{os.path.basename(media)!r} is {found}, and the picture must be a PNG, a JPEG or a WebP: give a file of one of the three")
    ending = PICTURE_CODECS[streams[0]["codec_name"]]
    name = f"image-{hashlib.sha1(open(local, 'rb').read()).hexdigest()[:10]}{ending}"
    if not os.path.exists(_path(project_id, name)):
        shutil.copy(local, _path(project_id, name))
    return name, int(streams[0]["width"]), int(streams[0]["height"])


@tool(annotations=ADD, structured_output=True)
def add_image(project_id: str, media: str, start_ms: int, end_ms: int, x: float = 0.6, y: float = 0.06, w: float = 0.34,
              h: Optional[float] = None, opacity: float = 1.0, enter: str = "fade", exit: str = "fade",
              timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Put a picture on the video from start_ms to end_ms: a logo in a corner, a photo, a screenshot. media is a file
    path on this machine, an http(s) link, or upload:<id>, and the file must be a PNG, a JPEG or a WebP. The file is
    copied into the project. x and y are the top left corner of the picture on the output frame and w its width,
    each as a part of the frame from 0 to 1. Leave h out and the picture keeps its own shape. opacity is from 0.1 to
    1. enter and exit are "fade" (0.25 s) or "none". The picture is drawn over the video after a zoom, so a zoom does
    not move it, and under the texts and the subtitles. With a speed op on the same time it is on for a shorter or a
    longer time, as its footage.
    Refused: a file of another kind (the sentence names the three), a video (not built yet), a box that leaves the
    frame, and a reversed range. A range that crosses the end stops at the end. update_op moves or resizes it, and
    remove_op takes it away. The export shows it: get_frame does not draw a picture yet."""
    proj = load(project_id)
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    name, pw, ph = _picture_into_project(project_id, media)
    if h is None:
        fw, fh = _frame_size(proj)
        height = round(w * fw / fh * ph / pw, 6)  # no h: the box has the shape of the picture itself on the frame
    else:
        height = h
    return _add_timed(proj, {"op": "image", "media": name, "start": start, "end": end, "box": {"x": x, "y": y, "w": w, "h": height},
                             "opacity": opacity, "enter": enter, "exit": exit, "note": note}, "add_image", said)


@tool(annotations=ADD, structured_output=True)
def add_shape(project_id: str, kind: str, start_ms: int, end_ms: int, x: float, y: float, w: float, h: float,
              color: str = "#ffd23f", fill: Optional[str] = None, stroke: float = 8, flip: bool = False, enter: str = "fade",
              exit: str = "fade", timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Draw a shape on the video from start_ms to end_ms, to point at a thing or to frame it. kind is "rect",
    "ellipse", "arrow" or "line". x and y are the top left corner of its box on the output frame and w and h its size,
    each as a part of the frame from 0 to 1: call get_frame first and read the box from the picture. A rect and an
    ellipse fill the box. An arrow and a line go from the top left corner of the box to its bottom right corner, and
    the arrow points at the bottom right: flip true makes them go from the bottom left to the top right. So for an
    arrow, put the corner where it ends on the thing that it points at.
    color is the outline as "#rrggbb". fill is the inside of a rect or an ellipse as "#rrggbb", and with no fill the
    video shows inside. stroke is the width of the outline, from 2 to 40, in pixels on a frame 1080 wide. enter and
    exit are "fade" (0.25 s) or "none". A shape is drawn on the finished frame, under the texts and the subtitles, so
    a zoom does not move it. get_frame shows it before an export.
    Refused: an unknown kind (the sentence names the four), a box that leaves the frame, and a reversed range. A range
    that crosses the end stops at the end. update_op changes it, and remove_op takes it away."""
    proj = load(project_id)
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    return _add_timed(proj, {"op": "shape", "kind": kind, "start": start, "end": end, "box": {"x": x, "y": y, "w": w, "h": h},
                             "color": color, "fill": fill, "stroke": stroke, "flip": flip, "enter": enter, "exit": exit, "note": note},
                      "add_shape", said)


@tool(annotations=ADD, structured_output=True)
def add_zoom(project_id: str, start_ms: int, end_ms: int, scale: float = 1.5, x: float = 0.5, y: float = 0.35,
             ease: str = "smooth", timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Zoom the picture in on a moment: a punch-in on the speaker at a strong sentence. From start_ms to end_ms the
    picture shows the part of size 1/scale around a point. scale is from 1.05 to 3.5. x and y are the point of the
    picture that the zoom goes to, each from 0 to 1 (0, 0 is the top left corner): call get_frame first, find the
    face, and give its place. Near an edge the part stays inside the picture. ease "smooth" goes in and out in 0.4 s,
    and "cut" jumps. The frame, the corners and the background stay, and subtitles and texts keep their size.
    Refused: a reversed range, a zoom under 0.2 s, a range that starts at or after the end of the video, and a zoom
    that overlaps another zoom (the refusal names it). A range that crosses the end stops at the end. A zoom is for
    emphasis: use it on a few moments, not on each sentence. update_op changes it, and remove_op takes it away."""
    proj = load(project_id)
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    return _add_timed(proj, {"op": "zoom", "start": start, "end": end, "scale": scale, "x": x, "y": y, "ease": ease, "note": note},
                      "add_zoom", said)


@tool(annotations=ADD, structured_output=True)
def add_blur(project_id: str, start_ms: int, end_ms: int, x: float, y: float, w: float, h: float, strength: float = 0.6,
             timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Blur a part of the picture from start_ms to end_ms, over a thing that must not be read: a phone number, a
    screen, a badge, a face. x and y are the top left corner of the box on the picture and w and h its size, each as
    a part of the picture from 0 to 1 (the picture is what shows after the crop). Call get_frame first and read the
    box from it, with some room around the thing. strength is from 0.1 to 1: at 0.6 or more a text in the box cannot
    be read. The box is on the picture, so it moves with a zoom. More than one blur can be on at one time.
    Refused: a reversed range, a blur under 0.2 s, a range that starts at or after the end of the video, a box that
    leaves the picture, and a side under 0.02. A range that crosses the end stops at the end. update_op moves or
    resizes it, and remove_op takes it away."""
    proj = load(project_id)
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    return _add_timed(proj, {"op": "blur", "start": start, "end": end, "box": {"x": x, "y": y, "w": w, "h": h},
                             "strength": strength, "note": note}, "add_blur", said)


@tool(annotations=ADD, structured_output=True)
def add_highlight(project_id: str, start_ms: int, end_ms: int, x: float, y: float, w: float, h: float, dim: float = 0.7,
                  timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Point at a part of the picture from start_ms to end_ms: the picture outside a box goes darker, and the box
    stays as it was. x and y are the top left corner of the box on the picture and w and h its size, each as a part
    of the picture from 0 to 1 (the picture is what shows after the crop). Call get_frame first and read the box from
    it. dim is how much darker the rest is, from 0.1 to 0.95. The box is on the picture, so it moves with a zoom.
    When two highlights are on at one time, each box stays bright and the rest is dim one time.
    Refused: a reversed range, a highlight under 0.2 s, a range that starts at or after the end of the video, a box
    that leaves the picture, and a side under 0.02. A range that crosses the end stops at the end. update_op moves or
    resizes it, and remove_op takes it away."""
    proj = load(project_id)
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    return _add_timed(proj, {"op": "highlight", "start": start, "end": end, "box": {"x": x, "y": y, "w": w, "h": h},
                             "dim": dim, "note": note}, "add_highlight", said)


@tool(annotations=READ)
def list_text_presets() -> List[Dict[str, Any]]:
    """The looks that add_text takes as `preset`: [{"preset_id", "name", "style"}]. The style holds x and y (the
    centre of the text, as parts of the output frame), size (pixels on a frame 1080 wide), color, box (a colour behind
    the text, or null: the text then has a thin dark outline) and align."""
    return [{"preset_id": p.preset_id, "name": p.name, "style": p.style.to_dict()} for p in captions.TEXT_PRESETS]


@tool(annotations=ADD, structured_output=True)
def add_text(project_id: str, text: str, start_ms: int, end_ms: int, preset: str = "title", x: Optional[float] = None,
             y: Optional[float] = None, size: Optional[float] = None, color: Optional[str] = None, box: Optional[str] = None,
             align: Optional[str] = None, enter: str = "fade", timeline: Timeline = "master", note: str = "") -> OpsAdded:
    """Put a text on the picture from start_ms to end_ms: a title, a name, a label, a number. text is 1 to 200
    characters on 1 to 3 lines (a line break divides them). preset is a look from list_text_presets: "title",
    "lower-third", "label", "quote", "big-number" or "note". The preset gives each value of the look, and an argument
    that you give replaces one: x and y are the centre of the text on the output frame, each from 0 to 1 (0, 0 is the
    top left corner). size is from 24 to 300, in pixels on a frame 1080 wide. color is "#rrggbb". box is a colour
    behind the text as "#rrggbb", or "none" for no box. align is "left", "center" or "right". enter "fade" fades the
    text in and out in 0.25 s, and "none" does not. The text is drawn on the finished frame, so a zoom does not
    magnify it, and start_render burns it into the export. More than one text can be on at one time.
    Refused: a reversed range, a text under 0.2 s, a range that starts at or after the end of the video, an unknown
    preset, and a value outside its limits. A range that crosses the end stops at the end. update_op changes it, and
    remove_op takes it away."""
    proj = load(project_id)
    try:
        look = captions.text_preset_of(preset, "add_text").style.to_dict()
    except captions.CaptionError as exc:
        raise StudioError(str(exc)) from None
    # None is "take the value of the preset". Each argument that is given replaces that one value.
    if x is not None:
        look["x"] = x
    if y is not None:
        look["y"] = y
    if size is not None:
        look["size"] = size
    if color is not None:
        look["color"] = color
    if box is not None:
        if box == "none":
            look["box"] = None  # the text "none" asks for no box, which a stored op writes as null
        else:
            look["box"] = box
    if align is not None:
        look["align"] = align
    start, end, said = _timed_range(proj, start_ms, end_ms, timeline)
    op = {"op": "text", "start": start, "end": end, "text": text, "preset": preset, **look, "enter": enter, "note": note}
    fitted = _fit_text_op(op, _frame_size(proj), "add_text")
    return _add_timed(proj, op, "add_text", "; ".join(part for part in (said, fitted) if part))


def _fit_text_op(op: Dict[str, Any], frame: typing.Tuple[int, int], tool_name: str) -> str:
    """Make a new text op fit the frame, in place, before it is stored: a line that is wider than the frame breaks
    between words (3 lines at most), and then the size goes down (captions.fit_text is the one owner of that rule).
    The parser judges the op first, so a bad value is refused as it was given. Returns one sentence that says what
    changed, or "" when the text fits as it was given."""
    typed = _typed(op, tool_name)
    text, size = captions.fit_text(typed.text, typed.look, frame[0], frame[1], se.effects.MAX_LINES)
    told = []
    if text != typed.text:
        told.append(f"the text is on {text.count(chr(10)) + 1} lines, so that each line is inside the frame")
    if size != typed.look.size:
        told.append(f"its size is {size:g}, smaller than {typed.look.size:g}, so that it is inside the frame")
    op.update(text=text, size=size)
    return ", and ".join(told)


# What update_op takes for each kind of timed op: the times in master milliseconds, the sides of a box by their own
# names, and each other field by the name that the op stores.
UPDATE_FIELDS: Dict[str, Tuple[str, ...]] = {
    "zoom": ("start_ms", "end_ms", "scale", "x", "y", "ease", "note"),
    "text": ("start_ms", "end_ms", "text", "preset", "x", "y", "size", "color", "box", "align", "enter", "note"),
    "blur": ("start_ms", "end_ms", "x", "y", "w", "h", "strength", "note"),
    "highlight": ("start_ms", "end_ms", "x", "y", "w", "h", "dim", "note"),
    "speed": ("start_ms", "end_ms", "rate", "note"),
    "image": ("start_ms", "end_ms", "x", "y", "w", "h", "opacity", "enter", "exit", "note"),
    "shape": ("start_ms", "end_ms", "kind", "x", "y", "w", "h", "color", "fill", "stroke", "flip", "enter", "exit", "note"),
}
BOXED_KINDS = ("blur", "highlight", "image", "shape")   # the kinds whose op holds a box: update_op takes its sides by their names


def _changed(old: Dict[str, Any], changes: Dict[str, Any]) -> Dict[str, Any]:
    """A stored timed op with the changes of update_op on it, as a new op for the parser. It judges no value: the
    parser does. It only puts each change in its place."""
    kind = old["op"]
    new = {k: v for k, v in old.items() if k not in ("id", "added")}
    if kind in BOXED_KINDS:
        new["box"] = dict(old["box"])
    if kind == "text" and "preset" in changes:
        try:
            chosen = captions.text_preset_of(changes["preset"], "update_op")
        except captions.CaptionError as exc:
            raise StudioError(str(exc)) from None
        new.update(preset=chosen.preset_id, **chosen.style.to_dict())  # another preset gives its whole look
    for key, value in changes.items():
        if key in ("start_ms", "end_ms"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise StudioError(f"update_op: '{key}' must be a time in milliseconds on the master, got {value!r}")
            new[key[:-3]] = round(value / 1000.0, 3)
        elif key == "preset":
            continue  # applied before the loop, so the other changes of this call are on top of it
        elif kind in BOXED_KINDS and key in ("x", "y", "w", "h"):
            new["box"][key] = value
        elif kind == "text" and key == "box" and value == "none":
            new["box"] = None  # the text "none" asks for no box, which a stored op writes as null
        elif kind == "shape" and key == "fill" and value == "none":
            new["fill"] = None  # the same for the fill of a shape
        else:
            new[key] = value
    return new


@tool(annotations=ADD, structured_output=True)
def update_op(project_id: str, op_id: str, changes: Dict[str, Any]) -> OpsAdded:
    """Change a zoom, a text, a blur or a highlight that exists: move it, resize it, or give it other values. changes
    holds the fields to change and their new values, and each other field stays. The op keeps its id.
    Times: start_ms and end_ms, in milliseconds on the master. A zoom takes scale, x, y, ease and note. A blur takes
    x, y, w, h, strength and note, and a highlight x, y, w, h, dim and note (x and y: the top left corner of the box).
    A text takes text, preset, x, y, size, color, box ("#rrggbb" or "none"), align, enter and note. Another preset
    gives the text its whole look, and the other changes of the same call apply after it.
    The result is judged as a whole, as the add tool judges it: a bad value, a reversed range, or a zoom that then
    overlaps another zoom is refused, and nothing changes. An unknown id, an unknown field, and an op of another kind
    are refused with the fields that this kind takes. A range that crosses the end of the video stops at the end."""
    def apply(p):
        found = [o for o in p["ops"] if o["id"] == op_id]
        if not found:
            raise StudioError(f"no op {op_id!r}: list_ops gives the ids, and kind 'zoom', 'text', 'blur' or 'highlight' gives one kind")
        old = found[0]
        kind = old["op"]
        if kind not in UPDATE_FIELDS:
            raise StudioError(f"op {op_id} is a {kind}, and update_op changes only the kinds {', '.join(se.effects.KINDS)}: "
                              f"take a {kind} away with remove_op and add it again with its own tool")
        fields = UPDATE_FIELDS[kind]
        if not changes:
            raise StudioError(f"changes is empty: give one or more of the fields of a {kind}: {', '.join(fields)}")
        unknown = sorted(set(changes) - set(fields))
        if unknown:
            raise StudioError(f"a {kind} has no field {', '.join(unknown)}: update_op takes for a {kind}: {', '.join(fields)}")
        new = _changed(old, changes)
        if new["end"] <= new["start"]:
            raise StudioError(f"empty or reversed range {new['start']}..{new['end']} s: give an end_ms that is after the start_ms")
        new["start"], new["end"], said = _in_video(p, new["start"], new["end"])
        typed = _typed(new, "update_op")
        if isinstance(typed, (se.effects.Zoom, se.effects.Speed)):
            _no_zoom_in_the_way(p["ops"], typed, op_id)
        kept = {k: old[k] for k in ("id", "added") if k in old}  # what the store wrote on the op stays
        p["ops"] = [dict(se.effects.stored(typed), **kept) if o["id"] == op_id else o for o in p["ops"]]
        return typed, said
    typed, said = update(project_id, apply)
    what = f"{typed.op} {op_id} is now on {_span_text(typed.start, typed.end)} with {', '.join(sorted(changes))} changed; the next start_render makes it"
    return OpsAdded(op_ids=[op_id], count=1, seconds=round(typed.end - typed.start, 3), note="; ".join([what] + ([said] if said else [])))


# ------------------------------------------------------------------ subtitles (captions.py owns the blocks, the style, the presets and the files)

import captions  # noqa: E402


def _subtitles_of(proj) -> Optional[captions.Subtitles]:
    """The latest subtitles op of the project, typed. None when the project has none: nobody set subtitles yet."""
    found = _ops_of(proj, "subtitles")
    if not found:
        return None
    return found[-1]


def _caption_cuts(proj) -> List[typing.Tuple[float, float]]:
    """The cuts that remove something (_applied_cuts: a proposed cut removes nothing), as the render makes them: each
    edge moved out of spoken words (smartedit.snap_cut), joined, in order. The captions leave these ranges out."""
    spans = _spoken_spans(proj)
    # For a clip, the two parts outside its range are cut also (_outside): no caption is there.
    return captions.merge_cuts([se.snap_cut(o["start"], o["end"], spans) for o in _applied_cuts(proj)]
                               + [se.snap_cut(a, b, spans) for a, b in _outside(proj)])


def _frame_size(proj) -> typing.Tuple[int, int]:
    """The size of the exported frame: the canvas when a canvas, background or crop op shapes the picture, else the
    size of the master."""
    w, h = _size(proj)
    pic = se.picture_of([o for kind in ("canvas", "background", "crop") for o in _ops_of(proj, kind)], w, h)
    if pic is None:
        return w, h
    return pic.w, pic.h


def _hide_fillers(proj) -> bool:
    """True when the captions of the project show no filler word: the choice of its subtitles op (set_subtitles
    hide_fillers), and true for a project with no subtitles op, which is the declared default."""
    sub = _subtitles_of(proj)
    if sub is None:
        return True
    return sub.hide_fillers


def _caption_blocks(proj, ws: List[Dict[str, Any]], style: captions.CaptionStyle, hide_fillers: bool) -> List[Dict[str, Any]]:
    """The caption blocks of the project with a look, in master time. The page, the caption file and the export all
    take their blocks from here. hide_fillers: no block shows a filler word (_is_filler), so a filler that stays in
    the sound, because a cut there would join two words, is not on the screen."""
    w, h = _frame_size(proj)
    # A word that merge_words took into the word before it shows in that word, so it is hidden also.
    hidden = [i for i, word in enumerate(ws) if (hide_fillers and _is_filler(word)) or "merged" in word]
    # The room of a line and its measure come from the drawn width on the frame, so each line is inside the frame.
    blocks = captions.caption_blocks(ws, _caption_cuts(proj), style.grouping, style.lines, captions.line_room(w, h, style),
                                     captions.measure_of(style), hidden)
    if not _ops_of(proj, "speed"):
        return blocks  # no speed op: each block is as long on the edited video as it is on the master
    segments = _time_map(proj)
    return captions.join_short(ws, blocks, lambda t: se.effects.to_edited(segments, t))


def _captions_view(proj, ws: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The field "captions" of editor_state: None when the project has no subtitles op, else the switch, the preset,
    the style and the blocks. The page draws from it and computes no block of its own."""
    sub = _subtitles_of(proj)
    if sub is None:
        return None
    w, h = _frame_size(proj)
    blocks = []
    for b in _caption_blocks(proj, ws, sub.style, sub.hide_fillers):
        scale = captions.block_scale(ws, b, sub.style, w, h)
        # A block with a line wider than the frame allows (one very long word) carries "scale": the page draws it
        # smaller by that part, as the export does. A block that fits has no such key.
        blocks.append(b if scale >= 1 else dict(b, scale=scale))
    # frame: the exported frame in pixels. font_px: the pixels of the font on that frame (captions.font_px is the one
    # owner of the size rule). The page draws the font at font_px times (the shown width of the frame / frame.w).
    # hide_fillers: the blocks show no filler word ("um", "uh"). The page draws the blocks, so it needs no rule of its own.
    return {"on": sub.on, "preset": sub.preset, "style": sub.style.to_dict(), "blocks": blocks, "hide_fillers": sub.hide_fillers,
            "frame": {"w": w, "h": h}, "font_px": captions.font_px(sub.style.font_size, w, h)}


def _type_scale(proj) -> Optional[Dict[str, Any]]:
    """The field "type_scale" of editor_state: the exported frame in pixels, and the pixels of one unit of size on it
    (captions.font_px), for the font_size of the subtitles and for the size of a text op. The page draws a size at
    size times px_per_size times (the shown width of the frame / w). None while the video is not prepared."""
    known = "shape" in proj and "w" in proj["shape"] and "h" in proj["shape"]
    if not known and not os.path.exists(_abs(proj["master"])):
        return None  # no size of the video yet (the import still runs): no frame, so no rule to give
    w, h = _frame_size(proj)
    return {"w": w, "h": h, "px_per_size": captions.font_px(1, w, h)}


@tool(annotations=READ)
def list_subtitle_presets() -> List[Dict[str, Any]]:
    """The subtitle looks that set_subtitles takes as `preset`: [{"preset_id", "name", "style"}]. The style holds
    font_size, position, text_case, color, outline, box, word_highlight, highlight_color, grouping and lines."""
    return [{"preset_id": p.preset_id, "name": p.name, "style": p.style.to_dict()} for p in captions.PRESETS]


@tool(annotations=ADD, structured_output=True)
def set_subtitles(project_id: str, on: Optional[bool] = None, preset: Optional[str] = None,
                  position: Optional[typing.Union[Dict[str, float], str]] = None, font_size: Optional[float] = None,
                  grouping: Optional[str] = None, lines: Optional[int] = None, word_highlight: Optional[bool] = None,
                  text_case: Optional[str] = None, hide_fillers: Optional[bool] = None, note: str = "") -> OpsAdded:
    """Turn the subtitles on or off and set their look. An argument that you leave out keeps its stored value. The
    first call on a project starts from the preset "plain" with the subtitles on. `preset` (an id from
    list_subtitle_presets) replaces the whole look, then the other arguments apply. position is {"x", "y"}, the
    centre of the caption, each from 0 to 1 of the frame, or "auto" (centred, near the lower edge). font_size is from
    40 to 200, in pixels on a frame 1080 wide. grouping is "chunked" (some words at a time) or "single_word". lines is
    1, 2 or 3. word_highlight colours the word that is spoken. text_case is "as_spoken" or "upper". The project holds
    one subtitles op: each call changes it in place and keeps its op id. The editor shows it, and start_render burns
    the subtitles while they are on. remove_op takes the subtitles away. font_size is in pixels on a frame 1080 wide
    for a tall frame, and for a wide or square frame it follows the height. Each caption line stays inside the frame.
    hide_fillers (true from the first call): no caption shows a filler word ("um", "uh"), also a filler that
    remove_fillers had to leave in the sound. The caption file obeys it. Give false to show each word as spoken."""
    proj = load(project_id)
    stored = _subtitles_of(proj)
    if stored is None:
        # No subtitles op yet: the declared start is the default preset with the subtitles on and the fillers hidden.
        state_on, preset_id, hide = True, captions.DEFAULT_PRESET, True
        style = captions.preset_of(captions.DEFAULT_PRESET, "set_subtitles").style.to_dict()
    else:
        state_on, preset_id, style, hide = stored.on, stored.preset, stored.style.to_dict(), stored.hide_fillers
    if hide_fillers is not None:
        hide = hide_fillers
    if preset is not None:
        try:
            chosen = captions.preset_of(preset, "set_subtitles")
        except captions.CaptionError as exc:
            raise StudioError(str(exc)) from None
        preset_id, style = chosen.preset_id, chosen.style.to_dict()
    if on is not None:
        state_on = on
    if position is not None:
        if isinstance(position, str):
            if position != "auto":
                raise StudioError(f'set_subtitles: position must be {{"x", "y"}}, each from 0 to 1, or "auto", got {position!r}')
            style["position"] = None  # null is the automatic position
        else:
            style["position"] = position
    if font_size is not None:
        style["font_size"] = font_size
    if grouping is not None:
        style["grouping"] = grouping
    if lines is not None:
        style["lines"] = lines
    if word_highlight is not None:
        style["word_highlight"] = word_highlight
    if text_case is not None:
        style["text_case"] = text_case
    op = {"op": "subtitles", "on": state_on, "preset": preset_id, "style": style, "hide_fillers": hide, "note": note}
    typed = _typed(op, "set_subtitles")
    op["style"] = typed.style.to_dict()  # as the parser read it, so one look is one op
    ids = [set_one(proj, op)]
    where = "automatic position" if typed.style.position is None else f"position {typed.style.position[0]}, {typed.style.position[1]}"
    burn = "the next start_render burns them" if typed.on else "start_render does not burn them"
    return OpsAdded(op_ids=ids, count=1, note=f"subtitles {'on' if typed.on else 'off'}, preset {typed.preset}, "
                                              f"size {typed.style.font_size}, {where}; {burn}")


# ------------------------------------------------------------------ clips: make one, list them, export them

CLIP_PAUSE_S = 0.3   # the most of a pause that a clip takes before its first word and after its last word
CLIP_MIN_S = 3.0     # the shortest clip


class ClipMade(TypedDict):
    clip_id: str
    name: str
    start_ms: int
    end_ms: int
    seconds: float
    ops_copied: int
    note: str


def _clips(parent_id: str) -> List[Dict[str, Any]]:
    """Each clip project of a parent, in the order of their start. A clip names its parent in its field "clip"."""
    found = []
    if os.path.isdir(PROJECTS):
        for pid in sorted(os.listdir(PROJECTS)):
            if not os.path.exists(os.path.join(PROJECTS, pid, "project.json")):
                continue
            p = load(pid)
            if "clip" in p and isinstance(p["clip"], dict) and "of" in p["clip"] and p["clip"]["of"] == parent_id:
                _clip_of(p)  # a clip of this parent with a field that cannot be read is refused here, by name
                found.append(p)
    return sorted(found, key=lambda p: (p["clip"]["start"], p["id"]))


def _part_seconds(proj) -> float:
    """The length of the export of a project, less an intro: the length of its time map (_time_map), which holds each
    cut, each speed change, and for a clip only its range."""
    return round(se.effects.edited_duration(_time_map(proj)), 3)


def _clip_edges(proj, ws: List[Dict[str, Any]], first: int, last: int) -> Tuple[float, float]:
    """The range of a clip of the words first to last: it starts halfway into the pause before the first word and ends
    halfway into the pause after the last word, as cut_by_transcript places an edge, and takes CLIP_PAUSE_S of a pause
    at most. Before the first word of the video the pause starts at 0, and after its last word it ends with the video.
    The two edges are then on the frame grid of the video, toward the clip: the start on the frame at or after it and
    the end on the frame at or before it (as the render puts the edge of a cut, smartedit.cut_frames). So the export
    of the clip is the clip to the frame, and no frame of the word before or of the word after is in it."""
    master = _abs(proj["master"])
    if not os.path.exists(master):
        raise StudioError("the video is still being prepared: wait for the import to finish, then make the clip")
    fps = se.probe(master)["fps"]
    before = float(ws[first - 1]["end"]) if first > 0 else 0.0
    after = float(ws[last + 1]["start"]) if last + 1 < len(ws) else _duration(proj)
    start, end = float(ws[first]["start"]), float(ws[last]["end"])
    start = start - min(max(0.0, start - before) / 2, CLIP_PAUSE_S)
    end = end + min(max(0.0, after - end) / 2, CLIP_PAUSE_S)
    return round(float(se.frame_at_or_after(start, fps)), 6), round(float(se.frame_at_or_before(end, fps)), 6)


def _ops_of_part(parent, lo: float, hi: float, ws: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A copy of each op of a parent that lies in the part lo to hi, for a new clip, in the parent's order: applied
    cuts, camera covers, ducks, zooms, blurs, highlights and texts, each held inside the part. Then the latest crop
    and the latest background. Not the intro, a proposed cut, a split, the canvas or the subtitles: a clip has its
    own. Not a word fix: a fix has one home, the video, and the clip reads it there (_word_fixes). A cut of which
    less than MIN_CUT_S is in the part, and a timed op of which less than its shortest length is in the part, is left out."""
    out: List[Dict[str, Any]] = []
    crops: List[Dict[str, Any]] = []
    backgrounds: List[Dict[str, Any]] = []
    for o in parent["ops"]:
        kind = o["op"]
        body = {k: v for k, v in o.items() if k not in ("id", "added")}
        if kind in ("cut", "cover", "duck") or kind in se.effects.KINDS:
            a, b = round(max(float(o["start"]), lo), 3), round(min(float(o["end"]), hi), 3)
            if kind == "cut":
                cut = _typed(o, f"op {o['id']}")
                if cut.state == "applied" and b - a >= MIN_CUT_S:
                    out.append({"op": "cut", "start": a, "end": b, "note": cut.note})
            elif kind in se.effects.KINDS:
                if b - a >= se.effects.MIN_SEC:
                    if "media" in body:
                        # The picture file of an image op is in the parent's folder: the clip reads it there, by its whole path.
                        body["media"] = _proj_abs(parent["id"], body["media"])
                    out.append(se.effects.stored(_typed(dict(body, start=a, end=b), f"op {o['id']}")))
            elif b - a >= MIN_CUT_S:
                out.append(dict(body, start=a, end=b))
        elif kind == "crop":
            crops.append(body)
        elif kind == "background":
            backgrounds.append(body)
    return out + crops[-1:] + backgrounds[-1:]


def _own_ops(parent, canvas: Optional[str], subtitles: Optional[str]) -> List[Dict[str, Any]]:
    """The ops that a new clip gets for itself, but for its title (_title_op): its canvas and its subtitles. The
    parser judges each one."""
    ops: List[Dict[str, Any]] = []
    if canvas is not None:
        ops.append({"op": "canvas", "ratio": canvas, "note": ""})
    else:
        # canvas None keeps the shape of the parent: a copy of its latest canvas op, when it has one.
        ops += [{k: v for k, v in o.items() if k not in ("id", "added")} for o in parent["ops"] if o["op"] == "canvas"][-1:]
    if subtitles is not None:
        try:
            look = captions.preset_of(subtitles, "create_clip")
        except captions.CaptionError as exc:
            raise StudioError(str(exc)) from None
        style = look.style.to_dict()
        if canvas == "9:16" and style["position"] is None:
            style["position"] = {"x": 0.5, "y": CLIP_SUBTITLE_Y}  # above the lowest fifth, where the app draws its own text
        ops.append({"op": "subtitles", "on": True, "preset": look.preset_id, "style": style, "note": ""})
    for op in ops:
        _typed(op, "create_clip")
    return ops


CLIP_SUBTITLE_Y = 0.72   # the centre of the subtitles of a 9:16 clip: above the lowest fifth, and under the faces


def _subtitle_place(ops: List[Dict[str, Any]]) -> str:
    """The sentence of the answer of create_clip that says where its subtitles are, when it placed them."""
    for o in ops:
        if o["op"] == "subtitles" and o["style"]["position"] == {"x": 0.5, "y": CLIP_SUBTITLE_Y}:
            return (f"; the subtitles are centred at y {CLIP_SUBTITLE_Y}, above the lowest fifth of the frame where the app draws its "
                    f"own text (set_subtitles position moves them)")
    return ""


CLIP_TITLE_Y = 0.14          # the centre of the title of a clip: the top safe area, over a head and far from the subtitles
CLIP_TITLE_BOX = "#111111"   # the dark box behind it, so that it reads on each picture
CLIP_TITLE_MIN_S = 0.2       # the shortest time that a title shows (the shortest timed op)


def _title_end(start: float, end: float, title_seconds: Optional[float]) -> float:
    """Where the title of a clip of start to end stops: title_seconds after its start, and at the end of the clip at
    the latest. None is the whole clip. A length that is no number, or under CLIP_TITLE_MIN_S, is refused."""
    if title_seconds is None:
        return end
    if isinstance(title_seconds, bool) or not isinstance(title_seconds, (int, float)) or title_seconds < CLIP_TITLE_MIN_S:
        raise StudioError(f"title_seconds must be a number of seconds from {CLIP_TITLE_MIN_S} (4 shows the title for the opening), "
                          f"or null for the whole clip, got {title_seconds!r}")
    return round(min(end, start + float(title_seconds)), 6)


def _title_op(start: float, end: float, title: str, frame: typing.Tuple[int, int]) -> Dict[str, Any]:
    """The text op of the title of a new clip, from start to end, with the preset "title" at the top safe area
    (CLIP_TITLE_Y) on a dark box: the title on the lines and at the size that fit the frame of the clip
    (_fit_text_op, the code that add_text uses)."""
    look = captions.text_preset_of("title", "create_clip").style.to_dict()
    look.update(y=CLIP_TITLE_Y, box=CLIP_TITLE_BOX)
    op = {"op": "text", "start": start, "end": end, "text": title, "preset": "title", **look, "enter": "fade", "note": ""}
    _fit_text_op(op, frame, "create_clip")
    return op


@tool(annotations=ADD, structured_output=True)
def create_clip(project_id: str, first_word: int, last_word: int, name: Optional[str] = None, title: Optional[str] = None,
                canvas: Optional[str] = "9:16", subtitles: Optional[str] = "spoken-word",
                title_seconds: Optional[float] = 4.0) -> ClipMade:
    """Make a clip from a part of a long video: a new project that is the words first_word to last_word of this one
    (indices from get_transcript, as cut_by_transcript takes them). Choose a part that stands alone: start at the
    first word of a sentence and end at the last word of a sentence. The clip starts halfway into the pause before
    first_word and ends halfway into the pause after last_word, with 0.3 s of a pause at most on each side.
    The clip is a project of its own (clip_id): each tool takes it as project_id. It shares the video and the words
    of this project and copies no file. get_transcript of the clip gives only its words, with the same indices.
    It takes a copy of each edit of this project that lies in its part: applied cuts, cameras, zooms, blurs,
    highlights, texts, and the latest crop and background. It does not take the intro or a proposed cut. After
    that, the edits of the clip are its own: a later change of this project does not reach the clip. The words are
    the one thing that the two share: a word that fix_words corrects, in this project or in the clip, is correct in
    both, also when the fix comes after the clip was made.
    canvas is the shape of the clip ("9:16", "1:1", "4:5", "16:9", ...), or null to keep the shape of this project.
    subtitles is a look from list_subtitle_presets, or null for no subtitles. On a 9:16 clip the subtitles are centred
    at y 0.72, above the lowest fifth of the frame where an app draws its own text (set_subtitles moves them, and a
    look with a position of its own keeps it). title puts one text on the clip with
    the preset "title" (update_op changes it) and is the name of the clip. The title shows from the start of the clip
    for title_seconds, which is 4 s when you give none, with a fade in and out. title_seconds null shows it for the
    whole clip. Its place is the top safe area: its centre at y 0.14, on a dark box, so that it is not on a face and
    not on the subtitles. A title that is wider than the frame goes on 2 or 3 lines, and then gets a smaller size.
    name gives another name. With no name and no title the name is "Clip <n>". seconds is the length of the export of
    the clip.
    The same words again give the same clip and change nothing, and the note says so. Refused: a clip shorter than
    3 s, indices out of range or reversed, and a project that is a clip itself (make the clip from its parent).
    Then export_clips renders the clips, and delete_project removes one."""
    parent = load(project_id)
    of = _clip_of(parent)
    if of is not None:
        raise StudioError(f"{project_id} is a clip of {of['of']}, and a clip is made from a whole video: call create_clip on {of['of']} with the same word indices")
    ws = words_of(parent)
    if not ws:
        raise StudioError("this video has no words, so a clip cannot be made from its words; transcribe_again finds its words")
    for value in (first_word, last_word):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(ws):
            raise StudioError(f"first_word and last_word must be word indices from 0 to {len(ws) - 1} (get_transcript shows them), got {value!r}")
    if last_word < first_word:
        raise StudioError(f"reversed words: first_word {first_word} is after last_word {last_word}; give the first word of the clip, then its last word")
    start, end = _clip_edges(parent, ws, first_word, last_word)
    for old in _clips(project_id):
        if (old["clip"]["start"], old["clip"]["end"]) == (start, end):
            draft = old
            return {"clip_id": draft["id"], "name": draft["name"], "start_ms": round(start * 1000), "end_ms": round(end * 1000),
                    "seconds": _part_seconds(draft), "ops_copied": 0,
                    "note": f"the clip {draft['id']} of these words exists already, and nothing changed: change it with its own tools, or delete_project it and make it again"}
    copied = _ops_of_part(parent, start, end, ws)
    ops = copied + _own_ops(parent, canvas, subtitles)
    if title is not None:
        # The frame of the clip (its canvas, crop and background are in ops now) gives the title its lines and its size.
        shaped = {"master": parent["master"], "ops": [dict(o, id=f"new-{k}") for k, o in enumerate(ops)]}
        if "shape" in parent:
            shaped["shape"] = parent["shape"]
        title_end = _title_end(start, end, title_seconds)
        ops.append(_title_op(start, title_end, title, _frame_size(shaped)))
        if title_end < end:
            titled = f"; the title shows for the first {title_end - start:g} s, at the top of the frame"
        else:
            titled = "; the title shows for the whole clip, at the top of the frame"
    else:
        titled = ""  # a clip with no title
    numbers = [int(c["id"].rsplit("-", 1)[1]) for c in _clips(project_id) if c["id"].startswith(f"{project_id}-clip-") and c["id"].rsplit("-", 1)[1].isdigit()]
    n = max(numbers) + 1 if numbers else 1
    clip_id = f"{project_id}-clip-{n}"
    if name is not None:
        shown = name
    elif title is not None:
        shown = title
    else:
        shown = f"Clip {n}"  # no name and no title: the declared name
    draft = {"id": clip_id, "name": shown, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "master": _abs(parent["master"]),
             "transcript": parent["transcript"], "cameras": parent["cameras"], "ops": [], "renders": [],
             "clip": {"of": project_id, "start": start, "end": end, "title": title, "first_word": first_word, "last_word": last_word}}
    # What the clip shares with its parent, when the parent has it: the sound, the camera plan, the size, the speakers
    # and the maker of the words. A key that the parent does not have stays absent in the clip.
    for key in ("audio_media", "master_edl", "split_media", "shape", "speakers", "speakers_named", "transcript_engine"):
        if key in parent:
            draft[key] = parent[key]
    for op in ops:
        op["id"] = _op_id(op)
        op["added"] = draft["created"]
        if op["id"] not in [o["id"] for o in draft["ops"]]:
            draft["ops"].append(op)
    seconds = _part_seconds(draft)
    if seconds < CLIP_MIN_S:
        raise StudioError(f"the words {first_word} to {last_word} make a clip of {seconds:.1f} s, and a clip is {CLIP_MIN_S:g} s or longer: give more words")
    os.makedirs(_path(clip_id, "renders"), exist_ok=True)
    _create(draft)
    return {"clip_id": clip_id, "name": shown, "start_ms": round(start * 1000), "end_ms": round(end * 1000), "seconds": seconds,
            "ops_copied": len(copied), "note": f"clip {clip_id} is {_span_text(start, end)} of {parent['name']}{titled}{_subtitle_place(ops)}; export_clips renders it"}


class ClipRow(TypedDict):
    clip_id: str
    name: str
    title: Optional[str]
    start_ms: int
    end_ms: int
    seconds: float
    renders: int
    newest_render: Optional[Dict[str, Any]]


class ClipJob(TypedDict):
    clip_id: str
    job_id: str


class ClipSkipped(TypedDict):
    clip_id: str
    reason: str


class ClipsExport(TypedDict):
    jobs: List[ClipJob]
    skipped: List[ClipSkipped]
    note: str


def _parent_of_clips(project_id: str, tool_name: str) -> Dict[str, Any]:
    """The project whose clips a tool works on. A clip has no clips: it is refused with the name of its parent."""
    proj = load(project_id)
    of = _clip_of(proj)
    if of is not None:
        raise StudioError(f"{project_id} is a clip of {of['of']}, and a clip has no clips: call {tool_name} on {of['of']}")
    return proj


@tool(annotations=READ, structured_output=True)
def list_clips(project_id: str) -> List[ClipRow]:
    """The clips that create_clip made from this project, in the order of their start: clip_id (each tool takes it as
    project_id), name, title, start_ms and end_ms on the master of this project, seconds (the length of its export),
    the count of its renders, and newest_render ({"n", "files", "checks", "current"}, or null with no render).
    current false: the clip changed after that render (an edit of the clip, or a fix of one of its words in the
    video), so its file is out of date, and export_clips renders it again."""
    _parent_of_clips(project_id, "list_clips")
    rows: List[ClipRow] = []
    for c in _clips(project_id):
        if c["renders"]:
            last = c["renders"][-1]
            # current: the render shows the clip as it is now. False after an edit of the clip, and after a fix of one
            # of its words in the video: export_clips renders such a clip again.
            newest: Optional[Dict[str, Any]] = {"n": last["n"], "files": last["files"], "checks": last["checks"],
                                                "current": _unchanged_since_render(c)}
        else:
            newest = None  # the clip has no render yet
        rows.append({"clip_id": c["id"], "name": c["name"], "title": c["clip"]["title"], "start_ms": round(c["clip"]["start"] * 1000),
                     "end_ms": round(c["clip"]["end"] * 1000), "seconds": _part_seconds(c), "renders": len(c["renders"]),
                     "newest_render": newest})
    return rows


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True),
      structured_output=True)
def export_clips(project_id: str, clip_ids: Optional[List[str]] = None,
                 formats: List[Literal["video", "9:16", "audio"]] = ["video"],
                 missing_cameras: Literal["refuse", "master"] = "refuse") -> ClipsExport:
    """Render the clips of this project: one render job for each clip, as start_render makes it (subtitles and texts
    are burned when the clip has them). clip_ids chooses clips (ids from list_clips), and with no clip_ids each clip
    is rendered. The jobs run one after the other, so 5 clips do not start 5 encoders at one time. The answer holds
    jobs: [{"clip_id", "job_id"}]: call get_job with the clip_id as project_id and the job_id, for each one, until it
    is completed, and tell the person each file with its checks. A clip with no change since its newest render is
    not rendered again: it is in skipped with the reason, and list_clips gives its file. Refused: a project with no
    clips (create_clip makes one), an id that is no clip of this project, and a project that is a clip itself.
    missing_cameras: as in start_render. "refuse" refuses the call when a clip shows a camera that cannot be read, and
    names the camera and the ways forward. "master" shows the master's picture there, and each job's
    checks.covers_skipped is the count."""
    import threading
    _parent_of_clips(project_id, "export_clips")
    clips = _clips(project_id)
    if not clips:
        raise StudioError(f"{project_id} has no clips to export: create_clip makes a clip from a part of its words")
    if clip_ids is None:
        chosen = clips  # no choice: each clip of the project
    else:
        unknown = [c for c in clip_ids if c not in [p["id"] for p in clips]]
        if unknown:
            raise StudioError(f"{unknown[0]} is no clip of {project_id}: its clips are {', '.join(p['id'] for p in clips)}")
        chosen = [p for p in clips if p["id"] in clip_ids]
    todo, skipped = [], []
    for c in chosen:
        if _unchanged_since_render(c):
            skipped.append({"clip_id": c["id"], "reason": f"no change since its newest render v{c['renders'][-1]['n']}"})
            continue
        if not os.path.exists(_abs(c["master"])) and _master_step(c) is None:
            raise StudioError("the video is still being prepared: wait for the import to finish")
        _camera_gate(c, missing_cameras)  # a camera that cannot be read is refused here, before a job starts
        _burn_plan(c["id"], c, None)  # a burn that this computer cannot make is refused here, before a job starts
        text_count = sum(1 for o in c["ops"] if o["op"] in se.effects.BURNED_KINDS)
        if text_count:
            _texts_ready(text_count)
        todo.append(c)
    jobs, runs = [], []
    for c in todo:
        n = len(c["renders"]) + 1
        job, run = _open_job(c["id"], "render", lambda job_id, progress, cid=c["id"], n=n: _render_job(cid, n, list(formats), progress, None, missing_cameras))
        jobs.append({"clip_id": c["id"], "job_id": job.job_id})
        runs.append(run)

    def one_after_the_other() -> None:
        for run in runs:
            run()  # a job that fails writes its failure, and the next clip still renders

    if runs:
        threading.Thread(target=one_after_the_other, daemon=False).start()
    if jobs:
        note = f"{len(jobs)} clip{'s' if len(jobs) != 1 else ''} render{'s' if len(jobs) == 1 else ''}, one after the other: call get_job for each"
    else:
        note = "no clip is rendered"
    if skipped:
        note += f"; {len(skipped)} skipped, with no change since the newest render: list_clips gives each file"
    return {"jobs": jobs, "skipped": skipped, "note": note}


def _intro_sec(project_id: str, proj) -> float:
    """The length of the intro that the export puts first (the prepend ops), in seconds. 0 with no intro."""
    total = 0.0
    for o in proj["ops"]:
        if o["op"] == "prepend":
            local = se.cached(_proj_abs(project_id, o["media"]))
            if not os.path.exists(local):
                raise StudioError(f"the intro file of op {o['id']} is missing at {local}: add_intro again, or remove_op {o['id']}")
            total += float(se.probe(local)["duration"])
    return total


@tool(annotations=READ)
def get_captions_file(project_id: str, format: str = "srt", lang: Optional[str] = None) -> str:
    """The captions as a file text: format "srt" (SubRip) or "vtt" (WebVTT). The times are on the edited video, as the
    next export has them: each cut before a cue makes it earlier, and an intro makes it later. It works also while the
    subtitles are off. The cues follow the grouping and the lines of the look (set_subtitles), with the words as
    spoken. lang: a language that add_subtitle_language stored; the file then has one cue for each translated sentence."""
    if format not in captions.FILE_FORMATS:
        raise StudioError(f"unknown format {format!r}; get_captions_file writes {' and '.join(captions.FILE_FORMATS)}")
    proj = load(project_id)
    ws = words_of(proj)
    if not ws:
        raise StudioError("this video has no words yet, so it has no captions; transcribe_again finds its words")
    cuts, to_out = _caption_cuts(proj), _to_export(project_id, proj)
    if lang is not None:
        cues = _track_cues(proj, ws, lang, cuts, to_out)
    else:
        sub = _subtitles_of(proj)
        if sub is None:
            # No subtitles op: the caption file has the grouping and the lines of the default preset (chunked, 2 lines).
            style = captions.preset_of(captions.DEFAULT_PRESET, "get_captions_file").style
        else:
            style = sub.style
        cues = captions.block_cues(ws, _caption_blocks(proj, ws, style, _hide_fillers(proj)), to_out)
    return captions.FILE_FORMATS[format](cues)


def _tracks(proj) -> Dict[str, Any]:
    """The translated subtitle tracks of the project: {language: {"sentences": {sentence index as text: {"text",
    "source"}}}}. "source" is the text of the sentence that was translated."""
    if "subtitle_tracks" in proj:
        return proj["subtitle_tracks"]
    return {}  # a project file with no key "subtitle_tracks" has no track: add_subtitle_language writes the key


def _language(tag: Any) -> str:
    try:
        return captions.language_tag(tag)
    except captions.CaptionError as exc:
        raise StudioError(str(exc)) from None


def _sentence_texts(ws: List[Dict[str, Any]]) -> List[str]:
    """The text of each sentence of the transcript, in the order of editor_state "sentences"."""
    return [" ".join(_shown(ws[i]) for i in range(first, last + 1)) for first, last in _sentences(ws)]


def _track_summary(language: str, track: Dict[str, Any], sources: List[str]) -> Dict[str, Any]:
    """{"language", "total", "translated", "out_of_date"}: total is the sentences of the video. A stored sentence is
    out of date when its source text is not the text of that sentence now (a word fix, or a new transcript)."""
    fresh = sum(1 for k, s in track["sentences"].items() if int(k) < len(sources) and s["source"] == sources[int(k)])
    return {"language": language, "total": len(sources), "translated": fresh, "out_of_date": len(track["sentences"]) - fresh}


def _stored_track(proj, lang: Any) -> typing.Tuple[str, Dict[str, Any]]:
    language, tracks = _language(lang), _tracks(proj)
    if language not in tracks:
        have = ", ".join(tracks) if tracks else "none"
        raise StudioError(f"no subtitle language {language!r} in this project (it has: {have}); add_subtitle_language adds one")
    return language, tracks[language]


def _track_cues(proj, ws: List[Dict[str, Any]], lang: str, cuts, to_out) -> List[captions.Cue]:
    """The cues of a translated track: one for each translated sentence, with the times of the source sentence."""
    _, track = _stored_track(proj, lang)
    texts = {int(k): s["text"] for k, s in track["sentences"].items()}
    return captions.sentence_cues(ws, _sentences(ws), texts, cuts, to_out)


@tool(annotations=ADD, structured_output=True)
def add_subtitle_language(project_id: str, language: str, sentences: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Store subtitles in another language. You translate: read the sentences with get_transcript (one line is one
    sentence; the first line is index 0), then pass [{"index": sentence index, "text": the translation}]. language is
    a BCP 47 tag ("es", "de", "pt-BR"). A second call for the same language adds or replaces the sentences that it
    names and keeps the others. Returns {"language", "total", "translated", "out_of_date"}: a sentence is out of date
    when its words changed after you translated it. get_captions_file with lang gives the track as SRT or WebVTT. A
    track does not change the burned subtitles."""
    tag = _language(language)
    sources = _sentence_texts(words_of(load(project_id)))
    if not sources:
        raise StudioError("this video has no words yet, so it has no sentences to translate; transcribe_again finds its words")
    if not sentences:
        raise StudioError("sentences is empty: give at least one {'index', 'text'}")
    for k, row in enumerate(sentences):
        if not isinstance(row, dict) or "index" not in row or isinstance(row["index"], bool) or not isinstance(row["index"], int):
            raise StudioError(f"sentences[{k}] needs 'index', a whole number: the sentence index from get_transcript's lines")
        if not 0 <= row["index"] < len(sources):
            raise StudioError(f"sentences[{k}]: sentence index {row['index']} is out of 0 to {len(sources) - 1}")
        if "text" not in row or not isinstance(row["text"], str) or not row["text"].strip():
            raise StudioError(f"sentences[{k}] needs 'text', the translation of sentence {row['index']}, and it is empty or missing")

    def apply(p):
        now = _sentence_texts(words_of(p))  # read under the lock: the source text that each translation belongs to
        if "subtitle_tracks" not in p:
            p["subtitle_tracks"] = {}
        if tag not in p["subtitle_tracks"]:
            p["subtitle_tracks"][tag] = {"sentences": {}}
        for row in sentences:
            if row["index"] >= len(now):
                raise StudioError(f"the transcript changed during this call: sentence {row['index']} is gone; read get_transcript again")
            p["subtitle_tracks"][tag]["sentences"][str(row["index"])] = {"text": row["text"].strip(), "source": now[row["index"]]}
        return _track_summary(tag, p["subtitle_tracks"][tag], now)
    return update(project_id, apply)


@tool(annotations=READ)
def list_subtitle_languages(project_id: str) -> List[Dict[str, Any]]:
    """The translated subtitle tracks: [{"language", "total", "translated", "out_of_date"}]. Translate the sentences
    that are out of date or missing again with add_subtitle_language."""
    proj = load(project_id)
    sources = _sentence_texts(words_of(proj))
    return [_track_summary(language, track, sources) for language, track in _tracks(proj).items()]


@tool(annotations=UNDO)
def remove_subtitle_language(project_id: str, language: str) -> Dict[str, Any]:
    """Remove a translated subtitle track. The spoken-language captions stay. Returns {"removed", "languages"}."""
    tag = _language(language)

    def apply(p):
        _stored_track(p, tag)  # refuses a language that the project does not have
        del p["subtitle_tracks"][tag]
    update(project_id, apply)
    return {"removed": tag, "languages": list_subtitle_languages(project_id)}


def _burn_ready() -> None:
    """Refuse, with the way out, when this computer cannot burn subtitles now: the ffmpeg that the server uses needs the
    filter `subtitles`, and the font files must exist."""
    path_before = os.environ.get("PATH")
    kit.use_ffmpeg()  # the studio's own ffmpeg has libass; an ffmpeg from elsewhere on PATH may not
    if os.environ.get("PATH") != path_before:
        se.has_videotoolbox.cache_clear()  # the answer belonged to the ffmpeg that was first on PATH before
    if not se.has_subtitles_filter():
        raise StudioError("the studio's ffmpeg cannot burn subtitles yet (it has no 'subtitles' filter): studio_next shows when "
                          "Video Studio's own tools are ready. Until then, call start_render with subtitles=False and give the "
                          "person the captions from get_captions_file")
    try:
        captions.font_files()
    except captions.CaptionError as exc:
        raise StudioError(f"{exc}. Call start_render with subtitles=False, and get_captions_file gives the captions as a file") from None


def _burn_plan(project_id: str, proj, subtitles: Optional[bool]) -> Optional[captions.CaptionStyle]:
    """The look to burn into the next render, or None when it burns nothing. subtitles None: burn when the latest
    subtitles op is on. True: burn with the stored look, or with the default preset when no op exists. False: do not."""
    sub = _subtitles_of(proj)
    if subtitles is False:
        return None
    if subtitles is None and (sub is None or not sub.on):
        return None
    _burn_ready()
    if sub is None:
        # start_render(subtitles=True) on a project with no subtitles op: the declared look is the default preset.
        return captions.preset_of(captions.DEFAULT_PRESET, "start_render").style
    return sub.style


def _texts_ready(count: int) -> None:
    """Refuse, with the way out, when this computer cannot draw the texts of a video now. A text is burned on the same
    road as the subtitles, so _burn_ready is the one check, and its sentence is the cause."""
    try:
        _burn_ready()
    except StudioError as exc:
        raise StudioError(f"this video has {count} text ops and the studio cannot draw a text on the picture now: studio_next shows when "
                          f"Video Studio's own tools are ready, and remove_op takes a text away. The cause: {exc}") from None


def _burn_of(proj, style: Optional[captions.CaptionStyle], tl, el: se.EditList) -> captions.Burn:
    """The captions and the texts of a render as one ASS text on its output timeline. style None: no captions, only
    the texts. The blocks are the ones the page shows (_caption_blocks). The times follow the timeline that the
    render makes: each cut as compile_timeline snapped it to a frame, after the intro. A text that crosses a cut is
    shorter by the cut. The frame is the canvas when the timeline has a picture plan, else the base."""
    import opentimelineio as otio
    meta = tl.metadata["smartedit"]
    fps = se.Fraction(meta["fps"])
    if "picture" in meta:
        w, h = int(meta["picture"]["w"]), int(meta["picture"]["h"])
    else:
        w, h = int(meta["w"]), int(meta["h"])
    segments = se.segments_of(tl)  # the time map of this render, to the frame: each cut and each speed change
    video = next(t for t in tl.tracks if t.kind == otio.schema.TrackKind.Video)
    intro = sum(c.source_range.duration.to_seconds() for c in video.find_clips() if c.name == "prepend")
    def to_out(t: float) -> float:
        return intro + se.effects.to_edited(segments, t)

    texts = [o for o in el.ops if isinstance(o, se.effects.BURNED)]  # the texts and the shapes: libass draws the two
    return captions.Burn(ass=_ass_of(proj, style, texts, w, h, to_out), fonts=tuple(captions.font_files()), whole=style is not None)


def _ass_of(proj, style: Optional[captions.CaptionStyle], texts: List[se.effects.Text], w: int, h: int, to_out) -> str:
    """The one ASS text of a project for a frame of w x h: its captions with a look (style None: no captions) and
    its texts on the picture. to_out gives the time of a master time on the timeline of the reader. The render (its
    output timeline) and the frame tools (the master's own time) both take their ASS text from here, so a picture of
    get_frame shows what the export burns."""
    parts = []
    if style is not None:
        ws = words_of(proj)
        parts.append(captions.caption_part(ws, _caption_blocks(proj, ws, style, _hide_fillers(proj)), style, w, h, to_out))
    fade = se.effects.FADE_SEC
    # The shapes come before the texts in the file, so a text is drawn over a shape.
    drawn = [captions.Drawn(kind=o.kind, start=to_out(o.start), end=to_out(o.end), box=(o.box.x, o.box.y, o.box.w, o.box.h),
                            color=o.color, fill=o.fill, stroke=o.stroke, flip=o.flip, fade_in=fade if o.enter == "fade" else 0.0,
                            fade_out=fade if o.exit == "fade" else 0.0) for o in texts if isinstance(o, se.effects.Shape)]
    parts.append(captions.shape_part(drawn, w, h))
    shown = [captions.Shown(start=to_out(o.start), end=to_out(o.end), text=o.text, look=o.look,
                            fade=se.effects.FADE_SEC if o.enter == "fade" else 0.0) for o in texts if isinstance(o, se.effects.Text)]
    parts.append(captions.text_part(shown, w, h))
    return captions.ass_document(w, h, parts)


def _overlay_work(proj, edited: bool, overlays: bool) -> Tuple[Optional[str], str]:
    """For one call of a frame tool: a work folder with the ASS text of the project in master time and its fonts, so
    that each picture of the call shows the subtitles (when they are on) and the texts of its moment. Returns the
    folder, or None when nothing is drawn, and then the sentence that says why. The caller removes the folder."""
    import tempfile
    if not edited:
        return None, "Subtitles and texts are not drawn on the master frame (edited false)."
    if not overlays:
        return None, "Subtitles and texts are not drawn (overlays false). The export has them."
    sub = _subtitles_of(proj)
    style = sub.style if sub is not None and sub.on else None
    texts = [o for o in _timed_ops(proj) if isinstance(o, se.effects.BURNED)]  # the texts and the shapes
    if style is None and not texts:
        return None, ""  # no subtitles that are on and no text: the picture is whole with nothing drawn
    try:
        _burn_ready()
    except StudioError as exc:
        # The picture still comes, and the answer says that it lacks what the export has, with the cause.
        return None, f"Subtitles and texts are NOT drawn on this picture, and the export has them. The cause: {exc}"
    w, h = _frame_size(proj)
    work = tempfile.mkdtemp(prefix="studio-frame-")
    se._burn_setup(captions.Burn(ass=_ass_of(proj, style, texts, w, h, lambda t: t), fonts=tuple(captions.font_files()), whole=True), work)
    return work, ""


def _drawn_line(proj, t: float, why_not: str) -> str:
    """One sentence beside a picture of a frame tool: what is drawn on it. why_not: the sentence of _overlay_work
    when nothing is drawn ("" when the subtitles and the texts of the moment are drawn)."""
    if why_not:
        return why_not
    sub = _subtitles_of(proj)
    on = sub is not None and sub.on
    count = sum(1 for o in _timed_ops(proj) if isinstance(o, se.effects.Text) and o.start <= t < o.end)
    return f"Drawn on the picture: subtitles: {'on' if on else 'off'}, text: {count}."


@tool(annotations=ADD, structured_output=True)
def propose_cuts(project_id: str, cuts: List[Dict[str, Any]], note: str = "") -> OpsAdded:
    """Leave cuts for the person to review: [{"word_indices": [int], "reason": str}], indices from get_transcript.
    Each entry is one run of words that follow each other. It becomes one proposed cut with its reason (1 to 80
    characters, for example "False start: the sentence starts again"). A proposed cut removes nothing: the script
    shows it, get_transcript marks its words with '?', and no render reads it. accept_ops makes it a cut, and
    decline_ops removes it. Edges are placed as cut_by_transcript places them. Refused when a word is out of range,
    a reason is empty, or each word of an entry is cut already."""
    proj = load(project_id)
    ws = words_of(proj)
    if not ws:
        raise StudioError("this video has no words, so no word can be proposed; transcribe_again finds its words")
    if not cuts:
        raise StudioError("cuts is empty: give one {'word_indices', 'reason'} for each cut to propose")
    gone = {i for o in _applied_cuts(proj) for i in _words_of_cut(o, ws)}  # the words that the script marks as cut
    ops = []
    for k, c in enumerate(cuts):
        where = f"cuts[{k}]"
        if "word_indices" not in c or "reason" not in c:
            raise StudioError(f"{where} needs 'word_indices' and 'reason'; nothing was proposed")
        idx, reason = c["word_indices"], c["reason"]
        if not isinstance(idx, list) or not idx or any(isinstance(i, bool) or not isinstance(i, int) for i in idx):
            raise StudioError(f"{where}: 'word_indices' must be a list of whole numbers from get_transcript, got {idx!r}; nothing was proposed")
        run = sorted(set(idx))
        if run[0] < 0 or run[-1] >= len(ws):
            raise StudioError(f"{where}: word indices must be in 0..{len(ws) - 1}, got {run[0]}..{run[-1]}; nothing was proposed")
        if run != list(range(run[0], run[-1] + 1)):
            raise StudioError(f"{where}: words {run} do not follow each other. One proposal is one run of words: give one entry for each run. Nothing was proposed.")
        _words_in_part(proj, ws, run)  # in a clip: only the words of its part
        if all(i in gone for i in run):
            raise StudioError(f"{where}: words {run[0]}..{run[-1]} are cut already (get_transcript marks them with '~'), so there is nothing to propose; nothing was proposed")
        start, end = _run_range(proj, ws, run)
        # words: the words that this call named. The script and the page mark exactly these, also after it is accepted.
        op = {"op": "cut", "start": start, "end": end, "words": [run[0], run[-1]], "state": "proposed",
              "reason": reason.strip() if isinstance(reason, str) else reason, "note": note}
        _typed(op, where)  # the one parser judges the reason
        ops.append(op)
    ids = add_ops(proj, ops)
    would = sum(o["end"] - o["start"] for o in ops)
    return OpsAdded(op_ids=ids, count=len(ids), note=f"{len(ids)} cuts wait for review and remove nothing now; accepted, they remove {would:.1f} s")


def _proposed_by_id(p: Dict[str, Any], op_ids: List[str]) -> List[Dict[str, Any]]:
    """The stored proposed cuts that op_ids name, once each, in the order given. The whole list is judged before a
    caller changes one op: an empty list, an unknown id and an op that is not a proposed cut are refused by name."""
    if not op_ids:
        raise StudioError("op_ids is empty: give the ids of the proposed cuts; list_ops shows them with state 'proposed'")
    by_id = {o["id"]: o for o in p["ops"]}
    unknown = [i for i in op_ids if i not in by_id]
    if unknown:
        raise StudioError(f"no op {', '.join(unknown)}; list_ops shows the ids. Nothing was changed.")
    waits = {o["id"] for o in _cuts_in(p, "proposed")}
    other = [i for i in op_ids if i not in waits]
    if other:
        raise StudioError(f"{', '.join(other)} is not a proposed cut; list_ops shows state 'proposed' on each cut that waits. "
                          "Nothing was changed. remove_op takes back an edit that is applied.")
    return [by_id[i] for i in dict.fromkeys(op_ids)]


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False),
      structured_output=True)
def accept_ops(project_id: str, op_ids: List[str]) -> OpsAdded:
    """Accept proposed cuts (ids from propose_cuts or list_ops): each one becomes a cut with the same id, its reason
    becomes its note, and the next render removes it. Refused, with nothing changed, when the list is empty, an id
    is unknown, or an op is not a proposed cut. remove_op restores a cut that was accepted."""
    def apply(p):
        picked = _proposed_by_id(p, op_ids)
        for o in picked:
            reason = o.pop("reason")
            del o["state"]  # a cut with no state is an applied cut (smartedit.parse_op)
            if "note" in o and o["note"]:
                o["note"] = f"{reason} ({o['note']})"
            else:
                o["note"] = reason
        return [dict(o) for o in picked]
    done = update(project_id, apply)
    spans = _spoken_spans(load(project_id))
    seconds = 0.0
    for o in done:
        a, b = se.snap_cut(o["start"], o["end"], spans)
        seconds += b - a
    return OpsAdded(op_ids=[o["id"] for o in done], count=len(done), seconds=round(seconds, 3),
                    note=f"{len(done)} cuts accepted; the next render removes them")


@tool(annotations=UNDO, structured_output=True)
def decline_ops(project_id: str, op_ids: List[str]) -> RemovedMany:
    """Decline proposed cuts (ids from propose_cuts or list_ops): each one is removed, and its words stay. Refused,
    with nothing changed, when the list is empty, an id is unknown, or an op is not a proposed cut (remove_op takes
    back an applied edit)."""
    def apply(p):
        gone = [o["id"] for o in _proposed_by_id(p, op_ids)]
        p["ops"] = [o for o in p["ops"] if o["id"] not in gone]
        return gone
    gone = update(project_id, apply)
    return RemovedMany(removed=gone, count=len(gone))


def _checks(out: str, words, cuts, decoded: Optional[List[str]] = None) -> Dict[str, Any]:
    """The checks of an export. decoded: the decode errors that the render found in its pieces and at its joins
    (smartedit.render, stats["decode_errors"]). None decodes the whole file here, which takes minutes for an episode."""
    if decoded is None:
        dec = subprocess.run(["ffmpeg", "-v", "error", "-hwaccel", "videotoolbox", "-i", out, "-f", "null", "-"], capture_output=True, text=True)
        decoded = dec.stderr.strip().splitlines()[:5]
    d = se.ffprobe_json(out, "-show_streams")
    dur = {s["codec_type"]: float(s["duration"]) for s in d["streams"]}
    # A cut lands on a frame, so an edge less than one frame into a word that touches its neighbour is the best any
    # cut can do there; only an edge deeper than a frame into a word clips it.
    fps = float(se.probe(out)["fps"])
    frame = 1.0 / fps
    inside = [(round(edge, 3), w.get("word", "")) for a, b in cuts for edge in (a, b) for w in words
              if min(edge - w["start"], w["end"] - edge) > frame]
    return {"decode_errors": decoded[:5], "video_sec": dur.get("video"), "audio_sec": dur.get("audio"),
            "av_drift_ms": round(abs(dur.get("video", 0) - dur.get("audio", 0)) * 1000, 1), "cuts_inside_words": len(inside),
            "inside_words": inside[:5],
            # The bar is 40 ms, inclusive, compared in rounded milliseconds (103.2 - 103.16 is 0.04000000000000625 in floats).
            "ok": not decoded and round(abs(dur.get("video", 0) - dur.get("audio", 0)) * 1000, 1) <= 40.0 and not inside}


def _render_job(project_id: str, n: int, formats: List[str], progress=None, subtitles: Optional[bool] = None,
                missing_cameras: str = "refuse") -> Dict[str, Any]:
    """Compile the current ops and render version n. Runs in a worker thread; state goes to renders/v<n>.json.
    subtitles: see _burn_plan. missing_cameras: see _cameras_for_render."""
    proj = load(project_id)
    _wait_for_master(proj, progress)
    proj = load(project_id)
    burn_style = _burn_plan(project_id, proj, subtitles)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", proj["name"]).strip("-")[:60] or "video"
    base = os.path.join(PROJECTS, project_id, "renders", f"{slug}-v{n}")
    os.makedirs(os.path.dirname(base), exist_ok=True)  # a copied or restored project can come with no renders folder
    if getattr(_JOB_KEY, "key", None):
        _JOB_FILES[_JOB_KEY.key] = base  # cancel_job kills the processes of these files and deletes them
    ops = [{k: (_proj_abs(project_id, v) if k == "media" else v) for k, v in o.items() if k not in ("id", "added")} for o in proj["ops"]]
    # A clip: the render removes the two parts outside its range. They are cuts for the render only, and no ops of the project.
    ops += [{"op": "cut", "start": a, "end": b} for a, b in _outside(proj)]
    # The cameras first: each one that a cover shows comes to this machine, or the render says what to do.
    ops, covers_skipped = _cameras_for_render(proj, ops, missing_cameras, progress)
    # Preflight: every input this render reads, by name, before any encoding starts.
    used = {o["source"] for o in ops if o["op"] == "cover"}
    needs = [("the video", _abs(proj["master"]))] + [(f"camera {c['id']} ({c.get('person', c['id'])})", _abs(c["media"])) for c in proj["cameras"] if c["id"] in used]
    needs += [("the intro", o["media"]) for o in ops if o["op"] == "prepend"]
    if proj.get("audio_media"):
        needs.append(("the episode sound", _abs(proj["audio_media"])))
    for label, media in needs:
        if progress:
            progress(0.01, f"Reading {label}")
        try:
            local = se.cached(media)
        except Exception as exc:
            raise RuntimeError(f"{label} cannot be read: {se.redact(str(exc))[:200]}") from None
        if not os.path.exists(local):
            raise RuntimeError(f"{label} is missing at {local}")
    edit = {"version": 1, "base": _abs(proj["master"]),
            "sources": {c["id"]: {"media": _abs(c["media"]), "offset_sec": c["offset_sec"], "vf": c.get("vf")} for c in proj["cameras"]},
            "ops": ops}
    if proj.get("transcript"):
        edit["words"] = _abs(proj["transcript"])
    if proj.get("audio_media"):
        edit["audio_media"] = _abs(proj["audio_media"])
    el = se.parse_edit_list(edit)
    tl = se.compile_timeline(el)
    t0 = time.time()
    out = {}
    import opentimelineio as otio
    otio.adapters.write_to_file(tl, base + ".otio")
    texts = [o for o in el.ops if isinstance(o, se.effects.Text)]
    shapes = [o for o in el.ops if isinstance(o, se.effects.Shape)]
    if burn_style is None and not texts and not shapes:
        burn = None  # nothing to burn: the render copies base runs as before
    else:
        if burn_style is None:
            _texts_ready(len(texts) + len(shapes))  # texts or shapes and no subtitles: the burn is for them alone
        burn = _burn_of(proj, burn_style, tl, el)
    stats = se.render(tl, base + ".mp4", work=base + "-work", log=lambda *a: None, progress=progress, burn=burn,
                      mp3_path=base + ".mp3" if "audio" in formats else None)
    out["video"] = base + ".mp4"
    if "audio" in formats:
        out["audio"] = stats.pop("mp3")  # the render made it from the same mixed sound as the video
    fps = se.probe(el.base)["fps"]
    cuts_sec = [tuple(float(t) for t in se.cut_frames(o.start, o.end, el.words, fps)) for o in se.applied_cuts(el.ops)]
    vt = next(t for t in tl.tracks if t.kind == otio.schema.TrackKind.Video)
    clips = list(vt.find_clips())
    prepend = sum(c.source_range.duration.to_seconds() for c in clips if c.name == "prepend")
    kept, seen = [], el.base
    master_dur = float(se._snap(se.probe(el.base)["duration"], fps))
    kept = [[float(a), float(b)] for a, b in se._intervals_minus((se.Fraction(0), se._snap(master_dur, fps)),
                                                              [(se.Fraction(a).limit_denominator(1000000), se.Fraction(b).limit_denominator(1000000)) for a, b in cuts_sec])]
    checks = _checks(out["video"], [w for w in words_of(proj) if se.is_spoken(w)], cuts_sec, decoded=stats.get("decode_errors"))
    # The length that the export must have: the intro, and the length of the time map of this render (each kept part
    # of the master at its rate; for a clip, of its range). The picture must have that length within one frame.
    segments = se.segments_of(tl)
    expected = prepend + se.effects.edited_duration(segments)
    checks["expected_sec"] = round(expected, 3)
    checks["length_ok"] = checks["video_sec"] is not None and abs(checks["video_sec"] - expected) <= 1.0 / float(fps) + 0.001
    checks["ok"] = checks["ok"] and checks["length_ok"]
    checks["subtitles"] = "none" if burn_style is None else "burned"
    checks["text"] = len(texts)  # the texts on the picture that this render burned
    checks["shape"] = len(shapes)  # and the shapes
    # The camera changes that this render left out, because their camera could not be read (missing_cameras "master").
    # It is a count for the person, and it does not make ok false: the file itself is sound.
    checks["covers_skipped"] = covers_skipped
    # The doubtful words that the export shows (list_doubtful_words). A count for the agent: it does not make ok false.
    checks["doubtful_words"] = _doubtful_in_export(proj)
    rec = {"n": n, "files": out, "seconds": round(time.time() - t0, 1), "stats": stats, "checks": checks,
           "prepend_sec": prepend, "kept": kept, "ops": _render_op_ids(proj), "digest": _ops_digest(proj),
           # The time map of this render, [start, end, rate] in master seconds: to_master reads it for the timeline
           # "last_render". "kept" stays for a reader of before: the parts that no cut removed, with no rate.
           "segments": [[round(g.start, 6), round(g.end, 6), round(g.rate, 9)] for g in segments]}
    update(project_id, lambda p: p["renders"].append(rec))
    import shutil
    shutil.rmtree(base + "-work", ignore_errors=True)
    return {**{k: rec[k] for k in ("n", "files", "seconds", "stats", "checks")}, "note": _render_note(checks)}


def _render_note(checks: Dict[str, Any]) -> str:
    """The note of a finished render: the doubtful words that its burned subtitles show, when there are some."""
    n = checks["doubtful_words"]
    if n and checks["subtitles"] == "burned":
        return (f"the burned subtitles show {n} doubtful word{'s' if n != 1 else ''}: list_doubtful_words lists them, check_words "
                f"gives a second opinion, and the person answers the rest before this file goes out")
    return ""


# ------------------------------------------------------------------ jobs (a handle the client polls; nothing blocks for minutes)

JobKind = Literal["render", "preview", "import", "transcribe"]  # the one list of job kinds; ids are <kind>-<n>
JOB_KINDS = typing.get_args(JobKind)


class JobState(BaseModel):
    job_id: str
    kind: JobKind
    status: Literal["working", "completed", "failed", "cancelled"]
    progress: float = 0.0
    phase: str = ""
    result: Dict[str, Any] = {}
    error: str = ""
    poll_after_ms: int = 2000
    # The seconds since the start (to the end, for a job that ended), and the seconds that a working job still needs:
    # elapsed * (1 - progress) / progress, null until 5 % is done. A job file of before 0.15.2 has no start: null.
    elapsed_s: Optional[float] = None
    seconds_left: Optional[float] = None


class JobCancelled(Exception):
    """A person stopped this job (cancel_job). The job ends as "cancelled", and it is no failure."""


_STOPS: Dict[Tuple[str, str], Any] = {}       # (project_id, job_id) -> threading.Event of each job that runs here
_JOB_FILES: Dict[Tuple[str, str], str] = {}   # (project_id, job_id) -> the base path of the files that a render writes
_JOB_KEY = __import__("threading").local()     # the job of the thread that runs it


def _job_path(project_id: str, job_id: str) -> str:
    if not re.fullmatch(r"(" + "|".join(JOB_KINDS) + r")-[0-9]+", job_id):
        raise StudioError(f"job_id {job_id!r} must look like " + ", ".join(k + "-1" for k in JOB_KINDS))
    return _path(project_id, "jobs", job_id + ".json")


def _write_job(project_id: str, job_id: str, **state: Any) -> None:
    p = _job_path(project_id, job_id)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    # A temp file of its own for each writer: an import writes its progress from two threads (the preview beside the mix).
    tmp = f"{p}.{os.getpid()}.{__import__('threading').get_ident()}.tmp"
    json.dump({"job_id": job_id, "pid": os.getpid(), **state}, open(tmp, "w"))
    os.replace(tmp, p)


def _start_job(project_id: str, kind: str, work) -> JobState:
    """Open a job and run it at once in a thread of its own."""
    import threading
    job, run = _open_job(project_id, kind, work)
    threading.Thread(target=run, daemon=False).start()
    return job


JOB_TOOLS = {"render": "start_render", "preview": "start_preview", "import": "import_video", "transcribe": "transcribe_again"}


def _job_sentence(kind: str, exc: BaseException) -> str:
    """The error of a failed job as one sentence for a person: what stopped, and what to do. It holds no name of a
    Python error and no command line (a command line can hold an OAuth header). A refusal of this server and a
    failure that this server raised with its own sentence go out as they are."""
    again = f"call {JOB_TOOLS[kind]} again" if kind in JOB_TOOLS else "start the job again"
    told = f"{again}, and when it stops again, give the person this sentence"
    if isinstance(exc, StudioError):
        return se.redact(str(exc))
    if isinstance(exc, subprocess.CalledProcessError):
        cmd = exc.cmd[0] if isinstance(exc.cmd, (list, tuple)) else str(exc.cmd).split(" ")[0]
        return f"{os.path.basename(str(cmd))} stopped with exit code {exc.returncode} during the {kind}: {told}"
    if isinstance(exc, FileNotFoundError):
        return f"the {kind} stopped because a file or a folder that it needs is missing ({exc.filename}): {told}"
    text = " ".join(se.redact(str(exc)).split())
    if isinstance(exc, RuntimeError) and text:
        return text  # this server writes its own failures as sentences (a missing input, an encoder that stopped)
    return f"the {kind} stopped at a fault inside Video Studio ({text if text else 'it gave no detail'}): {told}"


def _open_job(project_id: str, kind: str, work) -> Tuple[JobState, Any]:
    """Write a new job as "working" and give its state and the call that runs it. The caller decides when it runs:
    _start_job runs it at once, and export_clips runs its jobs one after the other."""
    load(project_id)
    n = 1
    while os.path.exists(_path(project_id, "jobs", f"{kind}-{n}.json")):
        n += 1
    job_id = f"{kind}-{n}"
    started = time.time()
    _write_job(project_id, job_id, kind=kind, status="working", progress=0.0, phase="starting", started_at=started, at=started)
    last = [0.0]
    said = ["starting", 0.0]  # the phase that the job file holds, and when this function last wrote it (the first new text goes at once)
    key = (project_id, job_id)
    stop = __import__("threading").Event()
    _STOPS[key] = stop

    def progress(frac: float, phase: str) -> None:
        if stop.is_set():
            raise JobCancelled()
        # A new sentence is written too, at most twice a second: a step that waits ("Waiting for the full-quality copy:
        # 40 %") moves no fraction, and the person must still see it.
        new_text = phase != said[0] and time.time() - said[1] >= 0.5
        if frac - last[0] >= 0.01 or frac >= 0.99 or new_text:
            last[0] = max(last[0], frac)
            said[0], said[1] = phase, time.time()
            _write_job(project_id, job_id, kind=kind, status="working", progress=round(frac, 3), phase=phase,
                       started_at=started, at=time.time())

    def run() -> None:
        _JOB_KEY.key = key
        try:
            result = work(job_id, progress)
            if stop.is_set():
                raise JobCancelled()
            _write_job(project_id, job_id, kind=kind, status="completed", progress=1.0, phase="done", result=result,
                       started_at=started, at=time.time())
        except Exception as exc:  # the failure is the result the client polls for; it is not swallowed
            if stop.is_set():  # a stopped job: its ffmpeg was killed, so its error is no fault
                _remove_job_files(key)
                _write_job(project_id, job_id, kind=kind, status="cancelled", progress=last[0], phase="stopped",
                           started_at=started, at=time.time())
                return
            msg = _job_sentence(kind, exc)
            # The log of the server keeps the kind of the fault for the engineer. The person gets the sentence.
            print(f"{job_id} of {project_id} failed ({type(exc).__name__}): {msg}", file=sys.stderr)
            _write_job(project_id, job_id, kind=kind, status="failed", progress=last[0], phase="failed", error=msg,
                       started_at=started, at=time.time())
        finally:
            _STOPS.pop(key, None)
            _JOB_FILES.pop(key, None)
            _JOB_KEY.key = None

    return JobState(job_id=job_id, kind=kind, status="working", phase="starting", elapsed_s=0.0), run


def _remove_job_files(key: Tuple[str, str]) -> None:
    """Delete what a stopped render wrote: its video, its sound, its timeline and its work folder."""
    import shutil
    base = _JOB_FILES.get(key)
    if not base:
        return
    shutil.rmtree(base + "-work", ignore_errors=True)
    for ext in (".mp4", ".mp3", ".otio"):
        try:
            os.remove(base + ext)
        except FileNotFoundError:
            pass


def _kill_job_processes(base: str) -> None:
    """Kill each child process of this server (an ffmpeg or an ffprobe) whose command line names the files of one render."""
    import signal
    me = os.getpid()
    rows = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout.splitlines()
    for row in rows:
        parts = row.split(None, 2)
        if len(parts) == 3 and parts[1] == str(me) and base in parts[2]:
            try:
                os.kill(int(parts[0]), signal.SIGKILL)
            except OSError:
                pass


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False),
          structured_output=True)
def cancel_job(project_id: str, job_id: str) -> JobState:
    """Stop a render that runs: call it when the person asks to stop an export, or when the ops must change before
    the render ends. The render stops between its pieces, its running ffmpeg is killed, its partial files are deleted,
    and the job ends "cancelled" with no new render version. A job that has ended (completed, failed, cancelled) is
    refused, and the refusal names its state. Only a render job can be stopped."""
    st = get_job(project_id, job_id)
    if st.status != "working":
        raise StudioError(f"job {job_id} has ended: it is {st.status}, so there is nothing to stop")
    if st.kind != "render":
        raise StudioError(f"job {job_id} is a {st.kind} job: only a render job can be stopped, wait for it to end")
    key = (project_id, job_id)
    stop = _STOPS.get(key)
    if stop is None:
        raise StudioError(f"job {job_id} runs in another server process: it cannot be stopped from here")
    stop.set()
    end = time.time() + 30
    work = None
    while time.time() < end:
        base = _JOB_FILES.get(key)
        if base:
            work = base + "-work"
            se.STOPPED.add(work)  # an edited piece that waits in the pool does not start its ffmpeg
            _kill_job_processes(base)
        st = get_job(project_id, job_id)
        if st.status != "working":
            break
        time.sleep(0.1)
    if work:
        se.STOPPED.discard(work)
    return st


@tool(annotations=READ, structured_output=True)
def get_job(project_id: str, job_id: str) -> JobState:
    """State of a render or preview job. A 'working' job whose server process is gone is reported failed."""
    p = _job_path(project_id, job_id)
    if not os.path.exists(p):
        raise StudioError(f"no job {job_id!r} in {project_id!r}")
    st = json.load(open(p))
    if st["status"] == "working":
        try:
            os.kill(st["pid"], 0)
        except OSError:
            st = {**st, "status": "failed", "error": "the server process that ran this job has stopped"}
    st.pop("pid", None)
    started, at = st.pop("started_at", None), st.pop("at", None)
    if started is not None:
        working = st["status"] == "working"
        elapsed = max(0.0, (time.time() if working else (at or started)) - started)
        st["elapsed_s"] = round(elapsed, 1)
        p = float(st.get("progress") or 0.0)
        if working and p > 0.05:
            st["seconds_left"] = round(elapsed * (1 - p) / p, 1)
    return JobState(**st)


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True),
          structured_output=True)
def start_render(project_id: str, formats: List[Literal["video", "9:16", "audio"]] = ["video", "audio"],
                 subtitles: Optional[bool] = None, missing_cameras: MissingCameras = "refuse") -> JobState:
    """Render the current ops; returns a job_id at once, poll get_job. Untouched footage is stream-copied; only
    edited moments are re-encoded. Every render is checked: full decode, picture and sound within 40 ms, no cut
    inside a word. 'video' has the shape that set_canvas gave, or the source's shape when no canvas is set. '9:16' is
    the same file as 'video', kept for older calls: it does not change the shape, so for a 9:16 picture call
    set_canvas("9:16") first. With a canvas, background or crop set, every moment is re-encoded. 'audio' is an MP3
    (192 kbps) of the cut, for podcast hosts.
    subtitles: leave it out to burn the subtitles into the picture when they are on (set_subtitles). true burns them
    also when they are off (with the stored look, or the preset "plain"). false does not burn them. With burned
    subtitles every moment is re-encoded, one time. The job's checks say subtitles "burned" or "none".
    missing_cameras: a camera change (set_camera) needs the file of its camera. "refuse", the default: when a camera
    is not on this machine and cannot be read, the call is refused at once and no job starts. The refusal names the
    camera, the reason with what to tell the person, and the ways forward: fetch_cameras, set_camera_media, or this
    argument. "master": the export shows the master's picture in place of each camera that cannot be read, and
    checks.covers_skipped is the count of camera changes that it left out: say that count to the person."""
    proj = load(project_id)
    if not os.path.exists(_abs(proj["master"])) and _master_step(proj) is None:
        raise StudioError("the video is still being prepared: wait for the import to finish")
    _camera_gate(proj, missing_cameras)  # a camera that cannot be read is refused here, before the job starts
    _burn_plan(project_id, proj, subtitles)  # a burn that this computer cannot make is refused here, before the job starts
    text_count = sum(1 for o in proj["ops"] if o["op"] in se.effects.BURNED_KINDS)
    if text_count:
        _texts_ready(text_count)  # the same for the texts on the picture
    n = len(proj["renders"]) + 1
    return _start_job(project_id, "render", lambda job_id, progress: _render_job(project_id, n, list(formats), progress, subtitles, missing_cameras))


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
          structured_output=True)
def start_preview(project_id: str) -> JobState:
    """Build the editor's preview (every camera side by side, with the sound) once; returns a job_id, poll get_job."""
    import preview
    out = _path(project_id, "preview.mp4")

    def work(job_id, progress):
        info = preview.build(load(project_id), _abs, out, progress)
        update(project_id, lambda p: p.__setitem__("preview", info))
        return info

    return _start_job(project_id, "preview", work)


# ------------------------------------------------------------------ cameras: where each file is, and what to do when one is not here

MissingCameras = Literal["refuse", "master"]  # what a render does with a camera that cannot be read
MISSING_CAMERAS = typing.get_args(MissingCameras)


def _camera_label(c: Dict[str, Any]) -> str:
    """A camera as a sentence about a render names it: camera A (Host)."""
    return f"camera {c['id']} ({c.get('person', c['id'])})"


def _camera_rows(proj) -> List[Dict[str, Any]]:
    """Each camera of a project for a list: its id, its person, and local: its file is on this machine now."""
    rows = []
    for c in proj["cameras"]:
        if "media" in c and isinstance(c["media"], str):
            local = se.local_copy(_abs(c["media"])) is not None
        else:
            local = False  # absent case: a camera that names no file
        rows.append({"id": c["id"], "person": c.get("person", c["id"]), "local": local})
    return rows


def _cover_cameras(proj, ops: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The cameras that a cover op of these ops shows, in the project's order."""
    used = {o["source"] for o in ops if o["op"] == "cover"}
    return [c for c in proj["cameras"] if c["id"] in used]


def _camera_stop(c: Dict[str, Any], refusal: se.MediaRefused) -> str:
    """The one text for a render that a camera stops: which camera, the reason with its way forward, and the ways to
    go on: fetch_cameras, set_camera_media, or the master's picture in its place."""
    return (f"{_camera_label(c)} cannot be read. {refusal.say} After that, call fetch_cameras, or give the file with "
            f"set_camera_media. To export now with the master's picture in place of this camera, call again with "
            f"missing_cameras=\"master\".")


def _camera_gate(proj, missing_cameras: str) -> None:
    """Before a render job starts: each camera that a cover op shows must be on this machine, or Drive must give one
    byte of it. A camera that fails this is refused here, in one text, and no job starts. With missing_cameras
    "master" nothing is refused: the job shows the master where a camera cannot be read."""
    if missing_cameras not in MISSING_CAMERAS:
        raise StudioError(f"missing_cameras {missing_cameras!r} must be one of: {', '.join(MISSING_CAMERAS)}")
    if missing_cameras == "master":
        return
    for c in _cover_cameras(proj, proj["ops"]):
        try:
            se.read_check(_abs(c["media"]))
        except se.MediaRefused as refusal:
            raise StudioError(_camera_stop(c, refusal)) from None


def _size_text(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _cameras_for_render(proj, ops: List[Dict[str, Any]], missing_cameras: str, progress) -> Tuple[List[Dict[str, Any]], int]:
    """Inside a render job: bring each camera that a cover op shows to this machine. A camera that cannot be read
    stops the job with the text of _camera_stop, or, with missing_cameras "master", loses its covers for this render.
    Gives the ops for the render and the count of covers that it left out."""
    away = set()
    for c in _cover_cameras(proj, ops):
        label = _camera_label(c)

        def on_bytes(done: int, total: int, label: str = label) -> None:
            if progress:
                progress(0.01, f"Fetching {label}: {_size_text(done)}" + (f" of {_size_text(total)}" if total else ""))

        if progress:
            progress(0.01, f"Reading {label}")
        try:
            se.fetch(_abs(c["media"]), on_bytes)
        except se.MediaRefused as refusal:
            if missing_cameras != "master":
                raise RuntimeError(_camera_stop(c, refusal)) from None
            away.add(c["id"])
        except RuntimeError as exc:  # a download that stopped for another cause (the network): its text is the reason
            if missing_cameras != "master":
                raise RuntimeError(_camera_stop(c, se.MediaRefused("stopped", se.redact(str(exc))[:200] + "."))) from None
            away.add(c["id"])
    kept = [o for o in ops if not (o["op"] == "cover" and o["source"] in away)]
    return kept, len(ops) - len(kept)


def _fetch_camera(c: Dict[str, Any], on_bytes) -> Dict[str, Any]:
    """Bring one camera to this machine, and say how it went: {"camera", "person", "state", "reason", "say", "bytes"}.
    state is local (the file is here), refused (Drive said no: reason is Drive's reason, say is the way forward), or
    failed (no file at a path, or a download that stopped)."""
    row = {"camera": c["id"], "person": c.get("person", c["id"]), "state": "local", "reason": "", "say": "", "bytes": 0}
    try:
        path = se.fetch(_abs(c["media"]), on_bytes)
    except se.DriveRefused as refusal:
        return {**row, "state": "refused", "reason": refusal.code, "say": refusal.say}
    except se.MediaRefused as refusal:
        return {**row, "state": "failed", "reason": refusal.code, "say": f"{refusal.say} set_camera_media takes the file."}
    except RuntimeError as exc:
        return {**row, "state": "failed", "reason": "stopped", "say": se.redact(str(exc))[:300]}
    return {**row, "bytes": os.path.getsize(path)}


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
      structured_output=True)
def fetch_cameras(project_id: str) -> JobState:
    """Bring the file of each camera of this project to this machine, one after the other. Returns a job at once (its
    kind is "import"): poll get_job, and its phase says the camera and the bytes that are here. A camera that is here
    already is not fetched again. The result holds cameras: [{"camera", "person", "state", "reason", "say", "bytes"}].
    state "local": the file is here, and a render and get_frame can show this camera. "refused": Google Drive said no:
    reason is Drive's reason, and say is the sentence for the person, with the way forward. "failed": no file is at
    the camera's path, or the download stopped: say tells which. Call it when start_render names a camera, and after
    set_camera_media with a link. For a refused camera, do what say tells, then call it again."""
    load(project_id)

    def work(job_id, progress):
        cameras = load(project_id)["cameras"]
        rows = []
        for i, c in enumerate(cameras):
            def on_bytes(done: int, total: int, i: int = i, c: Dict[str, Any] = c) -> None:
                part = done / total if total else 0.0
                progress(min(0.99, (i + part) / len(cameras)), f"Fetching {_camera_label(c)}: {_size_text(done)}" + (f" of {_size_text(total)}" if total else ""))

            rows.append(_fetch_camera(c, on_bytes))
        return {"cameras": rows}

    return _start_job(project_id, "import", work)


class CameraSet(BaseModel):
    camera: str
    person: str
    media: str = Field(description="what the project holds for this camera now: a path on this machine, or the link")
    local: bool = Field(description="true when the file is on this machine: a render and get_frame can show this camera")
    duration_sec: Optional[float] = Field(None, description="the length of the file, or null when Drive has not measured it yet")
    note: str = ""


def _camera_need(proj, c: Dict[str, Any]) -> float:
    """The seconds of its own recording that a camera must have: its offset (its time at the start of the master),
    and from there to the end of the last cover op that shows it."""
    ends = [float(o["end"]) for o in proj["ops"] if o["op"] == "cover" and o["source"] == c["id"]]
    return float(c["offset_sec"]) + (max(ends) if ends else 0.0)


def _video_seconds(source: str, said: str) -> float:
    """The length of a video file or link, by ffprobe. Refused: a file that ffprobe cannot read, and one with no
    picture."""
    done = subprocess.run(["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", source], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise StudioError(f"{said} cannot be read as a video: give a video file (mp4 or mov)")
    data = json.loads(done.stdout)
    if not any(s.get("codec_type") == "video" for s in data.get("streams", [])):
        raise StudioError(f"{said} has no picture: a camera needs a video file")
    return float(data["format"]["duration"])


def _fits(c: Dict[str, Any], seconds: float, need: float) -> None:
    """Refuse a camera file that is shorter than the project's use of that camera (with one frame of tolerance)."""
    if seconds + 0.05 < need:
        raise StudioError(f"this file is {seconds:.1f} s long, and the project needs {need:.1f} s of camera {c['id']}: the camera starts "
                          f"{float(c['offset_sec']):.1f} s before the video, and a camera change shows it to {_clock(need - float(c['offset_sec']))}. "
                          f"Give the whole recording of this camera.")


def _camera_file(project_id: str, c: Dict[str, Any], media: str, need: float) -> Tuple[str, Optional[float], str]:
    """Check a new file for a camera, and give (what the project stores, its length, a note). An upload moves into
    the project folder. A path stays where it is. A link stays a link: Drive's own record gives its kind and length,
    with no download."""
    if media.startswith("upload:"):
        name = media[7:]
        src = os.path.join(PROJECTS, "_uploads", name)
        if not name or os.path.basename(name) != name or not os.path.exists(src):
            raise StudioError("the upload is not on the server any more: upload the file again")
        seconds = _video_seconds(src, "the upload")
        _fits(c, seconds, need)
        dest = _path(project_id, f"camera-{c['id']}{os.path.splitext(name)[1]}")
        os.replace(src, dest)
        return dest, seconds, ""
    if media.startswith("gdrive:"):
        try:
            info = se.drive_file_info(media[7:])
        except se.MediaRefused as refusal:
            raise StudioError(f"Google Drive does not show this file. {refusal.say}") from None
        if not str(info["mime"]).startswith("video/"):
            raise StudioError(f"the Drive file is no video (Drive calls it {info['mime'] or 'a file of no kind'}): give the link of the camera's video")
        if info["duration"] is not None:
            _fits(c, float(info["duration"]), need)
        if se.local_copy(media) is not None:
            return media, info["duration"], ""
        return media, info["duration"], f"The file is on Google Drive ({_size_text(int(info['bytes']))}), and not on this machine yet: call fetch_cameras."
    if media.startswith(("http://", "https://")):
        seconds = _video_seconds(media, "the link")
        _fits(c, seconds, need)
        if se.local_copy(media) is not None:
            return media, seconds, ""
        return media, seconds, "The file is at a link, and not on this machine yet: call fetch_cameras."
    path = _abs(media)
    if not os.path.exists(path):
        raise StudioError(f"no file at {path}: give the path of the camera's video on this machine, a link, or an upload")
    seconds = _video_seconds(path, "the file")
    _fits(c, seconds, need)
    return path, seconds, ""


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
      structured_output=True)
def set_camera_media(project_id: str, camera: str, media: str) -> CameraSet:
    """Give a camera of this project another file: when Google Drive refuses the camera's file, or when the person
    has the recording on a disk. media is a file path on the studio's machine, a link (https, or gdrive:<file id>), or
    upload:<id> from the editor's upload. The file must be a video, and long enough for each camera change that shows
    this camera: a file that does not fit is refused with the two lengths, and nothing changes. The camera keeps its
    offset and its framing, so the file must be the same recording (a copy of it, or a download). The clips of the
    project take the same file. local in the answer says if the file is on this machine: when it is false, call
    fetch_cameras. Then check with get_frame at a moment where this camera is set."""
    proj = load(project_id)
    clip = _clip_of(proj)
    if clip is not None:
        raise StudioError(f"{project_id} is a clip: set the camera on its project {clip['of']}, and each of its clips takes the file")
    found = [c for c in proj["cameras"] if c["id"] == camera]
    if not found:
        raise StudioError(f"unknown camera {camera!r}; cameras: {[c['id'] for c in proj['cameras']]}")
    c = found[0]
    stored, seconds, note = _camera_file(project_id, c, media, _camera_need(proj, c))

    def apply(p):
        for cam in p["cameras"]:
            if cam["id"] == camera:
                cam["media"] = stored

    update(project_id, apply)
    for child in _clips(project_id):
        update(child["id"], apply)
    return CameraSet(camera=camera, person=c.get("person", camera), media=stored, local=se.local_copy(_abs(stored)) is not None,
                     duration_sec=None if seconds is None else round(seconds, 3), note=note)


def _camera_shown(proj, t: float, fps) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """What the export shows at master time t: (None, None) is the master's own picture. (camera, path) is the camera
    of the cover op at t, with its file on this machine. (camera, None) is a camera that is set for t while its file
    is not on this machine. The cover op at t is chosen by the render's own rule (smartedit.cover_at)."""
    cameras = {c["id"]: c for c in proj["cameras"]}
    covers = []
    for o in proj["ops"]:
        if o["op"] == "cover":
            try:
                covers.append(se.parse_op(o, f"op {o['id']}", cameras))
            except se.OpsError as exc:
                raise StudioError(str(exc)) from None
    op = se.cover_at(covers, t, fps)
    if op is None:
        return None, None
    c = cameras[op.source]
    return c, se.local_copy(_abs(c["media"]))


def _picture_line(shown: Tuple[Optional[Dict[str, Any]], Optional[str]], edited: bool) -> str:
    """One sentence beside a frame: which picture it is."""
    c, path = shown
    if not edited:
        return "Picture: the master, with no edit on it."
    if c is None:
        return "Picture: the master's own picture. No camera change is on this moment."
    who = f"camera {c['id']}, {c.get('person', c['id'])}"
    if path is None:
        return (f"Picture: the master. {who} is set for this moment, but its file is not on this machine, so the picture here is "
                f"not what the export shows: call fetch_cameras, then look again.")
    return f"Picture: {who}."


def _strip_note(shown: Tuple[Optional[Dict[str, Any]], Optional[str]], edited: bool) -> str:
    """The same, short, for one line of a filmstrip."""
    c, path = shown
    if not edited or c is None:
        return "the master"
    who = f"camera {c['id']}, {c.get('person', c['id'])}"
    if path is None:
        return f"the master ({who} is not on this machine: call fetch_cameras)"
    return who


# ------------------------------------------------------------------ any video in, one visible step at a time

@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True),
          structured_output=True)
def import_video(source: str, name: Optional[str] = None, session: Optional[str] = None) -> JobState:
    """Make a project from any video: a path on the studio's machine, an http(s) link, gdrive:<file id>, or
    upload:<id> (the editor's upload). Returns a job at once; the project's pipeline shows each step (receive,
    prepare, preview, transcribe, look) as it happens. The project id is in the job's result and in list_projects."""
    import importer
    title = name or os.path.splitext(os.path.basename(source.split("?")[0]))[0].replace("_", " ").replace("-", " ").strip() or "Untitled video"
    pid = importer.new_id(title)
    os.makedirs(_path(pid, "renders"), exist_ok=True)
    _create({"id": pid, "name": title, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "master": _path(pid, "master.mp4"),
          "transcript": None, "cameras": [{"id": "A", "person": "Camera", "media": _path(pid, "master.mp4"), "offset_sec": 0.0, "vf": None}],
          "audio_media": None, "master_edl": None, "split_media": None, "ops": [], "renders": [], "pipeline": importer.pipeline_fresh(),
          "origin_session": session})

    def work(job_id, progress):
        try:
            result = importer.run(pid, source, path_of=lambda p, *rest: _path(p, *rest), load=load, update=update, progress=progress,
                                  check=_import_check, fillers=_import_fillers)
        except Exception as exc:
            def failed(p):
                for s in p["pipeline"]:
                    if s["status"] in ("working", "pending"):
                        s.update(status="failed", detail=se.redact(str(exc))[:300])
                        break
            update(pid, failed)
            raise
        m = se.probe(load(pid)["master"])
        update(pid, lambda p: p.__setitem__("shape", {"w": m["w"], "h": m["h"], "duration": round(m["duration"], 3)}))
        return result

    job = _start_job(pid, "import", work)
    job.result = {"project_id": pid}
    return job


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
      structured_output=True)
def import_cameras(sources: List[str], people: List[str], name: Optional[str] = None, session: Optional[str] = None) -> JobState:
    """Make one project from one talk filmed on 2 to 4 cameras (a podcast with a phone on each person). sources: each
    camera's file, in the forms import_video takes; camera A is the first. people[i] is the person on camera i.
    Returns a job at once; the pipeline shows each step: receive, sync (each camera to camera A by the sound, with
    its clock drift), mix (one cleaned sound from the mics), master (the picture on whoever talks, each camera
    framed by its face), preview, transcribe (the speakers carry the people's names), look. A camera whose sound does
    not match camera A stops the import with that sentence. The same sources a second time give the first project."""
    import importer
    if not 2 <= len(sources) <= 4:
        raise StudioError(f"import_cameras takes 2 to 4 camera files, and {len(sources)} came: for one video call import_video")
    if len(people) != len(sources) or not all(p.strip() for p in people):
        raise StudioError(f"give one name for each camera: {len(sources)} cameras and {len(people)} names came")
    if os.path.isdir(PROJECTS):
        for d in sorted(os.listdir(PROJECTS)):
            pj = os.path.join(PROJECTS, d, "project.json")
            if os.path.exists(pj) and json.load(open(pj)).get("import_sources") == list(sources):
                # One import of these sources exists: its project, and its last import job.
                jobs = sorted(os.listdir(_path(d, "jobs"))) if os.path.isdir(_path(d, "jobs")) else []
                if jobs:
                    job = get_job(d, jobs[-1].removesuffix(".json"))
                    job.result = {**(job.result or {}), "project_id": d}
                    return job
    title = name or " and ".join(p.strip() for p in people)
    pid = importer.new_id(title)
    os.makedirs(_path(pid, "renders"), exist_ok=True)
    _create({"id": pid, "name": title, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "master": _path(pid, "master.mp4"),
             "transcript": None, "cameras": [{"id": importer.CAM_IDS[i], "person": people[i].strip(), "media": src, "offset_sec": 0.0, "vf": None}
                                             for i, src in enumerate(sources)],
             "audio_media": None, "master_edl": None, "split_media": None, "ops": [], "renders": [],
             "pipeline": importer.pipeline_fresh(importer.CAMERA_STEPS), "import_sources": list(sources), "origin_session": session})

    def speakers_of(p, words):
        return {str(k): v for k, v in _speaker_names(p, words).items()}

    def work(job_id, progress):
        try:
            result = importer.run_cameras(pid, list(sources), path_of=lambda p, *rest: _path(p, *rest), load=load, update=update,
                                          progress=progress, speakers_of=speakers_of, check=_import_check, fillers=_import_fillers)
        except Exception as exc:
            def failed(p):
                for s in p["pipeline"]:
                    if s["status"] in ("working", "pending"):
                        s.update(status="failed", detail=se.redact(str(exc))[:300])
                        break
            update(pid, failed)
            raise
        m = se.probe(load(pid)["master"])
        update(pid, lambda p: p.__setitem__("shape", {"w": m["w"], "h": m["h"], "duration": round(m["duration"], 3)}))
        return result

    job = _start_job(pid, "import", work)
    job.result = {"project_id": pid}
    return job


def _words_from_person(proj) -> bool:
    """True when the words of a project came from the person and not from this server's transcriber: the project has
    a transcript and names no maker of it (create_project with a transcript file), or it names another maker. The
    names of this server's transcribers are transcribe.is_ours (the local "whisper-..." or a service of ENGINES). Such words are
    never outdated, and transcribe_again replaces them only after a clear yes."""
    import transcribe
    if "transcript" not in proj or not proj["transcript"]:
        return False  # no words yet: nothing came from the person
    if "transcript_engine" not in proj or proj["transcript_engine"] is None:
        return True   # words with no maker named: the person gave the file
    return not transcribe.is_ours(proj["transcript_engine"])


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
      structured_output=True)
def transcribe_again(project_id: str, replace_given: bool = False) -> JobState:
    """Find the words and speakers of a project again with the current transcriber (list_services). Edits stay (they are
    times, also a proposed cut); speaker names stay when the number of speakers is the same. Each word that fix_words
    corrected keeps its fix: the fix follows the word to its new index, when the new word starts within 0.5 s of the
    old one. A fix with no such word is removed, and the job's result names it in "fixes_lost" (tell the person, and
    fix that word again when it is still wrong). Use it when studio_next says the transcript is older, or when the
    words do not match the sound.
    Words that the person gave (a transcript file, or words of another maker) are kept: the tool refuses, and
    studio_next never calls them outdated. Ask the person first, and call it with replace_given true only after a
    clear yes. A clip has the words of its parent: call the tool on the parent, and each of its clips gets the new words."""
    import transcribe
    proj = load(project_id)
    of = _clip_of(proj)
    if of is not None:
        raise StudioError(f"{project_id} is a clip of {of['of']} and has its words: call transcribe_again on {of['of']}, and each of its clips gets the new words")
    if _words_from_person(proj) and not replace_given:
        raise StudioError(f"the words of {proj['name']} came from the person and are kept: the studio's transcriber did not make them. "
                          f"Ask the person, and call transcribe_again with replace_given=True only after a clear yes to new words")
    sound = _audio_of(proj)  # the episode sound of a talk on cameras, else the master

    def work(job_id, progress):
        kit.wait_ready(lambda f, part: progress(0.0, f"Getting Video Studio ready on your computer: {part}"))
        out, turns = _path(project_id, "transcript.json"), _path(project_id, "turns.json")
        got = transcribe.run(sound, out + ".new", turns, [], lambda f: progress(f, "Transcribing words and speakers"))
        os.replace(out + ".new", out)
        engine = got.get("engine", transcribe.ENGINE)
        def apply(p):
            old = p.get("speakers") or {}
            p["transcript"], p["transcript_engine"] = out, engine
            words = _heard_words(p)
            lost = _follow_word_fixes(p, words)
            _forget_cut_words(p)  # the indices of a new transcript name other words
            p.pop("word_check", None)  # its rows name the indices of the old words
            spk = sorted({w.get("speaker", 0) for w in words})
            if len(spk) != len(old):
                p["speakers"] = {str(s): f"Speaker {i + 1}" for i, s in enumerate(spk)}
                p["speakers_named"] = []
            return lost
        lost = update(project_id, apply)

        def follow(p):
            # A clip has the words of its parent: the same file and the same maker, and its word fixes follow their words.
            p["transcript"], p["transcript_engine"] = out, engine
            _forget_cut_words(p)
            return _follow_word_fixes(p, _heard_words(p))
        for c in _clips(project_id):
            lost = lost + update(c["id"], follow)
        # The check of the new words, as the import runs it. A failure of the check does not fail the new words. A
        # service marks its own doubtful words, so its words get no local check (importer._transcribe_and_look).
        if engine != transcribe.ENGINE:
            check = "the service marks its own doubtful words"
        else:
            try:
                check = _import_check(project_id, lambda f: progress(0.99, "Hearing the words again"))
            except Exception as exc:
                check = f"no check of the words: {se.redact(str(exc))[:160]}"
        return {**got, "fixes_lost": lost, "check": check}

    return _start_job(project_id, "transcribe", work)


# A plan no step has changed for 10 minutes is the agent's last plan, not work in progress: an agent can stop mid-plan
# (a crash, a closed chat) and never clear it, and the editor must not say "Claude is editing" forever.
PLAN_STALE_S = 600


def _plan_view(rec: Any, now: float) -> Dict[str, Any]:
    """The plan as the editor draws it, with the seconds left before it stops reading as work (0: not live).
    A record in another shape is reported as unreadable, with what it holds: the editor names it, and the rest of
    the project still opens."""
    if not (isinstance(rec, dict) and isinstance(rec.get("items"), list) and isinstance(rec.get("at_epoch"), (int, float))):
        return {"unreadable": f"agent_plan is not {{items, at_epoch}}: {json.dumps(rec)[:120]}"}
    return {"items": rec["items"], "stale_in_s": int(max(0, PLAN_STALE_S - (now - rec["at_epoch"])))}


def _what_cuts_remove(ops: List[Dict[str, Any]], spans: List[Tuple[float, float]]) -> Tuple[float, List[str]]:
    """What will really go: edges inside a spoken word move out of it at render (smartedit.snap_cut). Returns the
    seconds removed and each moved range in words. A range that would remove nothing is refused, so no empty edit
    is added and the agent learns why."""
    seconds, empty = 0.0, []
    for o in ops:
        s, e = se.snap_cut(o["start"], o["end"], spans)
        if e - s < 0.1:
            empty.append(_span_text(o["start"], o["end"]))
        seconds += e - s
    if empty:
        raise StudioError(f"{', '.join(empty)} lies inside spoken words, so the cut would remove nothing and was not added. "
                          "Cut whole words with cut_by_transcript, or give a range whose edges fall in pauses.")
    return seconds, _moved_text(ops, spans)


def _moved_text(ops: List[Dict[str, Any]], spans: List[Tuple[float, float]]) -> List[str]:
    """One sentence for each cut whose range the render moves (an edge inside a word goes to the nearer edge of that
    word), with the range that was asked and the range that goes. Each moved range is named, also for a small move:
    a note that names only some of them reads as if the others did not move."""
    moved = []
    for o in ops:
        s, e = _real_range(o, spans)
        if abs(s - o["start"]) >= 0.001 or abs(e - o["end"]) >= 0.001:
            moved.append(f"{_span_text(o['start'], o['end'])} becomes {_span_text(s, e)} to stay out of spoken words")
    return moved


def _clock(t: float) -> str:
    """A time in minutes, seconds and tenths."""
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _span_text(a: float, b: float) -> str:
    """A range in minutes, seconds and tenths, so a moved edge of under a second still shows."""
    return f"{_clock(a)}-{_clock(b)}"


def _spoken_spans(proj) -> List[Tuple[float, float]]:
    """The words a cut must not enter, as the render reads them (smartedit.load_words)."""
    return [(w["start"], w["end"]) for w in words_of(proj) if se.is_spoken(w)]


def _ops_view(ops: List[Dict[str, Any]], spans: List[Tuple[float, float]]) -> List[Dict[str, Any]]:
    """The ops as the editor draws them. An applied cut also carries real: the range the render removes, edges out
    of words. A proposed cut removes nothing, so it has no real. Each cut carries its state, and a proposed cut its reason."""
    out = []
    for o in ops:
        o = _with_state(o)
        if o["op"] == "cut" and o["state"] == "applied":
            o = dict(o, real=list(_real_range(o, spans)))
        out.append(o)
    return out


class PlanItem(BaseModel):
    label: str = Field(description="what this step does, in the person's words, e.g. 'Cut the off-air chat 1:45-1:53'")
    state: Literal["now", "next", "done"]
    note: str = ""
    start_ms: Optional[int] = Field(None, description="start of the part of the video that this step works on, master time. Give it with end_ms, or give none of the two")
    end_ms: Optional[int] = Field(None, description="end of that part, master time. Equal to start_ms for one moment")


class PlanShown(BaseModel):
    items: int


def _plan_item(proj, item: PlanItem) -> Dict[str, Any]:
    """A plan item as the project stores it and the editor draws it. An item with a range carries "start" and "end"
    in master seconds: the page marks that part as held by the agent. An item with no range has neither key."""
    out: Dict[str, Any] = {"label": item.label, "state": item.state, "note": item.note}
    if item.start_ms is None and item.end_ms is None:
        return out  # a step with no part of the video, as "Export"
    if item.start_ms is None or item.end_ms is None:
        raise StudioError(f"the step {item.label!r} has one of start_ms and end_ms: give both, or none")
    start, end = round(item.start_ms / 1000.0, 3), round(item.end_ms / 1000.0, 3)
    if end < start:
        raise StudioError(f"the step {item.label!r} has a reversed range {start}..{end} s: give an end at or after the start")
    if start < 0:
        raise StudioError(f"the step {item.label!r} starts before the start of the video: give a time from 0")
    out["start"], out["end"], _ = _in_video(proj, start, end)
    return out


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
      structured_output=True)
def show_plan(project_id: str, items: List[PlanItem]) -> PlanShown:
    """Show the person what you are doing in the open editor: each step now, next or done. Call it before a run of
    edits and again as each step ends; an empty list clears it. It changes no edit.
    Give the range of the part that you work on (start_ms and end_ms, master time) in each step that has one, so the
    page marks that part as held and the person does not edit it at the same time. A step with no part of the video
    ("Export") has no range."""
    proj = load(project_id)
    plan = [_plan_item(proj, i) for i in items]
    update(project_id, lambda p: p.__setitem__("agent_plan", {"items": plan, "at_epoch": time.time()}))
    return PlanShown(items=len(plan))


class SpeakerNamed(BaseModel):
    speakers: Dict[str, str]


@tool(annotations=ADD, structured_output=True)
def name_speaker(project_id: str, speaker: str, name: str) -> SpeakerNamed:
    """Name a transcript speaker ("0", "1", …), so the script shows "Host" rather than "Speaker 1"."""
    if not name.strip() or len(name) > 60:
        raise StudioError("a name is 1 to 60 characters")

    def apply(p):
        if speaker not in (p.get("speakers") or {}):
            raise StudioError(f"no speaker {speaker!r}; speakers: {sorted((p.get('speakers') or {}).keys())}")
        p["speakers"][speaker] = name.strip()
        p["speakers_named"] = sorted(set(p.get("speakers_named") or []) | {speaker})
        return dict(p["speakers"])
    return SpeakerNamed(speakers=update(project_id, apply))


class Deleted(BaseModel):
    deleted: str


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False),
          structured_output=True)
def delete_project(project_id: str, confirm_name: str) -> Deleted:
    """Delete a project, its prepared files, previews and exports. confirm_name must equal the project's name."""
    proj = load(project_id)
    if confirm_name != proj["name"]:
        raise StudioError("confirm_name does not match the project's name; nothing was deleted")
    clips = [c["id"] for c in _clips(project_id)]
    if clips:
        # A clip reads the video and the words of this project by their paths: without them it is nothing.
        raise StudioError(f"{project_id} has {len(clips)} clip{'s' if len(clips) != 1 else ''} that use its video: {', '.join(clips)}. "
                          f"Call delete_project on each clip first; nothing was deleted")
    shutil.rmtree(_path(project_id))
    return Deleted(deleted=project_id)


STRIP_FRAMES = 60


def _strip(project_id: str) -> str:
    """The timeline's filmstrip: STRIP_FRAMES frames, evenly spaced, 64 px high, side by side in one JPEG."""
    out = _path(project_id, "strip.jpg")
    if os.path.exists(out):
        return out
    proj = load(project_id)
    src = _path(project_id, "preview.mp4") if os.path.exists(_path(project_id, "preview.mp4")) else _proj_abs(project_id, proj["master"])
    if not os.path.exists(src):
        raise FileNotFoundError("no prepared video yet")
    dur = se.probe(src)["duration"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", f"fps={STRIP_FRAMES / max(dur, 0.1):.6f},scale=-2:64,tile={STRIP_FRAMES}x1",
                    "-frames:v", "1", "-q:v", "5", out + ".part.jpg"], check=True)
    os.replace(out + ".part.jpg", out)
    return out


@resource("media://{project_id}/thumb", mime_type="image/jpeg")
def thumb_media(project_id: str) -> bytes:
    """The project's thumbnail."""
    p = _path(project_id, "thumb.jpg")
    if not os.path.exists(p):
        raise StudioError("no thumbnail yet")
    return open(p, "rb").read()


# ------------------------------------------------------------------ the picture, for the agent

from mcp.server.mcpserver import Image  # noqa: E402  (the SDK's own type for a picture that a tool answers)

FRAME_SIDES = (256, 1280)   # the long side of the picture of get_frame: the lowest and the highest
STRIP_SIDE = 512            # the long side of each picture of get_filmstrip
STRIP_COUNTS = (2, 12)      # how many pictures get_filmstrip answers: the lowest and the highest


def _picture_plan(proj, w: int, h: int) -> Optional[se.Picture]:
    """What smartedit.picture_of answers for the project's canvas, background and crop ops on a master of w x h. It
    answers None when no op shapes the picture: the caller then shows the master frame as it is."""
    ops = [o for kind in ("canvas", "background", "crop") for o in _ops_of(proj, kind)]
    return se.picture_of(ops, w, h)


def _frame_jpeg(proj, t: float, edited: bool, max_side: int, overlay_work: Optional[str]) -> bytes:
    """One frame of the master at t seconds, as a JPEG whose long side is at most max_side. edited: with the latest
    crop, canvas and background, through the one picture filter of the render (smartedit._picture_vf), so the agent
    sees what the export shows. Not edited, or no such op: the master frame. overlay_work: the folder of
    _overlay_work, and then libass draws the subtitles and the texts of the moment on the finished frame, as the
    render burns them. None draws none."""
    from fractions import Fraction
    master = _abs(proj["master"])
    if not os.path.exists(master):
        st = _master_step(proj)
        how = f" ({round(float(st.get('progress') or 0) * 100)} % done)" if st else ""
        raise StudioError(f"the full-quality picture is still being made{how}: the words and the plan are ready, so cut by the words now, "
                          f"and ask for the picture again when it is done")
    info = se.probe(master)
    pic = _picture_plan(proj, info["w"], info["h"]) if edited else None
    if edited:
        # The zoom, the blurs and the highlights that are on this moment, through the one filter of the render. A text
        # is not in the picture: the export burns it.
        part = se.WHOLE if pic is None else pic.crop
        at = se._snap(t, info["fps"])
        timed = se.effects.picture_filter(_timed_ops(proj), at, at + 1 / info["fps"], info["fps"],
                                          max(2, round(info["w"] * part[2])), max(2, round(info["h"] * part[3])))
    else:
        timed = None  # the source picture, with no op on it
    if pic is None:
        look, w, h = ("null" if timed is None else timed), info["w"], info["h"]
    else:
        look, w, h = se._picture_vf(pic, info["fps"], timed), pic.w, pic.h
    k = min(Fraction(1), Fraction(max_side, max(w, h)))
    tw, th = max(2, int(w * k) // 2 * 2), max(2, int(h * k) // 2 * 2)
    # A camera change on this moment: the frame is the camera's frame at its own time (its offset and the master time),
    # in the shape of the master, through the filter that the render uses for a cover (smartedit.cover_look).
    camera, camera_file = _camera_shown(proj, t, info["fps"]) if edited else (None, None)
    if camera_file is None:
        source, seek = master, t  # the master's own picture, or a camera whose file is not on this machine
    else:
        source, seek = camera_file, float(camera["offset_sec"]) + t
        shape = se.cover_look(se.Source(media=camera_file, offset_sec=float(camera["offset_sec"]), vf=camera.get("vf")), info)
        look = f"setpts=PTS-STARTPTS,{shape},{look}"
    if overlay_work is not None:
        # The frame takes its master time, so that libass draws the captions and the texts of this moment (with a fade
        # where one is), on the finished frame and before it is made small: the same road as the burn of the render.
        look = f"{look},setpts=PTS-STARTPTS+{t:.6f}/TB,subtitles=filename={se.BURN_ASS}:fontsdir={se.BURN_FONTS}"
    # -ss before -i seeks to the moment, and -frames:v 1 takes one frame (https://ffmpeg.org/ffmpeg.html).
    done = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{seek:.3f}", "-i", source, "-frames:v", "1",
                           "-filter_complex", f"[0:v]{look},scale={tw}:{th}[v]", "-map", "[v]", "-c:v", "mjpeg", "-q:v", "4",
                           "-f", "image2pipe", "-"], capture_output=True, cwd=overlay_work)
    if done.returncode != 0 or not done.stdout:
        said = done.stderr.decode(errors="replace").strip().splitlines()
        raise StudioError(f"ffmpeg gave no picture at {_clock(t)}: {said[-1] if said else 'it wrote nothing'}. Ask for a moment a little earlier.")
    return done.stdout


def _speaker_names(proj, ws: List[Dict[str, Any]]) -> Dict[int, str]:
    """The name of each speaker of the transcript that has one. This is the one owner of the rule, for each tool and
    for the editor state ("speaker_names"):
    - a project with several cameras and a camera plan: a speaker is the person whose camera is on the picture for
      the most time while that speaker talks (each word counts with its length, at its middle);
    - else: the name that the person gave to the speaker (name_speaker, setup_video).
    The label that the import writes ("Speaker 1") is no name of a person. A speaker with no name is not in the answer."""
    import bisect
    out: Dict[int, str] = {}
    cameras = proj["cameras"]
    if len(cameras) > 1 and "master_edl" in proj and proj["master_edl"]:
        shots = sorted(json.load(open(_abs(proj["master_edl"])))["segments"], key=lambda seg: seg["start"])
        starts = [seg["start"] for seg in shots]
        votes: Dict[int, Dict[str, float]] = {}
        for w in ws:
            middle = (w["start"] + w["end"]) / 2
            k = bisect.bisect_right(starts, middle) - 1
            if k < 0 or middle >= shots[k]["end"]:
                continue  # no camera of the plan is on the picture at this word
            tally = votes.setdefault(_speaker(w), {})
            cam = shots[k]["camera"]
            tally[cam] = (tally[cam] if cam in tally else 0.0) + (w["end"] - w["start"])
        people = {c["id"]: c["person"] for c in cameras if "person" in c and c["person"]}
        for speaker, tally in votes.items():
            best = max(tally, key=lambda cam: tally[cam])
            if best in people:
                out[speaker] = people[best]
    if "speakers" in proj and proj["speakers"]:
        for k, key in enumerate(sorted(proj["speakers"], key=lambda text: (len(text), text))):
            name = proj["speakers"][key]
            if key.isdigit() and int(key) not in out and name and name != f"Speaker {k + 1}":
                out[int(key)] = name
    return out


def _speaker_text(names: Dict[int, str], speaker: int) -> str:
    """A speaker as the agent reads it: the name when the project has one for that speaker (_speaker_names), else
    S<number>, which is the id that name_speaker takes."""
    if speaker in names:
        return names[speaker]
    return f"S{speaker}"  # absent case: the project has no name for this speaker


def _word_at(ws: List[Dict[str, Any]], t: float) -> Optional[int]:
    """The index of the word that is spoken at t seconds, or of the last word before it. None before the first word."""
    before = [i for i, w in enumerate(ws) if w["start"] <= t]
    if not before:
        return None
    return before[-1]


def _is_cut(cuts: List[Tuple[float, float]], t: float) -> bool:
    """True when the export does not show the moment t: it lies in a cut as the render makes it (_caption_cuts)."""
    return any(a <= t < b for a, b in cuts)


def _moment_text(proj, ws: List[Dict[str, Any]], cuts: List[Tuple[float, float]], t: float) -> str:
    """What the agent reads beside a frame: the time, the speaker at that time, and the sentence at that time with
    its word indices, written as get_transcript writes a line."""
    lines = [f"Time {_clock(t)} of {_clock(_duration(proj))} on the master ({round(t * 1000)} ms)."]
    at = _word_at(ws, t)
    if at is None:
        lines.append("No word is spoken yet at this time.")
    else:
        names = _speaker_names(proj, ws)
        first, last = next(pair for pair in _sentences(ws) if pair[0] <= at <= pair[1])
        where = "Speaker at this time" if t < ws[at]["end"] else "Nobody speaks at this time. The last speaker"
        lines.append(f"{where}: {_speaker_text(names, _speaker(ws[at]))}.")
        parts = [f"{'~' if _is_cut(cuts, ws[i]['start']) else ''}{i}:{_shown(ws[i])}" for i in range(first, last + 1)]
        lines.append("Sentence: " + _script_line(ws[first]["start"], _speaker_text(names, _speaker(ws[first])), parts, []))
    if _is_cut(cuts, t):
        lines.append("This moment is cut: the export does not show it.")
    return "\n".join(lines)


@tool(annotations=READ, structured_output=False)
def get_frame(project_id: str, at_ms: int, timeline: Timeline = "master", edited: bool = True, max_side: int = 768,
              overlays: bool = True) -> List[Any]:
    """Look at the video: one picture of the moment at_ms, and a text with the time, the speaker and the sentence at
    that time (word indices as in get_transcript). Call it before set_crop and set_camera, to see where each person
    and each thing is on the picture, and when the person says "her", "him", "the slide" or "this shot". Call it again
    after set_crop, set_canvas or set_background to check the result.
    edited true: the picture has the latest crop, canvas and background, and the camera of a camera change
    (set_camera) at that moment, as the export shows it. The last line of the text says which picture it is: "camera
    A, Host", or the master. So call it after set_camera also, to check that the right person is on the picture.
    When the file of that camera is not on this machine, the picture is the master and the text says so: call
    fetch_cameras, then look again. edited false: the master frame, which is the picture that the x, y, w, h of
    set_crop measure. max_side is the long side in pixels, from 256 to 1280. A moment inside a cut is allowed, and the
    text says that it is cut. It changes nothing.
    With edited true the picture also has the subtitles (while they are on) and each text of that moment, drawn as
    the export burns them, and the text of the answer names them ("Drawn on the picture: subtitles: on, text: 1").
    So look here after add_text, create_clip with a title, update_op or set_subtitles, to see where a title stands
    and if it is on a face, before an export. overlays false gives the picture with no subtitles and no text on it."""
    if not FRAME_SIDES[0] <= max_side <= FRAME_SIDES[1]:
        raise StudioError(f"max_side {max_side} must be from {FRAME_SIDES[0]} to {FRAME_SIDES[1]} pixels")
    proj = load(project_id)
    t = round(to_master(proj, at_ms, timeline), 3)
    if t < 0:
        raise StudioError(f"{at_ms} ms is before the start of the video: give a time from 0")
    _in_video(proj, t, t)
    work, why_not = _overlay_work(proj, edited, overlays)
    try:
        picture = Image(data=_frame_jpeg(proj, t, edited, max_side, work), format="jpeg")
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
    shown = _camera_shown(proj, t, se.probe(_abs(proj["master"]))["fps"]) if edited else (None, None)
    # The last line stays the line that says which picture it is (a camera, or the master).
    return [picture, _moment_text(proj, words_of(proj), _caption_cuts(proj), t) + "\n" + _drawn_line(proj, t, why_not)
            + "\n" + _picture_line(shown, edited)]


@tool(annotations=READ, structured_output=False)
def get_filmstrip(project_id: str, start_ms: int, end_ms: int, count: int = 6, timeline: Timeline = "master",
                  edited: bool = True, overlays: bool = True) -> List[Any]:
    """Look at a range of the video: count pictures (2 to 12) at equal steps from start_ms to end_ms, then one text
    with one line for each picture: its number, its time on the master, the speaker at that time, and which picture
    it is ("camera A, Host" for a camera change, or the master). Call it before set_camera, to see who is on the
    picture while each person talks, and after it, to check the change. Call it before set_crop when the picture
    changes in the range, and when the person says "this shot" or "that part" about more than a moment. Then
    get_frame gives one moment larger. edited: as in get_frame. The long side of each picture is at most 512 pixels.
    A range that crosses the end of the video stops there, and the text says so. It changes nothing.
    With edited true each picture also has the subtitles (while they are on) and the texts of its moment, as the
    export burns them, and each line names the count of texts on its picture ("text: 1"). overlays false gives the
    pictures with no subtitles and no text."""
    if not STRIP_COUNTS[0] <= count <= STRIP_COUNTS[1]:
        raise StudioError(f"count {count} must be from {STRIP_COUNTS[0]} to {STRIP_COUNTS[1]} pictures")
    proj = load(project_id)
    start, end = round(to_master(proj, start_ms, timeline), 3), round(to_master(proj, end_ms, timeline), 3)
    if start < 0:
        raise StudioError(f"{start_ms} ms is before the start of the video: give a time from 0")
    if end <= start:
        raise StudioError(f"empty or reversed range {start}..{end} s: give an end after the start")
    start, end, said = _in_video(proj, start, end)
    ws, cuts = words_of(proj), _caption_cuts(proj)
    names = _speaker_names(proj, ws)
    if not os.path.exists(_abs(proj["master"])):
        _frame_jpeg(proj, start, edited, 64, None)  # refuses with the progress of the full-quality copy
    fps = se.probe(_abs(proj["master"]))["fps"]
    step = (end - start) / count
    pictures, lines = [], []
    work, why_not = _overlay_work(proj, edited, overlays)
    texts = [o for o in _timed_ops(proj) if isinstance(o, se.effects.Text)]
    try:
        for n in range(count):
            t = round(start + (n + 0.5) * step, 3)  # the middle of part n of the range
            pictures.append(Image(data=_frame_jpeg(proj, t, edited, STRIP_SIDE, work), format="jpeg"))
            at = _word_at(ws, t)
            who = "no word yet" if at is None else _speaker_text(names, _speaker(ws[at]))
            shown = _camera_shown(proj, t, fps) if edited else (None, None)
            # The texts that are drawn on this picture, when the call draws them.
            drawn = "" if why_not else f", text: {sum(1 for o in texts if o.start <= t < o.end)}"
            lines.append(f"{n + 1}: {_clock(t)} {who}, picture: {_strip_note(shown, edited)}{drawn}"
                         + (" (this moment is cut)" if _is_cut(cuts, t) else ""))
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
    if why_not:
        lines.append(why_not)
    else:
        sub = _subtitles_of(proj)
        lines.append(f"Drawn on each picture: subtitles: {'on' if sub is not None and sub.on else 'off'}, and the texts of its moment.")
    if said:
        lines.append(said)
    return [*pictures, "\n".join(lines)]


# ------------------------------------------------------------------ comments on a moment or a span

from pydantic import ValidationError  # noqa: E402

Author = Literal["person", "agent"]
AUTHORS = typing.get_args(Author)
COMMENT_TEXT_MAX = 2000   # characters of a comment or of a reply
QUOTE_MAX = 200           # characters of the quote that a comment or a selection carries
COMMENT_ID = r"c_[0-9a-f]{10}"


class Reply(BaseModel):
    author: Author
    text: str
    at: str = Field(description="when it was written, local time")


class StoredComment(BaseModel):
    """A comment as the project file holds it, in the list "comments". Times are master seconds, so a comment stays
    where it is when the words are made again. editor_state gives this shape to the page."""
    id: str
    start: float
    end: float
    quote: str
    text: str
    author: Author
    resolved: bool
    replies: List[Reply]
    added: str


class Comment(BaseModel):
    """A comment as a tool answers it: the same record, with its times in milliseconds on the master."""
    id: str
    start_ms: int
    end_ms: int = Field(description="equal to start_ms for a comment on one moment")
    quote: str = Field(description="the words that start in the range, as the script showed them when the comment was made")
    text: str
    author: Author
    resolved: bool
    replies: List[Reply]
    added: str


class CommentRemoved(BaseModel):
    removed: str
    comments: int = Field(description="how many comments the project holds now")


def _comments_of(proj) -> List[Dict[str, Any]]:
    """The comments of a project, each one read once into its shape (StoredComment), in the order they were added.
    Each reader of comments uses this. A record that does not have the shape is refused by its place in the list."""
    if "comments" not in proj:
        # Absent case: nobody has put a comment on this project. The first add_comment writes the key.
        return []
    out = []
    for n, rec in enumerate(proj["comments"]):
        try:
            out.append(StoredComment.model_validate(rec).model_dump())
        except ValidationError as exc:
            where = ", ".join(str(part) for part in exc.errors()[0]["loc"])
            raise StudioError(f"comment {n} of project {proj['id']!r} cannot be read (field {where}: {exc.errors()[0]['msg']}): "
                              "correct it or remove it in the list comments of project.json") from None
    return out


def _comment_answer(c: Dict[str, Any]) -> Comment:
    """A stored comment as a tool answers it."""
    return Comment(id=c["id"], start_ms=round(c["start"] * 1000), end_ms=round(c["end"] * 1000), quote=c["quote"], text=c["text"],
                   author=c["author"], resolved=c["resolved"], replies=c["replies"], added=c["added"])


def _quote(ws: List[Dict[str, Any]], start: float, end: float) -> str:
    """The words of a range, as the script shows them: each word whose start lies in start..end, the end not
    included, so the word that begins where a selection ends is not in it. For one moment (start equal to end) it is
    the word that starts at that moment. At most QUOTE_MAX characters. Empty when no word starts there. Compared in
    whole milliseconds, which is what the tools take."""
    a, b = round(start * 1000), round(end * 1000)
    said = []
    for w in ws:
        t = round(w["start"] * 1000)
        if a <= t and (t < b or t == a):
            said.append(_shown(w))
    text = " ".join(said)
    if len(text) > QUOTE_MAX:
        return text[:QUOTE_MAX - 1] + "…"
    return text


def _note_text(text: str, what: str) -> str:
    """The text of a comment or a reply, without the space around it. Refused when empty or too long."""
    body = text.strip()
    if not body or len(body) > COMMENT_TEXT_MAX:
        raise StudioError(f"{what} is 1 to {COMMENT_TEXT_MAX} characters; this one has {len(body)}")
    return body


def _known_author(author: str) -> None:
    if author not in AUTHORS:
        raise StudioError(f"unknown author {author!r}: an author is 'person' or 'agent'")


def _span_of(proj, start_ms: int, end_ms: int, timeline: Timeline) -> Tuple[float, float]:
    """A span or a moment that a person points at, in master seconds: start equal to end is one moment. Refused when
    reversed, before the start, or at or after the end of the video. A span that crosses the end stops at the end."""
    start, end = round(to_master(proj, start_ms, timeline), 3), round(to_master(proj, end_ms, timeline), 3)
    if end < start:
        raise StudioError(f"reversed range {start}..{end} s: give an end at or after the start")
    if start < 0:
        raise StudioError(f"{start_ms} ms is before the start of the video: give a time from 0")
    start, end, _ = _in_video(proj, start, end)
    return start, end


def _change_comment(project_id: str, comment_id: str, change) -> Dict[str, Any]:
    """Change one stored comment under the project lock: change(rows, comment) edits the list or the comment. Returns
    the comment. An id of another shape, and an id that no comment has, are refused by name."""
    if not re.fullmatch(COMMENT_ID, comment_id):
        raise StudioError(f"{comment_id!r} is not a comment id (c_ and 10 hex digits): list_comments gives the ids")

    def apply(p):
        rows = _comments_of(p)
        found = [c for c in rows if c["id"] == comment_id]
        if not found:
            raise StudioError(f"no comment {comment_id!r} in project {project_id!r}: list_comments with open_only false gives each id")
        change(rows, found[0])
        p["comments"] = rows
        return found[0]
    return update(project_id, apply)


@tool(annotations=ADD, structured_output=True)
def add_comment(project_id: str, text: str, start_ms: int, end_ms: int, timeline: Timeline = "master",
                author: Author = "person") -> Comment:
    """Put a comment on a span of the video, or on one moment (start_ms equal to end_ms). The editor calls it when the
    person writes a comment, with author "person": such a comment is an ask to you. Call it yourself with author
    "agent" to leave a question or a note for the person at a place, where a chat message would lose the place.
    The answer holds the quote: the words that start in the span. A comment changes no edit and no word index, and it
    stays when the words are made again. The text is 1 to 2000 characters. A time at or after the end of the video is
    refused with its length. The same comment again is the same comment."""
    body = _note_text(text, "a comment")
    _known_author(author)
    proj = load(project_id)
    start, end = _span_of(proj, start_ms, end_ms, timeline)
    key = json.dumps({"start": start, "end": end, "text": body, "author": author}, sort_keys=True)
    rec = {"id": "c_" + hashlib.sha1(key.encode()).hexdigest()[:10], "start": start, "end": end,
           "quote": _quote(words_of(proj), start, end), "text": body, "author": author, "resolved": False, "replies": [],
           "added": time.strftime("%Y-%m-%dT%H:%M:%S")}

    def apply(p):
        rows = _comments_of(p)
        same = [c for c in rows if c["id"] == rec["id"]]
        if same:
            return same[0]  # the same span, text and author: the comment exists, and it stays as it is
        p["comments"] = rows + [rec]
        return rec
    return _comment_answer(update(project_id, apply))


@tool(annotations=READ, structured_output=True)
def list_comments(project_id: str, open_only: bool = True) -> List[Comment]:
    """The comments on the video, in time order: each with start_ms and end_ms (master time), the quote of the words
    there, the text, the author, resolved, and the replies. A comment of the person is an ask: call this at the start
    of each turn, do each open ask, then reply_comment with what you did and resolve_comment. open_only false gives
    the resolved ones also."""
    rows = sorted(_comments_of(load(project_id)), key=lambda c: (c["start"], c["end"], c["added"]))
    return [_comment_answer(c) for c in rows if not (open_only and c["resolved"])]


@tool(annotations=ADD, structured_output=True)
def reply_comment(project_id: str, comment_id: str, text: str, author: Author = "agent") -> Comment:
    """Answer a comment, under it. After you did what a comment asks, say in one or two sentences what you did, with
    the op id (so remove_op can take it back), then call resolve_comment. When you cannot do it, say why and leave it
    open. The text is 1 to 2000 characters. The same reply twice in a row is kept one time."""
    body = _note_text(text, "a reply")
    _known_author(author)

    def change(rows, c):
        if c["replies"] and (c["replies"][-1]["author"], c["replies"][-1]["text"]) == (author, body):
            return  # the last reply says this already: a call that was sent twice adds nothing
        c["replies"].append({"author": author, "text": body, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    return _comment_answer(_change_comment(project_id, comment_id, change))


@tool(annotations=ADD, structured_output=True)
def resolve_comment(project_id: str, comment_id: str, resolved: bool = True) -> Comment:
    """Mark a comment as done, after you did what it asks and wrote a reply. It leaves the open list and stays in the
    project. resolved false opens it again."""
    return _comment_answer(_change_comment(project_id, comment_id, lambda rows, c: c.__setitem__("resolved", resolved)))


@tool(annotations=UNDO, structured_output=True)
def remove_comment(project_id: str, comment_id: str) -> CommentRemoved:
    """Delete a comment and its replies. Use resolve_comment for an ask that is done: remove only a comment that the
    person wants gone, or one that you added by mistake."""
    left = []

    def change(rows, c):
        rows.remove(c)
        left.append(len(rows))
    _change_comment(project_id, comment_id, change)
    return CommentRemoved(removed=comment_id, comments=left[0])


# ------------------------------------------------------------------ the editor (MCP Apps, ext-apps spec 2026-01-26)

EDITOR_URI = "ui://video-studio/editor-v1.html"
EDITOR_HTML = os.path.join(os.path.dirname(HERE), "ui", "dist", "editor.html")


class EditorOpen(BaseModel):
    project_id: str
    name: str
    web_url: str = Field("", description="the same editor in any browser on this computer, for hosts that do not draw MCP Apps")


def _pick_port(preferred: int) -> int:
    """The side-car's port: the preferred one when free; else the port a live studio on this machine already serves
    (web.json); else any free port. Another app holding the preferred port must not stop the upload page."""
    import socket
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", preferred))
        return preferred
    except OSError:
        pass
    finally:
        s.close()
    state = os.path.join(ROOT, "web.json")
    if os.path.exists(state):
        st = json.load(open(state))
        try:
            os.kill(st["pid"], 0)
            return int(st["port"])
        except OSError:
            pass
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


WEB_PORT = _pick_port(int(os.environ.get("STUDIO_WEB_PORT", "3171")))
_WEB: Dict[str, Any] = {}


def _web_state_path() -> str:
    return os.path.join(ROOT, "web.json")


def web_url(project_id: str) -> str:
    """The browser link of the editor: this process's web side-car, else another live one's (web.json)."""
    st = _WEB or {}
    if not st and os.path.exists(_web_state_path()):
        st = json.load(open(_web_state_path()))
        try:
            os.kill(st["pid"], 0)
        except OSError:
            return ""
    if not st:
        return ""
    return f"http://127.0.0.1:{st['port']}/editor?project={project_id}&token={st['token']}"


def _web_app(token: str):
    """The editor page and the MCP endpoint for a browser on this machine. The Host header must name 127.0.0.1 or
    localhost (no DNS rebinding); /mcp needs the per-start bearer token; the page needs it in its link."""
    from starlette.responses import HTMLResponse, PlainTextResponse
    from starlette.routing import Route

    app = mcp.streamable_http_app()
    hosts = {f"127.0.0.1:{WEB_PORT}", f"localhost:{WEB_PORT}"}

    async def editor(request):
        # A link carries the token, and a wrong one is an old link. A reload carries none: the page takes the token out
        # of the visible address and keeps it in the tab. The page holds no secret, and each call that it makes (/mcp,
        # /media, /events, /upload) still needs the token.
        given = request.query_params.get("token")
        if given is not None and given != token:
            return PlainTextResponse("This link is not valid for the running Video Studio. Ask for a new one.", status_code=403)
        return HTMLResponse(open(EDITOR_HTML, encoding="utf-8").read(), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    async def media(request):
        # A <video> element cannot send headers, so the token rides in the query, as in the editor link.
        if request.query_params.get("token") != token:
            return PlainTextResponse("refused", status_code=403)
        from starlette.responses import FileResponse
        p = _path(request.path_params["project_id"], "preview.mp4")
        if not os.path.exists(p):
            return PlainTextResponse("no preview yet", status_code=404)
        return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store"})  # answers Range requests

    async def strip(request):
        # The filmstrip of the timeline: STRIP_FRAMES frames across the whole video, one image, made once.
        if request.query_params.get("token") != token:
            return PlainTextResponse("refused", status_code=403)
        from starlette.concurrency import run_in_threadpool
        from starlette.responses import FileResponse
        pid = request.path_params["project_id"]
        try:
            path = await run_in_threadpool(_strip, pid)
        except FileNotFoundError as e:
            return PlainTextResponse(str(e), status_code=404)
        return FileResponse(path, media_type="image/jpeg")

    async def thumb(request):
        if request.query_params.get("token") != token:
            return PlainTextResponse("refused", status_code=403)
        from starlette.responses import FileResponse
        p = _path(request.path_params["project_id"], "thumb.jpg")
        if not os.path.exists(p):
            return PlainTextResponse("no thumbnail yet", status_code=404)
        return FileResponse(p, media_type="image/jpeg")

    async def upload(request):
        # The editor streams a file here; import_video then takes upload:<id>. Bearer token, as for /mcp.
        from starlette.responses import JSONResponse
        if request.headers.get("authorization") != f"Bearer {token}":
            return PlainTextResponse("refused", status_code=403)
        name = os.path.basename(request.query_params.get("name", "video.mp4"))
        ext = os.path.splitext(name)[1].lower()[:8] or ".mp4"
        uid = secrets_token() + ext
        folder = os.path.join(PROJECTS, "_uploads")
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, uid)
        size = 0
        with open(dest + ".part", "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                f.write(chunk)
        os.replace(dest + ".part", dest)
        return JSONResponse({"upload_id": uid, "bytes": size, "name": name})

    async def events(request):
        # Server-sent events for a page: "changed" when the project (or a job of it) is written, by any process on this
        # Mac. File-system events (watchfiles), not polling. EventSource sends no headers, so the token is in the query.
        if request.query_params.get("token") != token:
            return PlainTextResponse("refused", status_code=403)
        import watchfiles
        from starlette.responses import StreamingResponse
        pid = request.query_params.get("project", "")
        folder = _path(pid) if pid else PROJECTS
        if not os.path.isdir(folder):
            return PlainTextResponse("no such project", status_code=404)

        def only_state(change, path: str) -> bool:
            return path.endswith(".json") and not path.endswith(".tmp") and "/renders/" not in path

        async def stream():
            yield "retry: 2000\nevent: hello\ndata: {}\n\n"
            async for changes in watchfiles.awatch(folder, watch_filter=only_state, debounce=120, rust_timeout=20000,
                                                   yield_on_timeout=True):
                if await request.is_disconnected():
                    return
                if not changes:
                    yield ": still here\n\n"
                    continue
                paths = sorted({os.path.relpath(p, folder) for _c, p in changes})[:20]
                yield "event: changed\ndata: " + json.dumps({"paths": paths}) + "\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"})

    async def connect_page(request):
        # The page where the person pastes a key (connect_service opens it). The key goes from this page to this computer's
        # server only, and from there to the service's own check and to the Keychain: never into a chat or a file.
        if request.query_params.get("token") != token:
            return PlainTextResponse("This link is not valid for the running Video Studio. Ask for a new one.", status_code=403)
        sid = request.query_params.get("service", "deepgram")
        if sid not in services.SERVICES:
            return PlainTextResponse("no such service", status_code=404)
        return HTMLResponse(_connect_html(services.SERVICES[sid]),
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    async def connect_save(request):
        from starlette.concurrency import run_in_threadpool
        from starlette.responses import JSONResponse
        if request.headers.get("authorization") != f"Bearer {token}":
            return PlainTextResponse("refused", status_code=403)
        sid = request.path_params["service"]
        if sid not in services.SERVICES:
            return JSONResponse({"ok": False, "say": "No such service."}, status_code=404)
        try:
            body = await request.json()
            key = str(body.get("key", ""))
            session = re.sub(r"[^a-f0-9]", "", str(body.get("session", "")))[:32]
        except Exception:
            return JSONResponse({"ok": False, "say": "The page sent no key."}, status_code=400)
        try:
            await run_in_threadpool(services.save, sid, key)
        except services.ServiceError as e:
            return JSONResponse({"ok": False, "say": str(e)})
        if session:
            os.makedirs(_connect_dir(), exist_ok=True)
            with open(os.path.join(_connect_dir(), session), "w") as f:
                f.write(sid)
        name = services.SERVICES[sid].name
        now = services.transcriber()
        say = f"Connected. {name} now transcribes your videos." if now == sid else f"Connected. {services.SERVICES[now].name if now != 'local' else 'Your computer'} still transcribes, because you chose it."
        return JSONResponse({"ok": True, "say": say})

    app.router.routes.append(Route("/connect", connect_page))
    app.router.routes.append(Route("/connect/{service}", connect_save, methods=["POST"]))
    app.router.routes.append(Route("/events", events))
    app.router.routes.append(Route("/editor", editor))
    app.router.routes.append(Route("/media/{project_id}/preview", media))
    app.router.routes.append(Route("/media/{project_id}/thumb.jpg", thumb))
    app.router.routes.append(Route("/media/{project_id}/strip.jpg", strip))
    app.router.routes.append(Route("/upload", upload, methods=["POST"]))

    async def guard(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            host = headers.get(b"host", b"").decode()
            bad = host not in hosts
            if not bad and scope["path"].startswith("/mcp"):
                bad = headers.get(b"authorization", b"").decode() != f"Bearer {token}"
            if bad:
                await PlainTextResponse("refused", status_code=403)(scope, receive, send)
                return
        await app(scope, receive, send)

    return guard


def _connect_html(s: "services.Service") -> str:
    """The connect page of one service: where to make a key, a field for it, and the answer of the check."""
    import html
    others = " ".join(f'<a href="#" data-other="{o.id}">{html.escape(o.name)}</a>' for o in services.SERVICES.values() if o.id != s.id)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect {html.escape(s.name)} · Video Studio</title>
<style>
:root{{color-scheme:light dark;--fg:#16161a;--muted:#6b6b76;--line:#e3e3e8;--bg:#fafafa;--card:#fff;--accent:#3b5bfd;--ok:#14804a;--bad:#c8312b}}
@media (prefers-color-scheme:dark){{:root{{--fg:#ececf1;--muted:#9a9aa6;--line:#2c2c33;--bg:#111114;--card:#1a1a1f;--accent:#7b93ff;--ok:#4cc38a;--bad:#ff6b63}}}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif}}
main{{width:min(440px,92vw);background:var(--card);border:1px solid var(--line);border-radius:14px;padding:28px}}
h1{{font-size:20px;margin:0 0 4px}}p{{margin:0 0 16px;color:var(--muted)}}ol{{padding-left:20px;margin:0 0 18px}}li{{margin:6px 0}}
a{{color:var(--accent)}}input{{width:100%;font:inherit;padding:10px 12px;border:1px solid var(--line);border-radius:9px;background:transparent;color:var(--fg)}}
input:focus{{outline:2px solid var(--accent);outline-offset:1px}}button{{margin-top:12px;width:100%;font:inherit;font-weight:600;padding:10px;border:0;border-radius:9px;background:var(--accent);color:#fff;cursor:pointer}}
button:disabled{{opacity:.6;cursor:default}}#said{{min-height:24px;margin-top:12px}}.ok{{color:var(--ok)}}.bad{{color:var(--bad)}}small{{display:block;margin-top:18px;color:var(--muted)}}
</style></head><body><main>
<h1>Connect {html.escape(s.name)}</h1>
<p>{html.escape(s.does)}</p>
<ol><li><a href="{html.escape(s.key_page)}" target="_blank" rel="noopener">Open {html.escape(s.name)}</a>, sign in, and make an API key.</li>
<li>Paste the key here and press Connect.</li></ol>
<form id="f"><input id="k" type="password" autocomplete="off" spellcheck="false" placeholder="Paste the {html.escape(s.name)} API key" aria-label="{html.escape(s.name)} API key" required>
<button id="b" type="submit">Connect</button></form>
<div id="said" role="status" aria-live="polite"></div>
<small>Video Studio checks the key with {html.escape(s.name)}, then keeps it in your Mac's Keychain (item "Video Studio"). It is not saved in a file and not sent to the chat. Another service: {others}</small>
</main><script>
const q=new URLSearchParams(location.search);const token=q.get("token");const session=q.get("session")||"";
history.replaceState(null,"",location.pathname+"?service={s.id}&session="+session);
document.querySelectorAll("[data-other]").forEach(a=>a.onclick=e=>{{e.preventDefault();location.href="/connect?service="+a.dataset.other+"&session="+session+"&token="+token}});
const said=document.getElementById("said"),b=document.getElementById("b"),k=document.getElementById("k");
document.getElementById("f").onsubmit=async e=>{{e.preventDefault();b.disabled=true;said.className="";said.textContent="Checking the key with {html.escape(s.name)}…";
try{{const r=await fetch("/connect/{s.id}",{{method:"POST",headers:{{"authorization":"Bearer "+token,"content-type":"application/json"}},body:JSON.stringify({{key:k.value,session}})}});
const j=await r.json();said.className=j.ok?"ok":"bad";said.textContent=j.ok?j.say+" You can close this tab.":j.say;if(j.ok){{k.value="";k.disabled=true;b.textContent="Connected"}}else b.disabled=false}}
catch(err){{said.className="bad";said.textContent="Video Studio did not answer. Is it still running?";b.disabled=false}}}};
</script></body></html>"""


def secrets_token() -> str:
    import secrets
    return secrets.token_hex(8)


def _start_web_sidecar() -> None:
    """Serve the browser editor beside stdio when the port is free; a second server on the same machine shares the first's."""
    import secrets
    import socket
    import threading
    import uvicorn
    probe = socket.socket()
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as uvicorn binds: a socket in TIME_WAIT is free
    try:
        probe.bind(("127.0.0.1", WEB_PORT))
    except OSError:
        return
    finally:
        probe.close()
    token = secrets.token_urlsafe(24)
    _WEB.update({"port": WEB_PORT, "token": token, "pid": os.getpid()})
    tmp = _web_state_path() + ".tmp"
    os.makedirs(ROOT, exist_ok=True)
    with open(tmp, "w") as f:
        json.dump(_WEB, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _web_state_path())
    server = uvicorn.Server(uvicorn.Config(_web_app(token), host="127.0.0.1", port=WEB_PORT, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()


class StudioOpen(BaseModel):
    projects: int
    web_url: str = Field("", description="the studio in any browser on this computer, for hosts that do not draw MCP Apps")


@apps.tool(resource_uri=EDITOR_URI, annotations=READ, structured_output=True)
def open_studio() -> StudioOpen:
    """Open Video Studio's library: every video as a card, and New video (drop a file, choose one, or paste a link).
    Hosts with MCP Apps draw it here; in any other host, give the person web_url."""
    link = web_url("")
    return StudioOpen(projects=len(list_projects()), web_url=link.replace("project=&", "") if link else "")


@apps.tool(resource_uri=EDITOR_URI, visibility=["app"], annotations=READ)
def studio_info() -> Dict[str, Any]:
    """For the page: the side-car's origin and token (uploads, thumbnails), or {} when none runs."""
    return _web_base()


@apps.tool(resource_uri=EDITOR_URI, annotations=READ, structured_output=True)
def open_editor(project_id: str) -> EditorOpen:
    """Open the video editor on a project: player with instant preview, the script (select words, press Delete
    to cut), the camera timeline, the edit list with undo, and export. Hosts with MCP Apps draw it here; in any other
    host, give the person web_url, which opens the same editor in a browser on this computer."""
    proj = load(project_id)
    return EditorOpen(project_id=project_id, name=proj["name"], web_url=web_url(project_id))


@resource("media://{project_id}/preview", mime_type="video/mp4")
def preview_media(project_id: str) -> bytes:
    """The project's preview video (start_preview builds it)."""
    p = _path(project_id, "preview.mp4")
    if not os.path.exists(p):
        raise StudioError("no preview yet: call start_preview")
    return open(p, "rb").read()


@apps.tool(resource_uri=EDITOR_URI, visibility=["app"], annotations=READ)
def editor_state(project_id: str) -> Dict[str, Any]:
    """Everything the editor draws, compact: words [index, text, start, end, speaker, filler], their sentences, the master's shots,
    the ops, the comments, the renders, the preview. Times are master seconds."""
    proj = load(project_id)
    ws = words_of(proj)
    clip = _clip_of(proj)
    has = _in_part(proj, ws)  # each word of a whole video, and for a clip the words of its part, with the parent's indices
    words = [[i, _shown(ws[i]), round(ws[i]["start"], 3), round(ws[i]["end"], 3), _speaker(ws[i]),
              1 if ws[i]["word"].lower().strip(".,?!") in FILLERS else 0] for i in has if "merged" not in ws[i]]
    sentences = _sentences(ws)
    shots = []
    if proj.get("master_edl"):
        shots = [[s["start"], s["end"], s["camera"]] for s in json.load(open(_abs(proj["master_edl"])))["segments"]]
    if clip is not None:
        # A clip: the sentences and the shots of its part only, each held inside the part.
        lo, hi = _range(proj)
        sentences = [[max(first, has[0]), min(last, has[-1])] for first, last in sentences if has and last >= has[0] and first <= has[-1]]
        shots = [[max(a, lo), min(b, hi), camera] for a, b, camera in shots if a < hi and b > lo]
    dur = se.probe(_abs(proj["master"]))["duration"] if os.path.exists(_abs(proj["master"])) else float((proj.get("shape") or {}).get("duration") or 0.0)
    jobs_dir = _path(project_id, "jobs")
    jobs = sorted(os.listdir(jobs_dir)) if os.path.isdir(jobs_dir) else []
    return {"project": {"id": proj["id"], "name": proj["name"], "duration": round(dur, 3),
                        "cameras": _camera_rows(proj)},  # each with local: its file is on this machine
            # The sentence groups that get_transcript prints, as [first word index, last word index]: the script and
            # the timeline draw these, and the page computes no sentence break of its own.
            "words": words, "sentences": sentences, "shots": shots, "ops": _ops_view(proj["ops"], _spoken_spans(proj)),
            # null for a whole video. For a clip: {of, start, end, title}, master seconds of the parent's media. The
            # words, the sentences and the shots above are then the ones of that part, and the media is the parent's.
            "clip": clip,
            # The subtitles: null until a subtitles op exists, else {on, preset, style, blocks} (see _captions_view).
            "captions": _captions_view(proj, ws),
            # The time map of the edited video, from its one owner (_time_map): each kept part of the master in order,
            # {start, end, rate} in master seconds. A cut leaves a hole, and a speed op gives a rate other than 1. The
            # page takes the edited time from this, and computes none of its own. duration_edited is its whole length.
            **_segments_view(proj),
            # The size rule for each text that the export draws: {w, h, px_per_size}, or null while the video is not prepared.
            "type_scale": _type_scale(proj),
            # Each comment, the resolved ones also, as the project holds it (StoredComment): master seconds.
            "comments": _comments_of(proj),
            "renders": [{"id": f"v{r['n']}", "files": r["files"], "checks": r["checks"]} for r in proj["renders"]],
            "preview": proj.get("preview"), "jobs": [j[:-5] for j in jobs if j.endswith(".json")],
            "picture": _picture_view(proj),  # what each output frame is, from the render's own picture_of
            # The doubtful words of the part, from their one owner (_doubtful), in order: {index, confidence (null
            # when the transcript has none), second (what the second transcriber heard, null before a check),
            # proposal ({first, last, text} or null)}. The script marks them, and Check words walks them.
            "doubtful": _doubtful_view(proj, ws),
            "media_url": _media_url(project_id), "peaks": _peaks(proj) if (proj.get("audio_media") or os.path.exists(_abs(proj["master"]))) else None,
            # The name of each speaker that has one, {speaker id as text: name}, from the one rule that each tool uses
            # (_speaker_names): the page shows these names, and a speaker that is not here has none.
            "speaker_names": {str(k): v for k, v in sorted(_speaker_names(proj, ws).items())},
            "speakers": proj.get("speakers") or {}, "naming": _naming(proj), "pipeline": proj.get("pipeline") or [], "suggestions": proj.get("suggestions"),  # null until the look step has run
            # agent_plan exists only after an agent called show_plan. Its absence is a state, so it goes out as null, and the
            # editor draws no plan. A plan that is present but broken raises in _plan_view. A plan item that has a
            # range carries "start" and "end" in master seconds (_plan_item): the page marks that part as held.
            "agent_plan": _plan_view(proj["agent_plan"], time.time()) if "agent_plan" in proj else None,
            "shape": proj.get("shape") or {}, "web": _web_base()}


def _picture_view(proj) -> Optional[Dict[str, Any]]:
    """The picture of each output frame, as the render makes it (smartedit.picture_of is its one owner): the canvas
    w and h, crop [x, y, w, h] as parts of the master, box [w, h, x, y] of that part on the canvas, the corner
    radius, and fill ("blur" or "#rrggbb"). The value null is the state "bare master": no canvas, background or crop
    op changes the picture. No error becomes null here: a broken op raises in _ops_of, and an unknown size in _size."""
    ops = [op for kind in ("canvas", "background", "crop") for op in _ops_of(proj, kind)]
    if ops:
        pic = se.picture_of(ops, *_size(proj))
    else:
        pic = None  # absent case: a project with no picture op has the bare master, the same answer as picture_of gives
    if pic is None:
        return None  # the state "bare master", which the editor draws as the master itself
    return pic.to_meta()


def _naming(proj: Dict[str, Any]) -> Literal["unnamed", "named", "not-tracked"]:
    """Whether the person has named the speakers: the editor asks "Who is speaking?" while it is unnamed.
    not-tracked: a project made before Video Studio recorded naming."""
    if "speakers_named" not in proj:
        return "not-tracked"
    # Named when every speaker has a name the person gave; the editor keeps asking until then.
    return "named" if set(proj.get("speakers") or {}) <= set(proj["speakers_named"]) else "unnamed"


def _web_base() -> Dict[str, Any]:
    """The side-car's origin and token, for a page that uploads or shows thumbnails; empty when none runs."""
    link = web_url("x")
    if not link:
        return {}
    return {"origin": link.split("/editor?")[0], "token": link.split("token=")[1], "where": _where()}


PEAKS_PER_SEC = 20


def _peaks(proj) -> Dict[str, Any]:
    """The sound's loudness, PEAKS_PER_SEC values a second (0-255, base64), from the episode audio, computed once."""
    import base64
    import numpy as np
    out = _path(proj["id"], "peaks.u8")
    if not os.path.exists(out):
        src = _audio_of(proj)
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", src, "-ac", "1", "-ar", "2000", "-f", "s16le", "-"])
        x = np.abs(np.frombuffer(raw, np.int16).astype(np.float32))
        hop = 2000 // PEAKS_PER_SEC
        x = x[: len(x) // hop * hop].reshape(-1, hop).max(axis=1)
        ref = float(np.percentile(x, 99.5)) or 1.0
        np.clip(x / ref * 255.0, 0, 255).astype(np.uint8).tofile(out)
    return {"per_sec": PEAKS_PER_SEC, "data": base64.b64encode(open(out, "rb").read()).decode()}


def _media_url(project_id: str) -> str:
    """The preview over the web side-car, for views whose host allows 127.0.0.1 media; empty when no side-car runs."""
    link = web_url(project_id)
    if not link:
        return ""
    base, token = link.split("/editor?")[0], link.split("token=")[1]
    return f"{base}/media/{project_id}/preview?token={token}"


@apps.tool(resource_uri=EDITOR_URI, visibility=["app"], annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
def reveal_render(project_id: str, render_id: str) -> Dict[str, Any]:
    """Show a render's files in Finder (macOS)."""
    proj = load(project_id)
    rec = next((r for r in proj["renders"] if f"v{r['n']}" == render_id), None)
    if rec is None:
        raise StudioError(f"no render {render_id!r}")
    path = rec["files"].get("video") or rec["files"].get("9:16")
    subprocess.run(["open", "-R", path], check=True)
    return {"shown": path}


# ------------------------------------------------------------------ what the person points at

VIEW_FRESH_S = 120   # a report of the page that is older than this does not say what the person looks at now
PANEL_MAX = 40       # characters of the panel name that the page reports

# The newest report of the page for each project, by project id: {playhead_ms, selection, panel, at_epoch}. It lives in
# the memory of this server and not in the project file: it says what a person looks at now, and it is not a part of
# the video. A server that starts again has none, and get_view then says that no view was reported.
_VIEWS: Dict[str, Dict[str, Any]] = {}


class ViewSelection(BaseModel):
    start_ms: int = Field(description="start of what the person selected, master time")
    end_ms: int = Field(description="end of it, master time. Equal to start_ms for one moment")


class SelectionSeen(TypedDict):
    start_ms: int
    end_ms: int
    quote: str


class View(TypedDict):
    """The answer of get_view and of set_view. With a report: playhead_ms, selection, panel, age_s and fresh. With no
    report: fresh false and the reason, and no other key."""
    fresh: bool
    reason: typing.NotRequired[str]
    playhead_ms: typing.NotRequired[int]
    selection: typing.NotRequired[Optional[SelectionSeen]]
    panel: typing.NotRequired[Optional[str]]
    age_s: typing.NotRequired[float]


def _view_of(project_id: str, now: float) -> View:
    """The answer of get_view at the time now: the newest report with its age, or that no report exists."""
    if project_id not in _VIEWS:
        # Absent case: no page has reported for this project since this server started.
        return {"fresh": False, "reason": "the editor has not reported a view"}
    rec = _VIEWS[project_id]
    age = round(max(0.0, now - rec["at_epoch"]), 1)
    return {"playhead_ms": rec["playhead_ms"], "selection": rec["selection"], "panel": rec["panel"], "age_s": age,
            "fresh": age <= VIEW_FRESH_S}


@apps.tool(resource_uri=EDITOR_URI, visibility=["app"],
           annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
           structured_output=True)
def set_view(project_id: str, playhead_ms: int, selection: Optional[ViewSelection] = None, panel: Optional[str] = None) -> View:
    """For the page, not for an agent: the editor page reports what the person sees now, on each change. playhead_ms is
    the playhead on the master. selection is what the person selected ({"start_ms", "end_ms"}, master time), or null
    when nothing is selected. panel is the open panel ("script", "edits"), at most 40 characters, or null. The server
    keeps the newest report of each project, adds the quote of the selected words and the time, and gives it to the
    agent in get_view. It changes no edit and no file. A reversed selection is refused."""
    proj = load(project_id)
    if playhead_ms < 0:
        raise StudioError(f"the playhead {playhead_ms} ms is before the start of the video: give a time from 0")
    if panel is not None and len(panel) > PANEL_MAX:
        raise StudioError(f"the panel name is at most {PANEL_MAX} characters; this one has {len(panel)}")
    if selection is None:
        chosen = None
    else:
        start, end = _span_of(proj, selection.start_ms, selection.end_ms, "master")
        chosen = {"start_ms": round(start * 1000), "end_ms": round(end * 1000), "quote": _quote(words_of(proj), start, end)}
    # A player that stands at the end reports the end, and a preview can be a frame longer than the master: such a
    # playhead stops at the end of the video.
    last_ms = round(_duration(proj) * 1000)
    _VIEWS[project_id] = {"playhead_ms": min(playhead_ms, last_ms), "selection": chosen, "panel": panel, "at_epoch": time.time()}
    return _view_of(project_id, time.time())


@tool(annotations=READ, structured_output=True)
def get_view(project_id: str) -> View:
    """What the person looks at in the editor now: playhead_ms, the selection ({start_ms, end_ms, quote}, master time,
    or null), the open panel, age_s and fresh. Call it when the person says "this", "here", "that part", "this
    sentence" or "from here": the selection is what they mean, and with no selection the playhead is. fresh is true
    when the page reported at most 120 s ago. When it is not fresh, or the answer is {"fresh": false, "reason"}, do
    not use it: ask the person which part they mean. Never change ops in a range that the person has selected now
    without a word to the person: say what you will change there first."""
    load(project_id)  # a project that does not exist is refused by name
    return _view_of(project_id, time.time())


# ------------------------------------------------------------------ the conversation: what next, ask for videos, set up

class NextStep(BaseModel):
    step: Literal["setting_up", "add_videos", "wait_for_import", "setup_video", "edit", "export", "fix_import", "fix_export"]
    project_id: str = ""
    say: str = Field(description="one sentence for the person, in their words")
    detail: Dict[str, Any] = {}


@tool(annotations=READ, structured_output=True)
def studio_next(project_id: Optional[str] = None) -> NextStep:
    """What to do next, from the studio's real state: the step, the project, and one sentence for the person.
    Call it at the start of a session and after each step; the video-studio skill follows it.
    When the person has a selection in the open editor now, detail.selection holds it ({start_ms, end_ms, quote},
    master time): that is what "this" means. get_view gives the playhead also.
    It tells what is true now. The step is fix_export when the newest job is a render that failed, or when the newest
    render did not pass its checks: say holds the cause, and the fix is to put it right and call start_render again.
    detail.failed_job is the newest job when it failed ({job_id, kind, error, tool}), for each kind of job.
    detail.proposals is the count of proposed cuts that wait for the person, and say names it. Tell the person each of these."""
    step = _next_step(project_id)
    if project_id is not None:
        view = _view_of(project_id, time.time())
        if view["fresh"] and view["selection"] is not None:
            step.detail = dict(step.detail, selection=view["selection"])
    return step


def _next_step(project_id: Optional[str]) -> NextStep:
    """The step of studio_next, from the state of the studio and of the project."""
    ready = kit.setup()
    if ready.status != "ready":
        why = f" It stopped: {ready.error}" if ready.status == "failed" else ""
        return NextStep(step="setting_up", say=f"Getting Video Studio ready on your computer, first time only: {ready.step} {round(ready.progress * 100)}%.{why} You can add a video now; it starts when this is done.",
                        detail={"progress": ready.progress, "parts": [p.model_dump() for p in ready.parts]})
    rows = list_projects()
    if project_id is None:
        # A Mac with no service transcribes with the local Whisper, about 300 times slower than Deepgram (proof/speed.json).
        # The agent offers connect_service once, before the first video.
        slow = services.transcriber() == "local"
        offer = {"transcriber": "local", "offer": "connect_service"} if slow else {}
        tip = (" Tip: connect Deepgram first (connect_service), and the words of a video arrive in seconds instead of "
               "many minutes." if slow else "")
        if not rows:
            return NextStep(step="add_videos", say="Which video should we work on? You can upload it, drop it, or paste a link." + tip,
                            detail=offer)
        working = [r for r in rows if r.status == "working"]
        if working:
            r = working[0]
            return NextStep(step="wait_for_import", project_id=r.id, say=f"{r.name} is being prepared: {r.step}.")
        return NextStep(step="add_videos", say="Open one of your videos, or add a new one." + tip,
                        detail={"projects": [{"id": r.id, "name": r.name, "status": r.status} for r in rows[:12]], **offer})
    proj = load(project_id)
    pipe = proj.get("pipeline") or []
    failed = next((s for s in pipe if s["status"] == "failed"), None)
    if failed:
        return NextStep(step="fix_import", project_id=project_id, say=f"Importing {proj['name']} stopped: {failed['detail']}")
    active = next((s for s in pipe if s["status"] in ("working", "pending") and not s.get("background")), None)
    if active:
        return NextStep(step="wait_for_import", project_id=project_id, say=f"{proj['name']}: {active['label'].lower()}…",
                        detail={"progress": active["progress"]})
    import transcribe
    # Words that the person gave are never outdated (_words_from_person). Words of an older transcriber of this server are.
    if proj.get("transcript") and not _words_from_person(proj) and transcribe.outdated(proj["transcript_engine"]) and not proj.get("master_edl"):
        return NextStep(step="edit", project_id=project_id, say=f"{proj['name']} has words from an older transcriber. Call transcribe_again first: the edits stay.",
                        detail={"transcript_outdated": True})
    if _naming(proj) == "unnamed":
        return NextStep(step="setup_video", project_id=project_id, say=f"{proj['name']} is ready. A few quick questions, then it opens.")
    return _moment_step(project_id, proj)


def _newest_job(project_id: str) -> Optional[JobState]:
    """The job of a project that was written last, as get_job answers it. None for a project with no job."""
    folder = _path(project_id, "jobs")
    if not os.path.isdir(folder):
        return None
    names = [n[:-5] for n in os.listdir(folder) if re.fullmatch(r"(" + "|".join(JOB_KINDS) + r")-[0-9]+\.json", n)]
    if not names:
        return None
    return get_job(project_id, max(names, key=lambda n: (os.path.getmtime(os.path.join(folder, n + ".json")), n)))


def _checks_problem(checks: Dict[str, Any]) -> str:
    """What is wrong with a render whose checks are not ok, in words, with the number of each check that did not pass."""
    said = []
    if "decode_errors" in checks and checks["decode_errors"]:
        said.append("the file does not play to its end")
    if "av_drift_ms" in checks and checks["av_drift_ms"] is not None and checks["av_drift_ms"] > 40:
        said.append(f"the sound and the picture differ by {checks['av_drift_ms']} ms (the bar is 40 ms)")
    if "cuts_inside_words" in checks and checks["cuts_inside_words"]:
        n = checks["cuts_inside_words"]
        said.append(f"{n} cut edge{'s are' if n != 1 else ' is'} inside a word (list_ops gives the real range of each cut)")
    if "length_ok" in checks and checks["length_ok"] is False:
        said.append("the length is not the length of the kept parts")
    if not said:
        said.append("a check did not pass (get_job gives the checks)")
    return ", and ".join(said)


def _moment_step(project_id: str, proj) -> NextStep:
    """The step for a project that is ready to edit, from what is true now: the newest job when it failed (the
    sentence of the failure and the tool that helps), the newest render when its checks are not ok, and the count of
    the proposed cuts that wait for the person. With none of these: edit, or export when the newest render shows the
    ops as they are."""
    detail: Dict[str, Any] = {}
    waits = len(_cuts_in(proj, "proposed"))
    tail = ""
    if waits:
        detail["proposals"] = waits
        tail = (f" {waits} proposed cut{'s' if waits != 1 else ''} wait{'s' if waits == 1 else ''} for the person: get_transcript marks "
                f"them with '?', and accept_ops or decline_ops answers them.")
    job = _newest_job(project_id)
    head = ""
    if job is not None and job.status == "failed":
        tool_name = JOB_TOOLS[job.kind]
        detail["failed_job"] = {"job_id": job.job_id, "kind": job.kind, "error": job.error, "tool": tool_name}
        why = job.error.rstrip(". ")
        if job.kind == "render":
            return NextStep(step="fix_export", project_id=project_id, detail=detail,
                            say=f"The last export of {proj['name']} stopped: {why}. Tell the person, and call {tool_name} again when that is put right.{tail}")
        head = f"The last {job.kind} job of {proj['name']} stopped: {why}. {tool_name} starts it again. "
    if proj["renders"]:
        last = proj["renders"][-1]
        if "ok" in last["checks"] and last["checks"]["ok"] is False:
            detail.update(render=last["n"], checks=last["checks"])
            return NextStep(step="fix_export", project_id=project_id, detail=detail,
                            say=f"{head}The last export of {proj['name']} (v{last['n']}) did not pass its checks: {_checks_problem(last['checks'])}. "
                                f"Tell the person before they post it, and call start_render again.{tail}")
    if not _unchanged_since_render(proj):
        detail["ops"] = len(proj["ops"])
        return NextStep(step="edit", project_id=project_id, detail=detail,
                        say=f"{head}Open the editor, or tell me your notes and I will make the edits.{tail}")
    return NextStep(step="export", project_id=project_id, detail=detail,
                    say=f"{head}Everything is exported. Want another version, or the podcast audio?{tail}")


class VideosAdded(BaseModel):
    session: str
    projects: List[Dict[str, Any]] = Field(description="videos that arrived from this request: id, name, status, step")
    upload_url: str = Field("", description="the studio's upload page, when the host cannot open it itself")
    say: str = ""


def _session_rows(session: str) -> List[Dict[str, Any]]:
    out = []
    for r in list_projects():
        if load(r.id).get("origin_session") == session:
            out.append({"id": r.id, "name": r.name, "status": r.status, "step": r.step})
    return out


def _add_url(session: str) -> str:
    link = web_url("")
    if not link:
        return ""
    base, token = link.split("/editor?")[0], link.split("token=")[1]
    return f"{base}/editor?mode=add&session={session}&token={token}"


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True),
      structured_output=True)
async def add_videos(ctx: Context, purpose: str = "", session: Optional[str] = None) -> VideosAdded | InputRequiredResult:
    """Ask the person for their videos. Where the host can open a link (URL elicitation), the studio's upload page
    opens and this call returns the videos that arrived; else it returns upload_url and a sentence to say. Each
    video then imports on its own (studio_next shows progress). Pass session to check again on the same request."""
    import secrets as _secrets
    caps = ctx.client_capabilities
    elic = caps.elicitation if caps is not None else None
    url_ok = elic is not None and elic.url is not None
    sid = session
    if sid is None and ctx.request_state:
        sid = json.loads(ctx.request_state).get("session")
    sid = sid or _secrets.token_hex(6)
    page = _add_url(sid)
    message = "Add the video" + (f" for {purpose}" if purpose else "") + ": drop it, choose it, or paste a link. Come back here when it says Added."
    if not page:
        return VideosAdded(session=sid, projects=[], say="The studio's upload page is not running on this machine. Ask for a link or a file path, then call import_video.")
    if not url_ok:
        return VideosAdded(session=sid, projects=_session_rows(sid), upload_url=page,
                           say="Open this page to add your video, then tell me when it says Added: " + page)
    if ctx.protocol_version is not None and is_version_at_least(ctx.protocol_version, "2026-07-28"):
        if ctx.input_responses is None:
            ask = ElicitRequest(params=ElicitRequestURLParams(message=message, url=page, elicitation_id=sid))
            return InputRequiredResult(input_requests={"videos": ask}, request_state=json.dumps({"session": sid}))
        answer = ctx.input_responses.get("videos")
        action = getattr(answer, "action", None)
        rows = _session_rows(sid)
        say = "Thanks, the video is arriving." if rows else ("No video arrived yet." if action == "accept" else "No video was added.")
        return VideosAdded(session=sid, projects=rows, upload_url=page, say=say)
    # 2025-era clients: a standalone elicitation/create, then wait for the upload and say it is complete.
    result = await ctx.elicit_url(message=message, url=page, elicitation_id=sid)
    if result.action != "accept":
        return VideosAdded(session=sid, projects=[], upload_url=page, say="No video was added.")
    for _ in range(450):
        rows = _session_rows(sid)
        if rows:
            break
        await anyio.sleep(2)
    await ctx.session.send_elicit_complete(sid)
    return VideosAdded(session=sid, projects=_session_rows(sid), upload_url=page,
                       say="Thanks, the video is arriving." if _session_rows(sid) else "No video arrived in 15 minutes.")


# ------------------------------------------------------------------ services (services.py owns the keys and the choice)

class ServiceConnect(BaseModel):
    service: str
    connected: bool
    session: str
    connect_url: str = Field("", description="the page where the person pastes the key, on your computer")
    say: str = ""
    services: services.ServicesState


def _connect_dir() -> str:
    return os.path.join(ROOT, "connect")


def _connect_url(service: str, session: str) -> str:
    link = web_url("")
    if not link:
        return ""
    base, token = link.split("/editor?")[0], link.split("token=")[1]
    return f"{base}/connect?service={service}&session={session}&token={token}"


def _connected_in(session: str) -> bool:
    """True when the connect page saved a key for this session (the page's process writes the mark)."""
    return os.path.exists(os.path.join(_connect_dir(), session))


def _where() -> str:
    """The machine that runs the studio, for the person: "your computer", or its computer name when a launcher on another
    machine started it over ssh (VIDEO_STUDIO_REMOTE, or ssh's own SSH_CONNECTION: a launcher of an older release does
    not set VIDEO_STUDIO_REMOTE). The person's screen is then on the other machine."""
    if os.environ.get("VIDEO_STUDIO_REMOTE") != "1" and not os.environ.get("SSH_CONNECTION"):
        return "your computer"
    try:
        got = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        got = ""
    return got or os.uname().nodename.split(".")[0]


def _services_state(say: str = "") -> services.ServicesState:
    st = services.state(say)
    st.local_ready = os.path.exists(os.path.join(kit.WHISPER, "model.bin"))
    st.where = _where()
    return st


class ServiceCheck(BaseModel):
    service: str
    ok: bool
    say: str
    ms: int = Field(0, description="how long the service took to answer")


@tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=True), structured_output=True)
def check_service(service: services.ServiceId) -> ServiceCheck:
    """Check that the key of a service works now: one small call to the service with the stored key. The answer says
    if it works, how long the service took, or why it refused (a wrong key, no network, no credit). No answer holds
    the key."""
    name = services.SERVICES[service].name
    k = services.key(service)
    if not k:
        return ServiceCheck(service=service, ok=False, say=f"{name} is not connected.")
    t0 = time.time()
    try:
        services.check(service, k)
    except services.ServiceError as e:
        return ServiceCheck(service=service, ok=False, say=str(e), ms=int((time.time() - t0) * 1000))
    ms = int((time.time() - t0) * 1000)
    extra = ""
    if service == "elevenlabs":
        try:
            import cleanup
            extra = f" {cleanup.credits_left(k):,} credits left this period (cleaning costs {cleanup.CREDITS_PER_MINUTE:,} for each minute of each mic)."
        except Exception:
            extra = ""
    return ServiceCheck(service=service, ok=True, say=f"{name} works: it answered in {ms / 1000:.1f} s.{extra}", ms=ms)


@tool(annotations=READ, structured_output=True)
def list_services() -> services.ServicesState:
    """The outside services that make Video Studio fast, and which one transcribes now. transcriber is the engine of
    the next import: a connected service (Deepgram transcribes a 2-minute clip in about 2 s), else "local", the
    Whisper on the person's computer, the backup (about 10 minutes for 2 minutes of talk on a busy M1 Pro). Each service row says if it is
    connected and where its key is: "environment" (its variable, such as DEEPGRAM_API_KEY), "keychain" (the macOS
    Keychain, item "Video Studio"), or "none". No result holds a key. When transcriber is "local", offer
    connect_service to the person once, with the reason: the words arrive in seconds. key_in "command" is the key
    command of the machine's config (the person's own store of keys). local_ready says if the local Whisper is here."""
    return _services_state()


@tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
      structured_output=True)
async def connect_service(ctx: Context, service: services.ServiceId = "deepgram", session: Optional[str] = None) -> ServiceConnect | InputRequiredResult:
    """Connect a service with its key, so that Video Studio uses it. The key never passes through the chat: where the
    host can open a link (URL elicitation), a page of the studio opens. It shows where to make a key, the person pastes
    it, Video Studio checks it with the service and keeps it in the macOS Keychain. Else the result gives connect_url
    and a sentence to say. Never ask the person to paste a key into the chat. Pass session to check again on the same
    request. A key in the environment variable of the service (list_services shows it) needs no connect."""
    import secrets as _secrets
    name = services.SERVICES[service].name
    caps = ctx.client_capabilities
    elic = caps.elicitation if caps is not None else None
    url_ok = elic is not None and elic.url is not None
    sid = session
    if sid is None and ctx.request_state:
        sid = json.loads(ctx.request_state).get("session")
    sid = sid or _secrets.token_hex(6)
    page = _connect_url(service, sid)

    def answer(say: str) -> ServiceConnect:
        st = services.state()
        row = next(r for r in st.services if r.id == service)
        return ServiceConnect(service=service, connected=row.connected, session=sid, connect_url=page, say=say, services=st)

    if not page:
        return answer(f"The studio's key page is not running. Set {services.SERVICES[service].env} in the environment of Video Studio instead.")
    message = f"Connect {name}: make a key on {name}'s page, paste it here, and press Connect. It stays in your Mac's Keychain."
    if not url_ok:
        return answer(f"Open this page to connect {name}, then tell me when it says Connected: {page}")
    if ctx.protocol_version is not None and is_version_at_least(ctx.protocol_version, "2026-07-28"):
        if ctx.input_responses is None:
            ask = ElicitRequest(params=ElicitRequestURLParams(message=message, url=page, elicitation_id=sid))
            return InputRequiredResult(input_requests={"key": ask}, request_state=json.dumps({"session": sid}))
        return answer(f"{name} is connected. The next video is transcribed by {name}." if _connected_in(sid) else f"{name} is not connected yet.")
    result = await ctx.elicit_url(message=message, url=page, elicitation_id=sid)
    if result.action != "accept":
        return answer(f"{name} was not connected.")
    for _ in range(300):
        if _connected_in(sid):
            break
        await anyio.sleep(2)
    await ctx.session.send_elicit_complete(sid)
    return answer(f"{name} is connected. The next video is transcribed by {name}." if _connected_in(sid) else f"{name} is not connected yet: no key arrived in 10 minutes.")


@tool(annotations=UNDO, structured_output=True)
def forget_service(service: services.ServiceId) -> services.ServicesState:
    """Delete the key of a service from the macOS Keychain, after the person asks for it. Video Studio then uses the
    next connected service, else the local Whisper. A key in an environment variable stays: say so."""
    gone = services.forget(service)
    name = services.SERVICES[service].name
    st = _services_state()
    row = next(r for r in st.services if r.id == service)
    if row.key_in == "environment":
        st.say = f"{name}'s key is in the environment variable {row.env}, and Video Studio does not change it."
    elif row.key_in == "command":
        st.say = f"{name}'s key comes from the key command of this machine's settings, and Video Studio does not change it."
    else:
        st.say = f"{name}'s key is deleted from the Keychain." if gone else f"{name} had no key in the Keychain."
    return st


@tool(annotations=ADD, structured_output=True)
def choose_cleanup(choice: services.CleanerChoice) -> services.ServicesState:
    """Choose who cleans the mics of a talk on several cameras (noise and room sound out of each mic): "auto" (the
    default: a connected service, ElevenLabs, else the person's computer when it can), "elevenlabs", "local" (the
    person's computer only, when DeepFilterNet is installed there), or "off" (the mics are mixed as recorded)."""
    services.set_cleaner_choice(choice)
    return _services_state()


@tool(annotations=ADD, structured_output=True)
def choose_transcriber(choice: services.Choice) -> services.ServicesState:
    """Choose the transcriber of the next imports: "auto" (the default: the first connected service, Deepgram first,
    else the person's computer), a service id, or "local" (the person's computer only, as a backup: nothing leaves it, and it is slow). A chosen service with
    no key falls back to auto. Words that a project has stay until transcribe_again."""
    services.set_choice(choice)
    return _services_state()


class SetupDone(BaseModel):
    project_id: str
    speakers: Dict[str, str] = {}
    applied: List[str] = []
    questions: List[str] = Field([], description="when the host cannot show a form: ask these in the chat, then call again with the answers")
    web_url: str = ""


def _first_quote(proj: Dict[str, Any], spk: str) -> str:
    words = [w for w in words_of(proj) if str(w.get("speaker", 0)) == spk][:9]
    return " ".join(w.get("punctuated_word", w["word"]) for w in words)


def _setup_form(project_id: str, speaker_names: Optional[Dict[str, str]], drop_fillers: Optional[bool],
                tighten_pauses: Optional[bool], ctx: Context):
    """The answers setup_video needs: given ones are used as they are; the rest are asked in one form. A question
    with nothing behind it (no fillers, no long pauses) is not asked."""
    from pydantic import create_model
    proj = load(project_id)
    speakers = proj.get("speakers") or {}
    sug = proj.get("suggestions") or {}
    want_fillers = drop_fillers is None and sug.get("fillers", 0) > 0
    want_pauses = tighten_pauses is None and sug.get("pauses", 0) > 0
    want_names = [s for s in speakers if speaker_names is None or s not in speaker_names]
    if not (want_fillers or want_pauses or want_names):
        return {"names": speaker_names or {}, "drop_fillers": bool(drop_fillers), "tighten_pauses": bool(tighten_pauses)}
    caps = ctx.client_capabilities
    if caps is None or caps.elicitation is None:
        return {"ask_in_chat": True}
    fields: Dict[str, Any] = {}
    for spk in want_names:
        fields[f"speaker_{spk}"] = (str, Field(speakers[spk], title=f"Who says “{_first_quote(proj, spk)}…”?"))
    if want_fillers:
        fields["drop_fillers"] = (bool, Field(True, title=f"Remove the {sug['fillers']} um/uh fillers that have a pause around them?"))
    if want_pauses:
        fields["tighten_pauses"] = (bool, Field(False, title=f"Shorten the {sug['pauses']} pauses longer than 1.5 s?"))
    Model = create_model("VideoSetup", **fields)
    return Elicit(f"A few questions about {proj['name']} before it opens.", Model)


@tool(annotations=ADD, structured_output=True)
def setup_video(project_id: str,
                answers: Annotated[ElicitationResult[Any], Resolve(_setup_form)],
                speaker_names: Optional[Dict[str, str]] = None, drop_fillers: Optional[bool] = None,
                tighten_pauses: Optional[bool] = None) -> SetupDone:
    """Set up a newly imported video with the person: who each speaker is, fillers out, long pauses shorter.
    The host shows one form (elicitation). Answers given as arguments skip their questions; a host without forms
    gets the questions back to ask in the chat. Ends with the editor link."""
    proj = load(project_id)
    # No form answer (the host has no forms, or nobody answered it, as in a headless run): the same questions come
    # back, to ask in the chat and pass as arguments. The editor link comes with them, so the work can go on.
    no_form = not isinstance(answers, AcceptedElicitation)
    data = {} if no_form else (answers.data if isinstance(answers.data, dict) else answers.data.model_dump())
    if no_form or data.get("ask_in_chat"):
        sug = proj.get("suggestions") or {}
        qs = [f"Who says “{_first_quote(proj, s)}…”? (speaker {s})" for s in (proj.get("speakers") or {})]
        if sug.get("fillers", 0):
            qs.append(f"Remove the {sug['fillers']} um/uh fillers that have a pause around them?")
        if sug.get("pauses", 0):
            qs.append(f"Shorten the {sug['pauses']} pauses longer than 1.5 s?")
        return SetupDone(project_id=project_id, questions=qs, web_url=web_url(project_id))
    names = dict(data.get("names") or {})
    for k, v in data.items():
        if k.startswith("speaker_") and isinstance(v, str) and v.strip():
            names[k[len("speaker_"):]] = v.strip()
    applied = []
    for spk, name in names.items():
        if spk in (proj.get("speakers") or {}):
            name_speaker(project_id, spk, name)
    if names:
        applied.append("named " + ", ".join(names.values()))
    if data.get("drop_fillers") or drop_fillers:
        r = remove_fillers(project_id)
        applied.append(f"removed {r.count} filler{'s' if r.count != 1 else ''}")
    if data.get("tighten_pauses") or tighten_pauses:
        r = remove_silences(project_id)
        applied.append(f"shortened {r.count} pause{'s' if r.count != 1 else ''}")
    return SetupDone(project_id=project_id, speakers=load(project_id).get("speakers") or {}, applied=applied, web_url=web_url(project_id))


SKILLS_ROOT = os.path.join(os.path.dirname(HERE), "skills")


def build_server() -> MCPServer:
    """The server with its extensions: MCP Apps (the editor view) and Skills (the guides that drive a session)."""
    if not os.path.exists(EDITOR_HTML):
        raise RuntimeError(f"the editor is not built ({EDITOR_HTML}): run npm ci && npm run build in ui/")
    port = WEB_PORT
    apps.add_html_resource(EDITOR_URI, open(EDITOR_HTML, encoding="utf-8").read(), name="Video Studio",
                           csp=ResourceCsp(connect_domains=[f"http://127.0.0.1:{port}"], resource_domains=[f"http://127.0.0.1:{port}"]),
                           prefers_border=False)
    server = MCPServer("video-studio", instructions=__doc__, version="0.24.0",
                       cache_hints={"tools/list": CacheHint(ttl_ms=3_600_000, scope="public")},
                       extensions=[apps, Skills(SKILLS_ROOT)])
    for kind, fn, kw in _DEFERRED:
        if kind == "tool":
            server.add_tool(fn, **kw)
        else:
            server.resource(kw.pop("uri"), **kw)(fn)
    return server


mcp = build_server()


def main() -> None:
    """stdio by default (Claude Code, Claude Desktop, Snappy); --http PORT serves Streamable HTTP on 127.0.0.1 for test hosts."""
    kit.start()  # first run on a Mac: the tools arrive in the background; studio_next shows the progress
    if "--http" in sys.argv:
        import uvicorn
        from starlette.middleware.cors import CORSMiddleware
        port = int(sys.argv[sys.argv.index("--http") + 1])
        # Browser-based test hosts (the ext-apps basic-host) call the server from their own origin: allow only those listed.
        origins = [o for o in os.environ.get("STUDIO_CORS", "http://localhost:8080").split(",") if o]
        app = CORSMiddleware(mcp.streamable_http_app(), allow_origins=origins, allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
                             allow_headers=["*"], expose_headers=["Mcp-Session-Id", "MCP-Protocol-Version"])
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    else:
        _start_web_sidecar()
        mcp.run()


if __name__ == "__main__":
    main()
