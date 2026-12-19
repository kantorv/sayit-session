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

What setup says goes through a `Report`: lines, a bar for what can be measured (a download: done of total, speed, time
left), a spinner and the size so far for what can't (an environment uv installs). `ENGINES` says what each engine
is and takes, `recommend` whether this machine should have it (init, SES-35).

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
import sys
import tempfile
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
QWEN_MODEL_BYTES = 2_498_388_392  # the model's files, for the download's bar
QWEN_PYTHON = "3.12"  # what Qwen3-TTS's README sets up; torch's wheels come first for it
QWEN_REPO = f"Qwen/{tts.QWEN_MODEL}"
GB = 1e9
# What each engine is and takes (measured on this machine, 2026-12-19): what init shows and recommends from.
ENGINES = {
    "kokoro": {"title": "Kokoro", "voices": "54 voices, 9 languages", "about": "fast and light, CPU or GPU",
               "download": 0.5 * GB, "disk": 0.5 * GB, "gpu_mb": 0},
    "qwen": {"title": "Qwen3-TTS 0.6B", "voices": "9 voices (2 English)", "about": "richer, slower, on a GPU",
             "download": 5 * GB, "disk": 9.1 * GB, "gpu_mb": 4000},
}


class SetupError(Exception):
    pass


def human(n: float) -> str:
    """Bytes for people: 312 MB, 2.4 GB."""
    return f"{n / GB:.1f} GB" if n >= GB else f"{n / 1e6:.0f} MB"


def clock(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


class Report:
    """What setup says (`report("text")`, a line) and its progress: `bar` for a download (done of total, its speed,
    the time left), `spin` for what can't be measured. On a terminal they redraw one line; elsewhere a line every
    10 s."""
    SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, out=None):
        self.out = out or sys.stdout
        self.tty = bool(getattr(self.out, "isatty", lambda: False)())
        self.open, self.drawn, self.turn = False, 0.0, 0
        self.started: dict[str, tuple[float, float]] = {}

    def __call__(self, text: str):
        self.end()
        print(text, file=self.out, flush=True)

    def bar(self, label: str, done: float, total: float, final: bool = False):
        now = time.monotonic()
        t0, d0 = self.started.setdefault(label, (now, done))
        rate = (done - d0) / (now - t0) if now - t0 > 0.5 else 0.0
        frac = min(1.0, done / total) if total else 0.0
        fill = int(frac * 24)
        text = (f"  {label:24} {'█' * fill}{'░' * (24 - fill)} {human(done)} of {human(total)}"
                + (f"  {human(rate)}/s" if rate > 0 else "")
                + (f"  {clock((total - done) / rate)} left" if rate > 0 and done < total else ""))
        self.line(text, now, final)

    def spin(self, label: str, detail: str):
        self.turn += 1
        self.line(f"  {label:24} {self.SPIN[self.turn % len(self.SPIN)]} {detail}", time.monotonic())

    def line(self, text: str, now: float, final: bool = False):
        if self.tty:
            if final or now - self.drawn >= 0.1:
                self.out.write("\r\033[K" + text)
                self.out.flush()
                self.open, self.drawn = True, now
        elif final or now - self.drawn >= 10:
            print(text, file=self.out, flush=True)
            self.drawn = now

    def end(self):
        if self.open:
            self.out.write("\n")
            self.out.flush()
            self.open = False


def folder_size(folder: Path) -> int:
    total = 0
    for root, _, files in os.walk(folder):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass  # a file renamed or removed while counting
    return total


def watch(argv: list[str], label: str, report: Report, folder: Path | None = None, total: float = 0,
          timeout: float = 7200):
    """A command run while what it writes is shown: a bar of `folder`'s size against `total`, else a spinner with
    the size so far. Its output is kept for the error, if it fails. Ctrl-C stops it too."""
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        t0 = time.monotonic()
        try:
            while proc.poll() is None:
                if time.monotonic() - t0 > timeout:
                    proc.kill()
                    raise SetupError(f"{label}: not done after {clock(timeout)}")
                size = folder_size(folder) if folder else 0
                if total:
                    report.bar(label, min(size, total), total)
                else:
                    report.spin(label, f"{human(size)} so far · {clock(time.monotonic() - t0)}")
                time.sleep(0.25)
        except BaseException:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            report.end()
            raise
        if total and proc.returncode == 0:
            report.bar(label, total, total, final=True)
        report.end()
        if proc.returncode != 0:
            log.seek(0)
            tail = log.read().decode(errors="replace").strip()[-400:]
            raise SetupError(f"{' '.join(argv[:3])} … failed: {tail}")


def gpu() -> dict | None:
    """The first NVIDIA GPU: {"name", "memory_mb"}, or None when nvidia-smi doesn't answer."""
    if not nvidia():
        return None
    try:
        done = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=10)
        name, memory = done.stdout.strip().splitlines()[0].rsplit(",", 1)
        return {"name": name.strip(), "memory_mb": int(float(memory))}
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {"name": "an NVIDIA GPU", "memory_mb": 0}


def machine(card: dict | None, free: int) -> list[dict]:
    """What sayit-session needs here, each {"ok", "what", "detail"}: the detail says the fix when it isn't there, and
    what won't work without it."""
    from . import ear, player
    claude = ear.claude_command()
    audio = player.audio_command()
    audio_bin = audio.split()[0] if audio else ""
    v = sys.version_info
    return [
        {"ok": True, "what": f"Python {v.major}.{v.minor}", "detail": ""},
        {"ok": bool(shutil.which("uv")), "what": "uv",
         "detail": "" if shutil.which("uv") else "installs the engines: https://docs.astral.sh/uv/ (without it: none)"},
        {"ok": bool(shutil.which(claude)), "what": "claude",
         "detail": "" if shutil.which(claude) else "Claude Code's command: the rewrite for the ear and the Teacher "
                                                   "use it (without it: replies read as written, no Teacher)"},
        {"ok": bool(shutil.which(audio_bin)), "what": f"audio: {audio_bin or 'none'}",
         "detail": "" if shutil.which(audio_bin) else "pw-play, paplay or aplay plays the sound (without one: silence)"},
        {"ok": card is not None, "what": f"GPU: {card['name']}" + (f", {card['memory_mb'] / 1000:.0f} GB"
                                                                  if card['memory_mb'] else "") if card else "GPU: none",
         "detail": "" if card else "no NVIDIA GPU answers: the engines run on the CPU (Qwen slowly)"},
        {"ok": free > 2 * GB, "what": f"free disk: {human(free)}", "detail": "" if free > 2 * GB else "little room"},
    ]


def free_disk() -> int:
    """Free bytes where the data folder is (or would be)."""
    p = paths.data_home()
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def recommend(engine: str, card: dict | None, free: int) -> tuple[bool, str]:
    """Whether this machine should have the engine, and why (or why not)."""
    e = ENGINES[engine]
    if e["gpu_mb"]:
        if card is None:
            return False, "wants an NVIDIA GPU (on the CPU it's slow)"
        if card["memory_mb"] and card["memory_mb"] < e["gpu_mb"]:
            return False, f"wants a GPU with {e['gpu_mb'] // 1000} GB; this one has {card['memory_mb'] / 1000:.0f}"
    if free < e["disk"] * 1.1:
        return False, f"takes {human(e['disk'])}; {human(free)} free"
    return True, f"recommended{': ' + card['name'] if e['gpu_mb'] and card else ''}"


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


def download(name: str, dest: Path, report: Report):
    expect = FILES[name]
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with urllib.request.urlopen(f"{RELEASE}/{name}", timeout=60) as r, part.open("wb") as out:
        done = 0
        while block := r.read(1 << 20):
            out.write(block)
            done += len(block)
            report.bar(name, done, expect["size"])
    report.bar(name, done, expect["size"], final=True)
    report.end()
    if part.stat().st_size != expect["size"] or sha256(part) != expect["sha256"]:
        part.unlink()
        raise SetupError(f"{name}: not the expected file (size or checksum): not used")
    part.replace(dest)


def model_files(given: Path | None, say: Report) -> Path:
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


def environment(variant: str, say: Report) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise SetupError("uv not found: it makes Kokoro's environment; install it: https://docs.astral.sh/uv/")
    folder, python = paths.runtime_dir("kokoro"), paths.runtime_python("kokoro")
    if not python.exists():
        say(f"  making its environment: {folder} (Python {PYTHON})")
        run([uv, "venv", "--python", PYTHON, str(folder)])
    watch([uv, "pip", "sync", "--python", str(python), str(paths.PACKAGE / "kokoro" / f"requirements-{variant}.txt")],
          f"kokoro-onnx ({variant})", say, folder)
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


def setup_kokoro(models: Path | None, variant: str | None, say: Report):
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


def qwen_environment(variant: str, say: Report) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise SetupError("uv not found: it makes Qwen's environment; install it: https://docs.astral.sh/uv/")
    folder, python = paths.runtime_dir("qwen"), paths.runtime_python("qwen")
    if not python.exists():
        say(f"  making its environment: {folder} (Python {QWEN_PYTHON})")
        run([uv, "venv", "--python", QWEN_PYTHON, str(folder)])
    watch([uv, "pip", "install", "--python", str(python), "-r", str(paths.PACKAGE / "qwen" / "requirements.txt")],
          "qwen-tts, torch", say, folder)
    run([str(python), "-c", "import qwen_tts"])
    (folder / "variant.txt").write_text(variant + "\n")
    return python


def qwen_model(say: Report) -> Path:
    """The model, from Hugging Face, into the data folder (a download that stops is taken up again)."""
    folder = tts.qwen_model()
    if (folder / "config.json").is_file() and not (folder / ".incomplete").exists():
        say(f"  {tts.QWEN_MODEL}: there")
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".incomplete").write_text("")
    fetch = ("import sys; from huggingface_hub import snapshot_download; "
             "snapshot_download(sys.argv[1], local_dir=sys.argv[2])")
    try:
        watch([str(paths.runtime_python("qwen")), "-c", fetch, QWEN_REPO, str(folder)], tts.QWEN_MODEL, say,
              folder, QWEN_MODEL_BYTES)
    except SetupError as e:
        raise SetupError(f"{QWEN_REPO}: the download failed (sayit-session setup qwen again goes on): {e}") from None
    if not (folder / "config.json").is_file():
        raise SetupError(f"{QWEN_REPO}: downloaded, but no config.json in {folder}")
    (folder / ".incomplete").unlink()
    return folder


def setup_qwen(models: Path | None, variant: str | None, say: Report):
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


SETUPS: dict[str, Callable[[Path | None, str | None, Report], object]] = {"kokoro": setup_kokoro, "qwen": setup_qwen}
STATUS: dict[str, Callable[[], dict]] = {"kokoro": kokoro_status, "qwen": qwen_status}


def setup(engine: str = "kokoro", models: Path | None = None, variant: str | None = None,
          say: Report | None = None):
    say = say or Report()
    if engine not in SETUPS:
        raise SetupError(f"no engine {engine!r} (there are: {', '.join(SETUPS)})")
    SETUPS[engine](models, variant, say)
    say(f"ready: a voice {engine}:VOICE in [voices] (sayit-session voices list {engine}), then sayit-session")


def status(engine: str = "kokoro") -> dict:
    """What's on disk for the engine: {"ready": set up, "variant": cpu or gpu, ...}."""
    return STATUS[engine]()


if __name__ == "__main__":
    print(json.dumps({name: status(name) for name in STATUS}, indent=2))
