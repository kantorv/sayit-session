"""The terminal player: a session's lines as a playlist (copied from Sayit's player, its backend now in-process).

    space / k   pause, resume                 ↑ ↓        previous / next line
    ← →         previous / next sentence      n p        next / previous turn
    + −         faster / slower (0.1×)
    j l         10 s back / forward           PgUp PgDn  this line from its start / skip the rest of it
    r 0         this line from the start      Home End   the start / the end (wait for new turns)
    y           your message again            s          your message slower
    t           the Teacher again             w          words lit as they're said, on / off
                                              q Esc      quit

The audio command (pw-play, paplay or aplay) can't pause or seek, so pausing remembers the position and resuming
plays the rest of the WAV from there (written to a temporary file), as sayit's player does. A speed change voices the
line again at that speed (cached) and carries on from the same point; the speed stays for what plays
next. Standard library only.
"""
from __future__ import annotations

import os
import queue
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Callable

SKIP = 10.0
SPEEDS = (0.5, 2.0)


class Keys:
    """Single keys from the terminal (cbreak), arrows and the like decoded; nothing when stdin isn't a terminal."""
    CSI = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end", "1~": "home", "7~": "home",
           "4~": "end", "8~": "end", "5~": "pageup", "6~": "pagedown"}

    def __init__(self):
        self.on = sys.stdin.isatty()
        if self.on:
            import termios
            import tty
            self.fd, self.saved = sys.stdin.fileno(), termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(self.fd)

    def read(self, timeout: float) -> list[str]:
        if not self.on:
            time.sleep(timeout)
            return []
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        if not ready:
            return []
        return decode(os.read(self.fd, 64).decode(errors="ignore"))

    def restore(self):
        if self.on:
            import termios
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)


def decode(data: str) -> list[str]:
    """Terminal input as key names: "left", "pageup", "space", "q", ... (Esc alone is "q")."""
    keys, i = [], 0
    while i < len(data):
        if data[i] == "\x1b" and data[i + 1:i + 2] in ("[", "O") and i + 2 < len(data):
            j = i + 2
            while j < len(data) - 1 and (data[j].isdigit() or data[j] == ";"):
                j += 1
            keys.append(Keys.CSI.get(data[i + 2:j + 1], ""))
            i = j + 1
        elif data[i] == "\x1b":
            keys.append("q")
            i += 1
        else:
            keys.append("space" if data[i] == " " else data[i].lower())
            i += 1
    return [k for k in keys if k]


def wav_length(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / w.getframerate()
    except (wave.Error, OSError, EOFError):
        return 0.0


PLAYERS = ("pw-play", "paplay", "aplay")  # the audio commands known, in the order tried when nothing decides


def pactl_info() -> dict[str, str]:
    """`pactl info` as a dict ("Server Name", "Default Sink", …); empty without pactl or a server answering."""
    if not shutil.which("pactl"):
        return {}
    try:
        out = subprocess.run(["pactl", "info"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    pairs = (line.split(":", 1) for line in out.splitlines() if ":" in line)
    return {k.strip(): v.strip() for k, v in pairs}


def sound_server() -> str:
    """What `pactl info` calls the sound server ("PulseAudio (on PipeWire 1.0.5)", "pulseaudio"), or "" without one."""
    return pactl_info().get("Server Name", "")


def automatic_command(server: str | None = None) -> str:
    """The audio command for this sound server: pw-play where PipeWire runs the sound, paplay where plain PulseAudio
    does (there pw-play plays into a PipeWire with no outputs: silence, and no error), else aplay."""
    server = sound_server() if server is None else server
    plain_pulse = bool(server) and "pipewire" not in server.lower()
    if plain_pulse and shutil.which("paplay"):
        return "paplay"
    return "pw-play" if shutil.which("pw-play") else "aplay"


def audio_command(server: str | None = None, saved: str = "") -> str:
    """The command that plays a WAV: SAYIT_SESSION_PLAYER, else `saved` (the setting player.audio), else
    automatic_command."""
    return os.environ.get("SAYIT_SESSION_PLAYER") or saved or automatic_command(server)


def audio_argv(command: str, wav: Path | str) -> list[str]:
    """The command line that plays one file: the command (it may carry options: "paplay --device=x") and the file."""
    return [*shlex.split(command), str(wav)]


def audio_candidates(server: str | None = None, saved: str = "") -> list[str]:
    """What the sound check tries, best first: the command in use, then the other installed players."""
    first = audio_command(server, saved)
    return [first] + [p for p in PLAYERS if p != first and shutil.which(p)]


class Playback:
    """One recording at a time, with pause and seek: the audio process is restarted from the position."""

    def __init__(self, fetch: Callable[[str], Path], command: str | None = None):
        self.cmd = command or audio_command()
        self.fetch = fetch
        self.dir = Path(tempfile.mkdtemp(prefix="sayit-session-"))
        self.proc: subprocess.Popen | None = None
        self.path: Path | None = None
        self.key = ""
        self.duration = self.offset = self.started = 0.0
        self.paused = False

    def load(self, key: str, at: float = 0.0, play: bool = True):
        self.halt()
        self.key, self.path = key, self.fetch(key)
        self.duration = wav_length(self.path)
        self.offset, self.paused = at, True
        if play:
            self.play(at)

    def play(self, at: float = 0.0):
        self.halt()
        if self.path is None:
            return
        try:
            os.utime(self.path)  # last heard now: what a cleanup by age goes by (STORAGE-MODEL.md §7)
        except OSError:
            pass  # only the time is lost
        at = max(0.0, min(at, self.duration))
        path = self.path
        if at > 0.05:
            path = self.dir / "rest.wav"
            with wave.open(str(self.path)) as src, wave.open(str(path), "wb") as dst:
                dst.setparams(src.getparams())
                src.setpos(min(int(at * src.getframerate()), src.getnframes()))
                dst.writeframes(src.readframes(src.getnframes()))
        self.proc = subprocess.Popen(audio_argv(self.cmd, path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.offset, self.started, self.paused = at, time.monotonic(), False

    def position(self) -> float:
        if self.paused or self.proc is None:
            return self.offset
        return min(self.duration, self.offset + time.monotonic() - self.started)

    def toggle(self):
        if self.path is None:
            return
        if self.paused:
            self.play(0.0 if self.offset >= self.duration - 0.05 else self.offset)
        else:
            self.offset = self.position()
            self.halt()
            self.paused = True

    def seek(self, delta: float):
        if self.path is None:
            return
        at = max(0.0, min(self.position() + delta, self.duration))
        if self.paused:
            self.offset = at
        else:
            self.play(at)

    def finished(self) -> bool:
        """It played to the end (not paused, not stopped)."""
        return self.path is not None and not self.paused and self.proc is not None and self.proc.poll() is not None

    def busy(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def halt(self):
        if self.busy():
            self.proc.terminate()
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def unload(self):
        self.halt()
        self.path, self.key, self.duration, self.offset, self.paused = None, "", 0.0, 0.0, False

    def close(self):
        self.unload()
        shutil.rmtree(self.dir, ignore_errors=True)


def estimate(text: str, duration: float) -> list[dict]:
    """Word times guessed from the text, until the aligner's arrive: longer words take longer, and punctuation adds
    a pause. Each: {"word", "start", "end"}."""
    words = text.split()
    weights = [len(w) + 1 + (3 if w[-1:] in ".!?" else 1 if w[-1:] in ",;:" else 0) for w in words]
    total, t, out = sum(weights) or 1, 0.0, []
    for w, weight in zip(words, weights):
        length = duration * weight / total
        out.append({"word": w, "start": round(t, 3), "end": round(t + length, 3)})
        t += length
    return out


def word_at(words: list[dict], position: float, lead: float = 0.05) -> int:
    """The index of the word being said at `position` (-1 before the first)."""
    current = -1
    for i, w in enumerate(words):
        if w["start"] <= position + lead:
            current = i
        else:
            break
    return current


def ticker(words: list[str], current: int, width: int, style: Callable[[str, str], str]) -> str:
    """The line of text with the word being said lit (style 'now'), what's been said dimmed ('said'), the rest plain
    ('next'); scrolled so the current word sits a third of the way in, cut to `width` characters."""
    if width < 8 or not words:
        return ""
    starts, pos = [], 0
    for w in words:
        starts.append(pos)
        pos += len(w) + 1
    text_len = pos - 1
    anchor = starts[current] if current >= 0 else 0
    left = max(0, min(anchor - width // 3, text_len - width))
    left = 0 if text_len <= width else left
    out, used = [], 0
    if left > 0:
        out.append(style("…", "said"))
        used, left = 1, left + 1
    for i, w in enumerate(words):
        a, b = starts[i], starts[i] + len(w)
        if b <= left:
            continue
        piece = w[max(0, left - a):]
        room = width - used - (1 if out and used else 0)
        if room <= 0:
            break
        if used:
            out.append(" ")
            used += 1
        if len(piece) > room:
            piece = piece[:max(0, room - 1)] + "…"
        out.append(style(piece, "now" if i == current else "said" if i < current else "next"))
        used += len(piece)
    return "".join(out)


def clock(seconds: float) -> str:
    seconds = max(0, int(seconds + 0.5))
    return f"{seconds // 60}:{seconds % 60:02d}"


class Banner:
    """Lines pinned at the top of the terminal: what's below scrolls in a region under them, so
    the player's lines and bar work as in sayit play. Redrawn in place; set again after a resize."""

    def __init__(self, out=None):
        self.out = out or sys.stdout
        self.height = 0
        self.lines: list[str] = []
        self.rows = 0

    def pin(self, lines: list[str]):
        self.lines, self.height = lines, len(lines)
        self.rows = shutil.get_terminal_size((100, 30)).lines
        w = self.out.write
        w("\033[2J\033[H")                        # a clean screen: the banner on top
        for i, line in enumerate(lines):
            w(f"\033[{i + 1};1H\033[K{line}")
        w(f"\033[{self.height + 1};{self.rows}r")  # what's below scrolls under it
        w(f"\033[{self.rows};1H")
        self.out.flush()

    def update(self, lines: list[str]):
        """Redraw the banner, the cursor (and the player's bar) left where they are."""
        if len(lines) != self.height or shutil.get_terminal_size((100, 30)).lines != self.rows:
            return self.pin(lines)
        if lines == self.lines:
            return
        self.lines = lines
        w = self.out.write
        w("\0337")
        for i, line in enumerate(lines):
            w(f"\033[{i + 1};1H\033[K{line}")
        w("\0338")
        self.out.flush()

    def unpin(self):
        if self.height:
            self.out.write(f"\033[r\033[{shutil.get_terminal_size((100, 30)).lines};1H\n")
            self.out.flush()
            self.height = 0


class Deck:
    """A session's lines as a playlist. Live: starts at the end and plays new turns as they come; the history is
    there to go back to. The backend (core.Reader) voices a line (`voice(seg, speed=None)`) and says where a
    recording is (`audio_path(key)`); a line whose audio is "silent" (a Teacher with nothing to say) is skipped."""

    @staticmethod
    def label(seg: dict) -> str:
        return seg.get("label") or seg["speaker"].capitalize()

    def __init__(self, backend, show_turn: Callable[[dict], None], paint: Callable[[str, str], str], *,
                 live: bool, speakers: set | None = None, slow: float = 0.75, keys=None, status: bool | None = None,
                 max_plays: int | None = None, quit_at_end: bool = False, audio: str | None = None):
        self.backend, self.show_turn, self.paint = backend, show_turn, paint
        self.live, self.speakers, self.slow = live, speakers, slow
        self.keys = keys if keys is not None else Keys()
        self.status_on = self.keys.on and sys.stdout.isatty() if status is None else status
        self.color = paint("x", "dim") != "x"
        self.max_plays, self.quit_at_end = max_plays, quit_at_end
        self.audio = Playback(self.fetch, audio)  # audio: the command that plays sound (the app decides)
        self.turns: list[dict] = []
        self.items: list[tuple[int, dict]] = []  # (turn index, segment), in playing order
        self.cur: int | None = None   # the item loaded (playing or paused)
        self.part = 0                 # a live long line: how many of its parts have been started
        self.at_end = live            # past the last item: live, new turns play as they arrive
        self.tempo = 1.0
        self.step = 1                 # the way we're moving through the lines (-1: going back)
        self.enabled = True           # this client holds the player
        self.off_note = "showing only"  # said in the bar while it doesn't
        self.hint = "space ⏯ ↑↓ line ←→ sentence n/p turn +− speed w words y s t q"  # the keys, in the bar when there's room
        self.plays = 0
        self.shown: int | None = None
        self.extra: list[str] = []    # recordings to play before going on (y, s, t)
        self.variants: dict[tuple[str, float], dict] = {}  # (segment id, tempo) -> audio info
        self.lock = threading.Lock()
        self.wanted = 0               # where the prefetcher looks
        self.stop = threading.Event()
        self.status_len = 0
        self.resume: tuple[str, float] | None = None  # the line a y / s / t interrupted, and where
        self.words_on = True                # the ticker: the word being said, lit (w toggles it)
        # Voicing can take seconds (a long line, another speed): it runs as a job on a worker thread, so keys and the
        # screen stay alive; the main loop applies a job's result when it's done, if it still applies.
        self.jobs: queue.Queue = queue.Queue()
        self.job: dict | None = None        # the line to load, or the speed to switch to (only the latest counts)
        self.extra_jobs: list[dict] = []    # y / s / t: recordings to play before going on
        threading.Thread(target=self.worker, daemon=True).start()

    # what's in the playlist
    def load_turns(self, turns: list[dict], start: int | None = None):
        self.turns = turns
        self.items = [(ti, seg) for ti, t in enumerate(turns) for seg in t["segments"]
                      if not self.speakers or seg["speaker"] in self.speakers]
        self.audio.unload()
        self.cur, self.part, self.shown = None, 0, None
        if start is None:
            self.at_end = True
        else:
            self.at_end = False
            self.go(start)

    def add_turn(self, turn: dict):
        self.turns.append(turn)
        ti = len(self.turns) - 1
        new = [(ti, seg) for seg in turn["segments"] if not self.speakers or seg["speaker"] in self.speakers]
        first = len(self.items)
        self.items += new
        if self.at_end and new:  # waiting at the end: play it now
            self.at_end = False
            self.go(first)
        elif new:
            self.say(f"a new turn arrived ({len(self.turns)}); End plays from there")

    def segment(self, seg_id: str) -> dict | None:
        return next((seg for _, seg in self.items if seg["id"] == seg_id), None)

    # audio
    def fetch(self, key: str) -> Path:
        return self.backend.audio_path(key)

    def ready(self, seg: dict, tempo: float | None = None) -> dict | None:
        """The segment's recording at a tempo, voicing it if needed (blocking); None if it can't be voiced."""
        tempo = self.tempo if tempo is None else tempo
        with self.lock:
            base = seg.get("audio") or {}
            got = self.variants.get((seg["id"], tempo))
        if got:
            return got
        try:
            if base.get("status") != "ready":
                base = self.backend.voice(seg)  # prepares the line first (the rewrite, the Teacher)
            if base.get("status") == "silent":
                return {"silent": True}
            got = base if abs(tempo - 1.0) < 1e-6 else self.backend.voice(
                seg, speed=round(base.get("speed", 1.0) * tempo, 2))
        except Exception as e:  # why it couldn't be voiced (the engine down, a model failing)
            self.say(f"! {self.label(seg)} not voiced: {e}", "warn")
            return None
        with self.lock:
            self.variants[(seg["id"], tempo)] = got
        return got

    def worker(self):
        while True:
            job = self.jobs.get()
            if job is not self.job and job not in self.extra_jobs:
                continue  # superseded (the user moved on) before it started
            job["result"] = self.ready(job["seg"], job["tempo"])
            job["done"] = True

    def quick(self, seg: dict, tempo: float) -> dict | None:
        """The recording without waiting, when it's known already (voiced, or this tempo fetched before)."""
        with self.lock:
            if abs(tempo - 1.0) < 1e-6 and (seg.get("audio") or {}).get("status") == "ready":
                return seg["audio"]
            return self.variants.get((seg["id"], tempo))

    def request(self, kind: str, seg: dict, **kw) -> dict:
        job = {"kind": kind, "seg": seg, "tempo": kw.pop("tempo", self.tempo), "done": False, "result": None, **kw}
        if kind == "extra":
            self.extra_jobs.append(job)
        else:
            self.job = job
        self.jobs.put(job)
        return job

    def prefetch(self):
        """Voices the next two lines while one plays, at the current tempo."""
        while not self.stop.is_set():
            start = self.wanted
            for _, seg in self.items[start:start + 2]:
                if self.stop.is_set():
                    return
                info = seg.get("audio") or {}
                if info.get("status") in ("queued", "voicing", "failed", "silent") and abs(self.tempo - 1) < 1e-6:
                    continue  # the voicer is voicing it right now (or can't, or there's nothing to say)
                self.ready(seg)
            self.stop.wait(0.3)

    # moving around
    def go(self, n: int, at: float = 0.0, step: int = 1):
        """Load item n and play it (n past the end: wait there). `step`: the way we're moving (-1 going back), the
        way a line with nothing to say is skipped, so going back over it doesn't bounce forward again."""
        self.step = step
        self.extra.clear()
        self.job = None
        if n >= len(self.items):
            self.audio.unload()
            self.cur, self.at_end = None, True
            if self.quit_at_end:
                return
            self.say("the end" + (": new turns play as they arrive" if self.live else ""))
            return
        n = max(0, n)
        self.cur, self.part, self.at_end = n, 0, False
        self.wanted = n + 1
        ti, seg = self.items[n]
        if ti != self.shown:
            self.clear_status()
            if not self.live:
                print(self.paint(f"[turn {ti + 1}/{len(self.turns)}]", "dim"), end=" ")
            self.show_turn(self.turns[ti])
            self.shown = ti
        self.start_current(at)

    def start_current(self, at: float = 0.0):
        """Play the current line; a line the voicer is voicing right now: its parts as they come, or wait."""
        if not self.enabled:
            self.audio.unload()
            return
        ti, seg = self.items[self.cur]
        info = seg.get("audio") or {}
        if info.get("status") == "silent":
            return self.skip()
        parts = info.get("parts") or []
        if info.get("status") == "failed" and self.part >= len(parts):
            self.say(f"! {self.label(seg)} not voiced: {info.get('error', 'the engine failed')}", "warn")
            return self.go(self.cur + 1)
        started_in_parts = self.part > 0 and abs(self.tempo - 1) < 1e-6
        if started_in_parts and self.part >= (info.get("count") or len(parts)) and info.get("status") == "ready":
            return self.go(self.cur + 1)  # every part has played
        if started_in_parts or (info.get("status") in ("queued", "voicing") and abs(self.tempo - 1) < 1e-6):
            # a line the voicer is voicing (or one already started in parts): its parts, in order, as they come
            if self.part < len(parts):
                self.audio.load(parts[self.part]["key"])
                self.part += 1
                self.plays += 1
            else:
                self.audio.unload()
            return
        got = self.quick(seg, self.tempo)
        if got:
            self.audio.load(got["key"], at)
            self.plays += 1
        else:
            self.audio.unload()
            self.request("load", seg, n=self.cur, at=at)  # voiced on the worker; tick() starts it

    def skip(self):
        """Past the current line, the way we're moving; going back from the first line, forward again."""
        n = self.cur + self.step
        if n < 0:
            return self.go(self.cur + 1)
        self.go(n, step=self.step)

    def turn_start(self, step: int) -> int:
        here = self.items[self.cur][0] if self.cur is not None else len(self.turns)
        if step < 0 and self.cur is not None and self.audio.position() > 2.0 and self.items[self.cur][0] == here:
            step = 0  # p a few seconds into a turn: back to its start, as players do
        target = here + step
        return next((k for k, (t, _) in enumerate(self.items) if t >= max(target, 0)), len(self.items))

    def turn_index(self, ti: int) -> int:
        return next((k for k, (t, _) in enumerate(self.items) if t >= ti), len(self.items))

    def after_current(self):
        """The line ended: on to the next (a live long line: its next part, when there is one)."""
        if self.cur is None:
            return
        ti, seg = self.items[self.cur]
        info = seg.get("audio") or {}
        if self.live and self.part and info.get("parts"):
            count = info.get("count") or 0
            if self.part < len(info["parts"]):
                self.audio.load(info["parts"][self.part]["key"])
                self.part += 1
                return
            if self.part < count or info.get("status") not in ("ready", "failed"):
                self.audio.unload()  # the next part isn't voiced yet
                return
        self.go(self.cur + 1)

    def your_line(self, kind: str) -> dict | None:
        """This turn's line of a kind: you (your message: the corrected one when there's one to say), coach (the
        Teacher)."""
        ti = self.items[self.cur][0] if self.cur is not None else (self.items[-1][0] if self.items else None)
        if ti is None:
            return None
        found = [s for s in self.turns[ti]["segments"] if s.get("kind") == kind]
        said = [s for s in found if (s.get("audio") or {}).get("status") != "silent"]
        return (said or found or [None])[-1]

    def again(self, kind: str, tempo: float | None = None):
        seg = self.your_line(kind)
        if not seg:
            return self.say(f"no {'message of yours' if kind == 'you' else 'Teacher'} in this turn"
                            + (" (u turns yours on)" if kind == "you" else " (e turns the Teacher on)"))
        if (seg.get("audio") or {}).get("status") == "silent":
            return self.say("the Teacher had nothing to say about this one")
        got = self.quick(seg, self.tempo if tempo is None else tempo)
        if got:
            self.play_now(got["key"])
        else:
            self.request("extra", seg, tempo=self.tempo if tempo is None else tempo)

    def play_now(self, key: str):
        """y / s / t: play this recording now, then come back to the line it interrupted."""
        if self.audio.busy():
            self.audio.toggle()  # pause the line where it is
        self.extra.append(key)
        self.play_extra()

    def play_extra(self):
        key = self.extra.pop(0)
        resume = (self.audio.key, self.audio.position()) if self.audio.path is not None else None
        self.audio.load(key)
        self.plays += 1
        self.resume = resume

    def set_tempo(self, delta: float):
        new = round(min(max(self.tempo + delta, SPEEDS[0]), SPEEDS[1]), 1)
        if new == self.tempo:
            return
        self.tempo = new
        self.say(f"speed {new:.1f}×")
        if self.cur is None or self.audio.path is None:
            return
        _, seg = self.items[self.cur]
        got = self.quick(seg, new)
        if got:
            self.switch(got["key"])
        else:  # the line plays on at the old speed until the new one is voiced
            self.request("tempo", seg, n=self.cur, tempo=new)

    def switch(self, key: str):
        """The same line at another speed: carry on from the same point of the text."""
        fraction = self.audio.position() / self.audio.duration if self.audio.duration else 0.0
        was_paused = self.audio.paused
        self.audio.load(key, play=False)
        at = fraction * self.audio.duration
        if was_paused:
            self.audio.offset = at
        else:
            self.audio.play(at)

    def tick(self):
        """Apply finished jobs; go on when a line has played out."""
        job = self.job
        if job and job["done"]:
            self.job = None
            if job.get("n") == self.cur and self.cur is not None:
                if job["result"] is None or job["result"].get("silent"):
                    if job["kind"] == "load":
                        self.skip()  # said why (or nothing to say); on, the way we were moving
                elif job["kind"] == "load" and job["tempo"] == self.tempo:
                    self.audio.load(job["result"]["key"], job.get("at", 0.0), play=self.enabled)
                    self.plays += 1
                elif job["kind"] == "load":
                    self.start_current(job.get("at", 0.0))  # the speed changed meanwhile
                elif job["kind"] == "tempo" and job["tempo"] == self.tempo and self.audio.path is not None:
                    self.switch(job["result"]["key"])
        while self.extra_jobs and self.extra_jobs[0]["done"]:
            job = self.extra_jobs.pop(0)
            if job["result"] and job["result"].get("silent"):
                self.say("the Teacher had nothing to say about this one")
            elif job["result"]:
                self.play_now(job["result"]["key"])
        if self.audio.finished():
            if self.extra:
                self.play_extra()
            elif self.resume:  # back to the line a y / s / t interrupted
                key, at = self.resume
                self.resume = None
                self.audio.load(key, play=False)
                self.audio.offset = at
                self.audio.paused = True
                self.audio.toggle()
            else:
                self.after_current()
        elif self.cur is not None and self.audio.path is None and self.enabled and self.job is None:
            self.start_current()  # waiting for a line (or a part) the voicer is voicing

    def settle(self, timeout: float = 15.0) -> bool:
        """For tests: tick until no job is pending."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.tick()
            if self.job is None and not self.extra_jobs:
                return True
            time.sleep(0.02)
        return False

    def key(self, k: str):
        a = self.audio
        if k in ("space", "k"):
            state = self.line_state(self.cur) if self.cur is not None else ""
            if self.cur is None and self.at_end:
                self.say("nothing is playing: new replies play as they finish (↑ or Home goes back to the others)")
            elif state in ("preparing", "voicing"):
                self.say(f"this line is still being {'prepared by the model' if state == 'preparing' else 'voiced'}"
                         ": it plays as soon as it's ready")
            elif self.cur is None and not self.at_end and self.items:
                self.go(0)
            elif a.path is None and self.cur is not None:
                self.start_current()
            elif a.path is not None and a.paused and a.position() >= a.duration - 0.05 and self.cur is not None:
                self.go(self.cur + 1)
            else:
                a.toggle()
        elif k == "up":
            self.go(max((self.cur if self.cur is not None else len(self.items)) - 1, 0), step=-1)
        elif k == "down":
            if self.cur is not None:
                self.go(self.cur + 1)
        elif k == "left":
            self.sentence(-1)
        elif k == "right":
            self.sentence(+1)
        elif k == "p":
            self.go(self.turn_start(-1))
        elif k == "n":
            self.go(self.turn_start(+1))
        elif k == "home":
            self.go(0)
        elif k == "end":  # live: the end, where new turns play as they arrive; a replay: the last turn
            self.go(len(self.items) if self.live else self.turn_index(len(self.turns) - 1))
        elif k in ("pageup", "r", "0") and self.cur is not None:
            a.play(0.0)
        elif k == "pagedown" and self.cur is not None:
            self.go(self.cur + 1)
        elif k in ("+", "="):
            self.set_tempo(+0.1)
        elif k in ("-", "_"):
            self.set_tempo(-0.1)
        elif k == "j":
            a.seek(-SKIP)
        elif k == "l":
            a.seek(SKIP)
        elif k == "y":
            self.again("you")
        elif k == "s":
            self.again("you", round(self.tempo * self.slow, 2))
        elif k == "t":
            self.again("coach")
        elif k == "w":
            self.words_on = not self.words_on
            self.say("words lit as they're said" if self.words_on else "words not lit")

    # by sentences
    def sentence_starts(self) -> list[float]:
        """When each sentence of the recording playing starts (seconds), from its words' times."""
        a = self.audio
        words = estimate(self.text_of(a.key), a.duration) if a.key and a.duration else []
        starts = [w["start"] for i, w in enumerate(words)
                  if i == 0 or words[i - 1]["word"].rstrip("\"')]»”’").endswith((".", "!", "?", ":"))]
        return starts or [0.0]

    def sentence(self, step: int):
        """→ the next sentence (past the last one: on, as if the line had ended); ← the start of this sentence, or
        the one before when it has only just begun (at the first: the line before)."""
        a = self.audio
        if self.cur is None:
            if step < 0 and self.items:
                self.go(len(self.items) - 1, step=-1)
            return
        if a.path is None:  # still being voiced: by lines
            return self.go(self.cur + 1) if step > 0 else self.go(max(self.cur - 1, 0), step=-1)
        pos, starts = a.position(), self.sentence_starts()
        here = max((k for k, t in enumerate(starts) if t <= pos + 0.05), default=0)
        if step > 0:
            if here + 1 < len(starts):
                return self.seek_to(starts[here + 1])
            a.halt()
            return self.after_current()
        if pos - starts[here] > 1.0:
            return self.seek_to(starts[here])
        if here > 0:
            return self.seek_to(starts[here - 1])
        self.go(max(self.cur - 1, 0), step=-1)

    def seek_to(self, at: float):
        a = self.audio
        if a.paused:
            a.offset = at
        else:
            a.play(at)

    # the words as they're said
    def text_of(self, key: str) -> str:
        """The text a recording says: a line's, one of its parts', or a line at another speed."""
        with self.lock:
            for (seg_id, _), info in self.variants.items():
                if info.get("key") == key:
                    seg = self.segment(seg_id)
                    if seg:
                        return seg["text"]
        for _, seg in self.items:
            info = seg.get("audio") or {}
            if info.get("key") == key:
                return seg["text"]
            for part in info.get("parts") or []:
                if part.get("key") == key:
                    return part.get("text", "")
        for t in self.turns:  # y / s / t can play a line of the turn that isn't in the playlist
            for seg in t["segments"]:
                if (seg.get("audio") or {}).get("key") == key:
                    return seg["text"]
        return ""

    def ticker_line(self, width: int) -> str:
        a = self.audio
        if not self.words_on or not a.key or not a.duration:
            return ""
        text = self.text_of(a.key)
        words = estimate(text, a.duration) if text else []
        if not words:
            return ""
        current = word_at(words, a.position())
        return ticker([w["word"] for w in words], current, width, self.style)

    def style(self, text: str, kind: str) -> str:
        if not self.color:
            return text
        return {"now": f"\033[1;4;33m{text}\033[0m", "said": f"\033[2m{text}\033[0m"}.get(kind, text)

    # the screen
    def say(self, text: str, style: str = "dim"):
        self.clear_status()
        print(self.paint(f"  {text}", style), flush=True)

    def clear_status(self):
        if self.status_on and self.status_len:
            sys.stdout.write("\r\033[K")
            self.status_len = 0

    # what a line is doing
    STATES = {"playing": ("▶", "playing"), "paused": ("❚❚", "paused"), "preparing": ("⋯", "preparing"),
              "voicing": ("◌", "voicing"), "waiting": ("○", "waiting"), "ready": ("●", "voiced"),
              "failed": ("✗", "failed"), "silent": ("–", "skipped"), "none": ("○", "not yet")}
    LEGEND = "● voiced · ○ not yet · ⋯ preparing · ◌ voicing · ▶ playing · ❚❚ paused · – nothing to say · ✗ failed"

    def line_state(self, n: int) -> str:
        """playing · paused (the line loaded) · preparing (the models) · voicing (the engine) · waiting · ready
        (voiced, not playing) · failed · silent (nothing to say) · none (nothing done yet)."""
        ti, seg = self.items[n]
        turn = self.turns[ti] if ti < len(self.turns) else {}
        status = (seg.get("audio") or {}).get("status")
        if n == self.cur and self.audio.path is not None:
            return "paused" if self.audio.paused else "playing" if self.audio.busy() else "ready"
        if turn.get("preparing"):
            return "preparing"
        if status in ("queued", "voicing") or (n == self.cur and self.job and self.job.get("n") == n):
            return "voicing"
        if status in ("ready", "failed", "silent"):
            return status
        return "waiting" if n == self.cur else "none"

    def status_line(self, width: int, note: str = "", words: bool = True) -> str:
        """The bar: what plays, where, the speed, and the words being said (or the keys, when nothing plays or
        `words` is False: the transcript view lights them in the line's own row)."""
        a = self.audio
        if self.cur is None:
            line = "■ the end · new turns play as they arrive" if self.at_end and self.live else "■"
        else:
            ti, seg = self.items[self.cur]
            mark, word = self.STATES[self.line_state(self.cur)]
            line = (f"{mark} {word.upper()} · turn {ti + 1}/{len(self.turns)} · {self.label(seg)}" +
                    (f" · {clock(a.position())}/{clock(a.duration)}" if a.path is not None else ""))
        if not note and self.job and self.job["kind"] == "tempo":
            note = f"voicing at {self.job['tempo']:.1f}×…"
        line += f" · {self.tempo:.1f}×" + (f" · {note}" if note else "") + ("" if self.enabled else f" · {self.off_note}")
        said = self.ticker_line(width - len(line) - 3) if self.cur is not None and words else ""
        if said:
            return self.paint(line, "dim") + self.paint(" │ ", "dim") + said
        line += "   " + self.hint
        return self.paint(line[:width], "dim")

    def draw(self, note: str = ""):
        if not self.status_on:
            return
        width = shutil.get_terminal_size((100, 20)).columns - 1
        sys.stdout.write("\r\033[K" + self.status_line(width, note))
        sys.stdout.flush()
        self.status_len = width

    # the loop
    def run(self, events=None, on_event: Callable[[dict], None] | None = None,
            on_key: Callable[[str], bool] | None = None):
        """Plays until q, Ctrl-C, or (quit_at_end) the end. `events`: a queue of the reader's events (live). `on_key`:
        sees each key first; True when it took the key (the view's switches, and q)."""
        threading.Thread(target=self.prefetch, daemon=True).start()
        try:
            while True:
                for k in self.keys.read(0.1):
                    if on_key is not None and on_key(k):
                        continue
                    if k == "q":
                        return
                    self.key(k)
                while events is not None and not events.empty():
                    e = events.get()
                    if on_event:
                        on_event(e)
                    if e.get("type") == "_quit":
                        return
                if self.max_plays and self.plays >= self.max_plays and not self.audio.busy():
                    return
                self.tick()
                if self.quit_at_end and self.at_end and self.cur is None:
                    self.clear_status()
                    print(self.paint(f"— the end ({len(self.turns)} turns)", "dim"), flush=True)
                    return
                self.draw()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop.set()
            self.clear_status()
            self.keys.restore()
            self.audio.close()
