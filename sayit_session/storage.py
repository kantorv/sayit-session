"""What sayit-session keeps on disk: which recordings are each session's (`AudioIndex`), and how much room everything
takes (`survey`, for `sayit-session storage`). STORAGE-MODEL.md is the design.

A recording is named by its content (core.audio_key), so the file doesn't say who uses it. The index does:
<data>/sessions/<id>.audio.jsonl, a line per recording made or used for the session:

    {"key", "turn", "speaker", "voice": "kokoro:af_heart", "speed", "kind", "of"?, "bytes", "at"}

kind: "whole" (a line at its voice's own speed), "part" (a piece of a long new line; `of` is the whole's key) or
"tempo" (a line at another speed). A file's modified time is when it was last made or heard (player.Playback.play).
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

from . import paths, player, transcript

INDEX = ".audio.jsonl"
KINDS = ("whole", "part", "tempo")


def read_lines(path: Path) -> list[dict]:
    """A JSON Lines file's objects; none without the file, a line cut short by a crash skipped."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


class AudioIndex:
    """One session's recordings, a line each (append only; the same one for the same line isn't listed twice)."""

    def __init__(self, session: str):
        self.path = paths.sessions_dir() / f"{session}{INDEX}"
        self.lock = threading.Lock()
        self.listed = {(r.get("key"), r.get("turn"), r.get("speaker"), r.get("kind")) for r in read_lines(self.path)}

    def add(self, wav: Path, turn: str, speaker: str, voice: str, speed: float, kind: str, of: str = ""):
        me = (wav.stem, turn, speaker, kind)
        with self.lock:
            if me in self.listed:
                return
            rec = {"key": wav.stem, "turn": turn, "speaker": speaker, "voice": voice, "speed": speed, "kind": kind,
                   **({"of": of} if of else {}), "bytes": wav.stat().st_size,
                   "at": datetime.now().isoformat(timespec="seconds")}
            with self.path.open("a") as f:
                f.write(json.dumps(rec) + "\n")
            self.listed.add(me)


# how much room it takes
def folder_room(folder: Path) -> tuple[int, int]:
    """(bytes on disk, how many of them are in files hard-linked from another folder too: deleting ours frees none
    of those). A file linked twice inside the folder counts once, and as ours."""
    seen: dict[tuple[int, int], list[int]] = {}  # (device, inode) -> [bytes, links there are, links found here]
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:  # removed while we looked
                continue
            seen.setdefault((st.st_dev, st.st_ino), [st.st_blocks * 512, st.st_nlink, 0])[2] += 1
    return sum(b for b, _, _ in seen.values()), sum(b for b, links, here in seen.values() if links > here)


def recordings() -> dict[str, dict]:
    """Every recording there is: key -> {"bytes", "used" (last made or heard), "seconds"}."""
    out = {}
    for wav in paths.cache_dir("audio").glob("*.wav"):
        try:
            st = wav.stat()
        except OSError:
            continue
        out[wav.stem] = {"bytes": st.st_size, "used": st.st_mtime, "seconds": player.wav_length(wav)}
    return out


def tally(files: dict[str, dict], keys) -> dict:
    """{"count", "bytes"} of these recordings."""
    keys = list(keys)
    return {"count": len(keys), "bytes": sum(files[k]["bytes"] for k in keys)}


def survey() -> dict:
    """The recordings, by kind and by session (STORAGE-MODEL.md §7), from the files, the indexes and the records:

        {"files": recordings(), "kinds": {kind: tally}, "redundant": tally, "orphans": tally,
         "sessions": [{"id", "transcript": its path or None, "prepared", "keys", "bytes", "used", "kinds",
                       "redundant", "shared"}, ...] the most room first}

    A recording listed as more than one kind counts once, as the first of KINDS (a short reply can be the same words
    as another's first part). Redundant: a part whose whole is there too. An orphan: listed by no session."""
    files = recordings()
    folder = paths.sessions_dir()
    lists = {p.name.removesuffix(INDEX): [r for r in read_lines(p) if r.get("key") in files]
             for p in folder.glob(f"*{INDEX}")}
    records = {p.stem: {r["turn"] for r in read_lines(p) if "turn" in r}
               for p in folder.glob("*.jsonl") if not p.name.endswith(INDEX)}
    kind_of: dict[str, str] = {}
    whole_of: dict[str, set] = {}
    owners: dict[str, set] = {}
    for session, entries in lists.items():
        for r in entries:
            key, kind = r["key"], r.get("kind") if r.get("kind") in KINDS else "whole"
            kind_of[key] = min(kind_of.get(key, kind), kind, key=KINDS.index)
            owners.setdefault(key, set()).add(session)
            if r.get("of"):
                whole_of.setdefault(key, set()).add(r["of"])
    # every line it's a part of must have its whole: one still without needs its parts
    redundant = {k for k, kind in kind_of.items() if kind == "part" and whole_of.get(k) and whole_of[k] <= files.keys()}

    def by_kind(keys) -> dict:
        return {kind: tally(files, [k for k in keys if kind_of[k] == kind]) for kind in KINDS}

    there = transcript.transcripts()
    sessions = []
    for sid in lists.keys() | records.keys():
        keys = {r["key"] for r in lists.get(sid, [])}
        sessions.append({"id": sid, "transcript": there.get(sid), "prepared": len(records.get(sid, ())), "keys": keys,
                         "bytes": tally(files, keys)["bytes"],
                         "used": max((files[k]["used"] for k in keys), default=None),
                         "kinds": by_kind(keys), "redundant": tally(files, keys & redundant),
                         "shared": tally(files, [k for k in keys if len(owners[k]) > 1])})
    sessions.sort(key=lambda s: (-s["bytes"], -s["prepared"], s["id"]))
    return {"files": files, "kinds": by_kind(kind_of), "redundant": tally(files, redundant),
            "orphans": tally(files, files.keys() - kind_of.keys()), "sessions": sessions}
