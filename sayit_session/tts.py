"""The voices: TTS engines, each a service of its own (its own process, run by its own Python), all reached the same
way over HTTP on localhost:

    GET  /health   {"ok", "device", ...}
    GET  /options  {"voices": [{"id", "lang", "gender"}], "ranges": {"speed": [low, high]}, ...}
    POST /speak    {"text", "voice", "speed", "lang"?} -> {"audio": base64 WAV, "duration_s", ...}

An engine kind (`Kokoro`, `Qwen`, in KINDS by its name) knows only how to start its service; `Engine` does the rest: it uses
a service already answering on the port, else starts one (setup made its Python and fetched its files) and stops it
at the end. A voice names its engine: kokoro:af_heart@1.0 (`Spec`). `Engines` holds the ones a session's voices use.
Standard library only.
"""
from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import threading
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
    """Who speaks with what: engine:voice@speed."""
    engine: str
    voice: str
    speed: float = 1.0

    def __str__(self):
        return f"{self.engine}:{self.voice}@{self.speed:g}"


def parse_spec(text: str) -> Spec:
    """engine:voice[@speed]; ValueError says what's wrong."""
    head, _, speed = text.strip().partition("@")
    engine, colon, voice = head.partition(":")
    if not colon or not engine or not voice:
        raise ValueError(f"a voice is engine:voice[@speed] (kokoro:af_heart@1.0), not {text!r}")
    if engine not in KINDS:
        raise ValueError(f"no engine {engine!r} in {text!r} (there are: {', '.join(KINDS)})")
    try:
        value = float(speed) if speed else 1.0
    except ValueError:
        raise ValueError(f"the speed in {text!r} isn't a number") from None
    if not 0.5 <= value <= 2.0:
        raise ValueError(f"speed {value} is outside 0.5-2.0")
    return Spec(engine, voice, value)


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


class Engine:
    """One engine's service: started (or found running) on its port, asked for its voices, and for speech. A kind
    says its `name`, its `title` (in messages) and how its service is started (`launch`)."""
    name = title = ""
    start_timeout = 90.0  # seconds its service may take to load

    def __init__(self, conf: dict, timeout: float = 60):
        self.conf, self.port, self.timeout = conf, conf["port"], timeout
        self.url = f"http://127.0.0.1:{self.port}"
        device = conf.get("device", "auto")
        self.device = self.auto_device() if device == "auto" else device
        self.proc: subprocess.Popen | None = None
        self.state = "stopped"  # starting · ready · failed · stopped
        self.reason = ""
        self.info: dict = {}
        self._options: dict | None = None

    # what a kind says
    def auto_device(self) -> str:
        return "cpu"

    def launch(self) -> list[str]:
        """The command line that starts the service; EngineError (for the user) when it can't run here."""
        raise NotImplementedError

    def setup_hint(self) -> str:
        return f"run sayit-session setup {self.name}"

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
            raise EngineError(f"{self.title}: {method} {path} answered {e.code}: {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise EngineError(f"{self.title} isn't reachable at {self.url} ({getattr(e, 'reason', e)})") from None
        except ValueError:
            raise EngineError(f"{self.title}: {method} {path} didn't answer JSON") from None

    def health(self) -> dict | None:
        try:
            h = self.call("GET", "/health", timeout=2)
        except EngineError:
            return None
        return h if isinstance(h, dict) and h.get("ok", True) else None

    def running(self) -> bool:
        """A service answers on the port (ours or not)."""
        return self.health() is not None

    def start(self, wait: bool = True) -> bool:
        """Use the service on the port, or start ours. False (and `reason`) when it can't run."""
        self.state = "starting"
        if (h := self.health()) is not None:
            self.info, self.state = {**h, "managed": False}, "ready"
            return True
        try:
            argv = self.launch()
        except EngineError as e:
            return self.fail(str(e))
        log = paths.log_file(self.name).open("a")
        log.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting {self.title} on port {self.port}, "
                  f"{self.device}\n")
        log.flush()
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                     start_new_session=True)  # Ctrl-C here doesn't reach it: stop() ends it
        return self.wait_ready() if wait else True

    def wait_ready(self, timeout: float | None = None) -> bool:
        timeout = timeout or self.start_timeout
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.proc is not None and self.proc.poll() is not None:
                return self.fail(f"{self.title} exited at start (its log: {paths.log_file(self.name)})")
            if (h := self.health()) is not None:
                self.info, self.state = {**h, "managed": True}, "ready"
                return True
            time.sleep(0.3)
        return self.fail(f"{self.title} didn't start in {timeout:.0f} s (its log: {paths.log_file(self.name)})")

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

    # what it can do
    def options(self) -> dict:
        if self._options is None:
            o = self.call("GET", "/options")
            self._options = o if isinstance(o, dict) else {}
        return self._options

    def voices(self) -> list[dict]:
        return [v if isinstance(v, dict) else {"id": v} for v in self.options().get("voices", [])]

    def speeds(self) -> tuple[float, float]:
        low, high = (self.options().get("ranges") or {}).get("speed") or (0.5, 2.0)
        return float(low), float(high)

    def problem(self, spec: Spec, role: str = "") -> str:
        """Why this engine can't say that voice, "" when it can (its /options: the voices, the speeds)."""
        who = f" (the {role}'s)" if role else ""
        if spec.voice not in {v["id"] for v in self.voices()}:
            return f"{self.title} has no voice {spec.voice}{who}: sayit-session voices list {self.name}"
        low, high = self.speeds()
        if not low <= spec.speed <= high:
            return f"{self.title} speaks at {low:g} to {high:g}, not {spec.speed:g}{who}"
        return ""

    # speaking
    def synthesize(self, text: str, spec: Spec) -> bytes:
        """A WAV of the text in that voice, at that speed. EngineError says why not."""
        if self.state == "starting":
            self.wait_ready()
        if self.state != "ready":
            raise EngineError(self.reason or f"{self.title} isn't running")
        parts = []
        for piece in split_text(text, MAX_TEXT):
            reply = self.call("POST", "/speak", {"text": piece, "voice": spec.voice, "speed": spec.speed})
            if not isinstance(reply, dict) or not reply.get("audio"):
                raise EngineError(f"{self.title}: /speak returned no audio")
            parts.append(base64.b64decode(reply["audio"]))
        return join_wavs(parts)


def models_folder(setting: str = "") -> Path:
    return Path(setting).expanduser() if setting else paths.models_dir("kokoro")


def missing_files(folder: Path) -> list[str]:
    return [f for f in MODEL_FILES if not (folder / f).is_file()]


def gpu_build() -> bool:
    """setup installed the GPU build of onnxruntime for Kokoro (it writes which one it chose)."""
    p = paths.runtime_dir("kokoro") / "variant.txt"
    return p.exists() and p.read_text().strip() == "gpu"


class Kokoro(Engine):
    """Kokoro (kokoro-onnx), on the GPU when setup installed the GPU build: kokoro/kokoro_service.py."""
    name, title = "kokoro", "Kokoro"

    def auto_device(self) -> str:
        return "cuda" if gpu_build() else "cpu"

    def launch(self) -> list[str]:
        python, folder = paths.runtime_python(self.name), models_folder(self.conf.get("models", ""))
        if not python.exists():
            raise EngineError(f"Kokoro isn't set up: {self.setup_hint()}")
        if missing := missing_files(folder):
            raise EngineError(f"no {', '.join(missing)} in {folder}: {self.setup_hint()}")
        return [str(python), str(paths.PACKAGE / "kokoro" / "kokoro_service.py"), "--models", str(folder),
                "--port", str(self.port), "--device", self.device]


QWEN_MODEL = "Qwen3-TTS-12Hz-0.6B-CustomVoice"  # setup fetches it from Hugging Face (Qwen/…), into models/qwen/


def qwen_model(setting: str = "") -> Path:
    return Path(setting).expanduser() if setting else paths.models_dir("qwen") / QWEN_MODEL


def qwen_gpu() -> bool:
    """setup found an NVIDIA GPU for Qwen (it writes cpu or gpu)."""
    p = paths.runtime_dir("qwen") / "variant.txt"
    return p.exists() and p.read_text().strip() == "gpu"


class Qwen(Engine):
    """Qwen3-TTS (the 0.6B CustomVoice model: its built-in speakers are the voices), torch on the GPU:
    qwen/qwen_service.py. It has no speed of its own: the service stretches what it says (SES-33)."""
    name, title = "qwen", "Qwen"
    start_timeout = 300.0  # torch and the model load slower than Kokoro

    def auto_device(self) -> str:
        return "cuda" if qwen_gpu() else "cpu"

    def launch(self) -> list[str]:
        python, model = paths.runtime_python(self.name), qwen_model(self.conf.get("model", ""))
        if not python.exists():
            raise EngineError(f"Qwen isn't set up: {self.setup_hint()}")
        if not (model / "config.json").is_file():
            raise EngineError(f"no Qwen model in {model}: {self.setup_hint()}")
        return [str(python), str(paths.PACKAGE / "qwen" / "qwen_service.py"), "--model", str(model),
                "--port", str(self.port), "--device", self.device]


KINDS: dict[str, type[Engine]] = {"kokoro": Kokoro, "qwen": Qwen}


class Engines:
    """The engines a session's voices use, by name: each started on its own, each voice checked against its engine
    once it's up; a line goes to its voice's engine."""

    def __init__(self, engines: dict[str, Engine], voices: dict[str, Spec] | None = None):
        self.engines, self.voices = engines, voices or {}

    @classmethod
    def for_voices(cls, values: dict) -> "Engines":
        """From the settings: the engines [voices] names, with their [engines.NAME] settings."""
        voices = {role: parse_spec(text) for role, text in values["voices"].items()}
        names = dict.fromkeys(s.engine for s in voices.values())
        return cls({n: KINDS[n](values["engines"][n]) for n in names}, voices)

    def __iter__(self):
        return iter(self.engines.items())

    def start(self):
        """Every engine started at once (each may take a while to load); then the voices on it checked."""
        threads = [threading.Thread(target=e.start, daemon=True) for e in self.engines.values()]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for role, spec in self.voices.items():
            e = self.engines[spec.engine]
            if e.state == "ready":
                try:
                    why = e.problem(spec, role)
                except EngineError as err:
                    why = str(err)
                if why:
                    e.fail(why)

    def failed(self) -> list[Engine]:
        return [e for e in self.engines.values() if e.state == "failed"]

    def managed(self) -> bool:
        """Some engine is a service we started (stop() ends it)."""
        return any(e.proc is not None for e in self.engines.values())

    def stop(self):
        for e in self.engines.values():
            e.stop()

    def synthesize(self, text: str, spec: Spec) -> bytes:
        e = self.engines.get(spec.engine)
        if e is None:
            raise EngineError(f"{spec.engine} isn't one of this session's engines")
        return e.synthesize(text, spec)
