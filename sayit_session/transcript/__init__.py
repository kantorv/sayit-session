"""Claude Code sessions: find them, read their turns, follow new ones as they finish.

The transcript format is undocumented and changes between Claude Code versions; that knowledge stays in
last_message.py, reached only from here. A turn record is:

    {"id": the reply's transcript entry, "text": the reply as written, "said": your own words (cleaned; "" when
     what started the turn wasn't you), "event": what the system said instead (a background agent finishing, a
     subagent reporting back, the session going on by itself) or "", "time": ISO time, "session": session id}
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

from .. import paths
from . import last_message


class SourceError(Exception):
    pass


def session_info(path: Path) -> dict:
    """id, folder, title and last activity of a transcript, read cheaply (no full parse)."""
    info = {"id": path.stem, "cwd": "", "title": "", "modified": path.stat().st_mtime, "path": str(path)}
    with path.open(errors="replace") as f:
        for line in f:
            if not info["cwd"] and '"cwd"' in line:
                try:
                    info["cwd"] = json.loads(line).get("cwd") or ""
                except ValueError:
                    pass
            if '"ai-title"' in line:
                try:
                    info["title"] = json.loads(line).get("aiTitle") or info["title"]
                except ValueError:
                    pass
    return info


def slug(cwd: str | Path) -> str:
    """Claude Code's folder name for a working directory's sessions."""
    return str(cwd).replace("/", "-").replace(".", "-")


def list_sessions(limit: int = 15, cwd: str | Path | None = None) -> list[dict]:
    """The most recently active sessions, newest first; only those started in `cwd` when it's given."""
    pattern = f"{slug(cwd)}/*.jsonl" if cwd else "*/*.jsonl"
    found = []
    for p in paths.projects_dir().glob(pattern):
        try:
            found.append((p.stat().st_mtime, p))
        except OSError:  # removed while we looked
            pass
    found.sort(key=lambda x: x[0], reverse=True)
    return [session_info(p) for _, p in found[:limit]]


def transcripts() -> dict[str, Path]:
    """Every session's transcript, by its id."""
    return {p.stem: p for p in paths.projects_dir().glob("*/*.jsonl")}


def find_transcript(session: str) -> Path:
    """A full session id or a unique prefix of one, in any project."""
    hits = list(paths.projects_dir().glob(f"*/{session}*.jsonl")) if session else []
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise SourceError(f"no session {session!r} under {paths.projects_dir()}")
    raise SourceError(f"{session!r} matches {len(hits)} sessions; give more of the id")


def record(rec: dict, session: str) -> dict:
    prompt, origin = rec.get("prompt") or "", rec.get("prompt_origin") or "human"
    if origin == "human":
        said, event = last_message.clean_prompt(prompt) or "", ""
    else:  # Claude Code writes events as user entries: they're not your words
        said = ""
        got = last_message.event_text(origin, prompt)
        event = got[0].split("\n\n")[0] if got else f"The system: {origin}."
    return {"id": rec.get("id") or "", "text": rec.get("text") or "", "said": said, "event": event,
            "time": rec.get("time") or "", "session": session}


class Transcript:
    """One session: its turns so far, then each new one as it finishes (on a thread of its own)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.session = self.path.stem
        self.stopped = threading.Event()

    def history(self) -> list[dict]:
        return [record(r, self.session) for r in last_message.conversation(self.path, False)
                if r.get("kind") == "answer" and r.get("speaker") == "assistant"]

    def start(self, on_turn: Callable[[dict], None], on_error: Callable[[str], None] = lambda e: None,
              poll: float = 0.3, settle: float = 1.5) -> threading.Thread:
        """Follows from the file's end now; each finished turn goes to on_turn until stop()."""
        def run():
            try:
                for r in last_message.follow(self.path, False, settle=settle, poll=poll):
                    if self.stopped.is_set():
                        return
                    on_turn(record(r, self.session))
            except Exception as e:  # the follower must say why it stopped
                if not self.stopped.is_set():
                    on_error(f"following {self.session[:8]} stopped: {e}")
        t = threading.Thread(target=run, name=f"follow-{self.session[:8]}", daemon=True)
        t.start()
        time.sleep(0)  # let it open the file
        return t

    def stop(self):
        """Nothing more goes to on_turn; the thread itself ends at its next turn (it's a daemon either way)."""
        self.stopped.set()
