"""Text for the ear: what a voice should say of written text, and the model calls that prepare it.

`speakable` is the plain cleanup (links, citations, markdown marks out). `ask` runs a small model (`claude -p`, no
tools, no session kept, in a neutral folder) with given instructions; `rewrite` uses it to turn a reply written for
the screen into one written for the ear (prompts/reader.md, verbosity 0 to 3). The command is SAYIT_SESSION_CLAUDE,
else `claude`.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile

from . import paths

VERBOSITY = (0, 3)  # 0 the headline, 1 brief, 2 faithful, 3 explained (1 to 5 before SES-28)


class ModelError(Exception):
    pass


def speakable(text: str) -> str:
    """Markdown emphasis and code marks out, paragraphs kept: what the voice should read."""
    text = re.sub(r"!?\[([^\]]*)\]\((?:[^()]|\([^)]*\))*\)", r"\1", text)  # [words](url): the words
    text = re.sub(r"\s*<?https?://\S+?>?(?=[\s).,;:!?]*(?:\s|$))", "", text)   # bare links: dropped
    text = re.sub(r"\s*\[\d+(?:[,–-]\s*\d+)*\]", "", text)                    # citation marks [1], [2-3]
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"\1", text)
    text = re.sub(r"^\s*>\s?", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*#{1,6}\s+", "", text, flags=re.MULTILINE)
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text)]
    return "\n\n".join(p for p in paragraphs if p)


CODE, QUOTE = "[code]", "[quote]"  # what stands for a block you pasted, and for lines you quoted


def mark_pasted(text: str) -> str:
    """Your message with what isn't your own words replaced by a placeholder: a fenced block of code or output by
    [code], a run of lines you quoted (each starting with >) by [quote]."""
    text = re.sub(r"```[^\n]*\n.*?(?:```|\Z)", f"\n\n{CODE}\n\n", text, flags=re.S)
    return re.sub(r"(?:^[ \t]*>.*(?:\n|\Z))+", f"\n\n{QUOTE}\n\n", text, flags=re.M)


def your_words(said: str) -> str:
    """Your message as shown: the marks out, the placeholders in."""
    return speakable(mark_pasted(said))


def spoken(shown: str) -> str:
    """What a voice says of a line shown with placeholders: the placeholders left out (a pause where they were)."""
    text = re.sub(r"[ \t]*\[(?:code|quote)\][ \t]*", "\n\n", shown)
    return "\n\n".join(p.strip() for p in re.split(r"\n\s*\n", text) if p.strip())


def prompt(name: str) -> str:
    return (paths.PACKAGE / "prompts" / f"{name}.md").read_text()


def claude_command() -> str:
    return os.environ.get("SAYIT_SESSION_CLAUDE") or "claude"


def key(*parts) -> str:
    """The same question asked the same way has the same answer: the key it's kept under."""
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()[:24]


def ask(instructions: str, text: str, model: str, timeout: float = 180) -> str:
    """The model's answer to `text`, with `instructions` as its system prompt. ModelError says why it couldn't be."""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    cmd = [claude_command(), "-p", "--model", model, "--tools", "", "--no-session-persistence",
           "--system-prompt", instructions]
    try:
        done = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=timeout, env=env,
                              cwd=tempfile.gettempdir())
    except FileNotFoundError:
        raise ModelError(f"no {cmd[0]} command (Claude Code) to ask") from None
    except subprocess.TimeoutExpired:
        raise ModelError(f"claude -p --model {model} took longer than {timeout:.0f} s") from None
    out = done.stdout.strip()
    if done.returncode != 0 or not out:
        why = (done.stderr or done.stdout).strip().splitlines()
        raise ModelError(f"claude -p --model {model} failed" + (f": {why[-1][:200]}" if why else
                                                                 f" (exit {done.returncode}, no text)"))
    return out


def rewrite_input(text: str, request: str = "", verbosity: int = 2) -> str:
    """What the rewrite reads: the verbosity, what you asked (context only), the reply."""
    parts = [f"Verbosity: {verbosity} (0 to 3)", ""]
    if request.strip():
        parts += ["<request>", request.strip(), "</request>", ""]
    return "\n".join(parts + ["<message>", text.strip(), "</message>"]) + "\n"


def rewrite(text: str, *, request: str = "", verbosity: int = 2, model: str = "haiku") -> str:
    """The reply rewritten for the ear (kept in the cache: asked once). Model "none": the reply as written."""
    if model == "none":
        return speakable(text)
    low, high = VERBOSITY
    if not low <= int(verbosity) <= high:
        raise ModelError(f"verbosity goes from {low} to {high}, not {verbosity}")
    instructions = prompt("reader")
    asked = rewrite_input(text, request, int(verbosity))
    k = key("rewrite", model, verbosity, instructions, asked)
    kept = paths.cache_dir("rewrites") / f"{k}.txt"
    if kept.exists():
        return kept.read_text()
    out = speakable(ask(instructions, asked, model))  # a mark the model left (**bold**) isn't said
    tmp = kept.with_suffix(".part")
    tmp.write_text(out)
    tmp.replace(kept)
    return out
