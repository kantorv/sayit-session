"""sayit-session setup [ENGINE]: an engine's model files and its own Python environment, in the data folder, then a
test sentence. ENGINE is one of tts.KINDS (none: kokoro); SETUPS says how each is set up, `status` what's there.

Kokoro:

    <data>/models/kokoro/    kokoro-v1.0.onnx, voices-v1.0.bin (linked from a folder that has them, else downloaded,
                             checksums checked)
    <data>/runtime/kokoro/   a Python 3.14 environment (uv) with kokoro-onnx; onnxruntime-gpu when an NVIDIA GPU
                             answers (or --gpu), else the CPU build; variant.txt says which

Qwen (SES-33):
    <data>/models/qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice/   the model, from Hugging Face (about 2 GB)
    <data>/runtime/qwen/     a Python 3.12 environment (uv) with qwen-tts and torch (a few GB); variant.txt: gpu when
                             an NVIDIA GPU answers (or --gpu), else cpu

Kokoro's files already on this machine are looked for in Sayit's places (its data folder and its engines.toml) and in a
folder given with --models; they're hard-linked (copied across file systems), so sayit-session doesn't depend on them.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
import tomllib
import urllib.request
from pathlib import Path
from typing import Callable

from . import paths, tts

RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
FILES = {
    "kokoro-v1.0.onnx": {"size": 325532387,
                         "sha256": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5"},
    "voices-v1.0.bin": {"size": 28214398,
                        "sha256": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"},
}
PYTHON = "3.14"
QWEN_PYTHON = "3.12"  # what Qwen3-TTS's README sets up; torch's wheels come first for it
QWEN_REPO = f"Qwen/{tts.QWEN_MODEL}"
Say = Callable[[str], object]


class SetupError(Exception):
    pass


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def good(path: Path) -> bool:
    expect = FILES[path.name]
    return path.is_file() and path.stat().st_size == expect["size"] and sha256(path) == expect["sha256"]


def candidates() -> list[Path]:
    """Folders on this machine that may hold the files: Sayit's own, and the paths in Sayit's engines.toml."""
    home = Path.home()
    out = [home / ".local/share/sayit/models/kokoro", home / ".local/share/aiengtrainer/models/kokoro"]
    for conf in (home / ".config/sayit/engines.toml", home / ".config/aiengtrainer/engines.toml"):
        try:
            data = tomllib.loads(conf.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        for section in (data.get("tts") or {}, data.get("engines") or {}):
            for c in section.values():
                if isinstance(c, dict) and c.get("path"):
                    out.append(Path(c["path"]).expanduser())
    return [p for p in dict.fromkeys(out) if p.is_dir()]


def link(src: Path, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    try:
        os.link(src, tmp)
    except OSError:  # another file system, or no hard links: a copy
        shutil.copyfile(src, tmp)
    tmp.replace(dest)


def download(name: str, dest: Path, say: Say):
    expect = FILES[name]
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    say(f"  downloading {name} ({expect['size'] / 1e6:.0f} MB)")
    shown = time.monotonic()
    with urllib.request.urlopen(f"{RELEASE}/{name}", timeout=60) as r, part.open("wb") as out:
        done = 0
        while block := r.read(1 << 20):
            out.write(block)
            done += len(block)
            if time.monotonic() - shown > 5:
                say(f"    {done * 100 // expect['size']}%")
                shown = time.monotonic()
    if part.stat().st_size != expect["size"] or sha256(part) != expect["sha256"]:
        part.unlink()
        raise SetupError(f"{name}: not the expected file (size or checksum): not used")
    part.replace(dest)


def model_files(given: Path | None, say: Say) -> Path:
    folder = paths.models_dir("kokoro")
    for name in FILES:
        dest = folder / name
        if good(dest):
            say(f"  {name}: there")
            continue
        sources = [given] if given else candidates()
        found = next((s / name for s in sources if s and good(s / name)), None)
        if given and found is None:
            raise SetupError(f"{given / name}: missing or not the expected file")
        if found:
            link(found, dest)
            say(f"  {name}: from {found.parent}")
        else:
            download(name, dest, say)
    return folder


def nvidia() -> bool:
    if not shutil.which("nvidia-smi"):
        return False
    try:
        done = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and "GPU" in done.stdout


def run(argv: list[str]):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
    if done.returncode != 0:
        raise SetupError(f"{' '.join(argv[:3])} … failed: {(done.stderr or done.stdout).strip()[-400:]}")


def environment(variant: str, say: Say) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise SetupError("uv not found: it makes Kokoro's environment; install it: https://docs.astral.sh/uv/")
    folder, python = paths.runtime_dir("kokoro"), paths.runtime_python("kokoro")
    if not python.exists():
        say(f"  making its environment: {folder} (Python {PYTHON})")
        run([uv, "venv", "--python", PYTHON, str(folder)])
    say(f"  installing kokoro-onnx ({variant})")
    run([uv, "pip", "sync", "--python", str(python), str(paths.PACKAGE / "kokoro" / f"requirements-{variant}.txt")])
    run([str(python), "-c", "import kokoro_onnx"])
    (folder / "variant.txt").write_text(variant + "\n")
    return python


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test(engine: tts.Engine, voice: str) -> str:
    """A sentence said by the engine, on a free port: how long it took."""
    try:
        if not engine.start():
            raise SetupError(engine.reason)
        t = time.monotonic()
        wav = engine.synthesize("This is sayit-session's test sentence.", tts.Spec(engine.name, voice))
        return (f"{tts.wav_length(wav)} s of speech in {time.monotonic() - t:.1f} s on "
                f"{engine.info.get('device', engine.device)}")
    finally:
        engine.stop()


def setup_kokoro(models: Path | None, variant: str | None, say: Say):
    variant = variant or ("gpu" if nvidia() else "cpu")
    say("Kokoro's files:")
    model_files(models, say)
    say("Kokoro's environment:")
    environment(variant, say)
    say("a test sentence:")
    device = "cuda" if variant == "gpu" else "cpu"
    say("  " + test(tts.Kokoro({"port": free_port(), "device": device}), "af_heart"))


def kokoro_status() -> dict:
    folder, python = paths.models_dir("kokoro"), paths.runtime_python("kokoro")
    variant = paths.runtime_dir("kokoro") / "variant.txt"
    missing = tts.missing_files(folder)
    return {"ready": python.exists() and not missing, "models": str(folder), "missing": missing,
            "python": str(python) if python.exists() else "",
            "variant": variant.read_text().strip() if variant.exists() else ""}


def qwen_environment(variant: str, say: Say) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise SetupError("uv not found: it makes Qwen's environment; install it: https://docs.astral.sh/uv/")
    folder, python = paths.runtime_dir("qwen"), paths.runtime_python("qwen")
    if not python.exists():
        say(f"  making its environment: {folder} (Python {QWEN_PYTHON})")
        run([uv, "venv", "--python", QWEN_PYTHON, str(folder)])
    say("  installing qwen-tts and torch (a few GB the first time)")
    run([uv, "pip", "install", "--python", str(python), "-r", str(paths.PACKAGE / "qwen" / "requirements.txt")])
    run([str(python), "-c", "import qwen_tts"])
    (folder / "variant.txt").write_text(variant + "\n")
    return python


def qwen_model(say: Say) -> Path:
    """The model, from Hugging Face, into the data folder (a download that stops is taken up again)."""
    folder = tts.qwen_model()
    if (folder / "config.json").is_file() and not (folder / ".incomplete").exists():
        say(f"  {tts.QWEN_MODEL}: there")
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".incomplete").write_text("")
    say(f"  downloading {QWEN_REPO} (about 2 GB)")
    fetch = ("import sys; from huggingface_hub import snapshot_download; "
             "snapshot_download(sys.argv[1], local_dir=sys.argv[2])")
    done = subprocess.run([str(paths.runtime_python("qwen")), "-c", fetch, QWEN_REPO, str(folder)], timeout=7200)
    if done.returncode != 0 or not (folder / "config.json").is_file():
        raise SetupError(f"{QWEN_REPO}: the download failed (run sayit-session setup qwen again to go on)")
    (folder / ".incomplete").unlink()
    return folder


def setup_qwen(models: Path | None, variant: str | None, say: Say):
    if models is not None:
        raise SetupError("--models is Kokoro's; Qwen's model folder is a setting: engines.qwen.model")
    variant = variant or ("gpu" if nvidia() else "cpu")
    say("Qwen's environment:")
    qwen_environment(variant, say)
    say("Qwen's model:")
    qwen_model(say)
    say("a test sentence:")
    device = "cuda" if variant == "gpu" else "cpu"
    say("  " + test(tts.Qwen({"port": free_port(), "device": device}), "Ryan"))


def qwen_status() -> dict:
    python, model = paths.runtime_python("qwen"), tts.qwen_model()
    variant = paths.runtime_dir("qwen") / "variant.txt"
    there = (model / "config.json").is_file() and not (model / ".incomplete").exists()
    return {"ready": python.exists() and there, "model": str(model), "missing": [] if there else [tts.QWEN_MODEL],
            "python": str(python) if python.exists() else "",
            "variant": variant.read_text().strip() if variant.exists() else ""}


SETUPS: dict[str, Callable[[Path | None, str | None, Say], object]] = {"kokoro": setup_kokoro, "qwen": setup_qwen}
STATUS: dict[str, Callable[[], dict]] = {"kokoro": kokoro_status, "qwen": qwen_status}


def setup(engine: str = "kokoro", models: Path | None = None, variant: str | None = None, say: Say = print):
    if engine not in SETUPS:
        raise SetupError(f"no engine {engine!r} (there are: {', '.join(SETUPS)})")
    SETUPS[engine](models, variant, say)
    say(f"ready: a voice {engine}:VOICE in [voices] (sayit-session voices list {engine}), then sayit-session")


def status(engine: str = "kokoro") -> dict:
    """What's on disk for the engine: {"ready": set up, "variant": cpu or gpu, ...}."""
    return STATUS[engine]()


if __name__ == "__main__":
    print(json.dumps({name: status(name) for name in STATUS}, indent=2))
