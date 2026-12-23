"""The reader: a session's turns as lines to say, prepared by the models and voiced by the engine.

A turn is one reply and the message it answers:

    {"id", "time", "said", "session", "warnings": [...], "verdict": the Teacher's or None,
     "segments": [you?, teacher?, corrected?, reader]}

You is your message as you wrote it; Corrected (when both You and the Teacher are on) the Teacher's corrected version,
in your voice, silent when there was nothing to correct.

and a segment {"id", "speaker", "kind" (coach · you · lead), "label", "text", "audio"}. The segments a turn has are
fixed when it's made (the switches then); their text is filled when the turn is *prepared*: the Teacher's verdict and
the reply's rewrite, asked side by side. A Teacher with nothing to say leaves its segment silent (audio status
"silent": skipped). A new turn is prepared before it's announced, then voiced in order (a long line first sentence
first, so it plays sooner); a turn from the history is prepared and voiced when the player gets to it.

Segment audio: {"status": none · queued · voicing · ready · failed · silent, "key", "duration_s", "speed",
"parts", "count", "error"}; the recordings are <cache>/audio/<key>.wav.

What a turn's preparing found is kept per session (`SessionStore`, <data>/sessions/<id>.jsonl): the rewrite (with
the model and verbosity it was made with) and the Teacher's verdict (with its model and verbosity). Attaching again restores them,
in order (so the Teacher's memory of your mistakes is rebuilt too), without asking a model; a line whose recording
is in the cache shows as voiced. Which recordings are the session's is kept beside it (storage.AudioIndex): each one
made, or found in the cache, for one of its lines.
"""
from __future__ import annotations

import hashlib
import json
import queue
import re
import threading
import time
from pathlib import Path
from typing import Callable

from . import ear, paths, storage, teacher, transcript, tts

PARTS_FROM = 160   # characters: a longer line is voiced in parts, so its first sentence can play sooner
PART_SIZE = 300    # characters per part after the first
PART_PAUSE = 0.25  # seconds between parts in the joined recording
LABELS = {"you": "You", "teacher": "Teacher", "corrected": "Corrected", "reader": "Reader"}
KINDS = {"you": "you", "teacher": "coach", "corrected": "you", "reader": "lead"}
VOICE = {"corrected": "you"}  # whose voice a line is said in, when not its own


def parts_of(text: str) -> list[str]:
    """The first sentence on its own (it plays while the rest is voiced), then the rest packed into parts."""
    if len(text) < PARTS_FROM:
        return [text]
    sentences = [s for p in text.split("\n\n") for s in re.split(r"(?<=[.!?])\s+", p.strip()) if s]
    if len(sentences) < 2:
        return [text]
    parts, cur = [sentences[0]], ""
    for s in sentences[1:]:
        if cur and len(cur) + 1 + len(s) > PART_SIZE:
            parts.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        parts.append(cur)
    return parts


def audio_key(text: str, spec: tts.Spec) -> str:
    """A recording's name: the engine, the voice, the speed and the words (kokoro's are named as before SES-31)."""
    return hashlib.sha256(f"{spec.engine}\0{spec.voice}\0{spec.speed:g}\0{text}".encode()).hexdigest()[:20]


class SessionStore:
    """One session's prepared turns, one JSON line each ({"turn", "rewrite"?, "verdict"?, "teacher_model"?}); the
    last line for a turn wins."""

    def __init__(self, session: str):
        self.path = paths.sessions_dir() / f"{session}.jsonl"
        self.lock = threading.Lock()

    def load(self) -> dict[str, dict]:
        kept: dict[str, dict] = {}
        try:
            lines = self.path.read_text().splitlines()
        except OSError:
            return kept
        for line in lines:
            try:
                rec = json.loads(line)
                kept[rec["turn"]] = rec
            except (ValueError, KeyError, TypeError):
                continue  # a line cut short by a crash
        return kept

    def save(self, turn: str, record: dict):
        with self.lock, self.path.open("a") as f:
            f.write(json.dumps({"turn": turn, **record}, ensure_ascii=False) + "\n")


class Reader:
    def __init__(self, values: dict, engine, publish: Callable[[dict], object] = lambda e: None,
                 rewrite: Callable[..., str] = ear.rewrite, check: Callable[..., dict] = teacher.check):
        self.values, self.engine, self.publish = values, engine, publish
        self.rewrite, self.check = rewrite, check
        self.you_on = bool(values["roles"]["you"])
        self.teacher_on = bool(values["roles"]["teacher"])
        self.lock = threading.RLock()
        self.turns: list[dict] = []
        self.session: dict | None = None
        self.source: transcript.Transcript | None = None
        self.store: SessionStore | None = None
        self.indexes: dict[str, storage.AudioIndex] = {}  # by session: a line of one we've left may still be voicing
        self.held: list = []  # the locks that keep a clean off what's being played (storage.hold)
        self.seen: list[str] = []      # the mistake types made in this session (the Teacher's repeats)
        self.since_upgrade = 99        # messages since the Teacher last offered an upgrade
        self.key_locks: dict[str, threading.Lock] = {}
        self.audio_dir = paths.cache_dir("audio")
        self.q: queue.Queue = queue.Queue()
        threading.Thread(target=self._voicer, name="voicer", daemon=True).start()

    def verbosity(self, role: str) -> int:
        """How much a role says, 0 to 3 (SES-28)."""
        return int(self.values.get("verbosity", {}).get(role, 2))

    # voices
    def spec(self, speaker: str) -> tts.Spec:
        return tts.parse_spec(self.values["voices"][VOICE.get(speaker, speaker)])

    def audio_path(self, key: str) -> Path:
        return self.audio_dir / f"{key}.wav"

    # the session
    def attach(self, path: Path, follow: bool = True) -> list[dict]:
        """Follow this session: its history as turns (not prepared yet), then each new turn as it finishes."""
        self.detach()
        src = transcript.Transcript(path)
        info = transcript.session_info(src.path)
        self.held = storage.hold(src.session)
        store = SessionStore(src.session)
        kept = store.load()
        with self.lock:
            self.session, self.source, self.store = info, src, store
            self.indexes[src.session] = storage.AudioIndex(src.session)  # read again: it may have been cleaned
            self.seen, self.since_upgrade = [], 99
            self.turns = [self.make_turn(r) for r in src.history()]
            for turn in self.turns:  # in order: the Teacher's memory of your mistakes is rebuilt as it was
                self.restore(turn, kept.get(turn["id"]))
        if follow:
            src.start(self.on_record, lambda e: self.publish({"type": "error", "message": e}))
        return list(self.turns)

    def detach(self):
        if self.source is not None:
            self.source.stop()
        self.source = None
        while self.held:
            self.held.pop().close()

    def make_turn(self, rec: dict) -> dict:
        said = rec.get("said") or ""
        you, teach = self.you_on and bool(said), self.teacher_on and bool(said)
        who = (["you"] if you else []) + (["teacher"] if teach else []) + (["corrected"] if you and teach else []) + \
            ["reader"]
        segs = [{"id": f"{rec['id']}:{s}", "speaker": s, "kind": KINDS[s], "label": LABELS[s], "text": "",
                 "audio": {"status": "none"}} for s in who]
        reader = segs[-1]
        reader["written"] = rec.get("text") or ""
        reader["text"] = ear.speakable(reader["written"])  # until it's rewritten
        for seg in segs:
            if seg["speaker"] == "you":  # shown with [quote] and [code]; said without them
                seg["shown"] = ear.your_words(said)
                seg["text"] = ear.spoken(seg["shown"])
        return {"id": rec["id"], "time": rec.get("time") or "", "said": said, "event": rec.get("event") or "",
                "session": rec.get("session") or "",
                "segments": segs, "warnings": [], "verdict": None, "prepared": False, "lock": threading.Lock()}

    def on_record(self, rec: dict):
        src = self.source
        if src is None or rec["session"] != src.session:
            return  # a turn from a session we've left
        turn = self.make_turn(rec)
        self.publish({"type": "preparing", "turn": turn["id"]})
        self.prepare(turn)
        with self.lock:
            if self.source is not src:
                return
            self.turns.append(turn)
        self.submit(turn)
        self.publish({"type": "turn", "turn": turn})

    # what was done before (SessionStore)
    def restore(self, turn: dict, rec: dict | None):
        """A turn as it was prepared before, where the settings still match; its lines already voiced, as voiced."""
        segs = {s["speaker"]: s for s in turn["segments"]}
        read = self.values["read"]
        rw = (rec or {}).get("rewrite")
        if rw and rw.get("model") == read["model"] and rw.get("verbosity") == self.verbosity("reader"):
            segs["reader"]["text"], segs["reader"]["rewritten"] = rw["text"], True
        v = (rec or {}).get("verdict")
        if "teacher" in segs and v and rec.get("teacher_model") == self.values["teacher"]["model"] \
                and rec.get("teacher_verbosity") == self.verbosity("teacher"):
            self.apply(turn, segs, v)
        turn["prepared"] = self.is_prepared(turn, segs)
        for seg in turn["segments"]:
            if seg["audio"].get("status") == "silent" or not seg["text"].strip():
                continue
            if seg["speaker"] == "reader" and not seg.get("rewritten") and read["model"] != "none":
                continue  # not the text it'll be said with
            if seg["speaker"] in ("teacher", "corrected") and not turn["verdict"]:
                continue
            p = self.audio_path(key := audio_key(seg["text"], self.spec(seg["speaker"])))
            if p.exists() and p.stat().st_size > 0:
                seg["audio"] = {"status": "ready", "key": key, "speed": self.spec(seg["speaker"]).speed,
                                "duration_s": tts.wav_length(p.read_bytes())}
                self.list_recording(turn, seg, key, self.spec(seg["speaker"]), "whole")

    def is_prepared(self, turn: dict, segs: dict) -> bool:
        rewritten = segs["reader"].get("rewritten") or self.values["read"]["model"] == "none"
        return bool(rewritten) and ("teacher" not in segs or turn["verdict"] is not None)

    def remember(self, turn: dict, segs: dict):
        if self.store is None or turn.get("session") != (self.session or {}).get("id"):
            return
        read = self.values["read"]
        rec = {}
        if segs["reader"].get("rewritten"):
            rec["rewrite"] = {"model": read["model"], "verbosity": self.verbosity("reader"),
                              "text": segs["reader"]["text"]}
        if turn["verdict"] is not None:
            rec["verdict"] = {k: turn["verdict"][k] for k in ("level", "type", "teacher", "others", "corrected", "you",
                                                              "strayed") if k in turn["verdict"]}
            rec["teacher_model"] = self.values["teacher"]["model"]
            rec["teacher_verbosity"] = self.verbosity("teacher")
        if rec:
            self.store.save(turn["id"], rec)

    # preparing: the Teacher's verdict and the rewrite, side by side
    def prepare(self, turn: dict):
        if turn["prepared"]:
            return
        turn["preparing"] = True  # shown: the models are working on this turn
        try:
            self._prepare(turn)
        finally:
            turn["preparing"] = False

    def _prepare(self, turn: dict):
        with turn["lock"]:
            if turn["prepared"]:
                return
            segs = {s["speaker"]: s for s in turn["segments"]}
            verdict: dict = {}
            t = None
            if "teacher" in segs and turn["verdict"] is None:  # not already restored
                t = threading.Thread(target=lambda: verdict.update(self.judge(turn)), daemon=True)
                t.start()
            reader = segs["reader"]
            read = self.values["read"]
            if not reader.get("rewritten"):
                try:
                    asked = turn["said"] or turn.get("event", "")  # what the reply answers: you, or an event
                    reader["text"] = self.rewrite(reader["written"], request=asked, verbosity=self.verbosity("reader"),
                                                  model=read["model"]) or reader["text"]
                    reader["rewritten"] = read["model"] != "none"
                except ear.ModelError as e:
                    turn["warnings"].append(f"the reply is read as written: {e}")
            if t is not None:
                t.join()
                self.apply(turn, segs, verdict)
            turn["prepared"] = True
            self.remember(turn, segs)

    def judge(self, turn: dict) -> dict:
        with self.lock:
            seen, since = list(self.seen), self.since_upgrade
        try:
            return self.check(turn["said"], seen=seen, since_upgrade=since, model=self.values["teacher"]["model"],
                              verbosity=self.verbosity("teacher"))
        except ear.ModelError as e:
            return {"error": str(e)}

    def apply(self, turn: dict, segs: dict, verdict: dict):
        coach, fixed = segs["teacher"], segs.get("corrected")
        if "error" in verdict:
            turn["warnings"].append(f"the Teacher couldn't judge this one: {verdict['error']}")
            for seg in (coach, fixed):
                if seg is not None:
                    seg["audio"] = {"status": "silent"}
            return
        turn["verdict"] = verdict
        with self.lock:
            if verdict["level"] > 0 and verdict["type"] and verdict["type"] not in self.seen:
                self.seen.append(verdict["type"])
            self.since_upgrade = 0 if verdict["type"] == "upgrade" else self.since_upgrade + 1
        if verdict.get("teacher"):
            coach["text"] = verdict["teacher"]
            coach["tag"] = f"{verdict['level']} · {verdict['type']}" if verdict["type"] else str(verdict["level"])
        else:
            coach["audio"] = {"status": "silent"}
        if fixed is not None:
            if verdict["level"] > 0 and not verdict.get("strayed") and ear.spoken(verdict["you"]):
                fixed["shown"], fixed["text"] = verdict["you"], ear.spoken(verdict["you"])
            else:
                fixed["audio"] = {"status": "silent"}
            if verdict.get("strayed"):
                turn["warnings"].append("the Teacher's corrected message strayed from yours: not said")

    # voicing
    def voice(self, seg: dict, speed: float | None = None) -> dict:
        """The line's recording (voiced now, or from the cache), at its voice's speed or `speed`. Prepares the turn
        first if needed. {"status": "silent"} for a Teacher with nothing to say. Raises tts.EngineError."""
        turn = self.turn_of(seg)
        if turn is not None:
            self.prepare(turn)
        if seg["audio"].get("status") == "silent" or not seg["text"].strip():
            seg["audio"] = {"status": "silent"}
            return seg["audio"]
        own = spec = self.spec(seg["speaker"])
        if speed is not None:
            spec = tts.Spec(spec.engine, spec.voice, round(speed, 2))
        if speed is None and seg["audio"].get("status") != "ready":
            seg["audio"] = {**seg["audio"], "status": "voicing"}  # shown: the engine is working on this line
        try:
            info = self.recording(seg["text"], spec)
        except Exception as e:
            if speed is None:
                seg["audio"] = {"status": "failed", "error": str(e)}
            raise
        if turn is not None:
            self.list_recording(turn, seg, info["key"], spec, "whole" if spec == own else "tempo")
        if speed is None:
            with self.lock:
                seg["audio"] = {**seg["audio"], **info}
        return info

    def list_recording(self, turn: dict, seg: dict, key: str, spec: tts.Spec, kind: str, of: str = ""):
        """This recording is the session's (storage.AudioIndex), made for it or found in the cache."""
        index = self.indexes.get(turn.get("session") or "")
        if index is None:
            return
        try:
            index.add(self.audio_path(key), turn["id"], seg["speaker"], f"{spec.engine}:{spec.voice}", spec.speed, kind,
                      of)
        except OSError:
            pass  # the recording is there and plays: unlisted, it's an orphan to a cleanup

    def recording(self, text: str, spec: tts.Spec) -> dict:
        key = audio_key(text, spec)
        with self.lock:
            lock = self.key_locks.setdefault(key, threading.Lock())
        with lock:  # the voicer and the player may want the same line at once: voiced once
            p = self.audio_path(key)
            if not (p.exists() and p.stat().st_size > 0):
                wav = self.engine.synthesize(text, spec)
                tmp = p.with_suffix(".part")
                tmp.write_bytes(wav)
                tmp.replace(p)
            return {"key": key, "status": "ready", "speed": spec.speed, "duration_s": tts.wav_length(p.read_bytes())}

    def submit(self, turn: dict):
        """A prepared new turn: its lines queued for voicing, in order."""
        for seg in turn["segments"]:
            if not seg["text"].strip():  # nothing to say (a message that was only a quote)
                seg["audio"] = {"status": "silent"}
            elif seg["audio"].get("status") != "silent":
                seg["audio"] = {"status": "queued"}
                self.q.put((turn, seg))

    def turn_of(self, seg: dict) -> dict | None:
        with self.lock:
            return next((t for t in reversed(self.turns) if seg in t["segments"]), None)

    def _voicer(self):
        while True:
            turn, seg = self.q.get()
            try:
                seg["audio"]["status"] = "voicing"
                spec = self.spec(seg["speaker"])
                parts = parts_of(seg["text"])
                key = audio_key(seg["text"], spec)
                if len(parts) == 1:
                    info = self.recording(seg["text"], spec)
                else:
                    done = []
                    for text in parts:
                        got = self.recording(text, spec)
                        self.list_recording(turn, seg, got["key"], spec, "part", of=key)
                        done.append({"key": got["key"], "duration_s": got["duration_s"], "text": text})
                        with self.lock:
                            seg["audio"]["parts"], seg["audio"]["count"] = list(done), len(parts)
                    p = self.audio_path(key)
                    if not p.exists():
                        wav = tts.join_wavs([self.audio_path(d["key"]).read_bytes() for d in done], PART_PAUSE)
                        p.with_suffix(".part").write_bytes(wav)
                        p.with_suffix(".part").replace(p)
                    info = {"key": key, "status": "ready", "speed": spec.speed,
                            "duration_s": tts.wav_length(p.read_bytes()), "parts": done, "count": len(parts)}
                self.list_recording(turn, seg, key, spec, "whole")
                with self.lock:
                    seg["audio"] = {**seg["audio"], **info}
            except Exception as e:  # a broken engine mustn't stop the voicer
                with self.lock:
                    seg["audio"] = {**seg["audio"], "status": "failed", "error": str(e)}
                self.publish({"type": "error", "message": f"{seg['label']} not voiced: {e}"})
            finally:
                self.q.task_done()

    def wait_idle(self, timeout: float = 10) -> bool:
        """For tests: True once everything queued has been voiced."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.q.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return False
