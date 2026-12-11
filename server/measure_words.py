#!/usr/bin/env python3
"""
measure_words.py: the word error rate and the speed of Whisper models on one clip. It decides the model that kit.py ships.

Each model runs through transcribe.run (the code path of the product) with kit.WHISPER set to the folder of that model,
so the time is the time a person waits: load the model, find the words, find the speakers.
The audio and the reference text stay outside git. This script prints and writes numbers and model names only.

Usage:
  uv run python measure_words.py --audio clip.m4a --reference reference.txt \\
      --models Systran/faster-whisper-base.en@3d3d5dee26484f91867d81cb899cfcf72b96be6c,<repository>@<commit> \\
      [--cache DIR] [--proof ../proof/words.json [--add] [--label "what the reference is"]] [--transcripts DIR]
A model is <Hugging Face repository>@<commit>. Its files go to <cache>/<owner>--<name>/<commit>, once.
--proof writes the measurement file that test_transcribe.py holds kit.py to, after each model. --add keeps the models
that the file already has and this run does not measure (the models do not fit on the disk together). Two runs with
--add can write one file at the same time.

The rule for "chosen" (the lead of audit round 2): the lowest word error rate among the models that need 0.5 s or less
for each second of audio on this machine. Among the models within 0.5 points of that rate, the smallest.
The wall time measures the model only on a free machine. When the load average is above the number of cores at the
start of a model, its row says speed_judged false, and the rule does not put that model out for its time.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from typing import Dict, List, Optional

import kit
import transcribe

MODEL_FILES = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]  # as faster-whisper
MAX_RTF = 0.5
NEAR_WER = 0.005


def normalise(text: str) -> List[str]:
    """The words that count: lower case, "$50" is "50 dollars", and each character that is not a letter, a digit or an
    apostrophe is a space."""
    text = re.sub(r"\$(\d+)", r"\1 dollars", text.lower().replace("\u2019", "'"))
    return "".join(c if c.isalnum() or c == "'" else " " for c in text).split()


def reference_words(text: str) -> List[str]:
    """The words of a reference text. The raw answer of Tella's get_transcript (view text) is read too: its JSON cover,
    the time at the start of each line and the index before each word are not words."""
    if text.lstrip().startswith("{"):
        text = json.loads(text)["text"]
    if re.search(r"(?m)^\[\d+:\d\d(\.\d+)?\] ", text):
        text = re.sub(r"(?m)^\[\d+:\d\d(\.\d+)?\] ", "", text)
        text = re.sub(r"(?<!\S)\d+:(?=\S)", "", text)
    return normalise(text)


def word_errors(reference: List[str], got: List[str]) -> int:
    """Substitutions + deletions + insertions: the word-level edit distance."""
    row = list(range(len(got) + 1))
    for i, r in enumerate(reference, 1):
        prev, row[0] = row[0], i
        for j, g in enumerate(got, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (r != g))
    return row[-1]


def fetch(repo: str, revision: str, cache: str) -> str:
    folder = os.path.join(cache, repo.replace("/", "--"), revision)
    if not os.path.exists(os.path.join(folder, "model.bin")):
        from huggingface_hub import snapshot_download
        snapshot_download(repo, revision=revision, local_dir=folder, allow_patterns=MODEL_FILES)
    return folder


def measure(model: str, audio: str, reference: List[str], cache: str, transcripts: Optional[str]) -> Dict:
    repo, sep, revision = model.partition("@")
    if not sep or not revision:
        raise SystemExit(f"{model!r}: write a model as <repository>@<commit>, so the measurement names one revision")
    folder = fetch(repo, revision, cache)
    size = sum(os.path.getsize(os.path.join(folder, f)) for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f)))
    kit.WHISPER = folder
    cores = os.cpu_count()
    if cores is None:
        raise SystemExit("this machine does not tell its number of cores")
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "transcript.json")
        load = os.getloadavg()[0]
        cpu0, t0 = sum(os.times()[:4]), time.perf_counter()
        transcribe.run(audio, out, os.path.join(tmp, "turns.json"), [])
        seconds, cpu = time.perf_counter() - t0, sum(os.times()[:4]) - cpu0
        doc = json.load(open(out))
        if transcripts is not None:
            os.makedirs(transcripts, exist_ok=True)
            shutil.copy(out, os.path.join(transcripts, repo.replace("/", "--") + ".json"))
    got = normalise(" ".join(w["punctuated_word"] for w in doc["results"]["channels"][0]["alternatives"][0]["words"]))
    errors = word_errors(reference, got)
    duration = doc["metadata"]["duration"]
    return {"model": repo, "revision": revision, "wer": round(errors / len(reference), 4), "errors": errors,
            "reference_words": len(reference), "seconds": round(seconds, 1), "rtf": round(seconds / duration, 3),
            "mb": round(size / 1e6), "audio_seconds": round(duration, 2), "cpu_seconds": round(cpu, 1),
            "load": round(load, 1), "cores": cores, "speed_judged": load <= cores}


def choose(rows: List[Dict]) -> Dict:
    fast = [r for r in rows if not r["speed_judged"] or r["rtf"] <= MAX_RTF]
    if not fast:
        raise SystemExit(f"no model has a real-time factor of {MAX_RTF} or less on this machine")
    best = min(r["wer"] for r in fast)
    return min((r for r in fast if r["wer"] <= best + NEAR_WER), key=lambda r: r["mb"])


def machine() -> str:
    if platform.system() == "Darwin":
        chip = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    else:
        chip = platform.machine()
    return f"{chip}, {os.cpu_count()} cores"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--reference", required=True, help="a text file with the right words of the audio")
    ap.add_argument("--models", required=True, help="<repository>@<commit>, separated by commas")
    ap.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "measure-words-models"))
    ap.add_argument("--proof", default=None, help="write the measurement file here (numbers and model names only)")
    ap.add_argument("--add", action="store_true", help="keep the models --proof already has and this run does not measure")
    ap.add_argument("--label", default="reference text of the test clip (not in git)")
    ap.add_argument("--transcripts", default=None, help="keep each transcript in this folder (outside git)")
    args = ap.parse_args()

    if not kit.use_ffmpeg() and shutil.which("ffmpeg") is None:
        raise SystemExit("no ffmpeg: start Video Studio once, so kit installs it")
    reference = reference_words(open(args.reference).read())
    if not reference:
        raise SystemExit(f"{args.reference} holds no words")
    here, keep = machine(), args.add
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        row = measure(model, args.audio, reference, args.cache, args.transcripts)
        print(f"{row['model']}@{row['revision'][:8]}  wer {row['wer'] * 100:.2f} % ({row['errors']}/{row['reference_words']})  "
              f"{row['seconds']:.1f} s  rtf {row['rtf']:.3f}  cpu {row['cpu_seconds']:.0f} s  load {row['load']}  {row['mb']} MB", flush=True)
        if args.proof is not None:
            chosen = write_proof(args.proof, row, keep, args.label, here)
            keep = True
            print(f"chosen: {chosen}  ->  {args.proof}", flush=True)


def write_proof(path: str, row: Dict, keep: bool, label: str, here: str) -> str:
    """Put one row in the measurement file. keep: the rows of the other models stay."""
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = [row]
        if keep and os.path.exists(path):
            old = json.load(open(path))
            if old["machine"] != here or old["reference"] != label:
                raise SystemExit(f"{path} is from another machine or reference: measure all models again without --add")
            rows = [c for c in old["candidates"] if (c["model"], c["revision"]) != (row["model"], row["revision"])] + rows
        lengths = {r["audio_seconds"] for r in rows}
        if len(lengths) != 1:
            raise SystemExit(f"the models were measured on audio of different lengths: {sorted(lengths)}")
        fields = ("model", "revision", "wer", "seconds", "rtf", "mb", "errors", "reference_words", "cpu_seconds", "load",
                  "cores", "speed_judged")
        candidates = sorted(rows, key=lambda r: r["mb"])
        loaded = [r["model"] for r in candidates if not r["speed_judged"]]
        proof = {"measured": datetime.date.today().isoformat(), "machine": here, "audio_seconds": lengths.pop(),
                 "reference": label, "rule": f"lowest wer with rtf <= {MAX_RTF}; within {NEAR_WER} of it, the smallest",
                 "speed_bar": "judged for each model" if not loaded else
                 f"not judged for {len(loaded)} of {len(candidates)} models: the load average was above the number of cores, "
                 "so the wall time measures the queue of the machine. Measure again on a free machine.",
                 "chosen": {k: choose(candidates)[k] for k in fields},
                 "candidates": [{**{k: r[k] for k in fields}, "audio_seconds": r["audio_seconds"]} for r in candidates]}
        tmp = path + ".part"
        with open(tmp, "w") as f:
            json.dump(proof, f, indent=1)
            f.write("\n")
        os.replace(tmp, path)
    return proof["chosen"]["model"]


if __name__ == "__main__":
    main()
