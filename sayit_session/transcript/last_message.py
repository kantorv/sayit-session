#!/usr/bin/env python3
# Copied from Sayit (aiengtrainer, sayit/transcript/last_message.py, itself from sdlctools/sayit, MIT, the same
# authors) on 2026-12-10: this copy is sayit-session's own. Its command line (main) is kept as it was, unused here.
"""Print the agent's last message from a Claude Code transcript (JSONL), as it was shown.

The "last message" is the text the agent wrote at the end of its latest finished turn: the text
blocks after the turn's last tool call. Turns started by /sayit itself are skipped, and so is a turn
with no text yet (the one that is running this script).

    last_message.py [--transcript PATH] [--session ID] [--whole-turn] [--json]
    last_message.py --follow [--session ID]   # from now on, one JSON line per finished turn
    last_message.py --list N                  # the N most recently active sessions
    last_message.py --conversation [--with-user]   # the whole conversation, one JSON line per message, in order

A JSON record is {"text", "speaker", "kind", "id", "time", "prompt", "prompt_id", "prompt_time", "session",
"title", "cwd", "branch"}: the message; who says it (assistant or user) and what it is (answer, prompt, question,
pick); the transcript entry it comes from and its ISO time; the user's prompt that started its turn (answers only);
and where the session runs.

The conversation (--conversation) is, in order: each turn's closing answer, and the question dialogs the assistant
opened (the question and options; the user's pick folded in). With --with-user also the user's prompts (slash
commands only when they carry words, never /sayit turns, never system or tool text) and the picks as the user's
own messages. With --with-system also the events around the conversation, as a third speaker ("system"):
background jobs finishing, subagents reporting back, the session resuming by itself. They arrive as user entries
too; the transcript's origin field (or, in older transcripts, their text) tells them from the user.
"""
import argparse
import glob
import json
import os
import re
import sys
import textwrap
import time
from pathlib import Path

PROJECTS = Path.home() / ".claude" / "projects"


def find_transcript(session: str | None) -> Path:
    if session:
        # A full id or a unique prefix of one, in any project.
        hits = glob.glob(str(PROJECTS / "*" / f"{glob.escape(session)}*.jsonl"))
        if len(hits) == 1:
            return Path(hits[0])
        if not hits:
            sys.exit(f"sayit: no transcript for session {session} under {PROJECTS}")
        sys.exit(f"sayit: session prefix {session} matches {len(hits)} transcripts; give more of the id")
    # No session id: the newest transcript of this working directory's project.
    slug = str(Path.cwd()).replace("/", "-").replace(".", "-")
    hits = sorted((PROJECTS / slug).glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not hits:
        sys.exit(f"sayit: no transcript found for {Path.cwd()}")
    return hits[-1]


def is_human_prompt(entry: dict) -> bool:
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return False
    content = entry.get("message", {}).get("content")
    if isinstance(content, str):
        return True
    return isinstance(content, list) and any(b.get("type") == "text" for b in content)


def prompt_text(entry: dict) -> str:
    content = entry["message"]["content"]
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content if b.get("type") == "text")


def is_main_reply(entry: dict) -> bool:
    return entry.get("type") == "assistant" and not entry.get("isSidechain")


def assistant_blocks(entry: dict) -> list:
    """The entry's blocks as ('text', str) or ('tool', None); [] for anything not from the main agent."""
    if not is_main_reply(entry):
        return []
    blocks = []
    for b in entry.get("message", {}).get("content", []) or []:
        if b.get("type") == "text" and b.get("text", "").strip():
            blocks.append(("text", b["text"]))
        elif b.get("type") == "tool_use":
            blocks.append(("tool", None))
    return blocks


def message(prompt: str, blocks: list, whole_turn: bool) -> str | None:
    """The turn's message as shown: the text after its last tool call (or all its text), None if nothing to say."""
    if "<command-name>/sayit" in prompt:
        return None
    texts = [t for kind, t in blocks if kind == "text"]
    if not texts:
        return None
    if not whole_turn:
        last_tool = max((i for i, (kind, _) in enumerate(blocks) if kind == "tool"), default=-1)
        texts = [t for kind, t in blocks[last_tool + 1:] if kind == "text"] or texts[-1:]
    return "\n\n".join(texts)


def entries(lines):
    for line in lines:
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def active(path: Path) -> list[dict]:
    """The transcript's entries on the conversation as it stands: the chain of parents from the newest message back.
    A prompt the user edited and sent again leaves the old attempt on a dead branch; those entries drop out.
    Entries without an id (title, mode records) stay."""
    all_entries = list(entries(path.open()))
    by_id = {e["uuid"]: e for e in all_entries if e.get("uuid")}
    chained = [e for e in all_entries if e.get("uuid") and e.get("type") in ("user", "assistant", "system")]
    keep, node = set(), chained[-1] if chained else None
    while node is not None and node["uuid"] not in keep:
        keep.add(node["uuid"])
        parent = node.get("parentUuid") or node.get("logicalParentUuid")
        node = by_id.get(parent) if parent else None
    return [e for e in all_entries if not e.get("uuid") or e["uuid"] in keep]


class Session:
    """What the transcript says about the session so far: its title, folder, branch."""

    def __init__(self, path: Path):
        self.id, self.title, self.cwd, self.branch = path.stem, "", "", ""

    def see(self, entry: dict):
        if entry.get("type") == "ai-title" and entry.get("aiTitle"):
            self.title = entry["aiTitle"]
        self.cwd = entry.get("cwd") or self.cwd
        self.branch = entry.get("gitBranch") or self.branch

    def record(self, text: str, when: str, prompt: str = "", **extra) -> dict:
        return {"text": text, "speaker": "assistant", "kind": "answer", "prompt": prompt[:4000], "session": self.id,
                "title": self.title, "cwd": self.cwd, "branch": self.branch, "time": when, **extra}

    def answer(self, turn: "Turn", text: str) -> dict:
        return self.record(text, turn.time, turn.prompt, id=turn.id, prompt_id=turn.prompt_id,
                           prompt_time=turn.prompt_time, prompt_origin=turn.prompt_origin)


class Turn:
    def __init__(self, prompt: str = "", entry: dict | None = None):
        self.prompt, self.blocks, self.time, self.ended, self.id = prompt, [], "", False, ""
        self.prompt_id = (entry or {}).get("uuid", "")
        self.prompt_time = (entry or {}).get("timestamp", "")
        self.prompt_origin = origin_of(entry) if entry else "human"

    def see(self, entry: dict):
        blocks = assistant_blocks(entry)
        self.blocks += blocks
        if any(kind == "text" for kind, _ in blocks):
            self.time = entry.get("timestamp", self.time)
            self.id = entry.get("uuid", self.id)
        if is_main_reply(entry):
            self.ended = entry.get("message", {}).get("stop_reason") == "end_turn"


def last(path: Path, whole_turn: bool) -> dict | None:
    session, turns, turn = Session(path), [], Turn()
    for entry in active(path):
        session.see(entry)
        if is_human_prompt(entry):
            turns.append(turn)
            turn = Turn(prompt_text(entry), entry)
        else:
            turn.see(entry)
    turns.append(turn)
    for t in reversed(turns):
        if (text := message(t.prompt, t.blocks, whole_turn)) is not None:
            return session.answer(t, text)
    return None


EVENTS = ("task-notification", "peer", "auto-continuation")


def origin_of(entry: dict) -> str:
    """Who a user-type entry really comes from: human, or an event (task-notification, peer, auto-continuation)."""
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind"):
        return origin["kind"]
    text = prompt_text(entry).lstrip() if entry.get("message") else ""
    if text.startswith("<task-notification>"):
        return "task-notification"
    if text.startswith("Another Claude session sent a message"):
        return "peer"
    return "human"


def event_text(kind: str, text: str) -> tuple[str, bool] | None:
    """What the system voice says for an event, and whether it's said as written (True) or rewritten."""
    if kind == "task-notification":
        summary = re.search(r"<summary>(.*?)</summary>", text, re.S)
        status = re.search(r"<status>(.*?)</status>", text)
        said = summary.group(1).strip() if summary else ""
        m = re.match(r'(Background command|Agent|Task)\s+"(.+?)"\s*(.*)', said)
        if not m:
            return (f"A background job reported: {said}" if said else "A background job finished."), True
        what, name, rest = m.groups()
        code = re.search(r"exit code (\d+)", rest)
        noun = "A background job" if what == "Background command" else f"A background {what.lower()}"
        state = status.group(1) if status else "completed"
        if state == "completed" and (not code or code.group(1) == "0"):
            return f"{noun} finished: {name}.", True
        return f"{noun} {'failed' if code else state}: {name}{f', exit code {code.group(1)}' if code else ''}.", True
    if kind == "auto-continuation":
        return ("The usage limit reset, and the session went on by itself." if "usage limit" in text
                else "The session went on by itself."), True
    if kind == "peer":
        body = text.split("The report follows:", 1)[1] if "The report follows:" in text else \
            re.sub(r"^.*?<agent-message[^>]*>", "", text, flags=re.S)
        body = textwrap.dedent(body.split("</agent-message>", 1)[0]).strip()
        return ("A subagent reported back.\n\n" + body if body else "A subagent reported back."), False
    return None


def clean_prompt(text: str) -> str | None:
    """The user's own words in a prompt, or None when there are none to say (a bare slash command, /sayit, local
    command output, an interruption)."""
    if "<command-name>/sayit" in text or "<local-command-" in text or text.startswith("[Request interrupted"):
        return None
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.S)
    text = re.sub(r"<(ide_opened_file|ide_selection|browser_instruction)>.*?</\1>", "", text, flags=re.S)
    text = re.sub(r"\[Image #\d+\]", "I attached a screenshot.", text)
    if "<command-name>" in text:  # a slash command: as typed, "/topic hooks"
        name = re.search(r"<command-name>(.*?)</command-name>", text, flags=re.S)
        args = re.search(r"<command-args>(.*?)</command-args>", text, flags=re.S)
        text = " ".join(x.group(1).strip() for x in (name, args) if x)
    text = re.sub(r"</?pasted_content[^>]*>", "", text)
    return text.strip() or None


def dialog_text(questions: list, answers: dict | None, fold: bool) -> str:
    """A question dialog as a short markdown message; with fold, the user's picks are in it too."""
    parts = []
    for q in questions:
        options = "\n".join(f"- {o.get('label', '')}: {o.get('description', '')}" for o in q.get("options", []))
        part = f"I asked you: {q.get('question', '')}\n\nThe options:\n{options}"
        if fold and answers and q.get("question") in answers:
            part += f"\n\nYou chose: {answers[q['question']]}"
        parts.append(part)
    return "\n\n".join(parts)


def conversation(path: Path, with_user: bool, with_system: bool = False) -> list[dict]:
    """The conversation in order: prompts (with_user), question dialogs and picks, each turn's closing answer."""
    session, out, turn = Session(path), [], Turn()
    dialogs = {}  # tool_use id -> (the question record, its questions)

    def close(t: Turn):
        if (text := message(t.prompt, t.blocks, False)) is not None:
            out.append(session.answer(t, text))

    for entry in active(path):
        session.see(entry)
        if is_human_prompt(entry):
            close(turn)
            turn = Turn(prompt_text(entry), entry)
            if turn.prompt_origin == "human":
                if with_user and (words := clean_prompt(turn.prompt)) is not None:
                    out.append(session.record(words, entry.get("timestamp", ""), speaker="user", kind="prompt",
                                              id=entry.get("uuid", "")))
            elif with_system and (event := event_text(turn.prompt_origin, turn.prompt)):
                out.append(session.record(event[0], entry.get("timestamp", ""), speaker="system", kind="event",
                                          id=entry.get("uuid", ""), verbatim=event[1]))
            continue
        turn.see(entry)
        if "<command-name>/sayit" in turn.prompt or entry.get("isSidechain"):
            continue
        content = entry.get("message", {}).get("content") if isinstance(entry.get("message"), dict) else None
        for b in content if isinstance(content, list) else []:
            if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion" and entry.get("type") == "assistant":
                questions = (b.get("input") or {}).get("questions", [])
                record = session.record(dialog_text(questions, None, False), entry.get("timestamp", ""),
                                        turn.prompt, kind="question", id=entry.get("uuid", ""))
                out.append(record)
                dialogs[b.get("id")] = (record, questions)
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in dialogs:
                record, questions = dialogs.pop(b["tool_use_id"])
                result = entry.get("toolUseResult")  # a dict with the picks; a string when the question was refused
                answers = (result.get("answers") if isinstance(result, dict) else None) or {}
                if with_user and answers:
                    # Already in the user's words and short: said as written, not rewritten (a model tends to
                    # reply to a bare pick instead of voicing it).
                    headers = {q.get("question"): q.get("header") or "that" for q in questions}
                    chosen = [(headers.get(q, "that"), re.sub(r"\s*\(Recommended\)", "", a)) for q, a in answers.items()]
                    picks = (f"I chose {chosen[0][1]}." if len(chosen) == 1 else
                             "I chose " + "; ".join(f"{a} for {h}" for h, a in chosen) + ".")
                    out.append(session.record(picks, entry.get("timestamp", ""), speaker="user", kind="pick",
                                              id=entry.get("uuid", ""), verbatim=True))
                elif answers:
                    record["text"] = dialog_text(questions, answers, True)
    if turn.ended:  # the turn still running isn't part of the conversation yet; follow mode adds it when it ends
        close(turn)
    return out


def follow(path: Path, whole_turn: bool, settle: float = 1.5, poll: float = 0.3):
    """Yield a record per turn as the turn finishes, from the transcript's current end on.

    A turn is finished when the agent's reply ends with stop_reason end_turn; the message goes out on the
    system turn_duration record that follows it, or after `settle` seconds with nothing new in the file.
    """
    session, turn = Session(path), Turn()
    with path.open() as f:
        # What's already there: the session's title, folder and branch, and a turn still running (its prompt was
        # written before following started: the answer is said with it). A turn that ended is history's.
        *lines, partial = f.read().split("\n")
        for entry in entries(lines):
            session.see(entry)
            if is_human_prompt(entry):
                turn = Turn(prompt_text(entry), entry)
            else:
                turn.see(entry)
        if turn.ended:
            turn = Turn()
        quiet_since = time.monotonic()

        def done():
            nonlocal turn
            text = message(turn.prompt, turn.blocks, whole_turn)
            record = session.answer(turn, text) if text is not None else None
            origin = turn.prompt_origin
            turn = Turn(turn.prompt)
            turn.prompt_id = turn.prompt_time = ""  # the prompt was said with its answer
            turn.prompt_origin = origin  # sayit-session: a reply after an event is still not answering you
            return record

        while True:
            chunk = f.read()
            if chunk:
                partial += chunk
                *lines, partial = partial.split("\n")
                quiet_since = time.monotonic()
                for entry in entries(lines):
                    session.see(entry)
                    if is_human_prompt(entry):
                        turn = Turn(prompt_text(entry), entry)
                        continue
                    turn.see(entry)
                    if turn.ended and entry.get("type") == "system" and entry.get("subtype") == "turn_duration":
                        if record := done():
                            yield record
            elif turn.ended and time.monotonic() - quiet_since >= settle:
                if record := done():
                    yield record
            else:
                time.sleep(poll)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--transcript", help="path to a .jsonl transcript")
    p.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    p.add_argument("--whole-turn", action="store_true", help="all text of the turn, not just the closing part")
    p.add_argument("--json", action="store_true", help="print the message as a JSON record with its session's details")
    p.add_argument("--follow", action="store_true", help="print each finished turn as a JSON line, until Ctrl-C")
    p.add_argument("--conversation", action="store_true", help="the whole conversation, one JSON line per message")
    p.add_argument("--with-user", action="store_true", help="in the conversation, the user's prompts and picks too")
    p.add_argument("--with-system", action="store_true", help="in the conversation, background jobs and other events")
    p.add_argument("--info", action="store_true", help="print the session's details as JSON (no message) and exit")
    p.add_argument("--list", type=int, metavar="N", help="list the N most recently active sessions and exit")
    args = p.parse_args()

    if args.list:
        transcripts = sorted(PROJECTS.glob("*/*.jsonl"), key=lambda t: t.stat().st_mtime, reverse=True)
        recordings = Path(os.environ.get("SAYIT_OUT", Path.home() / ".cache" / "sayit"))
        for t in transcripts[:args.list]:
            when = time.strftime("%m-%d %H:%M", time.localtime(t.stat().st_mtime))
            heard = sum(1 for r in (recordings / t.stem).glob("*/speech.wav")) if (recordings / t.stem).is_dir() else 0
            print(f"{t.stem[:8]}  {when}  {f'{heard} recorded' if heard else '':>11}  {t.parent.name}")
        return

    path = Path(args.transcript) if args.transcript else find_transcript(args.session)
    if args.info:
        session = Session(path)
        for entry in entries(path.open()):
            session.see(entry)
        print(json.dumps(session.record("", "")))
        return
    if args.conversation:
        for record in conversation(path, args.with_user, args.with_system):
            print(json.dumps(record))
        return
    if args.follow:
        try:
            for record in follow(path, args.whole_turn):
                print(json.dumps(record), flush=True)
        except KeyboardInterrupt:
            pass
        return
    record = last(path, args.whole_turn)
    if record is None:
        sys.exit(f"sayit: no agent message found in {path}")
    print(json.dumps(record) if args.json else record["text"])


if __name__ == "__main__":
    main()
