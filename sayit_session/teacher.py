"""The Teacher: your English in one message, judged by a small model (prompts/teacher.md, the English trainer's rubric).

`check` returns a verdict {"level", "type", "teacher", "others", "corrected"}: level 0 to 3, the mistake's type, what
the Teacher says about it ("" for nothing), the other mistakes as short fixes (shown, not said: given a place of
their own, the model keeps them out of what the Teacher says), and your message corrected (what You says). A verdict
is kept in the cache: a message is judged once for the same context. A corrected message that strays too far from yours (a model that answered or
rewrote it) isn't used: You then says your message as written.
"""
from __future__ import annotations

import difflib
import json
import re

from . import ear, paths

TYPES = {"tense", "articles", "prepositions", "word-order", "agreement", "plural", "word-choice", "collocation",
         "register", "phrasal-verb", "idiom", "upgrade"}
CLOSE_ENOUGH = 0.6  # how alike (difflib's ratio) the corrected message must be to yours to be said


def ask_input(said: str, seen: list[str], since_upgrade: int, verbosity: int = 2) -> str:
    return (f"<seen>{', '.join(seen) or 'none'}</seen>\n<since-upgrade>{since_upgrade}</since-upgrade>\n"
            f"<verbosity>{verbosity}</verbosity>\n\n<message>{said.strip()}</message>\n")


def parse(out: str) -> dict:
    """The verdict in the model's answer (the first JSON object in it), checked; ModelError when there's none."""
    m = re.search(r"\{.*\}", out, flags=re.S)
    if not m:
        raise ear.ModelError("the teacher's answer had no JSON")
    try:
        v = json.loads(m.group(0))
    except ValueError:
        raise ear.ModelError("the teacher's answer wasn't valid JSON") from None
    try:
        level = int(v.get("level", 0))
    except (TypeError, ValueError):
        raise ear.ModelError(f"the teacher's level isn't a number: {v.get('level')!r}") from None
    kind = str(v.get("type") or "").strip().lower()
    others = v.get("others") if isinstance(v.get("others"), list) else []
    return {"level": max(0, min(level, 3)), "type": kind if kind in TYPES else "",
            "teacher": ear.speakable(str(v.get("teacher") or "")), "others": [str(o) for o in others if o],
            "corrected": str(v.get("corrected") or "").strip()}


def settle(verdict: dict, written: str) -> dict:
    """The verdict as it'll be used: You says the corrected message only when there was a mistake and it's close to
    what you wrote; level 0 says nothing unless it's an upgrade."""
    v = dict(verdict)
    v.setdefault("others", [])
    if v["level"] == 0 and v["type"] != "upgrade":
        v["teacher"], v["type"], v["others"] = "", "", []
    corrected = ear.speakable(v["corrected"])
    close = bool(corrected) and difflib.SequenceMatcher(None, written.lower(), corrected.lower()).ratio() >= CLOSE_ENOUGH
    v["you"] = corrected if v["level"] > 0 and close else written
    v["strayed"] = v["level"] > 0 and not close
    return v


def check(said: str, *, seen: list[str] | tuple = (), since_upgrade: int = 99, model: str = "haiku",
          verbosity: int = 2) -> dict:
    """Your message judged: {"level", "type", "teacher", "others", "corrected", "you", "strayed"}. ModelError says why it
    couldn't be. verbosity (0 to 3, SES-28): how much the Teacher says, never what it judges."""
    written = ear.your_words(said)
    instructions = ear.prompt("teacher")
    asked = ask_input(ear.mark_pasted(said), list(seen), min(since_upgrade, 3), int(verbosity))
    k = ear.key("teacher", model, instructions, asked)
    kept = paths.cache_dir("teacher") / f"{k}.json"
    if kept.exists():
        try:
            return settle(json.loads(kept.read_text()), written)
        except (ValueError, KeyError):
            pass
    verdict = parse(ear.ask(instructions, asked, model))
    kept.write_text(json.dumps(verdict))
    return settle(verdict, written)
