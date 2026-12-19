"""The full-screen view: the banner on top, the transcript in the middle (one row per spoken line, the one playing
lit, its words lit as they're said, each row's state as an icon: Deck.STATES), a note line and the player's bar at
the bottom. Collapsed (a row per line, cut with …) or expanded (x: each line's whole text, wrapped at words, its
paragraphs kept). Drawn on the terminal's alternate screen, only the rows that changed, about ten times a second.

A transcript row is `time · who · text`: the time on a reply's first row, who says it, the text. A Teacher with
nothing to say has its row ("✓ nothing to correct"), so its silence is visible; one not checked yet says so.
"""
from __future__ import annotations

import re
import shutil
import sys
import time
import unicodedata
from datetime import datetime
from typing import Callable

from .player import Deck, estimate, word_at

LABEL_WIDTH = 11  # "Corrected" and a gap
TIME_WIDTH = 8
STATE_STYLE = {"playing": "on", "paused": "warn", "preparing": "coach", "voicing": "coach", "failed": "warn"}


def cells(text: str) -> int:
    """Terminal columns the text takes (wide characters count two)."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 0 if unicodedata.combining(c) else 1 for c in text)


def cut(text: str, width: int) -> str:
    """One line of at most `width` columns, ending in … when it was longer."""
    text = " ".join(text.split())
    if cells(text) <= width:
        return text
    out, used = [], 0
    for c in text:
        w = cells(c)
        if used + w > width - 1:
            break
        out.append(c)
        used += w
    return "".join(out).rstrip() + "…"


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - cells(text))


def clock_of(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except ValueError:
        return ""


def seg_text(turn: dict, seg: dict) -> tuple[str, str]:
    """(what the row says, its style) for a line."""
    status = (seg.get("audio") or {}).get("status")
    if seg["speaker"] == "corrected":
        v = turn.get("verdict")
        if status == "silent":
            if not v:
                return "– couldn't judge this one", "dim"
            return ("– not used: it strayed from what you wrote" if v.get("strayed") else "✓ nothing to correct"), "dim"
        if not seg["text"]:
            return ("checking your English…" if turn.get("preparing") else "not checked yet"), "dim"
    if seg["speaker"] == "teacher":
        if status == "silent":
            v = turn.get("verdict")
            return ("✓ nothing to correct" if v else "– couldn't judge this one"), "dim"
        if not seg["text"]:
            return ("checking your English…" if turn.get("preparing") else "not checked yet"), "dim"
        return (f"[{seg['tag']}] " if seg.get("tag") else "") + seg["text"], "coach"
    shown = seg.get("shown") or seg["text"]  # your message with its [quote] and [code]
    if status == "failed":
        return "✗ " + shown, "warn"
    return shown, seg["kind"]


def rows(turns: list[dict], items: list[tuple[int, dict]]) -> list[dict]:
    """Every row of the transcript: {"item": the playlist index or None, "time", "label", "text", "style"}; a row
    with style "divider" between two turns."""
    index = {id(seg): k for k, (_, seg) in enumerate(items)}
    out = []
    for n, turn in enumerate(turns):
        if n:
            out.append({"item": None, "time": "", "label": "", "text": "", "style": "divider"})
        first = True

        def add(item, label, text, style, seg=None):
            nonlocal first
            out.append({"item": item, "time": clock_of(turn["time"]) if first else "", "label": label,
                        "text": text, "style": style, "seg": seg})
            first = False
        speakers = {s["speaker"] for s in turn["segments"]}
        if turn.get("event"):
            add(None, "system", turn["event"], "dim")  # what started the turn wasn't you: shown, not said
        if turn["said"] and "you" not in speakers:
            add(None, "you wrote", turn["said"], "dim")  # your message, not said (You is off)
        for seg in turn["segments"]:
            text, style = seg_text(turn, seg)
            add(index.get(id(seg)), seg["label"], text, style, seg)
        v = turn.get("verdict") or {}
        if v.get("others"):
            add(None, "", "also fixed: " + " · ".join(v["others"]), "dim")
        for w in turn["warnings"]:
            add(None, "", "! " + w, "warn")
    return out


def wrap_words(paragraphs: list[list[str]], width: int) -> list[list[int]]:
    """Paragraphs of words as lines of at most `width` columns, broken between words (a word wider than a line has
    one to itself); each line as the indexes of its words, counted across the paragraphs."""
    lines, n = [], 0
    for words in paragraphs:
        cur, used = [], 0
        for w in words:
            w_cells = cells(w)
            if cur and used + 1 + w_cells > width:
                lines.append(cur)
                cur, used = [], 0
            used = w_cells if not cur else used + 1 + w_cells
            cur.append(n)
            n += 1
        if cur:
            lines.append(cur)
    return lines or [[]]


def shown_index(shown: str, said: str, n: int) -> int:
    """The word said n-th, as an index into the row as shown: a row shows more than it says (the Teacher's tag
    "[2 · tense]" before its words, [quote] and [code] where your message had them). -1 if they can't be matched."""
    if n < 0:
        return -1
    row, words = shown.split(), said.split()
    kept = [j for j, w in enumerate(row) if w not in ("[quote]", "[code]")]
    plain = [row[j] for j in kept]
    for start in range(len(plain) - len(words) + 1):  # where the words said begin (after a tag)
        if plain[start:start + len(words)] == words:
            return kept[start + n] if n < len(words) else -1
    return -1


def window(total: int, height: int, focus: int | None) -> int:
    """The first row to show: the focused row in view (a third from the top), else the end."""
    if total <= height:
        return 0
    if focus is None:
        return total - height
    return max(0, min(focus - height // 3, total - height))


class TranscriptDeck(Deck):
    """The deck drawn as the full-screen view; what it says goes to the note line instead of scrolling."""

    def __init__(self, backend, paint: Callable[[str, str], str], banner: Callable[[], list[str]], **kw):
        super().__init__(backend, lambda turn: None, paint, **kw)
        self.banner = banner
        self.note, self.note_at = "", 0.0
        self.note_style = "dim"
        self.shown_lines: list[str] = []
        self.size = (0, 0)
        self.on_screen = False
        self.expanded = False  # x: each line's whole text, wrapped at words

    # what the deck says
    def say(self, text: str, style: str = "dim"):
        if not self.status_on:
            return super().say(text, style)
        self.note, self.note_style, self.note_at = text, style, time.monotonic()

    def clear_status(self):
        if not self.status_on:
            super().clear_status()

    # the screen
    def frame(self, width: int, height: int) -> list[str]:
        """Exactly `height` lines of at most `width` columns."""
        top = self.banner()
        body_height = max(1, height - len(top) - 2)
        all_rows = rows(self.turns, self.items)
        focus = next((k for k, r in enumerate(all_rows) if r["item"] == self.cur), None) \
            if self.cur is not None else None
        lines: list[str] = []
        focus_line = None
        for k, r in enumerate(all_rows):
            if r["style"] == "divider":
                lines.append(self.paint("─" * (width - 1), "dim"))
                continue
            got, at = self.row_lines(r, width, k == focus)
            if k == focus:
                focus_line = len(lines) + at
            lines += got
        start = window(len(lines), body_height, focus_line)
        body = lines[start:start + body_height]
        if not all_rows:
            body.append(self.paint("  no replies yet: they play as they finish", "dim"))
        body += [""] * (body_height - len(body))
        note = self.paint(cut(self.note, width - 3), self.note_style) if self.note and \
            time.monotonic() - self.note_at < 12 else ""
        return top + body + ["  " + note, self.status_line(width - 1, words=False)]

    def row_lines(self, r: dict, width: int, active: bool) -> tuple[list[str], int]:
        """A row's lines on screen (one when collapsed; its text wrapped at words when expanded), and which of them
        to keep in view (the one with the word being said)."""
        state = self.line_state(r["item"]) if r["item"] is not None else "none"
        mark = pad(self.STATES[state][0] if r["item"] is not None else "", 2)
        shown = self.paint(mark, STATE_STYLE.get(state, "dim"))
        lead = pad(r["time"], TIME_WIDTH - 1) + pad(r["label"], LABEL_WIDTH)
        head = shown + " " + self.paint(lead, "active" if active else "dim")
        indent = " " * (cells(mark) + 1 + cells(lead))
        room = max(4, width - cells(mark) - 1 - cells(lead) - 1)
        playing = active and state in ("playing", "paused")
        if not self.expanded:
            text = cut(r["text"], room)
            if active:
                said = self.ticker_line(room) if playing else ""
                return [head + (said or self.paint(pad(text, room), "active"))], 0
            return [head + (self.paint(text, r["style"]) if r["style"] in ("dim", "warn") else text)], 0
        paragraphs = [p.split() for p in re.split(r"\n\s*\n", r["text"]) if p.split()] or [[]]
        words = [w for p in paragraphs for w in p]
        current = self.current_word(r) if playing else -1
        out, at = [], 0
        for i, line in enumerate(wrap_words(paragraphs, room)):
            if current in line:
                at = i
            if active and playing and self.words_on:
                text = " ".join(self.style(words[j], "now" if j == current else "said" if j < current else "next")
                                for j in line)
            else:
                text = cut(" ".join(words[j] for j in line), room)
                text = self.paint(text, r["style"]) if r["style"] in ("dim", "warn") else text
            out.append((head if i == 0 else indent) + text)
        return out, at

    def current_word(self, r: dict) -> int:
        """The index, in the row's text, of the word being said (-1 when it can't be told)."""
        a = self.audio
        seg = r.get("seg")
        if seg is None or not a.key or not a.duration or not self.words_on:
            return -1
        text = self.text_of(a.key)
        here = word_at(estimate(text, a.duration), a.position())
        if text != seg["text"]:
            parts = (seg.get("audio") or {}).get("parts") or []
            for n, part in enumerate(parts):  # a long new line, played in parts
                if part.get("key") == a.key:
                    here += sum(len(p.get("text", "").split()) for p in parts[:n])
                    break
            else:
                return -1
        return shown_index(r["text"], seg["text"], here)

    def key(self, k: str):
        if k == "x":
            self.expanded = not self.expanded
            return self.say("expanded: each line's whole text" if self.expanded else "collapsed: a row per line")
        super().key(k)

    def draw(self, note: str = ""):
        if not self.status_on:
            return
        size = shutil.get_terminal_size((100, 30))
        out = sys.stdout
        if not self.on_screen:
            out.write("\033[?1049h\033[?25l\033[2J")  # the alternate screen, no cursor
            self.on_screen = True
        if (size.columns, size.lines) != self.size:
            self.size, self.shown_lines = (size.columns, size.lines), []
            out.write("\033[2J")
        lines = self.frame(size.columns, size.lines)
        for i, line in enumerate(lines):
            if i >= len(self.shown_lines) or self.shown_lines[i] != line:
                out.write(f"\033[{i + 1};1H\033[K{line}")
        self.shown_lines = lines
        out.flush()

    def leave(self):
        if self.on_screen:
            sys.stdout.write("\033[?25h\033[?1049l")
            sys.stdout.flush()
            self.on_screen = False

    def run(self, *a, **kw):
        try:
            return super().run(*a, **kw)
        finally:
            self.leave()
