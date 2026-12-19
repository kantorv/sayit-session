"""Where sayit-session keeps things. Each can be moved by a variable (the tests move them all).

    SAYIT_SESSION_CONFIG   the settings folder   (~/.config/sayit-session)
    SAYIT_SESSION_DATA     the data folder       (~/.local/share/sayit-session): models, runtime (per engine), cache, logs
    SAYIT_SESSION_CLAUDE_PROJECTS   Claude Code's transcripts (~/.claude/projects)
"""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent


def config_home() -> Path:
    return Path(os.environ.get("SAYIT_SESSION_CONFIG") or Path(os.environ.get("XDG_CONFIG_HOME") or
                                                                  Path.home() / ".config") / "sayit-session")


def data_home() -> Path:
    return Path(os.environ.get("SAYIT_SESSION_DATA") or Path(os.environ.get("XDG_DATA_HOME") or
                                                                Path.home() / ".local" / "share") / "sayit-session")


def projects_dir() -> Path:
    return Path(os.environ.get("SAYIT_SESSION_CLAUDE_PROJECTS") or Path.home() / ".claude" / "projects")


def settings_file() -> Path:
    return config_home() / "settings.toml"


def presets_dir() -> Path:
    return config_home() / "presets"


def cache_dir(kind: str) -> Path:
    p = data_home() / "cache" / kind
    p.mkdir(parents=True, exist_ok=True)
    return p


def sessions_dir() -> Path:
    """What sayit-session has done for each session (the Teacher's verdicts, the rewrites): <id>.jsonl."""
    p = data_home() / "sessions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def models_dir(engine: str) -> Path:
    """An engine's model files (setup fetches them): <data>/models/<engine>."""
    return data_home() / "models" / engine


def runtime_dir(engine: str) -> Path:
    """An engine's own Python environment (setup makes it): <data>/runtime/<engine>."""
    return data_home() / "runtime" / engine


def runtime_python(engine: str) -> Path:
    return runtime_dir(engine) / "bin" / "python"


def log_file(engine: str) -> Path:
    """What an engine's service says, kept: <data>/logs/<engine>.log."""
    p = data_home() / "logs" / f"{engine}.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p
