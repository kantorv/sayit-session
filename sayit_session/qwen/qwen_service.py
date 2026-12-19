#!/usr/bin/env python3
"""sayit-session's Qwen service (SES-33): Qwen3-TTS's 0.6B CustomVoice model loads once and stays warm; one HTTP
request per line. It speaks the protocol every sayit-session engine speaks (the one Kokoro's service set):

  GET  /health   {"ok", "model", "device", "voices", "sample_rate", "load_s", "requests"}
  GET  /options  /health plus {"voices": [{"id", "lang", "gender", "about"}], "languages", "defaults", "ranges",
                 "max_text"}
  POST /speak    {"text", "voice"?, "speed"?, "lang"?}
                 -> {"audio" (base64 WAV, 16-bit mono), "sample_rate", "duration_s", "voice", "device", "synth_s"}

    python qwen_service.py --model DIR [--port 31633] [--host 127.0.0.1] [--device cpu|cuda] [--language English]

Self-contained on purpose: it imports nothing of sayit-session, so the Python setup made for it (qwen-tts, torch) runs
it by path. The voices are the model's built-in speakers. The model has no speed of its own: what it says is stretched
to the speed asked (WSOLA: the pitch stays). Plain HTTP on localhost, the standard library's server.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_TEXT = 2000  # characters per request
# The built-in speakers (Qwen3-TTS's README): their own language, gender, and how they sound. Each can speak any of
# the model's languages; their own sounds best.
SPEAKERS = {
    "Vivian": ("zh", "female", "bright, slightly edgy young female voice"),
    "Serena": ("zh", "female", "warm, gentle young female voice"),
    "Uncle_Fu": ("zh", "male", "seasoned male voice with a low, mellow timbre"),
    "Dylan": ("zh", "male", "youthful Beijing male voice with a clear, natural timbre"),
    "Eric": ("zh", "male", "lively Chengdu male voice with a slightly husky brightness"),
    "Ryan": ("en", "male", "dynamic male voice with strong rhythmic drive"),
    "Aiden": ("en", "male", "sunny American male voice with a clear midrange"),
    "Ono_Anna": ("ja", "female", "playful Japanese female voice with a light, nimble timbre"),
    "Sohee": ("ko", "female", "warm Korean female voice with rich emotion"),
}
DEFAULTS = {"speed": 1.0, "voice": "Ryan"}
RANGES = {"speed": [0.5, 2.0]}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--model", required=True, type=Path, help="the model's folder (Qwen3-TTS-12Hz-0.6B-CustomVoice)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=31633)
    p.add_argument("--device", choices=["cpu", "cuda"], default="cuda")
    p.add_argument("--language", default="English",
                   help="the language a request is said in when it names none (English, Auto, Chinese …)")
    return p.parse_args(argv)


def stretch(samples, rate: float, sample_rate: int):
    """Speech `rate` times faster (above 1) or slower, its pitch kept: WSOLA. Frames of 30 ms are taken from the
    input every 15 ms x rate, each moved by up to 10 ms to where it best continues the frame before it (the most
    alike, by cross-correlation), and overlapped-added under a Hann window."""
    import numpy as np
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if abs(rate - 1.0) < 1e-3 or len(x) < sample_rate // 20:
        return x
    win = int(sample_rate * 0.03)
    hop = win // 2
    tol = int(sample_rate * 0.01)
    window = np.hanning(win).astype(np.float32)
    want = int(len(x) / rate)
    padded = np.concatenate([np.zeros(tol, np.float32), x, np.zeros(win + tol + int(hop * rate) + 1, np.float32)])
    out = np.zeros(want + win, np.float32)
    norm = np.zeros(want + win, np.float32)
    prev = tol
    for k, at in enumerate(range(0, want, hop)):
        center = tol + int(k * hop * rate)
        if k == 0:
            pos = center
        else:
            natural = padded[prev + hop:prev + hop + win]
            region = padded[center - tol:center + tol + win]
            if len(region) < 2 * tol + win or len(natural) < win:
                break
            pos = center - tol + int(np.argmax(np.correlate(region, natural, mode="valid")))
        frame = padded[pos:pos + win]
        if len(frame) < win:
            break
        out[at:at + win] += frame * window
        norm[at:at + win] += window
        prev = pos
    norm[norm < 1e-3] = 1.0
    return (out / norm)[:want]


def wav_bytes(samples, rate: int) -> bytes:
    """Float samples (-1..1) as a 16-bit mono WAV."""
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype=np.float32).reshape(-1), -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class Engine:
    """One Qwen3-TTS model, one synthesis at a time."""

    def __init__(self, args):
        import torch
        from qwen_tts import Qwen3TTSModel
        if not (args.model / "config.json").is_file():
            sys.exit(f"qwen_service: no model in {args.model} (sayit-session setup qwen)")
        self.args, self.requests, self.note = args, 0, ""
        self.device = "cpu"
        if args.device == "cuda":
            if torch.cuda.is_available():
                self.device = "cuda"
            else:
                self.note = "asked for cuda, but torch sees no GPU: on the CPU"
                print(f"qwen_service: {self.note}", file=sys.stderr, flush=True)
        t0 = time.perf_counter()
        self.model = Qwen3TTSModel.from_pretrained(
            str(args.model), device_map="cuda:0" if self.device == "cuda" else "cpu",
            dtype=torch.bfloat16 if self.device == "cuda" else torch.float32, attn_implementation="sdpa")
        known = self.model.get_supported_speakers() or list(SPEAKERS)
        self.voices = [next((s for s in SPEAKERS if s.lower() == str(v).lower()), str(v)) for v in known]
        self.languages = [str(lang) for lang in (self.model.get_supported_languages() or [])]
        _, self.rate = self.model.generate_custom_voice(text="Warm up.", speaker=self.voices[0],
                                                        language=args.language)  # the first run sets things up
        self.load_s = round(time.perf_counter() - t0, 2)
        self.lock = threading.Lock()

    def health(self) -> dict:
        return {"ok": True, "model": self.args.model.name, "device": self.device, "voices": len(self.voices),
                "default_voice": DEFAULTS["voice"], "sample_rate": self.rate, "load_s": self.load_s,
                "requests": self.requests, **({"note": self.note} if self.note else {})}

    def options(self) -> dict:
        voices = [{"id": v, "lang": SPEAKERS.get(v, ("", "", ""))[0], "gender": SPEAKERS.get(v, ("", "", ""))[1],
                   "about": SPEAKERS.get(v, ("", "", ""))[2]} for v in self.voices]
        return {**self.health(), "voices": voices, "languages": self.languages,
                "defaults": {**DEFAULTS, "lang": self.args.language}, "ranges": RANGES, "max_text": MAX_TEXT}

    def speak(self, text: str, voice: str, speed: float, lang: str) -> dict:
        with self.lock:
            t0 = time.perf_counter()
            wavs, rate = self.model.generate_custom_voice(text=text, speaker=voice, language=lang)
            audio = stretch(wavs[0], speed, rate)
            synth_s = time.perf_counter() - t0
        self.requests += 1
        return {"audio": base64.b64encode(wav_bytes(audio, rate)).decode(), "sample_rate": rate,
                "duration_s": round(len(audio) / rate, 3), "voice": voice, "device": self.device,
                "synth_s": round(synth_s, 3)}


def check(req: dict, voices: list[str], language: str) -> tuple[dict | None, str]:
    """The request's parameters, checked: (params, "") or (None, the reason)."""
    try:
        text = str(req.get("text", "")).strip()
        params = {"text": text, "voice": req.get("voice") or DEFAULTS["voice"],
                  "speed": float(req.get("speed", DEFAULTS["speed"])), "lang": str(req.get("lang") or language)}
    except (TypeError, ValueError) as e:
        return None, f"bad request: {e}"
    if not text:
        return None, "text is empty"
    if len(text) > MAX_TEXT:
        return None, f"text is longer than {MAX_TEXT} characters"
    if params["voice"] not in voices:
        return None, f"unknown voice: {params['voice']}"
    low, high = RANGES["speed"]
    if not low <= params["speed"] <= high:
        return None, f"speed should be between {low} and {high}"
    return params, ""


def handler(engine: Engine):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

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
            params, reason = check(req if isinstance(req, dict) else {}, engine.voices, engine.args.language)
            if params is None:
                return self.reply(400, {"error": reason})
            try:
                self.reply(200, engine.speak(**params))
            except (ValueError, RuntimeError) as e:  # the model's own checks, or out of GPU memory
                self.reply(500 if isinstance(e, RuntimeError) else 400, {"error": str(e)[:300]})

        def log_message(self, fmt, *args):
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} {self.address_string()} {fmt % args}\n")

    return Handler


def main(argv=None):
    args = parse_args(argv)
    engine = Engine(args)
    server = ThreadingHTTPServer((args.host, args.port), handler(engine))
    print(f"qwen_service: {args.model.name} on {engine.device}, loaded in {engine.load_s} s, "
          f"http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
