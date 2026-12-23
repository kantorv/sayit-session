"""Fakes for the tests: a Claude Code transcript writer, a `claude` command, a Kokoro service, an engine. Every folder
sayit-session uses is moved under the test's tmp_path: no test touches the user's settings, data or sessions."""
import base64
import io
import json
import math
import os
import struct
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# Outside a test too (a thread that outlives its test, when the fixture below has put the variables back): never the
# user's real folders.
for _name in ("CONFIG", "DATA", "CLAUDE_PROJECTS"):
    os.environ[f"SAYIT_SESSION_{_name}"] = os.path.join(tempfile.gettempdir(), "sayit-session-tests-late", _name.lower())

_n = 0


def make_wav(seconds: float = 0.2, rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                               for i in range(int(seconds * rate))))
    return out.getvalue()


class Transcript:
    """A Claude Code transcript (JSONL) in the shapes last_message.py reads."""

    def __init__(self, path: Path, cwd="/home/me/project", title="Fixing the tests"):
        self.path, self.cwd, self.last = path, cwd, None
        path.parent.mkdir(parents=True, exist_ok=True)
        self.write({"type": "ai-title", "aiTitle": title, "sessionId": path.stem})

    def write(self, *entries):
        with self.path.open("a") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def entry(self, type_, **kw):
        global _n
        _n += 1
        e = {"type": type_, "uuid": f"{type_[0]}{_n:04d}", "parentUuid": self.last, "cwd": self.cwd,
             "sessionId": self.path.stem, "timestamp": f"2026-12-10T11:{_n % 60:02d}:00Z", **kw}
        self.last = e["uuid"]
        return e

    def turn(self, said: str, answer: str) -> str:
        prompt = self.entry("user", message={"role": "user", "content": said})
        reply = self.entry("assistant", message={"role": "assistant", "content": [{"type": "text", "text": answer}],
                                                 "stop_reason": "end_turn"})
        done = self.entry("system", subtype="turn_duration", durationMs=1200)
        self.write(prompt, reply, done)
        return reply["uuid"]


FAKE_CLAUDE = r'''#!/usr/bin/env python3
"""A fake `claude -p`: the Teacher's JSON from verdicts.json (by the message), else the reply "for the ear"."""
import json, os, re, sys
args = sys.argv[1:]
system = args[args.index("--system-prompt") + 1]
text = sys.stdin.read()
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "calls.log"), "a") as f:
    f.write(json.dumps({"teacher": "English teacher" in system, "input": text}) + "\n")
if os.path.exists(os.path.join(here, "fail")):
    sys.exit("the model is down")
m = re.search(r"<message>(.*?)</message>", text, re.S)
message = m.group(1).strip() if m else ""
if "English teacher" in system:
    verdicts = json.load(open(os.path.join(here, "verdicts.json")))
    v = verdicts.get(message, {"level": 0, "type": "", "teacher": "", "corrected": message})
    print("Here you go:\n" + json.dumps(v))
else:
    print("For the ear: " + message)
'''


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Every folder in tmp_path; the fake claude; a player command that plays nothing."""
    monkeypatch.setenv("SAYIT_SESSION_CONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("SAYIT_SESSION_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("SAYIT_SESSION_CLAUDE_PROJECTS", str(tmp_path / "projects"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    claude = bin_dir / "claude"
    claude.write_text(FAKE_CLAUDE.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
    claude.chmod(0o755)
    (bin_dir / "verdicts.json").write_text("{}")
    monkeypatch.setenv("SAYIT_SESSION_CLAUDE", str(claude))
    monkeypatch.setenv("SAYIT_SESSION_PLAYER", "true")
    # the engines' ports: free ones, never the real defaults, where the user's own engines may be answering
    from sayit_session import settings as sm, setup
    text = sm.GLOBAL_TEXT
    for name, engine in sm.DEFAULTS["engines"].items():
        port = setup.free_port()
        text = text.replace(f"port = {engine['port']}", f"port = {port}")
        monkeypatch.setitem(engine, "port", port)
    monkeypatch.setattr(sm, "GLOBAL_TEXT", text)
    return tmp_path


class FakeClaude:
    def __init__(self, folder: Path):
        self.folder = folder

    def verdict(self, message: str, **v):
        p = self.folder / "verdicts.json"
        data = json.loads(p.read_text())
        data[message] = v
        p.write_text(json.dumps(data))

    def calls(self, teacher: bool | None = None) -> list[dict]:
        p = self.folder / "calls.log"
        rows = [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []
        return [r for r in rows if teacher is None or r["teacher"] == teacher]

    def fail(self, on: bool = True):
        p = self.folder / "fail"
        p.write_text("") if on else p.unlink(missing_ok=True)


@pytest.fixture
def claude(isolated):
    return FakeClaude(isolated / "bin")


@pytest.fixture
def projects(isolated):
    return isolated / "projects"


@pytest.fixture
def session(projects):
    return Transcript(projects / "-home-me-project" / "ea55d16c-0000-4000-8000-000000000001.jsonl")


class FakeEngine:
    """Kokoro without Kokoro: a short WAV per line; records what it said."""

    def __init__(self):
        self.said: list[tuple[str, str, float]] = []
        self.state, self.reason, self.info, self.proc = "ready", "", {"device": "cpu", "managed": True}, None
        self.fail = False
        self.lock = threading.Lock()

    def synthesize(self, text, spec):
        from sayit_session.tts import EngineError
        if self.fail:
            raise EngineError("Kokoro is down")
        with self.lock:
            self.said.append((text, spec.voice, spec.speed))
        return make_wav(0.05)


@pytest.fixture
def engine():
    return FakeEngine()


class FakeKokoro:
    """A Kokoro service (any engine's: they all speak it) speaking the protocol (GET /health, /options; POST /speak), on a free port."""

    def __init__(self, voices=("af_heart", "bf_emma"), speeds=(0.5, 2.0)):
        self.requests, self.voices, self.speeds = [], list(voices), list(speeds)
        svc = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/health":
                    return self.reply(200, {"ok": True, "device": "cpu"})
                if self.path == "/options":
                    return self.reply(200, {"voices": [{"id": v, "lang": "en-us", "gender": "female"}
                                                       for v in svc.voices], "ranges": {"speed": svc.speeds}})
                self.reply(404, {"error": "no"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                svc.requests.append(body)
                self.reply(200, {"audio": base64.b64encode(make_wav(0.1)).decode(), "duration_s": 0.1})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def kokoro():
    k = FakeKokoro()
    yield k
    k.close()
