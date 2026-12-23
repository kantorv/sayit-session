"""What sayit-session keeps on disk: which recordings are each session's (`AudioIndex`), and how much room everything
takes (`survey`, for `sayit-session storage`), and removing it (`plan`, then `clean`, for `sayit-session clean`).
STORAGE-MODEL.md is the design. Only the recordings, the rewrites, the verdicts and what's kept per session are ever
removed: never the settings, the models, the runtimes or a transcript.

A recording is named by its content (core.audio_key), so the file doesn't say who uses it. The index does:
<data>/sessions/<id>.audio.jsonl, a line per recording made or used for the session:

    {"key", "turn", "speaker", "voice": "kokoro:af_heart", "speed", "kind", "of"?, "bytes", "at"}

kind: "whole" (a line at its voice's own speed), "part" (a piece of a long new line; `of` is the whole's key) or
"tempo" (a line at another speed). A file's modified time is when it was last made or heard (player.Playback.play).

A running sayit-session holds two locks (`hold`): its session's and RUNNING's. A clean takes them for itself first
(`only_us`), so what's being played is never removed. They're the kernel's (flock): gone with the process, however it
ends; the empty <data>/sessions/*.lock files mean nothing by themselves.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import paths, player, transcript

INDEX = ".audio.jsonl"
KINDS = ("whole", "part", "tempo")
RUNNING = "running"  # the lock every running sayit-session holds, whatever its session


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


# one at a time: playing a session, or cleaning it
class Busy(Exception):
    """A sayit-session is running: on the session named, or (RUNNING) on any."""


def lock_path(name: str) -> Path:
    return paths.sessions_dir() / f"{name}.lock"


def take(name: str, alone: bool):
    """The lock's open file: held until it's closed. Shared between running sayit-sessions (waits for a clean to
    finish); `alone`, for a clean: None when someone has it."""
    path = lock_path(name)
    while True:
        f = path.open("a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB if alone else fcntl.LOCK_SH)
            if os.path.samestat(os.fstat(f.fileno()), path.stat()):
                return f
        except BlockingIOError:
            f.close()
            return None
        except FileNotFoundError:
            pass
        except BaseException:
            f.close()
            raise
        f.close()  # a clean removed this file while we waited for it: the lock is the new one


def hold(session: str) -> list:
    """What a sayit-session holds while it's on a session: files to close when it leaves it."""
    held = []
    for name in (RUNNING, session):
        try:
            held.append(take(name, alone=False))
        except OSError:
            pass  # no lock to be had here: it still plays
    return held


@contextmanager
def only_us(names):
    """Nobody else is on these (RUNNING: on anything) while inside. Busy when someone is."""
    held = []
    try:
        for name in names:
            f = take(name, alone=True)
            if f is None:
                raise Busy(name)
            held.append((name, f))
        yield
    finally:
        for name, f in held:
            lock_path(name).unlink(missing_ok=True)
            f.close()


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

        {"files": recordings(), "kind_of": {key: kind}, "owners": {key: sessions}, "redundant_keys": keys,
         "kinds": {kind: tally}, "redundant": tally, "orphans": tally,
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
    return {"files": files, "kind_of": kind_of, "owners": owners, "redundant_keys": redundant, "kinds": by_kind(kind_of), "redundant": tally(files, redundant),
            "orphans": tally(files, files.keys() - kind_of.keys()), "sessions": sessions}


# removing it
def seconds_of(age: str) -> float:
    """14d, 12h, 2w. ValueError for anything else."""
    m = re.fullmatch(r"([1-9]\d*)([hdw])", age.strip().lower())
    if not m:
        raise ValueError(f"{age!r} isn't an age: a number and h, d or w (12h, 14d, 2w)")
    return int(m[1]) * {"h": 3600, "d": 86400, "w": 7 * 86400}[m[2]]


def plan(kept: dict, scope: str, session: str = "", age: float = 0) -> dict:
    """What a clean would remove, from a survey: {"keys": recordings, "sessions": whose index goes, "records": their
    records too, "texts": other files (rewrites, verdicts, half-written recordings), "locks": what it needs alone}.

    scope: session (all that's kept for `session`) · audio (its recordings, not its record) · gone (as session, for
    every one whose transcript is gone) · redundant · speeds · older (not made or heard for `age` seconds) · orphans ·
    all. A recording another session lists too stays with it (session, audio, gone)."""
    files, owners, kind_of = kept["files"], kept["owners"], kept["kind_of"]
    out = {"keys": set(), "sessions": set(), "records": scope != "audio", "texts": set(), "locks": [RUNNING]}
    if scope in ("session", "audio", "gone"):
        out["sessions"] = {s["id"] for s in kept["sessions"] if s["transcript"] is None} if scope == "gone" else {session}
        out["keys"] = {k for k, who in owners.items() if who <= out["sessions"]}
        out["locks"] = sorted(out["sessions"])
    elif scope == "redundant":
        out["keys"] = set(kept["redundant_keys"])
    elif scope == "speeds":
        out["keys"] = {k for k, kind in kind_of.items() if kind == "tempo"}
    elif scope == "older":
        before = time.time() - age
        out["keys"] = {k for k, f in files.items() if f["used"] < before}
    elif scope == "orphans":
        out["keys"] = files.keys() - kind_of.keys()
    elif scope == "all":
        out["keys"], out["sessions"] = set(files), {s["id"] for s in kept["sessions"]}
        out["texts"] = {p for kind, ext in (("rewrites", "*.txt"), ("teacher", "*.json"), ("audio", "*.part"))
                        for p in paths.cache_dir(kind).glob(ext)}
    else:
        raise ValueError(scope)
    return out


def rewritten(path: Path, records: list[dict]):
    """The file with these lines instead, in one step."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    tmp.replace(path)


def clean(shown: dict, again) -> dict:
    """Removes what the plan `shown` says, and that `again()`, the same plan made now, still says: a recording another
    session has taken up since it was shown stays. {"count", "bytes": recordings removed, "failed": [why, ...]}.
    Raises Busy, with nothing removed."""
    done, failed = {"count": 0, "bytes": 0}, []

    def remove(path: Path) -> bool:
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError as e:
            failed.append(str(e))
            return False

    with only_us(shown["locks"]):
        now = again()
        removed = set()
        for key in shown["keys"] & now["keys"]:
            path = paths.cache_dir("audio") / f"{key}.wav"
            size = path.stat().st_size if path.exists() else 0
            if remove(path):
                removed.add(key)
                done["count"] += 1
                done["bytes"] += size
        for path in shown["texts"] & now["texts"]:
            remove(path)
        going = shown["sessions"] & now["sessions"] if not failed else set()  # what couldn't go stays listed
        folder = paths.sessions_dir()
        for index in folder.glob(f"*{INDEX}"):
            session = index.name.removesuffix(INDEX)
            entries = read_lines(index)
            if session in going:
                remove(index)
            elif any(r.get("key") in removed for r in entries):
                rewritten(index, [r for r in entries if r.get("key") not in removed])
        for session in going:
            record = folder / f"{session}.jsonl"
            if shown["records"]:
                remove(record)
            elif record.exists():  # it stays: only its last line per turn
                rewritten(record, list({r["turn"]: r for r in read_lines(record) if "turn" in r}.values()))
    return {**done, "failed": failed}
