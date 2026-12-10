#!/usr/bin/env python3
"""Sayit's Kokoro service (AET-59): the model loads once and stays warm; one HTTP request per line.

Self-contained on purpose: it imports nothing of sayit, so any Python that has kokoro-onnx (with onnxruntime, or
onnxruntime-gpu for CUDA) and numpy can run it by path, which lets the engine have its own environment (DESIGN-v2.md
§8.3). Replaces talking-head-tts's scripts/tts_server.py, keeping the protocol sayit's http adapter speaks:

  GET  /health   {"ok", "model", "device", "voices", "sample_rate", "load_s", "requests"}
  GET  /options  /health plus {"voices": [{"id", "lang", "gender"}], "languages", "defaults", "ranges", "max_text"}
  POST /speak    {"text", "voice"?, "speed"?, "lang"?, "trim"?}
                 -> {"audio" (base64 WAV, 16-bit mono), "sample_rate", "duration_s", "voice", "device", "synth_s"}

    python kokoro_service.py --models DIR [--port 31622] [--host 127.0.0.1] [--device cpu|cuda] [--threads N]

DIR holds kokoro-v1.0.onnx and voices-v1.0.bin. With --device cuda it runs on the GPU when onnxruntime has the
CUDA provider, else it says so and runs on the CPU. Plain HTTP on localhost, the standard library's server.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODEL_FILE, VOICES_FILE = "kokoro-v1.0.onnx", "voices-v1.0.bin"
MAX_TEXT = 2000  # characters per request: a sentence or a short paragraph
# A voice id's first letter is its language, its second f or m.
LANGUAGE_OF_VOICE = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it", "j": "ja", "p": "pt-br",
                     "z": "cmn"}
LANGUAGES = sorted(set(LANGUAGE_OF_VOICE.values()))
DEFAULTS = {"speed": 1.0, "lang": "en-us", "trim": True}
RANGES = {"speed": [0.5, 2.0]}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--models", required=True, type=Path, help=f"the folder with {MODEL_FILE} and {VOICES_FILE}")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=31622)
    p.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    p.add_argument("--threads", type=int, default=min(os.cpu_count() or 4, 8),
                   help="ONNX Runtime CPU threads (default: the cores, at most 8; 0: onnxruntime's own choice). "
                        "Measured: 4 on a 4-core PC is ~17%% faster than onnxruntime's choice; 8 best on 20 cores")
    p.add_argument("--voice", default="af_heart", help="the voice when a request names none")
    return p.parse_args(argv)


def espeak_config():
    """An EspeakConfig espeak-ng can open, or None for its default. espeak-ng copies its data path into a ~160-char
    buffer, so a venv under a long path silently falls back to a missing data dir: then the data (18 MB) is copied
    once to a short temporary path, keyed by its fingerprint, and used from there."""
    import espeakng_loader
    from kokoro_onnx.config import EspeakConfig
    data = Path(espeakng_loader.get_data_path())
    if len(str(data)) <= 150:
        return None
    fingerprint = hashlib.sha1("\n".join(f"{p.relative_to(data)}:{p.stat().st_size}"
                                         for p in sorted(data.rglob("*")) if p.is_file()).encode()).hexdigest()
    short = Path(tempfile.gettempdir()) / f"sayit-espeak-{fingerprint[:12]}"
    if not (short / ".source").is_file():
        tmp = Path(tempfile.mkdtemp(prefix=f"{short.name}.tmp-{os.getpid()}-", dir=short.parent))
        try:
            shutil.copytree(data, tmp, dirs_exist_ok=True)
            (tmp / ".source").write_text(str(data))
            try:
                os.rename(tmp, short)
            except OSError:  # another process published it first
                shutil.rmtree(tmp, ignore_errors=True)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    return EspeakConfig(data_path=str(short))


def wav_bytes(samples, rate: int) -> bytes:
    """Float samples (-1..1) as a 16-bit mono WAV."""
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class Engine:
    """One Kokoro session, one synthesis at a time."""

    def __init__(self, args):
        import onnxruntime as ort
        from kokoro_onnx import Kokoro
        ort.set_default_logger_severity(3)
        model, voices = args.models / MODEL_FILE, args.models / VOICES_FILE
        missing = [str(p) for p in (model, voices) if not p.is_file()]
        if missing:
            sys.exit(f"kokoro_service: missing {', '.join(missing)} (sayit models add kokoro, or set its path)")
        self.args, self.requests, self.note = args, 0, ""
        providers = ["CPUExecutionProvider"]
        self.device = "cpu"
        if args.device == "cuda":
            if "CUDAExecutionProvider" in ort.get_available_providers():
                providers, self.device = ["CUDAExecutionProvider", "CPUExecutionProvider"], "cuda"
            else:
                self.note = "asked for cuda, but this onnxruntime has no CUDA provider: on the CPU"
                print(f"kokoro_service: {self.note}", file=sys.stderr, flush=True)
        options = ort.SessionOptions()
        if args.threads:
            options.intra_op_num_threads = args.threads
        t0 = time.perf_counter()
        session = ort.InferenceSession(str(model), options, providers=providers)
        self.kokoro = Kokoro.from_session(session, str(voices), espeak_config=espeak_config())
        self.kokoro.create("Warm up.", voice=args.voice)  # the first run includes kernel and graph setup
        self.load_s = round(time.perf_counter() - t0, 2)
        self.voices = list(self.kokoro.get_voices())
        self.lock = threading.Lock()

    def health(self) -> dict:
        return {"ok": True, "model": MODEL_FILE, "device": self.device, "voices": len(self.voices),
                "default_voice": self.args.voice, "sample_rate": 24000, "load_s": self.load_s,
                "requests": self.requests, **({"note": self.note} if self.note else {})}

    def options(self) -> dict:
        voices = [{"id": v, "lang": LANGUAGE_OF_VOICE.get(v[0]), "gender": {"f": "female", "m": "male"}.get(v[1:2])}
                  for v in self.voices]
        return {**self.health(), "voices": voices, "languages": LANGUAGES, "defaults": DEFAULTS, "ranges": RANGES,
                "max_text": MAX_TEXT}

    def speak(self, text: str, voice: str, speed: float, lang: str, trim: bool) -> dict:
        with self.lock:
            t0 = time.perf_counter()
            audio, rate = self.kokoro.create(text, voice=voice, speed=speed, lang=lang, trim=trim)
            synth_s = time.perf_counter() - t0
        self.requests += 1
        return {"audio": base64.b64encode(wav_bytes(audio, rate)).decode(), "sample_rate": rate,
                "duration_s": round(len(audio) / rate, 3), "voice": voice, "device": self.device,
                "synth_s": round(synth_s, 3)}


def check(req: dict, engine: Engine) -> tuple[dict | None, str]:
    """The request's parameters, checked: (params, "") or (None, the reason)."""
    try:
        text = str(req.get("text", "")).strip()
        params = {"text": text, "voice": req.get("voice") or engine.args.voice,
                  "speed": float(req.get("speed", DEFAULTS["speed"])),
                  "lang": str(req.get("lang") or DEFAULTS["lang"]), "trim": bool(req.get("trim", DEFAULTS["trim"]))}
    except (TypeError, ValueError) as e:
        return None, f"bad request: {e}"
    if not text:
        return None, "text is empty"
    if len(text) > MAX_TEXT:
        return None, f"text is longer than {MAX_TEXT} characters"
    if params["voice"] not in engine.voices:
        return None, f"unknown voice: {params['voice']}"
    if params["lang"] not in LANGUAGES:
        return None, f"unknown language: {params['lang']}"
    low, high = RANGES["speed"]
    if not low <= params["speed"] <= high:
        return None, f"speed should be between {low} and {high}"
    return params, ""


def handler(engine: Engine):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # keep-alive: the server sends a request per sentence

        def reply(self, code: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/health":
                return self.reply(200, engine.health())
            if path == "/options":
                return self.reply(200, engine.options())
            self.reply(404, {"error": f"no such path: {self.path}"})

        def do_POST(self):
            if self.path.split("?")[0] != "/speak":
                return self.reply(404, {"error": f"no such path: {self.path}"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError as e:
                return self.reply(400, {"error": f"bad request: {e}"})
            params, reason = check(req if isinstance(req, dict) else {}, engine)
            if params is None:
                return self.reply(400, {"error": reason})
            try:
                self.reply(200, engine.speak(**params))
            except ValueError as e:  # Kokoro's own checks
                self.reply(400, {"error": str(e)})

        def log_message(self, fmt, *args):  # one short line per request, on stderr (the engine's log)
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} {self.address_string()} {fmt % args}\n")

    return Handler


def main(argv=None):
    args = parse_args(argv)
    engine = Engine(args)
    server = ThreadingHTTPServer((args.host, args.port), handler(engine))
    print(f"kokoro_service: Kokoro on {engine.device}, loaded in {engine.load_s} s, http://{args.host}:{args.port}",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
