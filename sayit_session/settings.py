"""Settings: the built-in defaults, the global file, a preset laid over it, then the command's flags.

The global file is written with comments the first time it's missing (`ensure_global`). A preset is a file of the same
shape, holding only what it changes: `--preset NAME` is <config>/presets/NAME.toml, anything with a slash or ending in
.toml is a path. Each value remembers where it came from (`sayit-session settings` shows it); `sayit-session set KEY
VALUE` writes one into the global file, keeping the rest of it (comments too).

How much each role says (SES-28, the scale of Sayit's AET-101): [verbosity] reader and teacher, 0 the fewest words, 1
brief, 2 as described (the default), 3 more descriptive.

The voices name their engine (SES-31): [voices] reader = "kokoro:af_heart@1.0"; each engine has its own section,
[engines.kokoro] (port, device, models), so a setting's name can have three parts: engines.kokoro.port.
"""
from __future__ import annotations

import copy
import re
import tomllib
from pathlib import Path

from . import paths, tts

DEFAULTS: dict[str, dict] = {
    "read": {"model": "haiku"},
    "verbosity": {"reader": 2, "teacher": 2},
    "roles": {"you": False, "teacher": False},
    "teacher": {"model": "haiku"},
    "voices": {"reader": "kokoro:af_heart@1.0", "you": "kokoro:am_michael@0.9", "teacher": "kokoro:bf_emma@1.0"},
    "engines": {"kokoro": {"port": 31632, "device": "auto", "models": ""},
                "qwen": {"port": 31633, "device": "auto", "model": ""}},
    "player": {"speed": 1.0, "audio": ""},
}

GLOBAL_TEXT = """\
# sayit-session's settings: every session you hear uses them. A preset (sayit-session --preset NAME, a file in
# presets/NAME.toml next to this one, or a path) holds only what it changes, and is laid over this file.
# Flags (--you, --teacher, -v, --speed …) go over both. sayit-session settings shows what's in effect.

[read]
model = "haiku"          # the model that rewrites each reply for the ear; "none": read as written

[verbosity]              # how much each says: 0 the fewest words · 1 brief · 2 as described · 3 more descriptive
reader = 2               # the replies: 0 headline · 1 brief · 2 faithful · 3 explained (-v reader=N)
teacher = 2              # the Teacher's words; never what it corrects (-v teacher=N; -v N: both)

[roles]
you = false              # your own messages said too, in your voice (--you)
teacher = false          # the Teacher: your English corrected when it's worth it (--teacher)

[teacher]
model = "haiku"          # the model that judges your English

[voices]                 # engine:voice@speed (sayit-session voices list); roles may use different engines
reader  = "kokoro:af_heart@1.0"
you     = "kokoro:am_michael@0.9"
teacher = "kokoro:bf_emma@1.0"

[engines.kokoro]         # Kokoro, a service of its own (sayit-session engines; sayit-session setup kokoro)
port = 31632             # its port (a service already answering there is used as it is)
device = "auto"          # auto (the GPU when setup installed the GPU build) | cpu | cuda
models = ""              # a folder with kokoro-v1.0.onnx and voices-v1.0.bin (default: what setup fetched)

[engines.qwen]           # Qwen3-TTS, 0.6B CustomVoice: voices qwen:Ryan, qwen:Aiden … (sayit-session setup qwen)
port = 31633
device = "auto"          # auto (the GPU when setup found one) | cpu | cuda
model = ""               # the model's folder (default: what setup fetched)

[player]
speed = 1.0              # the speed you start at (↑ ↓ change it while playing)
audio = ""               # the command that plays a WAV, e.g. "paplay" (default: chosen by the sound server)
"""

TYPES = {"read.model": str, "verbosity.reader": int, "verbosity.teacher": int, "roles.you": bool, "roles.teacher": bool, "teacher.model": str,
         "voices.reader": str, "voices.you": str, "voices.teacher": str, "engines.kokoro.port": int,
         "engines.kokoro.device": str, "engines.kokoro.models": str, "engines.qwen.port": int,
         "engines.qwen.device": str, "engines.qwen.model": str, "player.speed": float, "player.audio": str}
VERBOSITY = (0, 3)


class SettingsError(Exception):
    pass


def ensure_global() -> Path:
    p = paths.settings_file()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(GLOBAL_TEXT)
    return p


def preset_path(name: str) -> Path:
    if "/" in name or name.endswith(".toml"):
        p = Path(name).expanduser()
    else:
        p = paths.presets_dir() / f"{name}.toml"
    if not p.is_file():
        known = sorted(f.stem for f in paths.presets_dir().glob("*.toml")) if paths.presets_dir().is_dir() else []
        raise SettingsError(f"no preset {name!r} ({p})" + (f"; there are: {', '.join(known)}" if known else ""))
    return p


def read_file(p: Path) -> dict:
    try:
        return tomllib.loads(p.read_text())
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{p}: {e}") from None


def check_value(key: str, value):
    kind = TYPES.get(key)
    if kind is None:
        raise SettingsError(f"unknown setting {key!r} (known: {', '.join(TYPES)})")
    if kind is float and isinstance(value, int) and not isinstance(value, bool):
        value = float(value)
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise SettingsError(f"{key} is a {kind.__name__}, not {value!r}")
    if key.startswith("verbosity.") and not VERBOSITY[0] <= value <= VERBOSITY[1]:
        raise SettingsError(f"{key} goes from 0 to 3 (0 the fewest words … 2 as described … 3 more descriptive), "
                            f"not {value}")
    if key == "player.speed" and not 0.5 <= value <= 2.0:
        raise SettingsError(f"player.speed goes from 0.5 to 2.0, not {value}")
    if key.startswith("engines.") and key.endswith(".device") and value not in ("auto", "cpu", "cuda"):
        raise SettingsError(f"{key} is auto, cpu or cuda, not {value!r}")
    if key.startswith("voices."):
        try:
            tts.parse_spec(value)
        except ValueError as e:
            raise SettingsError(f"{key}: {e}") from None
    return value


def get(values: dict, key: str):
    """A value by its full name (engines.kokoro.port)."""
    *sections, name = key.split(".")
    for s in sections:
        values = values[s]
    return values[name]


def put(values: dict, key: str, value):
    *sections, name = key.split(".")
    for s in sections:
        values = values.setdefault(s, {})
    values[name] = value


def flat(data: dict, prefix: str = "") -> list[tuple[str, object]]:
    """A file's settings as (full name, value): sections in sections ([engines.kokoro]) give three-part names."""
    out = []
    for key, value in data.items():
        full = f"{prefix}{key}"
        if isinstance(value, dict):
            out += flat(value, full + ".")
        elif not prefix:
            raise SettingsError(f"{key} should be a [{key}] section")
        else:
            out.append((full, value))
    return out


def lay(values: dict, sources: dict, data: dict, source: str):
    try:
        for full, value in flat(data):
            put(values, full, check_value(full, value))
            sources[full] = source
    except SettingsError as e:
        raise SettingsError(f"{source}: {e}") from None


def resolve(preset: str | None = None, overrides: dict | None = None) -> tuple[dict, dict]:
    """(values, where each came from): defaults, the global file, the preset, the overrides ("section.key": value)."""
    values, sources = copy.deepcopy(DEFAULTS), {k: "default" for k in TYPES}
    g = paths.settings_file()
    if g.exists():
        lay(values, sources, read_file(g), str(g))
    if preset:
        p = preset_path(preset)
        lay(values, sources, read_file(p), str(p))
    for full, value in (overrides or {}).items():
        put(values, full, check_value(full, value))
        sources[full] = "flag"
    return values, sources


def parse_value(key: str, text: str):
    """A value typed on the command line, as its setting's type: on/off/true/false, a number, or text."""
    kind = TYPES.get(key)
    if kind is None:
        raise SettingsError(f"unknown setting {key!r}; known: {', '.join(TYPES)}")
    if kind is bool:
        word = text.strip().lower()
        if word in ("on", "true", "yes", "1"):
            return True
        if word in ("off", "false", "no", "0"):
            return False
        raise SettingsError(f"{key} is on or off, not {text!r}")
    if kind in (int, float):
        try:
            return check_value(key, kind(text))
        except ValueError:
            raise SettingsError(f"{key} is a number, not {text!r}") from None
    return check_value(key, text)


def toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def comment_of(rest: str) -> str:
    """The `# …` after a value ("" if none); a # inside a quoted value isn't one."""
    rest = rest.strip()
    if rest[:1] in ('"', "'"):
        m = re.match(r'"(?:[^"\\]|\\.)*"' if rest[0] == '"' else r"'[^']*'", rest)
        rest = rest[m.end():] if m else ""
    m = re.search(r"#.*$", rest)
    return m.group(0).strip() if m else ""


def set_value(key: str, text: str, p: Path | None = None):
    """Write one setting into the global file (written first if it's missing), keeping everything else, comments too.
    Returns the typed value."""
    value = parse_value(key, text)
    p = p or ensure_global()
    section, _, name = key.rpartition(".")
    lines = p.read_text().splitlines()
    header = re.compile(r"^\s*\[\s*([^\]]+?)\s*\]\s*(#.*)?$")

    def span(sec):
        start = next((i for i, line in enumerate(lines) if (m := header.match(line)) and m.group(1) == sec), None)
        if start is None:
            return None, None
        return start, next((i for i in range(start + 1, len(lines)) if header.match(lines[i])), len(lines))

    def find(sec, nm):
        start, end = span(sec)
        if start is None:
            return None
        return next((i for i in range(start + 1, end) if re.match(rf"^\s*{re.escape(nm)}\s*=", lines[i])), None)

    line = f"{name} = {toml_value(value)}"
    at = find(section, name)
    if at is not None:
        comment = comment_of(lines[at].split("=", 1)[1])
        lines[at] = line + (f"{' ' * max(1, 24 - len(line))}{comment}" if comment else "")
    else:
        start, _ = span(section)
        if start is None:
            lines += ["", f"[{section}]", line]
        else:
            lines.insert(start + 1, line)
    text_out = "\n".join(lines) + "\n"
    tomllib.loads(text_out)  # never write a file that doesn't read back
    p.write_text(text_out)
    return value
