"""Choosing on a full screen, with keys: a list with one row in focus (`Menu`), one engine's voices for each role
(`VoicePicker`, `sayit-session voices pick ENGINE`, SES-36, SES-37), samples of a voice played while you choose
(`Sampler`), and init's engines to tick (`Checklist`).

The pickers are state machines: keys in (`key`), lines out (`lines`), so the tests drive them without a terminal;
`show` puts one on the alternate screen and feeds it the terminal's keys until it's done.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import time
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
    it's doing, for the screen: "voicing", "playing", "failed" (`error` says why: the engine, or the audio command
    failing) or "" (nothing); `spec` is the voice it's about."""

    def __init__(self, engines: tts.Engines, command: str, text: str = SAMPLE):
        self.engines, self.command, self.text = engines, command, text
        self.folder = Path(tempfile.mkdtemp(prefix="sayit-session-samples-"))
        self.proc: subprocess.Popen | None = None
        self.state, self.error = "", ""
        self.spec: tts.Spec | None = None
        self.lock = threading.Lock()
        self.turn = 0  # the newest request: an older one that finishes late doesn't play

    def busy(self, spec: tts.Spec) -> bool:
        return self.spec == spec and self.state in ("voicing", "playing")

    def toggle(self, spec: tts.Spec):
        """Space: this voice's sample, or stop it when it's the one going."""
        if self.busy(spec):
            self.stop()
        else:
            self.play(spec)

    def play(self, spec: tts.Spec):
        self.stop()
        with self.lock:
            self.turn += 1
            turn = self.turn
            self.state, self.error, self.spec = "voicing", "", spec
        threading.Thread(target=self._play, args=(spec, turn), daemon=True).start()

    def _play(self, spec: tts.Spec, turn: int):
        wav = self.folder / f"{spec.engine}_{spec.voice}_{spec.speed:g}.wav"
        try:
            if not wav.exists():
                wav.write_bytes(self.engines.synthesize(self.text.format(name=spec.voice.replace("_", " ")), spec))
        except tts.EngineError as e:
            return self._fail(turn, str(e))
        with self.lock:
            if turn != self.turn:
                return
            try:
                self.proc = subprocess.Popen(audio_argv(self.command, wav), stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            except OSError as e:
                self.state, self.error = "failed", f"the audio command ({self.command}) didn't start: {e}"
                return
            self.state = "playing"
            proc = self.proc
        _, err = proc.communicate()
        with self.lock:
            if turn != self.turn:
                return  # stopped: its exit code is ours
            self.proc = None
            if proc.returncode != 0:
                said = (err or b"").decode(errors="replace").strip().splitlines()
                self.state = "failed"
                self.error = f"the audio command ({self.command}) failed ({proc.returncode})" + \
                    (f": {said[-1][:160]}" if said else "")
            else:
                self.state = ""

    def _fail(self, turn: int, why: str):
        with self.lock:
            if turn == self.turn:
                self.state, self.error = "failed", why

    def stop(self):
        with self.lock:
            self.turn += 1
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
            self.proc, self.state, self.error = None, "", ""

    def close(self):
        self.stop()
        shutil.rmtree(self.folder, ignore_errors=True)


class VoicePicker:
    """One engine's voices for each role. The roles are tabs at the top (← → or Tab), the voices a list below (↑ ↓);
    space plays the focused voice's sample (or stops it), a turns autoplay on (each voice played once you rest on
    it), Enter sets it for the role in view, s saves, q leaves (asking first when something is set). `chosen` holds a
    voice per role; `done` is "save" or "quit" once it's over."""

    AUTOPLAY_AFTER = 0.5  # seconds resting on a voice before autoplay plays it

    def __init__(self, engine: str, current: dict[str, tts.Spec], voices: list[dict],
                 suggested: dict[str, tts.Spec], sampler: Sampler | None = None):
        self.engine, self.current, self.suggested, self.sampler = engine, dict(current), suggested, sampler
        self.chosen = dict(current)
        self.voices = sorted(voices, key=lambda v: (not str(v.get("lang") or "").startswith("en"), v["id"]))
        self.roles = [r for r in ROLES if r in current]
        self.role = 0
        self.menus = {r: Menu(len(self.voices), self.index(current[r])) for r in self.roles}
        self.done, self.note = "", ""
        self.autoplay, self.moved, self.heard = False, 0.0, None
        self.leaving = False  # q pressed once with something set

    def index(self, spec: tts.Spec) -> int:
        return next((i for i, v in enumerate(self.voices) if (self.engine, v["id"]) == (spec.engine, spec.voice)), 0)

    def focused(self) -> tts.Spec | None:
        """The voice in focus, at the speed the role has now."""
        if not self.voices:
            return None
        role = self.roles[self.role]
        return tts.Spec(self.engine, self.voices[self.menus[role].focus]["id"], self.current[role].speed)

    def changes(self) -> dict[str, tts.Spec]:
        return {r: s for r, s in self.chosen.items() if s != self.current[r]}

    def key(self, k: str, now: float = 0.0):
        role = self.roles[self.role]
        if k != "q":
            self.leaving = False
        self.note = ""
        if self.menus[role].move(k):
            self.moved = now
            return
        if k in ("left", "right", "\t"):
            self.role = (self.role + (-1 if k == "left" else 1)) % len(self.roles)
            self.moved = now
        elif k == "space" and self.sampler is not None and (spec := self.focused()):
            self.sampler.toggle(spec)
            self.heard = spec
        elif k == "a":
            self.autoplay = not self.autoplay
            self.heard = None if self.autoplay else self.heard
            self.moved = now
            if not self.autoplay and self.sampler is not None:
                self.sampler.stop()
        elif k in ("\n", "\r") and (spec := self.focused()):
            self.chosen[role] = spec
            self.note = f"the {role}: {spec}" + (" (s saves)" if self.changes() else " (as it was)")
        elif k == "s":
            self.finish("save")
        elif k == "q":
            if self.changes() and not self.leaving:
                self.leaving = True
                self.note = "not saved yet: s saves, q again leaves without saving"
            else:
                self.finish("quit")

    def tick(self, now: float):
        """Autoplay: the voice in focus, once it has been rested on (and wasn't the last one played)."""
        spec = self.focused()
        if self.autoplay and self.sampler is not None and spec is not None and spec != self.heard \
                and now - self.moved >= self.AUTOPLAY_AFTER:
            self.sampler.play(spec)
            self.heard = spec

    def finish(self, how: str):
        self.done = how
        if self.sampler is not None:
            self.sampler.stop()

    def player_line(self) -> str:
        s = self.sampler
        auto = "   autoplay on (a: off)" if self.autoplay else ""
        if s is None or not s.state:
            return "space: hear the voice in focus" + (auto or "   a: autoplay as you move")
        if s.state == "voicing":
            return f"… voicing {s.spec.voice}" + auto
        if s.state == "playing":
            return f"▶ playing {s.spec.voice}   space: stop" + auto
        return f"✗ {s.error}" + auto

    def lines(self, width: int, height: int, paint: Paint) -> list[str]:
        role = self.roles[self.role]
        out = [paint(f"Choose the voices · {self.engine}, {len(self.voices)} voices", "bold"), ""]
        tabs = "  ".join(paint(f" {r.capitalize()} ", "active") if r == role else f" {r.capitalize()} "
                         for r in self.roles)
        out.append("  " + tabs + paint("     ← → another role", "dim"))
        now, new = self.current[role], self.chosen[role]
        out.append(f"  {ABOUT[role]}: now {now}" + (paint(f"  →  {new} (not saved)", "on") if new != now else ""))
        out.append("")
        player = self.player_line()
        out.append("  " + (paint(player, "warn") if player.startswith("✗") else
                           paint(player, "on") if player.startswith("▶") else player))
        out.append("  " + paint(self.note, "bold") if self.note else "")
        keys = (f"↑ ↓ voice · space play/stop · a autoplay · Enter use it for the {role} · ← → role · "
                "s save · q quit")
        menu = self.menus[role]
        room = max(1, height - len(out) - 2)
        for i in menu.window(room):
            v = self.voices[i]
            tags = []
            if (self.engine, v["id"]) == (new.engine, new.voice):
                tags.append("● set" if new != now else "● now")
            elif new != now and (self.engine, v["id"]) == (now.engine, now.voice):
                tags.append("○ now")
            if (self.engine, v["id"]) == (self.suggested[role].engine, self.suggested[role].voice):
                tags.append("★ suggested")
            mark = "▸" if i == menu.focus else " "
            line = (f"  {mark} {v['id']:16} {v.get('lang') or '':6} {v.get('gender') or '':7} {' '.join(tags):20}"
                    f" {v.get('about') or ''}")[:width]
            out.append(paint(line, "active") if i == menu.focus else line)
        if not self.voices:
            out.append(f"  {self.engine} has no voices")
        out += [""] * max(0, height - len(out) - 1)
        out.append(paint(keys[:width], "bold"))
        return out[:height]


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
                if isinstance(picker, VoicePicker):
                    picker.key(k, time.monotonic())
                else:
                    picker.key(k)
                if picker.done:
                    break
            if hasattr(picker, "tick") and not picker.done:
                picker.tick(time.monotonic())
    finally:
        keys.restore()
        out.write("\033[?25h\033[?1049l")
        out.flush()
