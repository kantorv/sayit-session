"""sayit-session: hear your Claude Code session read aloud, your own messages too, and a Teacher for your English.

    sayit-session [FOLDER | SESSION] [-y | --all] [--you] [--teacher] [--preset NAME] [-v [ROLE=]N] [--model M] [--speed X] [--last]
    sayit-session sessions [-n N] [--here]      the recent sessions
    sayit-session init [--yes] [--engines E,E]  the first run: checks, engines to install, the voices
    sayit-session engines                       the TTS engines: set up, their device, running
    sayit-session setup [ENGINE] [--models DIR] [--cpu | --gpu]   (no ENGINE: kokoro)
    sayit-session voices list [ENGINE]          the voices of the engines set up (or one engine's)
    sayit-session voices --play ENGINE:VOICE…   hear each say a sample, one after another
    sayit-session voices pick [ENGINE]          choose each role's voice from one engine, hearing them
    sayit-session settings [--preset NAME]      what's in effect, and where each value comes from
    sayit-session storage [SESSION]             the room everything kept takes: by kind and by session, or one session's
    sayit-session clean WHAT [--dry-run | --yes]   remove recordings: SESSION [--audio], --gone, --redundant, --speeds,
                                                --older-than 14d, --orphans, --all
    sayit-session set KEY VALUE                 one setting written into the global file (verbosity.teacher 0)

Standard library only: it runs with any Python 3.11+.
"""
from __future__ import annotations

import argparse
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from . import __version__, paths, picker as picker_mod, settings as sm, setup as setup_mod, storage, \
    transcript, tts
from .core import Reader
from .player import Deck, audio_argv, audio_command
from .screen import TranscriptDeck

COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
STYLE = {"bold": "1", "dim": "2", "warn": "1;33", "coach": "1;36", "you": "32", "lead": "35", "on": "1;32",
         "active": "7"}
KEYS_HELP = ("space pause · ↑ ↓ line · ← → sentence · n p turn · Home End · j l 10 s · + − speed · r again · "
             "y your message · "
             "s it slower · t the Teacher · w words · x expand/collapse · u you on/off · e teacher on/off · "
             "c another session · q quit")


def paint(text: str, style: str) -> str:
    return f"\033[{STYLE[style]}m{text}\033[0m" if COLOR else text


def ago(ts: float) -> str:
    s = max(0, time.time() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("min", 60)):
        if s >= n:
            return f"{int(s // n)} {unit} ago"
    return "just now"


def local_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return "--:--:--"


def home_short(path: str) -> str:
    h = str(Path.home())
    return "~" + path[len(h):] if path.startswith(h) else path


def session_line(i: int, s: dict, width: int) -> str:
    head = f"{i:>3}  {s['id'][:8]}  {ago(s['modified']):>11}  "
    rest = f"{s['title'] or '(no title yet)'}  {paint(home_short(s['cwd']), 'dim')}"
    return head + rest if len(head) + len(s["title"]) < width else head + rest[:width - len(head)]


def show_turn(turn: dict, out=None):
    out = out or sys.stdout
    head = f"— {local_time(turn['time'])}"
    v = turn.get("verdict")
    if v and v["level"]:
        head += f" · level {v['level']}" + (f" · {v['type']}" if v["type"] else "")
    print(paint(head, "dim"), file=out)
    said = " ".join(turn["said"].split())
    if said:
        print(paint(f"  you wrote: {said[:300] + ('…' if len(said) > 300 else '')}", "dim"), file=out)
    for seg in turn["segments"]:
        status = seg["audio"].get("status", "")
        if status == "silent":
            continue
        mark = paint(" ✗", "warn") if status == "failed" else ""
        tag = f" [{seg['tag']}]" if seg.get("tag") else ""
        print(f"  {paint(seg['label'] + tag + ':', seg['kind'])} {seg['text']}{mark}", file=out)
        if seg["speaker"] == "teacher" and v and v.get("others"):
            print(paint(f"    also fixed: {' · '.join(v['others'])}", "dim"), file=out)
    for w in turn["warnings"]:
        print(paint(f"  ! {w}", "warn"), file=out)
    out.flush()


# choosing a session
def is_folder(arg: str) -> bool:
    """A folder on the command line, not a session id: ".", a path (with a /, or ~), or a folder that's there."""
    return arg in (".", "..") or "/" in arg or arg.startswith("~") or os.path.isdir(arg)


def choose(arg: str | None, every: bool = False) -> tuple[str | None, Path | None]:
    """What the command line names: (folder, None) for a folder, whose sessions the picker lists (no argument: this
    folder; --all: every folder's, folder None), or (None, path) for a session id or a prefix of one (then c lists
    every folder's). SourceError says why not."""
    if arg and not is_folder(arg):
        return None, transcript.find_transcript(arg)
    if every:
        if arg:
            raise transcript.SourceError("--all lists every folder's sessions: give it no folder")
        return None, None
    folder = os.path.realpath(os.path.expanduser(arg or "."))
    if not os.path.isdir(folder):
        raise transcript.SourceError(f"no folder {arg}")
    return folder, None


def scope(folder: str | None) -> str:
    return f"started in {home_short(folder)}" if folder else f"under {paths.projects_dir()}"


def newest(folder: str | None) -> Path | None:
    """The newest session, without asking (-y, or no terminal to ask in): the folder's, or anywhere's (None)."""
    found = transcript.list_sessions(1, cwd=folder)
    return Path(found[0]["path"]) if found else None


def pick(folder: str | None = None, inp=input) -> Path | None:
    """The recent sessions (the folder's, or every folder's when it's None), numbered; the one chosen (Enter: the
    newest), or None to quit."""
    shown, limit = [], 15
    while True:
        sessions = transcript.list_sessions(limit, cwd=folder)
        if not sessions:
            print(f"no Claude Code sessions {scope(folder)}" + (" (sayit-session --all: every folder's)" if folder else ""))
            return None
        width = shutil.get_terminal_size((100, 30)).columns
        print(paint("Recent Claude Code sessions" + (f" in {home_short(folder)}" if folder else "") + ", newest first:", "bold"))
        for i, s in enumerate(sessions[len(shown):], len(shown) + 1):
            print(session_line(i, s, width))
        shown = sessions
        try:
            answer = inp(paint("Which one? a number or an id (Enter: 1 · m: more · q: quit) › ", "bold")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if answer in ("q", "quit"):
            return None
        if answer == "m":
            limit += 15
            continue
        if answer == "":
            return Path(sessions[0]["path"])
        if answer.isdigit() and 1 <= int(answer) <= len(sessions):
            return Path(sessions[int(answer) - 1]["path"])
        try:
            return transcript.find_transcript(answer)
        except transcript.SourceError as e:
            print(paint(f"  {e}", "warn"))


# the screen
def engine_state(name: str, e) -> str:
    """kokoro ✓ cuda, kokoro … starting, kokoro ✗ why."""
    if e.state == "ready":
        return f"{name} ✓ {e.info.get('device', '')}" + ("" if e.info.get("managed") else " (already running)")
    return {"starting": f"{name} … starting", "failed": f"{name} ✗ {e.reason}"}.get(e.state, f"{name} (stopped)")


class View:
    """The banner (the session, the engine, how it's read, the switches) over the transcript and the player
    (screen.py); in a pipe, the turns printed as they come."""

    def __init__(self, reader: Reader, engines: tts.Engines, values: dict, preset: str | None):
        self.reader, self.engines, self.values, self.preset = reader, engines, values, preset
        self.deck: Deck | None = None
        self.events: queue.Queue = queue.Queue()
        self.next = "quit"  # what follows the player: quit, or pick another session

    def lines(self) -> list[str]:
        width = max(60, min(shutil.get_terminal_size((100, 30)).columns, 120))
        inner = width - 4

        def row(text: str, plain: str | None = None) -> str:
            plain = text if plain is None else plain
            if len(plain) > inner:
                text = plain = plain[:inner - 1] + "…"
            return paint("│ ", "dim") + text + " " * max(0, inner - len(plain)) + paint(" │", "dim")

        title = f"─ sayit-session {__version__} "
        s = self.reader.session or {}
        n = len(self.reader.turns)
        engine = " · ".join(engine_state(name, e) for name, e in self.engines)
        read = self.values["read"]
        levels = self.values.get("verbosity") or {}
        r, t = levels.get("reader", 2), levels.get("teacher", 2)
        how = ("as written" if read["model"] == "none" else f"{read['model']} · verbosity {r}") + \
            (f", teacher {t}" if t != r or read["model"] == "none" else "")
        on = {True: "● on ", False: "○ off"}
        you, teach = self.reader.you_on, self.reader.teacher_on
        view = "collapse" if getattr(self.deck, "expanded", False) else "expand"
        switches = f"[u] you {on[you]}   [e] teacher {on[teach]}   [x] {view}   [c] session   [?] keys   [q] quit"
        styled = switches.replace(f"you {on[you]}", paint(f"you {on[you]}", "on" if you else "dim")).replace(
            f"teacher {on[teach]}", paint(f"teacher {on[teach]}", "on" if teach else "dim"))
        return [paint("╭" + title + "─" * max(0, width - 2 - len(title)) + "╮", "dim"),
                row(f"session  {s.get('id', '')[:8]} {s.get('title') or ''} · {home_short(s.get('cwd', ''))} · "
                    f"{n} repl{'y' if n == 1 else 'ies'}"),
                row(f"engine   {engine}"),
                row(f"reading  {how}" + (f" · preset {self.preset}" if self.preset else "")),
                row(styled, switches),
                paint("╰" + "─" * (width - 2) + "╯", "dim")]

    def on_event(self, e: dict):
        d = self.deck
        kind = e.get("type")
        if kind == "turn":
            d.add_turn(e["turn"])
        elif kind == "preparing":
            d.say("a new reply: preparing it…")
        elif kind == "error":
            d.say(f"! {e['message']}", "warn")
        elif kind == "_engine":
            for e in self.engines.failed():
                d.say(f"! {e.reason}", "warn")

    def on_key(self, k: str) -> bool:
        d, r = self.deck, self.reader
        if k == "u":
            r.you_on = not r.you_on
            d.say(f"— your messages {'on' if r.you_on else 'off'}, from the next reply")
        elif k == "e":
            r.teacher_on = not r.teacher_on
            d.say(f"— the Teacher {'on' if r.teacher_on else 'off'}, from the next reply")
        elif k == "c":
            self.next = "pick"
            self.events.put({"type": "_quit"})
        elif k == "?":  # the keys, and pressed again, what the icons mean
            self.help = not getattr(self, "help", False)
            d.say(KEYS_HELP + "   (? again: the icons)" if self.help else d.LEGEND)
        else:
            return False
        return True

    def play(self, turns: list[dict], last: bool, speed: float, audio: str):
        self.next = "quit"
        if sys.stdout.isatty():
            d = self.deck = TranscriptDeck(self.reader, paint, self.lines, live=True, audio=audio)
        else:
            d = self.deck = Deck(self.reader, show_turn, paint, live=True, audio=audio)
        d.tempo = speed
        d.hint = "space ⏯ ↑↓ line ←→ sentence +− speed y s t · x expand · u you · e teacher · c session · ? keys · q quit"
        start = None
        if last and turns:
            start = next(k for k, (ti, _) in enumerate([(ti, s) for ti, t in enumerate(turns) for s in t["segments"]])
                         if ti == len(turns) - 1)
        d.load_turns(turns, start)
        if start is None:
            d.wanted = len(d.items)  # nothing from the history is prepared until you go back to it
            d.say(f"{len(turns)} replies so far (↑ or Home goes back to them); new ones play as they finish"
                  if turns else "no replies yet: they play as they finish")
        d.run(self.events, self.on_event, self.on_key)


def run(a) -> int:
    sm.ensure_global()
    overrides = {}
    if a.you is not None:
        overrides["roles.you"] = a.you
    if a.teacher is not None:
        overrides["roles.teacher"] = a.teacher
    for v in a.verbosity or []:  # N: every role; ROLE=N: one (SES-28)
        who, sep, level = v.rpartition("=")
        roles = [who] if sep else ["reader", "teacher"]
        if sep and who not in ("reader", "teacher"):
            print(f"sayit-session: -v {v}: the roles with a verbosity are reader and teacher", file=sys.stderr)
            return 2
        try:
            number = int(level)
        except ValueError:
            print(f"sayit-session: -v takes N or ROLE=N, 0 to 3, not {v!r}", file=sys.stderr)
            return 2
        overrides.update({f"verbosity.{r}": number for r in roles})
    if a.model:
        overrides["read.model"] = a.model
    if a.speed is not None:
        overrides["player.speed"] = a.speed
    try:
        if a.cpu:
            overrides.update({f"engines.{n}.device": "cpu" for n in sm.resolve(a.preset)[0]["engines"]})
        values, _ = sm.resolve(a.preset, overrides)
    except sm.SettingsError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    try:  # a folder (none: this one) whose sessions the picker lists, then again when c switches; or a session id
        folder, path = choose(a.session, a.all)
    except transcript.SourceError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    if path is None and (a.yes or not sys.stdin.isatty()):  # its newest, no question (SES-30)
        path = newest(folder)
        if path is None:
            print(f"sayit-session: no Claude Code session {scope(folder)}" +
                  (" (sayit-session --all: every folder's)" if folder else ""), file=sys.stderr)
            return 2
    if not installed_engines(values):  # a first run (SES-35)
        print("sayit-session: no voice engine is set up yet: sayit-session init", file=sys.stderr)
        return 1
    engines = tts.Engines.for_voices(values)
    reader = Reader(values, engines)
    view = View(reader, engines, values, a.preset)
    reader.publish = view.events.put

    def start_engines():
        engines.start()
        view.events.put({"type": "_engine"})
    for _, e in engines:
        e.state = "starting"
    threading.Thread(target=start_engines, daemon=True).start()
    audio = audio_command(saved=values["player"]["audio"])
    try:
        while True:
            if path is None:
                path = pick(folder) if sys.stdin.isatty() else newest(folder)
                if path is None:
                    return 0
            turns = reader.attach(path)
            view.play(turns, a.last, values["player"]["speed"], audio)
            if view.next != "pick":
                return 0
            path, a.last = None, False
    except KeyboardInterrupt:
        return 130
    finally:
        reader.detach()
        if engines.managed():
            print(paint("stopping the engines…", "dim"), flush=True)
        engines.stop()


def cmd_sessions(a) -> int:
    width = shutil.get_terminal_size((100, 30)).columns
    sessions = transcript.list_sessions(a.n, cwd=os.getcwd() if a.here else None)
    for i, s in enumerate(sessions, 1):
        print(session_line(i, s, width))
    if not sessions:
        print(f"no Claude Code sessions under {paths.projects_dir()}")
    return 0


def cmd_setup(a) -> int:
    try:
        setup_mod.setup(a.engine, Path(a.models).expanduser() if a.models else None,
                        "gpu" if a.gpu else "cpu" if a.cpu else None)
    except setup_mod.SetupError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 1
    return 0


SAMPLE = "This is {name}. You wrote: I have went to the store yesterday. Better: I went to the store yesterday."


def cmd_voices(a) -> int:
    """voices list [ENGINE]: the voices; voices --play ENGINE:VOICE…: a sample of each, one after another (SES-32);
    voices pick: choose each role's voice on a screen (SES-36)."""
    if a.action == "pick":
        if a.play:
            print("sayit-session: voices pick [ENGINE], or voices --play ENGINE:VOICE…, not both", file=sys.stderr)
            return 2
        return pick_voices(a.engine)
    if a.play:
        if a.action or a.engine:
            print("sayit-session: voices list, or voices --play ENGINE:VOICE…, not both", file=sys.stderr)
            return 2
        return play_voices(a.play)
    if a.action != "list":
        print("sayit-session: voices list [ENGINE], voices pick, or voices --play ENGINE:VOICE…", file=sys.stderr)
        return 2
    if a.engine and a.engine not in tts.KINDS:
        print(f"sayit-session: no engine {a.engine!r} (there are: {', '.join(tts.KINDS)})", file=sys.stderr)
        return 2
    values, _ = sm.resolve(None)
    shown = 0
    for name, kind in tts.KINDS.items():
        if a.engine and name != a.engine:
            continue
        e = kind(values["engines"][name])
        if not setup_mod.status(name)["ready"] and not e.running():  # one answering on its port is asked too
            if a.engine:
                print(f"sayit-session: {name} isn't set up: sayit-session setup {name}", file=sys.stderr)
                return 1
            continue
        try:
            if not e.start():
                print(f"sayit-session: {e.reason}", file=sys.stderr)
                return 1
            for v in e.voices():
                print(f"{name:8} {v['id']:16} {v.get('lang') or '':6} {v.get('gender') or ''}")
                shown += 1
        finally:
            e.stop()
    if not shown:
        print("sayit-session: no engine is set up: sayit-session setup", file=sys.stderr)
        return 1
    print(paint("hear some: sayit-session voices --play kokoro:af_bella kokoro:bf_emma …; set one: sayit-session set "
                "voices.teacher kokoro:af_bella@1.0", "dim"))
    return 0


def cmd_init(a) -> int:
    """The first run (SES-35): the machine checked, the engines chosen and installed with progress, then the
    voices. Run again, it shows what's there and does only what's missing."""
    tty = terminal()
    g = sm.ensure_global()
    print(paint("sayit-session init", "bold") + paint(f"   settings: {home_short(str(g))}", "dim"))
    card, free = setup_mod.gpu(), setup_mod.free_disk()
    print("\nThis machine:")
    for c in setup_mod.machine(card, free):
        print(f"  {paint('✓', 'on') if c['ok'] else paint('✗', 'warn')} {c['what']}"
              + (paint(f"   {c['detail']}", "dim") if c["detail"] else ""))
    rows = []
    for name in tts.KINDS:
        info, installed = setup_mod.ENGINES[name], setup_mod.status(name)["ready"]
        good, why = setup_mod.recommend(name, card, free)
        rows.append({"name": name, "label": f"{info['title']:15} {info['voices']:23} {info['about']}",
                     "size": int(info["disk"]), "note": why, "installed": installed,
                     "ticked": good and not installed, "recommended": good})
    if a.engines:
        names = [n.strip() for n in a.engines.split(",") if n.strip()]
        if unknown := [n for n in names if n not in tts.KINDS]:
            print(f"sayit-session: no engine {unknown[0]!r} (there are: {', '.join(tts.KINDS)})", file=sys.stderr)
            return 2
    elif a.yes:
        names = [r["name"] for r in rows if r["ticked"]]
    elif tty:
        checklist = picker_mod.Checklist("Voice engines", rows, free, setup_mod.human)
        try:
            picker_mod.show(checklist, paint)
        except KeyboardInterrupt:
            return 130
        if checklist.done == "quit":
            print("nothing installed")
            return 0
        names = checklist.chosen()
    else:
        names = numbered_choice(rows)
    if names:
        print()
        if not shutil.which("uv"):
            print("sayit-session: uv is needed to install the engines: https://docs.astral.sh/uv/", file=sys.stderr)
            return 1
        need = sum(setup_mod.ENGINES[n]["disk"] for n in names if not setup_mod.status(n)["ready"])
        if need > free:
            print(f"sayit-session: {', '.join(names)} take {setup_mod.human(need)}; {setup_mod.human(free)} free",
                  file=sys.stderr)
            return 1
    failed = []
    report = setup_mod.Report()
    try:
        for name in names:
            report(paint(f"{setup_mod.ENGINES[name]['title']}:", "bold"))
            try:
                setup_mod.setup(name, None, None, report)
            except setup_mod.SetupError as e:
                report(paint(f"  ✗ {e}", "warn"))
                failed.append(name)
    except KeyboardInterrupt:
        report.end()
        print("\nstopped: sayit-session init again goes on from there")
        return 130
    ready = [n for n in tts.KINDS if setup_mod.status(n)["ready"]]
    if ready and tty and not a.yes:
        answer = input("\nChoose the voices now? (a sample plays only when you press p) [Y/n] ").strip().lower()
        if answer in ("", "y", "yes"):
            pick_voices()
    print("\n" + paint("Ready.", "bold") if ready and not failed else "")
    for name in tts.KINDS:
        st = setup_mod.status(name)
        print(f"  {name:8} " + ("set up" + (f" ({st['variant']})" if st.get("variant") else "") if st["ready"]
                                else ("failed: " if name in failed else "not set up: ") + f"sayit-session setup {name}"))
    if ready:
        print("\nthe voices: sayit-session voices pick · the settings: sayit-session settings\n"
              "then, next to Claude Code: cd ~/your-project && sayit-session")
    else:
        print("\nno voice engine is set up yet: sayit-session init (or sayit-session setup kokoro)")
    return 1 if failed or not ready else 0


def numbered_choice(rows: list[dict]) -> list[str]:
    """Without a terminal for the checkboxes: a number per engine, Enter (or nothing to read) the recommended."""
    for i, r in enumerate(rows, 1):
        print(f"  {i}. {r['label']}  {setup_mod.human(r['size'])}  "
              + ("✓ installed" if r["installed"] else r["note"]))
    recommended = [r["name"] for r in rows if r["ticked"]]
    try:
        answer = input(f"engines to install (numbers, e.g. 1,2; Enter: {','.join(recommended) or 'none'}): ")
    except EOFError:
        answer = ""
    picked = [rows[int(x) - 1]["name"] for x in answer.replace(" ", ",").split(",")
              if x.strip().isdigit() and 0 < int(x) <= len(rows)]
    return picked if answer.strip() else recommended


def terminal() -> bool:
    """Keys can be read and a screen drawn: both stdin and stdout are a terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def installed_engines(values: dict) -> dict[str, tts.Engine]:
    """The engines set up here, or answering on their port, by name."""
    out = {}
    for name, kind in tts.KINDS.items():
        e = kind(values["engines"][name])
        if setup_mod.status(name)["ready"] or e.running():
            out[name] = e
    return out


def pick_voices(engine: str | None = None) -> int:
    """One engine's voices chosen for each role on a screen, samples on space, the choices written into the global
    settings file. Only that engine is started (and stopped after): two at once would hold the GPU for nothing.
    Without ENGINE: which one is asked first (one installed: that one)."""
    if not terminal():
        print("sayit-session: voices pick needs a terminal; without one: sayit-session voices --play ENGINE:VOICE…, "
              "then sayit-session set voices.ROLE ENGINE:VOICE", file=sys.stderr)
        return 2
    values, _ = sm.resolve(None)
    if engine is not None and engine not in tts.KINDS:
        print(f"sayit-session: no engine {engine!r} (there are: {', '.join(tts.KINDS)})", file=sys.stderr)
        return 2
    found = installed_engines(values)
    if engine is None:
        if not found:
            print("sayit-session: no engine is set up: sayit-session init", file=sys.stderr)
            return 1
        engine = next(iter(found)) if len(found) == 1 else which_engine(list(found))
        if engine is None:
            return 0
    if engine not in found:
        print(f"sayit-session: {engine} isn't set up: sayit-session setup {engine}", file=sys.stderr)
        return 1
    print(paint(f"starting {engine}…", "dim"), flush=True)
    engines = tts.Engines({engine: found[engine]})
    sampler = None
    try:
        engines.start()
        if failed := engines.failed():
            print(f"sayit-session: {failed[0].reason}", file=sys.stderr)
            return 1
        voices = engines.engines[engine].voices()
        current = {r: tts.parse_spec(values["voices"][r]) for r in picker_mod.ROLES}
        suggested = {r: tts.parse_spec(sm.DEFAULTS["voices"][r]) for r in picker_mod.ROLES}
        sampler = picker_mod.Sampler(engines, audio_command(saved=values["player"]["audio"]))
        picker = picker_mod.VoicePicker(engine, current, voices, suggested, sampler)
        picker_mod.show(picker, paint)
    except KeyboardInterrupt:
        return 130
    finally:
        if sampler is not None:
            sampler.close()
        engines.stop()
    return save_voices(picker)


def which_engine(names: list[str]) -> str | None:
    """Which engine's voices to choose from, asked before any is started. None: none (q or nothing typed back)."""
    for i, name in enumerate(names, 1):
        info = setup_mod.ENGINES.get(name, {})
        print(f"  {i}. {name:8} {info.get('voices', '')}   {info.get('about', '')}")
    try:
        answer = input(f"which engine's voices? (1-{len(names)}, Enter: 1, q: none) ").strip().lower()
    except EOFError:
        return None
    if answer == "q":
        return None
    if not answer:
        return names[0]
    if answer.isdigit() and 0 < int(answer) <= len(names):
        return names[int(answer) - 1]
    return answer if answer in names else None


def save_voices(picker) -> int:
    changes = picker.changes() if picker.done == "save" else {}
    for role, spec in changes.items():
        sm.set_value(f"voices.{role}", str(spec))
        print(f"voices.{role} = {str(spec)!r}  (was {picker.current[role]})")
    if not changes:
        print("the voices are as they were" + (" (nothing saved)" if picker.done == "quit" else ""))
    else:
        print(paint(f"in {home_short(str(paths.settings_file()))}; a running sayit-session takes them at its next "
                    "start", "dim"))
    return 0


def play_voices(texts: list[str]) -> int:
    """Each voice says a sample, in the order given, with the deck's audio command; nothing is played when one of them
    can't be said (a bad name, an engine that won't start, a voice its engine hasn't)."""
    try:
        specs = [tts.parse_spec(t) for t in texts]
    except ValueError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    values, _ = sm.resolve(None)
    engines = tts.Engines({n: tts.KINDS[n](values["engines"][n]) for n in dict.fromkeys(s.engine for s in specs)})
    try:
        engines.start()
        why = [e.reason for e in engines.failed()]
        why += [w for s in specs if engines.engines[s.engine].state == "ready"
                and (w := engines.engines[s.engine].problem(s))]
        if why:
            for w in why:
                print(f"sayit-session: {w}", file=sys.stderr)
            return 2
        command = audio_command(saved=values["player"]["audio"])
        with tempfile.TemporaryDirectory(prefix="sayit-session-voices-") as folder:
            for i, spec in enumerate(specs):
                wav = Path(folder) / f"{i}.wav"
                wav.write_bytes(engines.synthesize(SAMPLE.format(name=spec.voice.replace("_", " ")), spec))
                print(f"▶ {spec}", flush=True)
                subprocess.run(audio_argv(command, wav), stdin=subprocess.DEVNULL)
    except tts.EngineError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        engines.stop()
    return 0


def cmd_engines(a) -> int:
    values, _ = sm.resolve(None)
    used = {tts.parse_spec(v).engine for v in values["voices"].values()}
    for name, kind in tts.KINDS.items():
        st, conf = setup_mod.status(name), values["engines"][name]
        e = kind(conf)
        print(f"{name:10} " + (paint("set up", "on") + (f" ({st['variant']})" if st.get("variant") else "")
                               if st["ready"] else paint(f"not set up: sayit-session setup {name}", "warn")))
        print(f"{'':10} device {conf.get('device')} ({e.device}) · port {e.port} · "
              + ("running" if e.running() else "not running")
              + (" · in [voices]" if name in used else ""))
    return 0


def cmd_settings(a) -> int:
    g = sm.ensure_global()
    try:
        values, sources = sm.resolve(a.preset)
    except sm.SettingsError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    print(f"settings  {g}" + (f"  + preset {sm.preset_path(a.preset)}" if a.preset else ""))
    print(f"presets   {paths.presets_dir()}/NAME.toml")
    print(f"data      {paths.data_home()}")
    for name in tts.KINDS:
        st = setup_mod.status(name)
        print(f"{name:9} " + ("set up" if st["ready"] else f"not set up: sayit-session setup {name}")
              + (f" ({st['variant']})" if st.get("variant") else ""))
    print()
    for full in sm.TYPES:
        src = sources[full]
        print(f"{full:22} {sm.get(values, full)!r:24} "
              f"{paint(src if src in ('default', 'flag') else home_short(src), 'dim')}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sayit-session", description=__doc__.split("\n")[0],
                                epilog="also: sayit-session init | sessions | engines | setup | voices | settings | "
                                       "storage | clean | set (each with --help)")
    p.add_argument("session", nargs="?", metavar="FOLDER | SESSION",
                   help="a folder: pick from its sessions (default: this folder; . is this folder too); or a session "
                        "id, or a unique prefix of one")
    p.add_argument("-y", "--yes", action="store_true", help="the folder's newest session, no list, no question")
    p.add_argument("--all", action="store_true", help="every folder's sessions, not one folder's")
    p.add_argument("--you", action=argparse.BooleanOptionalAction, default=None,
                   help="your own messages said too, in your voice (roles.you)")
    p.add_argument("--teacher", action=argparse.BooleanOptionalAction, default=None,
                   help="the Teacher: your English corrected when it's worth it (roles.teacher)")
    p.add_argument("--preset", help="a settings file laid over the global one: a name in the presets folder, or a path")
    p.add_argument("-v", "--verbosity", action="append", metavar="[ROLE=]N",
                   help="how much each says, 0 to 3: 0 the fewest words, 1 brief, 2 as described, 3 more "
                        "descriptive; N for the reader and the teacher, reader=N or teacher=N for one (repeatable; "
                        "verbosity.reader, verbosity.teacher)")
    p.add_argument("--model", help="the model that rewrites the replies; none: read as written (read.model)")
    p.add_argument("--speed", type=float, help="the speed you start at, 0.5 to 2.0 (player.speed)")
    p.add_argument("--last", action="store_true", help="play the last reply now, then wait for new ones")
    p.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # SES-29's: this folder, now the default
    p.add_argument("--cpu", action="store_true", help="every engine on the CPU (engines.NAME.device)")
    p.add_argument("--version", action="version", version=f"sayit-session {__version__}")
    return p


def sub_parser(name: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=f"sayit-session {name}")
    if name == "sessions":
        p.add_argument("-n", type=int, default=15, help="how many (default 15)")
        p.add_argument("--here", action="store_true", help="only those started in this folder")
    elif name == "setup":
        p.add_argument("engine", nargs="?", default="kokoro", choices=list(tts.KINDS),
                       help="the engine to set up (default: kokoro)")
        p.add_argument("--models", help="kokoro: a folder that has kokoro-v1.0.onnx and voices-v1.0.bin")
        g = p.add_mutually_exclusive_group()
        g.add_argument("--gpu", action="store_true", help="the GPU build of onnxruntime (default: when nvidia-smi answers)")
        g.add_argument("--cpu", action="store_true", help="the CPU build")
    elif name == "init":
        p.description = ("the first run: this machine checked, the voice engines chosen and installed (with "
                         "progress), then the voices; run again, it does only what's missing")
        p.add_argument("--yes", "-y", action="store_true", help="no questions: the recommended engines")
        p.add_argument("--engines", metavar="NAME,NAME", help="these engines (set up again if they are)")
    elif name == "voices":
        p.description = "the voices of the engines, and samples of them"
        p.add_argument("action", nargs="?", choices=["list", "pick"],
                       help="list: the voices; pick: choose each role's voice on a screen, hearing them")
        p.add_argument("engine", nargs="?", help="only this engine's (e.g. kokoro); pick starts only this one")
        p.add_argument("--play", nargs="+", metavar="ENGINE:VOICE",
                       help="each says a sample, in this order (kokoro:af_bella, or with a speed: kokoro:af_bella@1.2)")
    elif name == "settings":
        p.add_argument("--preset", help="show it laid over the global file")
    elif name == "storage":
        p.description = "the room everything kept takes, by kind and by session; nothing is changed"
        p.add_argument("session", nargs="?", help="only this session's recordings (an id or a unique prefix of one)")
    elif name == "clean":
        p.description = ("remove what's kept, one of these at a time: it says what goes and how much, then asks. Never "
                         "the settings, the engines, their models or a transcript; a recording removed is voiced again "
                         "when you next hear its line")
        p.add_argument("session", nargs="?", help="all that's kept for this session (an id or a unique prefix of one), "
                                                  "but for the recordings it shares with others")
        p.add_argument("--audio", action="store_true", help="with SESSION: its recordings only, not its rewrites and "
                                                            "the Teacher's verdicts")
        p.add_argument("--gone", action="store_true", help="the same, for every session whose transcript Claude Code "
                                                           "removed")
        p.add_argument("--redundant", action="store_true", help="the parts of long lines whose whole is there too")
        p.add_argument("--speeds", action="store_true", help="the copies at another speed than the voice's own")
        p.add_argument("--older-than", metavar="AGE", help="recordings not made or heard for that long: 12h, 14d, 2w")
        p.add_argument("--orphans", action="store_true", help="recordings in no session's list")
        p.add_argument("--all", action="store_true", help="every recording, rewrite, verdict and session record")
        g = p.add_mutually_exclusive_group()
        g.add_argument("--dry-run", "-n", action="store_true", help="only say what would go")
        g.add_argument("--yes", "-y", action="store_true", help="don't ask")
    elif name == "set":
        p.description = "write one setting into the global file (comments kept); sayit-session settings lists them"
        p.add_argument("key", help="section.name, e.g. verbosity.reader, voices.teacher, engines.kokoro.port")
        p.add_argument("value", help="on/off for a switch, a number, or text")
    return p


# the storage (STORAGE-MODEL.md)
def room(n: float) -> str:
    """Bytes, a little text not said as 0 MB."""
    return f"{n / 1e6:.1f} MB" if n < 1e7 else setup_mod.human(n)


def spoken_time(seconds: float) -> str:
    m = round(seconds / 60)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def counted(t: dict) -> str:
    return f"{room(t['bytes'])} ({t['count']})"


def kinds_line(kinds: dict, redundant: dict) -> str:
    """whole 230 MB (120) · parts 120 MB (90), 96 MB redundant · other speeds 79 MB (41)"""
    return (f"whole {counted(kinds['whole'])} · parts {counted(kinds['part'])}"
            + (f", {room(redundant['bytes'])} redundant" if redundant["count"] else "")
            + f" · other speeds {counted(kinds['tempo'])}")


def engine_rooms(folder: Path) -> str:
    """The room each engine's folder takes: "kokoro 153 MB (all of it linked elsewhere) · qwen 2.4 GB"."""
    out = []
    for p in sorted(folder.iterdir()) if folder.is_dir() else []:
        size, linked = storage.folder_room(p)
        out.append(f"{p.name} {room(size)}" + (f" ({room(linked)} linked elsewhere)" if linked else ""))
    return " · ".join(out) or "none"


def where_from(s: dict) -> str:
    """A kept session's title and folder, from its transcript."""
    if s["transcript"] is None:
        return paint("(transcript gone)", "warn")
    try:
        info = transcript.session_info(s["transcript"])
    except OSError:
        return paint("(transcript gone)", "warn")
    return f"{info['title'] or '(no title yet)'}  {paint(home_short(info['cwd']), 'dim')}"


def cmd_storage(a) -> int:
    kept = storage.survey()
    if a.session is not None:
        return session_storage(a.session, kept["sessions"])
    files, data = kept["files"], paths.data_home()
    total, linked = storage.folder_room(data)
    print(f"data      {home_short(str(data))}  {room(total)}, {setup_mod.human(setup_mod.free_disk())} free on the disk")
    print(f"models    {engine_rooms(data / 'models')}")
    print(f"runtime   {engine_rooms(data / 'runtime')}")
    if linked:
        print(paint("          linked elsewhere: files shared with another folder (uv's cache, another copy of a model); "
                    "removing ours frees nothing of them", "dim"))
    print(f"audio     {room(sum(f['bytes'] for f in files.values()))}  {len(files)} recordings · "
          f"{spoken_time(sum(f['seconds'] for f in files.values()))} of speech")
    print(f"          {kinds_line(kept['kinds'], kept['redundant'])}")
    if kept["orphans"]["count"]:
        print(f"          in no session's list: {counted(kept['orphans'])}")
    text = sum(storage.folder_room(data / p)[0] for p in ("cache/rewrites", "cache/teacher", "sessions"))
    print(f"text      {room(text)}  the rewrites, the Teacher's verdicts, the session records")
    if kept["sessions"]:
        print("\n" + paint("sessions, the most room first", "bold"))
    for s in kept["sessions"]:
        used = ago(s["used"]) if s["used"] else "–"
        print(f"  {s['id'][:8]}  {room(s['bytes']):>7}  {len(s['keys']):>4} rec.  {s['prepared']:>3} prepared  "
              f"{used:>11}  {where_from(s)}")
    return 0


def kept_session(prefix: str, sessions: list[dict]) -> dict:
    """The one session with something kept whose id starts so. SourceError says why not."""
    hits = [s for s in sessions if s["id"].startswith(prefix)] if prefix else []  # "": an unset variable, not any
    if len(hits) != 1:
        raise transcript.SourceError(f"{prefix!r} matches {len(hits)} sessions; give more of the id" if hits else
                                     f"nothing is kept for a session {prefix!r} (sayit-session storage lists them)")
    return hits[0]


def session_storage(prefix: str, sessions: list[dict]) -> int:
    try:
        s = kept_session(prefix, sessions)
    except transcript.SourceError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    print(f"{s['id']}  {where_from(s)}")
    replies = len(transcript.Transcript(s["transcript"]).history()) if s["transcript"] else None
    print("  " + (f"{replies} repl{'y' if replies == 1 else 'ies'} · " if replies is not None else "")
          + f"{s['prepared']} prepared · {len(s['keys'])} recordings, {room(s['bytes'])}"
          + (f" · last made or heard {ago(s['used'])}" if s["used"] else ""))
    print(f"  {kinds_line(s['kinds'], s['redundant'])}")
    if s["shared"]["count"]:
        print(f"  shared with other sessions: {counted(s['shared'])}")
    return 0


def clean_scope(a, kept: dict) -> tuple[str, dict]:
    """What the command line asks to remove: storage.plan's scope and its arguments. ValueError or SourceError says
    why not."""
    named = {"gone": a.gone, "redundant": a.redundant, "speeds": a.speeds, "older": a.older_than is not None,
             "orphans": a.orphans, "all": a.all, "session": a.session is not None}
    asked = [scope for scope, on in named.items() if on]
    if len(asked) != 1:
        raise ValueError("clean one thing at a time: a SESSION, --gone, --redundant, --speeds, --older-than AGE, "
                         "--orphans or --all")
    if a.audio and not a.session:
        raise ValueError("--audio goes with a SESSION: its recordings only")
    if a.session is not None:
        return "audio" if a.audio else "session", {"session": kept_session(a.session, kept["sessions"])["id"]}
    if a.gone and not transcript.transcripts():  # the folder moved or not mounted: every session would look gone
        raise ValueError(f"no transcripts at all under {paths.projects_dir()}: not taking every session for gone")
    return asked[0], {"age": storage.seconds_of(a.older_than)} if a.older_than is not None else {}


def cmd_clean(a) -> int:
    kept = storage.survey()
    try:
        scope, args = clean_scope(a, kept)
    except (ValueError, transcript.SourceError) as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    plan = storage.plan(kept, scope, **args)
    if not (plan["keys"] or plan["sessions"] or plan["texts"]):
        print("nothing to remove")
        return 0
    size = storage.tally(kept["files"], plan["keys"])
    print(f"{'would remove' if a.dry_run else 'to remove'}: {size['count']} recordings, {room(size['bytes'])}"
          + (f" (of {len(kept['files'])}, {room(sum(f['bytes'] for f in kept['files'].values()))})"))
    for s in kept["sessions"]:
        if s["id"] in plan["sessions"]:
            shared = len(s["keys"] - plan["keys"])
            print(f"  {s['id'][:8]}  {where_from(s)}"
                  + (f"  · {s['prepared']} prepared turns' rewrites and verdicts" if plan["records"] else "")
                  + (f"  · {shared} recordings shared with other sessions stay" if shared else ""))
    if scope == "all":
        print("  and every rewrite and verdict: the models are asked again for a reply you go back to")
    if a.dry_run:
        return 0
    if not a.yes:
        try:
            answer = input("Remove them? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            answer = ""
        if answer not in ("y", "yes"):
            print("nothing removed")
            return 1
    try:
        done = storage.clean(plan, lambda: storage.plan(storage.survey(), scope, **args))
    except storage.Busy as e:
        on = "" if str(e) == storage.RUNNING else f" on {str(e)[:8]}"
        print(f"sayit-session: a sayit-session is running{on}: quit it first (nothing removed)", file=sys.stderr)
        return 1
    print(f"removed {done['count']} recordings: {room(done['bytes'])} freed")
    for why in done["failed"][:5]:
        print(f"sayit-session: not removed: {why}", file=sys.stderr)
    if len(done["failed"]) > 5:
        print(f"sayit-session: and {len(done['failed']) - 5} more", file=sys.stderr)
    return 1 if done["failed"] else 0


def cmd_set(a) -> int:
    try:
        value = sm.set_value(a.key, a.value)
    except sm.SettingsError as e:
        print(f"sayit-session: {e}", file=sys.stderr)
        return 2
    print(f"{a.key} = {value!r}  ({home_short(str(paths.settings_file()))}; a running sayit-session takes it at its "
          "next start)")
    return 0


COMMANDS = {"sessions": cmd_sessions, "init": cmd_init, "engines": cmd_engines, "setup": cmd_setup,
            "voices": cmd_voices, "settings": cmd_settings, "storage": cmd_storage,
            "clean": cmd_clean, "set": cmd_set}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in COMMANDS:
        return COMMANDS[argv[0]](sub_parser(argv[0]).parse_args(argv[1:]))
    return run(parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
