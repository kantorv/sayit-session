"""Choosing on a full screen, with keys: a list with one row in focus (`Menu`), the voices for each role
(`VoicePicker`, `sayit-session voices pick`, SES-36), and samples of a voice played while you choose (`Sampler`).

The pickers are state machines: keys in (`key`), lines out (`lines`), so the tests drive them without a terminal;
`show` puts one on the alternate screen and feeds it the terminal's keys until it's done.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable

from . import tts
from .player import Keys, audio_argv

Paint = Callable[[str, str], str]
ROLES = ("reader", "teacher", "you")
ABOUT = {"reader": "Claude's replies", "teacher": "the Teacher", "you": "your messages, and the corrected ones"}
SAMPLE = "This is {name}. You wrote: I have went to the store yesterday. Better: I went to the store yesterday."


class Menu:
    """Rows with one in focus: ↑ ↓, PgUp PgDn, Home End move it; `window` is the part that fits."""

    def __init__(self, count: int, focus: int = 0):
        self.count, self.focus, self.top = count, max(0, min(focus, count - 1)), 0

    def move(self, key: str, page: int = 10) -> bool:
        step = {"up": -1, "down": 1, "pageup": -page, "pagedown": page, "home": -self.count, "end": self.count}
        if key not in step or not self.count:
            return False
        self.focus = max(0, min(self.count - 1, self.focus + step[key]))
        return True

    def window(self, height: int) -> range:
        """The rows shown in `height` lines, scrolled just enough to keep the focus in them."""
        height = max(1, height)
        if self.focus < self.top:
            self.top = self.focus
        elif self.focus >= self.top + height:
            self.top = self.focus - height + 1
        self.top = max(0, min(self.top, max(0, self.count - height)))
        return range(self.top, min(self.count, self.top + height))


class Sampler:
    """A voice's sample, voiced and played in the background; another one (or stop) cuts it off. `state` says what
    it's doing, for the screen."""

    def __init__(self, engines: tts.Engines, command: str, text: str = SAMPLE):
        self.engines, self.command, self.text = engines, command, text
        self.folder = Path(tempfile.mkdtemp(prefix="sayit-session-samples-"))
        self.proc: subprocess.Popen | None = None
        self.state = ""
        self.lock = threading.Lock()
        self.turn = 0  # the newest request: an older one that finishes late doesn't play

    def play(self, spec: tts.Spec):
        self.stop()
        with self.lock:
            self.turn += 1
            turn = self.turn
            self.state = f"voicing {spec}…"
        threading.Thread(target=self._play, args=(spec, turn), daemon=True).start()

    def _play(self, spec: tts.Spec, turn: int):
        wav = self.folder / f"{spec.engine}_{spec.voice}_{spec.speed:g}.wav"
        try:
            if not wav.exists():
                wav.write_bytes(self.engines.synthesize(self.text.format(name=spec.voice.replace("_", " ")), spec))
        except tts.EngineError as e:
            with self.lock:
                if turn == self.turn:
                    self.state = f"! {e}"
            return
        with self.lock:
            if turn != self.turn:
                return
            self.proc = subprocess.Popen(audio_argv(self.command, wav), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.state = f"▶ {spec}"
            proc = self.proc
        proc.wait()
        with self.lock:
            if turn == self.turn and self.proc is proc:
                self.proc, self.state = None, ""

    def stop(self):
        with self.lock:
            self.turn += 1
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
            self.proc, self.state = None, ""

    def close(self):
        self.stop()
        shutil.rmtree(self.folder, ignore_errors=True)


class VoicePicker:
    """Each role's voice: the roles at the top (← → or Tab moves between them), the voices below (English first),
    p or space a sample, Enter chooses for the role in focus and goes to the next, s saves, q leaves without
    saving. `chosen` holds a voice per role; `done` is "save" or "quit" once it's over."""

    HELP = "↑ ↓ voice · ← → role · p sample · Enter choose · s save · q quit"

    def __init__(self, current: dict[str, tts.Spec], voices: list[dict], suggested: dict[str, tts.Spec],
                 sampler: Sampler | None = None):
        self.current, self.suggested, self.sampler = dict(current), suggested, sampler
        self.chosen = dict(current)
        self.voices = sorted(voices, key=lambda v: (not str(v.get("lang") or "").startswith("en"),
                                                    list(tts.KINDS).index(v["engine"]) if v["engine"] in tts.KINDS
                                                    else 99, v["id"]))
        self.roles = [r for r in ROLES if r in current]
        self.role = 0
        self.menus = {r: Menu(len(self.voices), self.index(current[r])) for r in self.roles}
        self.done = ""
        self.note = ""

    def index(self, spec: tts.Spec) -> int:
        return next((i for i, v in enumerate(self.voices) if (v["engine"], v["id"]) == (spec.engine, spec.voice)), 0)

    def focused(self) -> tts.Spec:
        """The voice in focus, at the speed the role has now."""
        role = self.roles[self.role]
        v = self.voices[self.menus[role].focus]
        return tts.Spec(v["engine"], v["id"], self.current[role].speed)

    def changes(self) -> dict[str, tts.Spec]:
        return {r: s for r, s in self.chosen.items() if s != self.current[r]}

    def key(self, k: str):
        role = self.roles[self.role]
        self.note = ""
        if self.menus[role].move(k):
            return
        if k in ("left", "right", "\t"):
            self.role = (self.role + (-1 if k == "left" else 1)) % len(self.roles)
        elif k in ("p", "space"):
            if self.sampler is not None:
                self.sampler.play(self.focused())
        elif k in ("\n", "\r"):
            self.chosen[role] = self.focused()
            if self.role == len(self.roles) - 1:
                self.finish("save")
            else:
                self.role += 1
        elif k == "s":
            self.finish("save")
        elif k == "q":
            self.finish("quit")

    def finish(self, how: str):
        self.done = how
        if self.sampler is not None:
            self.sampler.stop()

    def lines(self, width: int, height: int, paint: Paint) -> list[str]:
        out = [paint("Choose the voices", "bold") + paint(f"   {self.HELP}", "dim"), ""]
        for i, r in enumerate(self.roles):
            mark = "▸" if i == self.role else " "
            now, was = self.chosen[r], self.current[r]
            change = f"{was}  →  {now}" if now != was else f"{now}"
            line = f"{mark} {r:8} {change:48} {ABOUT[r]}"[:width]
            out.append(paint(line, "bold") if i == self.role else line)
        role = self.roles[self.role]
        state = self.note or (self.sampler.state if self.sampler else "")
        out += ["", paint(f"voices for the {role}" + (f"   {state}" if state else ""), "dim")]
        menu = self.menus[role]
        for i in menu.window(height - len(out)):
            v = self.voices[i]
            name = f"{v['engine']}:{v['id']}"
            tags = []
            if (v["engine"], v["id"]) == (self.chosen[role].engine, self.chosen[role].voice):
                tags.append("● chosen" if self.chosen[role] != self.current[role] else "● now")
            if (v["engine"], v["id"]) == (self.suggested[role].engine, self.suggested[role].voice):
                tags.append("★ suggested")
            about = v.get("about") or ""
            line = f"  {name:24} {v.get('lang') or '':6} {v.get('gender') or '':7} {' '.join(tags):22} {about}"
            line = line[:width]
            out.append(paint(line, "active") if i == menu.focus else line)
        return out


class Checklist:
    """Things to tick (init's engines, SES-35): ↑ ↓ move, space ticks, Enter goes on with what's ticked, q leaves.
    A row is {"name", "label", "size" (bytes it takes), "note", "ticked", "installed"}; the total of what's ticked
    and not installed is shown against `free`. `done` is "ok" or "quit" once it's over."""

    HELP = "↑ ↓ move · space tick · Enter install what's ticked · q quit"

    def __init__(self, title: str, rows: list[dict], free: int, human: Callable[[float], str]):
        self.title, self.rows, self.free, self.human = title, rows, free, human
        self.menu = Menu(len(rows))
        self.done = ""

    def chosen(self) -> list[str]:
        return [r["name"] for r in self.rows if r["ticked"]]

    def needed(self) -> int:
        return sum(r["size"] for r in self.rows if r["ticked"] and not r["installed"])

    def key(self, k: str):
        if self.menu.move(k):
            return
        if k == "space" and self.rows:
            row = self.rows[self.menu.focus]
            row["ticked"] = not row["ticked"]
        elif k in ("\n", "\r"):
            self.done = "ok"
        elif k == "q":
            self.done = "quit"

    def lines(self, width: int, height: int, paint: Paint) -> list[str]:
        out = [paint(self.title, "bold") + paint(f"   {self.HELP}", "dim"), ""]
        for i, r in enumerate(self.rows):
            box = "[x]" if r["ticked"] else "[ ]"
            what = ("✓ installed" + (" (ticked: set up again)" if r["ticked"] else "")) if r["installed"] \
                else r["note"]
            line = f" {box} {r['label']:62} {self.human(r['size']):>7}   {what}"[:width]
            out.append(paint(line, "active") if i == self.menu.focus else line)
        need = self.needed()
        out.append("")
        total = f"to install: {self.human(need)} on disk, {self.human(self.free)} free" if need else \
            "nothing new to install" + (" (Enter: go on to the voices)" if self.chosen() else "")
        out.append(paint(total, "warn") if need > self.free else paint(total, "dim"))
        return out[:height]


def show(picker, paint: Paint, keys: Keys | None = None):
    """The picker on the alternate screen, fed the terminal's keys, until it's done; drawn again 10 times a second
    (a sample's state changes on its own)."""
    keys = keys or Keys()
    out = sys.stdout
    shown: list[str] = []
    size = None
    out.write("\033[?1049h\033[?25l\033[2J")
    try:
        while not picker.done:
            now = shutil.get_terminal_size((100, 30))
            if now != size:
                size, shown = now, []
                out.write("\033[2J")
            lines = picker.lines(size.columns, size.lines, paint)
            for i in range(max(len(lines), len(shown))):
                line = lines[i] if i < len(lines) else ""
                if i >= len(shown) or shown[i] != line:
                    out.write(f"\033[{i + 1};1H\033[K{line}")
            shown = lines
            out.flush()
            for k in keys.read(0.1):
                picker.key(k)
                if picker.done:
                    break
    finally:
        keys.restore()
        out.write("\033[?25h\033[?1049l")
        out.flush()
