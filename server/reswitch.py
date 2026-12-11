#!/usr/bin/env python3
"""
reswitch.py: turn a corrected camera EDL into smartedit "cover" ops against the finished video.

Only the spans where the new EDL picks a different camera than the old one are re-encoded, from that camera's
source, framed exactly as multicam_sync framed it (_norm_chain). Spans shorter than --min-span are left alone:
they are cut-point shifts nobody sees.

Usage: reswitch.py OLD_EDL.json NEW_TURNS_EDL.json --cam-a gdrive:<id> --cam-b gdrive:<id> --out ops.json
       [--extra extra-ops.json]   (cuts, prepend, audio from notes; merged in)
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from multicam_sync import _norm_chain  # noqa: E402


def cam_runs(old, new, dur, hop=0.05):
    def at(segs, t):
        for s in segs:
            if s["start"] <= t < s["end"]:
                return s["camera"]
        return segs[-1]["camera"]
    runs, cur = [], None
    t = 0.0
    while t < dur:
        o, n = at(old, t), at(new, t)
        if o != n:
            if cur is None or cur[2] != n:
                if cur:
                    runs.append(cur)
                cur = [t, t + hop, n]
            else:
                cur[1] = t + hop
        elif cur:
            runs.append(cur)
            cur = None
        t += hop
    if cur:
        runs.append(cur)
    return runs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old_edl")
    ap.add_argument("new_edl")
    ap.add_argument("--cam-a", required=True)
    ap.add_argument("--cam-b", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--min-span", type=float, default=0.5)
    ap.add_argument("--extra", default=None)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    old = json.load(open(args.old_edl))
    new = json.load(open(args.new_edl))
    w, h = 1080, 1920
    sources = {
        "A": {"media": args.cam_a, "offset_sec": old["start_a_sec"], "vf": _norm_chain(old["cam_a"], w, h, fps=30)},
        "B": {"media": args.cam_b, "offset_sec": old["start_b_sec"], "vf": _norm_chain(old["cam_b"], w, h, fps=30)},
    }
    runs = [r for r in cam_runs(old["segments"], new["segments"], old["common_duration_sec"]) if r[1] - r[0] >= args.min_span]
    ops = [{"op": "cover", "start": round(s, 3), "end": round(e, 3), "source": c, "note": "diarization switcher"} for s, e, c in runs]
    doc = {"version": 1, "base": args.base, "sources": sources, "ops": ops}
    if args.extra:
        extra = json.load(open(args.extra))
        doc["ops"] = extra.get("ops", []) + doc["ops"]
        for key in ("audio_media", "words"):
            if key in extra:
                doc[key] = extra[key]
    json.dump(doc, open(args.out, "w"), indent=1)
    print(json.dumps({"covers": len(ops), "cover_sec": round(sum(e - s for s, e, _ in runs), 1)}))


if __name__ == "__main__":
    main()
