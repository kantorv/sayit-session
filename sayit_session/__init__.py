"""sayit-session: hear your own Claude Code session read aloud (DESIGN.md)."""
from pathlib import Path as _Path


def _checkout_version() -> str | None:
    """Run from a checkout, its pyproject.toml's version (CI stamps it: X.Y.Z, or X.Y.Z-dev.N between releases); an
    editable install's metadata is the one from when it was installed. As Sayit's (AET-75), SES-38."""
    try:
        import tomllib
        project = tomllib.loads((_Path(__file__).resolve().parent.parent / "pyproject.toml").read_text())["project"]
        return project["version"] if project.get("name") == "sayit-session" else None
    except (OSError, KeyError, ValueError, ImportError):
        return None


__version__ = _checkout_version()
if __version__ is None:
    try:  # installed: the version it was built with
        from importlib.metadata import version as _version
        __version__ = _version("sayit-session")
    except Exception:  # neither installed nor a checkout
        __version__ = "0+unknown"
