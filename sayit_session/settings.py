"""Settings: the built-in defaults, the global file, a preset laid over it, then the command's flags.

The global file is written with comments the first time it's missing (`ensure_global`). A preset is a file of the same
shape, holding only what it changes: `--preset NAME` is <config>/presets/NAME.toml, anything with a slash or ending in
.toml is a path. Each value remembers where it came from (`sayit-session settings` shows it).
"""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

from . import paths

DEFAULTS: dict[str, dict] = {
    "read": {"model": "haiku", "verbosity": 3},
    "roles": {"you": False, "teacher": False},
    "teacher": {"model": "haiku"},
    "voices": {"reader": "af_heart@1.0", "you": "am_michael@0.9", "teacher": "bf_emma@1.0"},
    "engine": {"port": 31632, "device": "auto", "models": ""},
    "player": {"speed": 1.0, "audio": ""},
}

GLOBAL_TEXT = """\
# sayit-session's settings: every session you hear uses them. A preset (sayit-session --preset NAME, a file in
# presets/NAME.toml next to this one, or a path) holds only what it changes, and is laid over this file.
# Flags (--you, --teacher, -v, --speed …) go over both. sayit-session settings shows what's in effect.

[read]
model = "haiku"          # the model that rewrites each reply for the ear; "none": read as written
verbosity = 3            # 1 headline · 2 brief · 3 faithful · 4 explained · 5 taught

[roles]
you = false              # your own messages said too, in your voice (--you)
teacher = false          # the Teacher: your English corrected when it's worth it (--teacher)

[teacher]
model = "haiku"          # the model that judges your English

[voices]                 # Kokoro voices as voice@speed (sayit-session voices lists them)
reader  = "af_heart@1.0"
you     = "am_michael@0.9"
teacher = "bf_emma@1.0"

[engine]
port = 31632             # the Kokoro service's port (one already answering there is used as it is)
device = "auto"          # auto (the GPU when setup installed the GPU build) | cpu | cuda
models = ""              # a folder with kokoro-v1.0.onnx and voices-v1.0.bin (default: what setup fetched)

[player]
speed = 1.0              # the speed you start at (↑ ↓ change it while playing)
audio = ""               # the command that plays a WAV, e.g. "paplay" (default: chosen by the sound server)
"""

TYPES = {"read.model": str, "read.verbosity": int, "roles.you": bool, "roles.teacher": bool, "teacher.model": str,
         "voices.reader": str, "voices.you": str, "voices.teacher": str, "engine.port": int, "engine.device": str,
         "engine.models": str, "player.speed": float, "player.audio": str}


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
    if key == "read.verbosity" and not 1 <= value <= 5:
        raise SettingsError(f"read.verbosity goes from 1 to 5, not {value}")
    if key == "player.speed" and not 0.5 <= value <= 2.0:
        raise SettingsError(f"player.speed goes from 0.5 to 2.0, not {value}")
    if key == "engine.device" and value not in ("auto", "cpu", "cuda"):
        raise SettingsError(f"engine.device is auto, cpu or cuda, not {value!r}")
    return value


def lay(values: dict, sources: dict, data: dict, source: str):
    for section, body in data.items():
        if not isinstance(body, dict):
            raise SettingsError(f"{source}: {section} should be a [{section}] section")
        for key, value in body.items():
            full = f"{section}.{key}"
            try:
                values.setdefault(section, {})[key] = check_value(full, value)
            except SettingsError as e:
                raise SettingsError(f"{source}: {e}") from None
            sources[full] = source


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
        section, _, key = full.partition(".")
        values[section][key] = check_value(full, value)
        sources[full] = "flag"
    return values, sources
