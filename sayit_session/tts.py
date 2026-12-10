"""The voice: sayit-session's Kokoro service (kokoro/kokoro_service.py), a process of its own run by its own Python,
reached over HTTP on localhost:

    GET  /health   {"ok", "device", ...}
    GET  /options  {"voices": [{"id", "lang", "gender"}], ...}
    POST /speak    {"text", "voice", "speed", "lang"?} -> {"audio": base64 WAV, "duration_s", ...}

`Kokoro.start` uses a service already answering on the port, else starts one (setup made its Python and fetched its
files) and stops it at the end. Standard library only.
"""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path

from . import paths

MAX_TEXT = 2000  # characters per request
MODEL_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")


class EngineError(Exception):
    """The engine couldn't do what was asked; the message says why, for the user."""


@dataclass(frozen=True)
class Spec:
    """Who speaks with what: voice@speed."""
    voice: str
    speed: float = 1.0

    def __str__(self):
        return f"{self.voice}@{self.speed:g}"


def parse_spec(text: str) -> Spec:
    voice, _, speed = text.strip().partition("@")
    if not voice:
        raise ValueError(f"expected voice[@speed], got {text!r}")
    try:
        value = float(speed) if speed else 1.0
    except ValueError:
        raise ValueError(f"the speed in {text!r} isn't a number") from None
    if not 0.5 <= value <= 2.0:
        raise ValueError(f"speed {value} is outside 0.5-2.0")
    return Spec(voice, value)


def wav_length(data: bytes) -> float:
    try:
        with wave.open(io.BytesIO(data)) as w:
            return round(w.getnframes() / w.getframerate(), 3) if w.getframerate() else 0.0
    except (wave.Error, EOFError) as e:
        raise EngineError(f"the engine returned something that isn't a WAV: {e}") from None


def join_wavs(parts: list[bytes], pause_s: float = 0.35) -> bytes:
    """WAVs of the same format, one after another with a pause between them."""
    if len(parts) == 1:
        return parts[0]
    out, params, frames = io.BytesIO(), None, []
    for data in parts:
        with wave.open(io.BytesIO(data)) as w:
            p = w.getparams()
            if params and (p.nchannels, p.sampwidth, p.framerate) != (params.nchannels, params.sampwidth,
                                                                       params.framerate):
                raise EngineError("the engine returned parts in different audio formats")
            params = params or p
            frames.append(w.readframes(w.getnframes()))
    silence = b"\0" * int(params.framerate * pause_s) * params.sampwidth * params.nchannels
    with wave.open(out, "wb") as w:
        w.setnchannels(params.nchannels)
        w.setsampwidth(params.sampwidth)
        w.setframerate(params.framerate)
        w.writeframes(silence.join(frames))
    return out.getvalue()


def split_text(text: str, limit: int) -> list[str]:
    """Paragraphs, then sentences, packed into pieces of at most `limit` characters."""
    if len(text) <= limit:
        return [text]
    units = [u for p in text.split("\n\n") for u in re.split(r"(?<=[.!?])\s+", p.strip()) if u]
    chunks = []
    for u in units:  # a sentence longer than the limit is cut at spaces
        while len(u) > limit:
            cut = u.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            chunks.append(u[:cut].strip())
            u = u[cut:].strip()
        if u:
            chunks.append(u)
    out, cur = [], ""
    for c in chunks:
        if cur and len(cur) + 1 + len(c) > limit:
            out.append(cur)
            cur = c
        else:
            cur = f"{cur} {c}".strip()
    if cur:
        out.append(cur)
    return out


def models_folder(setting: str = "") -> Path:
    return Path(setting).expanduser() if setting else paths.models_dir()


def missing_files(folder: Path) -> list[str]:
    return [f for f in MODEL_FILES if not (folder / f).is_file()]


def gpu_build() -> bool:
    """setup installed the GPU build of onnxruntime (it writes which one it chose)."""
    p = paths.runtime_dir() / "variant.txt"
    return p.exists() and p.read_text().strip() == "gpu"


class Kokoro:
    def __init__(self, port: int, device: str = "auto", models: str = "", timeout: float = 60):
        self.url = f"http://127.0.0.1:{port}"
        self.port, self.models, self.timeout = port, models, timeout
        self.device = ("cuda" if gpu_build() else "cpu") if device == "auto" else device
        self.proc: subprocess.Popen | None = None
        self.state = "stopped"  # starting · ready · failed · stopped
        self.reason = ""
        self.info: dict = {}
        self._voices: list[dict] | None = None

    # the service
    def call(self, method: str, path: str, body: dict | None = None, timeout: float | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            try:
                detail = json.loads(detail).get("error", detail)
            except (ValueError, AttributeError):
                pass
            raise EngineError(f"Kokoro: {method} {path} answered {e.code}: {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise EngineError(f"Kokoro isn't reachable at {self.url} ({getattr(e, 'reason', e)})") from None
        except ValueError:
            raise EngineError(f"Kokoro: {method} {path} didn't answer JSON") from None

    def health(self) -> dict | None:
        try:
            h = self.call("GET", "/health", timeout=2)
        except EngineError:
            return None
        return h if isinstance(h, dict) and h.get("ok", True) else None

    def start(self, wait: bool = True) -> bool:
        """Use the service on the port, or start ours. False (and `reason`) when it can't run."""
        self.state = "starting"
        if (h := self.health()) is not None:
            self.info, self.state = {**h, "managed": False}, "ready"
            return True
        python, folder = paths.runtime_python(), models_folder(self.models)
        if not python.exists():
            return self.fail("Kokoro isn't set up: run sayit-session setup")
        if missing := missing_files(folder):
            return self.fail(f"no {', '.join(missing)} in {folder}: run sayit-session setup")
        log = paths.log_file().open("a")
        log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting Kokoro on port {self.port}, {self.device}\n")
        log.flush()
        self.proc = subprocess.Popen([str(python), str(paths.PACKAGE / "kokoro" / "kokoro_service.py"), "--models",
                                      str(folder), "--port", str(self.port), "--device", self.device],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                     start_new_session=True)  # Ctrl-C here doesn't reach it: stop() ends it
        return self.wait_ready() if wait else True

    def wait_ready(self, timeout: float = 90) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.proc is not None and self.proc.poll() is not None:
                return self.fail(f"Kokoro exited at start (its log: {paths.log_file()})")
            if (h := self.health()) is not None:
                self.info, self.state = {**h, "managed": True}, "ready"
                return True
            time.sleep(0.3)
        return self.fail(f"Kokoro didn't start in {timeout:.0f} s (its log: {paths.log_file()})")

    def fail(self, reason: str) -> bool:
        self.state, self.reason = "failed", reason
        return False

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc, self.state = None, "stopped"

    # speaking
    def voices(self) -> list[dict]:
        if self._voices is None:
            raw = (self.call("GET", "/options") or {}).get("voices", [])
            self._voices = [v if isinstance(v, dict) else {"id": v} for v in raw]
        return self._voices

    def synthesize(self, text: str, spec: Spec) -> bytes:
        """A WAV of the text in that voice, at that speed. EngineError says why not."""
        if self.state == "starting":
            self.wait_ready()
        if self.state != "ready":
            raise EngineError(self.reason or "Kokoro isn't running")
        parts = []
        for piece in split_text(text, MAX_TEXT):
            reply = self.call("POST", "/speak", {"text": piece, "voice": spec.voice, "speed": spec.speed})
            if not isinstance(reply, dict) or not reply.get("audio"):
                raise EngineError("Kokoro: /speak returned no audio")
            parts.append(base64.b64decode(reply["audio"]))
        return join_wavs(parts)
