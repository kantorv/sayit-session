"""Choosing the voices on a screen (SES-36): the list's focus and scrolling, the picker driven by keys, samples
played in the background, and voices pick writing the settings (the screen and the keys faked)."""
import sys
import time

import pytest

from conftest import FakeKokoro
from sayit_session import cli, picker, settings as sm, tts


def plain(text, style):
    return text


def test_a_menu_moves_and_scrolls_to_keep_its_focus_in_view():
    m = picker.Menu(30)
    assert list(m.window(5)) == [0, 1, 2, 3, 4]
    for _ in range(7):
        m.move("down")
    assert m.focus == 7 and list(m.window(5)) == [3, 4, 5, 6, 7]
    m.move("end")
    assert m.focus == 29 and list(m.window(5)) == [25, 26, 27, 28, 29]
    m.move("pageup", page=10)
    assert m.focus == 19 and list(m.window(5)) == [19, 20, 21, 22, 23]
    m.move("home")
    assert m.focus == 0 and list(m.window(5))[0] == 0
    assert not m.move("x") and picker.Menu(0).window(5) == range(0, 0)


VOICES = [{"id": "zf_xiaobei", "lang": "cmn", "gender": "female"},
          {"id": "af_bella", "lang": "en-us", "gender": "female"},
          {"id": "bf_emma", "lang": "en-gb", "gender": "female"},
          {"id": "af_heart", "lang": "en-us", "gender": "female"},
          {"id": "am_michael", "lang": "en-us", "gender": "male"}]


class FakeSampler:
    def __init__(self):
        self.played, self.state, self.spec, self.error = [], "", None, ""

    def toggle(self, spec):
        if self.state == "playing" and self.spec == spec:
            self.stop()
        else:
            self.play(spec)

    def play(self, spec):
        self.played.append(str(spec))
        self.state, self.spec = "playing", spec

    def stop(self):
        self.state = ""


def make(sampler=None):
    current = {r: tts.parse_spec(sm.DEFAULTS["voices"][r]) for r in picker.ROLES}
    return picker.VoicePicker("kokoro", current, VOICES, dict(current), sampler)


def screen(p, height=30):
    return p.lines(120, height, plain)


def test_english_voices_come_first():
    assert [v["id"] for v in make().voices] == ["af_bella", "af_heart", "am_michael", "bf_emma", "zf_xiaobei"]


def test_enter_sets_the_voice_for_the_role_in_view_and_stays():
    p = make()
    assert p.roles == ["reader", "teacher", "you"] and p.focused() == tts.Spec("kokoro", "af_heart", 1.0)
    p.key("up")  # af_bella
    p.key("\n")
    assert p.roles[p.role] == "reader" and p.note == "the reader: kokoro:af_bella@1 (s saves)"
    p.key("right")
    assert p.roles[p.role] == "teacher" and p.focused().voice == "bf_emma"  # each role starts on its own voice
    p.key("\t")
    p.key("down")
    p.key("\n")
    assert p.chosen["you"] == tts.Spec("kokoro", "bf_emma", 0.9)  # the role's own speed
    p.key("s")
    assert p.done == "save"
    assert {r: str(v) for r, v in p.changes().items()} == {"reader": "kokoro:af_bella@1", "you": "kokoro:bf_emma@0.9"}


def test_space_plays_the_voice_in_focus_and_stops_it():
    s = FakeSampler()
    p = make(s)
    p.key("space")
    assert s.played == ["kokoro:af_heart@1"] and s.state == "playing"
    assert "▶ playing af_heart   space: stop" in "\n".join(screen(p))
    p.key("space")
    assert s.state == "" and "space: hear the voice in focus" in "\n".join(screen(p))
    s.state, s.error = "failed", "the audio command (pw-play) failed (1): no sink"
    assert "✗ the audio command (pw-play) failed (1): no sink" in "\n".join(screen(p))


def test_autoplay_plays_each_voice_rested_on():
    s = FakeSampler()
    p = make(s)
    p.key("a", now=10.0)
    p.tick(10.2)
    assert s.played == []  # not yet: still moving, maybe
    p.tick(10.6)
    assert s.played == ["kokoro:af_heart@1"]
    p.tick(11.5)
    assert s.played == ["kokoro:af_heart@1"]  # once
    p.key("down", now=12.0)
    p.key("down", now=12.1)
    p.tick(12.7)
    assert s.played[-1] == "kokoro:bf_emma@1" and len(s.played) == 2  # am_michael was passed by
    p.key("a", now=13.0)
    p.key("up", now=13.1)
    p.tick(14.0)
    assert len(s.played) == 2 and s.state == ""


def test_q_asks_first_when_something_is_set():
    p = make()
    p.key("q")
    assert p.done == "quit"  # nothing set: straight out
    p = make()
    p.key("up")
    p.key("\n")
    p.key("q")
    assert p.done == "" and "not saved yet: s saves, q again leaves without saving" in "\n".join(screen(p))
    p.key("down")  # anything else: the question is off
    p.key("q")
    assert p.done == ""
    p.key("q")
    assert p.done == "quit" and p.changes()


def test_the_screen_tabs_the_change_and_the_keys_at_the_bottom():
    p = make()
    p.key("right")
    p.key("up")
    p.key("up")
    p.key("\n")
    lines = screen(p)
    text = "\n".join(lines)
    assert lines[0] == "Choose the voices · kokoro, 5 voices"
    assert " Reader    Teacher    You " in lines[2]
    assert "the Teacher: now kokoro:bf_emma@1  →  kokoro:af_heart@1 (not saved)" in text
    assert "▸ af_heart" in text and "● set" in text and "○ now ★ suggested" in text
    assert len(lines) == 30 and lines[-1].startswith("↑ ↓ voice · space play/stop · a autoplay · Enter use it for "
                                                     "the teacher")
    assert len(screen(p, 12)) == 12 and screen(p, 12)[-1].startswith("↑ ↓ voice")  # the list scrolls; keys stay


def player_script(tmp_path, body):
    script = tmp_path / "bin" / "fake-player"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


def wait(cond, timeout=5):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    return cond()


def test_a_sample_is_voiced_and_played_in_the_background(tmp_path):
    k = FakeKokoro()
    try:
        played = tmp_path / "played.log"
        e = tts.Kokoro({"port": k.port})
        e.start()
        s = picker.Sampler(tts.Engines({"kokoro": e}), player_script(tmp_path, f'echo "$1" >> {played}; sleep 1'))
        spec = tts.Spec("kokoro", "bf_emma", 1.1)
        s.toggle(spec)
        assert wait(lambda: s.state == "playing") and played.exists()
        assert k.requests[0]["voice"] == "bf_emma" and k.requests[0]["speed"] == 1.1
        assert "This is bf emma." in k.requests[0]["text"]
        s.toggle(spec)  # space again: stopped
        assert s.state == "" and s.proc is None
        s.play(spec)  # the same sample again: not voiced again
        assert wait(lambda: s.state == "playing") and len(k.requests) == 1
        s.close()
        assert not s.folder.exists()
    finally:
        k.close()


def test_an_audio_command_that_fails_is_said(tmp_path):
    k = FakeKokoro()
    try:
        e = tts.Kokoro({"port": k.port})
        e.start()
        s = picker.Sampler(tts.Engines({"kokoro": e}), player_script(tmp_path, "echo 'no sink' >&2; exit 3"))
        s.play(tts.Spec("kokoro", "bf_emma"))
        assert wait(lambda: s.state == "failed")
        assert s.error.startswith("the audio command (") and s.error.endswith("failed (3): no sink")
        s.close()
    finally:
        k.close()


@pytest.fixture
def two(monkeypatch, capsys):
    """Kokoro and Qwen services answering (fakes), and a terminal."""
    kokoro, qwen = FakeKokoro(), FakeKokoro(voices=("Ryan", "Aiden"))
    sm.ensure_global()
    sm.set_value("engines.kokoro.port", str(kokoro.port))
    sm.set_value("engines.qwen.port", str(qwen.port))
    sm.set_value("voices.you", "kokoro:bf_emma@0.9")  # the fake has af_heart and bf_emma
    monkeypatch.setattr(cli, "terminal", lambda: True)
    yield kokoro, qwen
    kokoro.close()
    qwen.close()


def test_voices_pick_engine_starts_only_that_one_and_writes_the_choices(two, monkeypatch, capsys):
    seen = []

    def keys(p, paint):
        seen.append((p.engine, [v["id"] for v in p.voices]))
        for k in ("right", "up", "\n", "s"):  # the teacher: af_heart
            p.key(k)
    monkeypatch.setattr(picker, "show", keys)
    started, start = [], tts.Engine.start

    def spy(self, wait=True):
        started.append(self.name)
        return start(self, wait)
    monkeypatch.setattr(tts.Engine, "start", spy)
    assert cli.main(["voices", "pick", "kokoro"]) == 0
    assert started == ["kokoro"] and seen == [("kokoro", ["af_heart", "bf_emma"])]
    out = capsys.readouterr().out
    assert "voices.teacher = 'kokoro:af_heart@1'  (was kokoro:bf_emma@1)" in out
    assert sm.resolve()[0]["voices"]["teacher"] == "kokoro:af_heart@1"


def test_voices_pick_asks_which_engine_first(two, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(picker, "show", lambda p, paint: seen.append(p.engine) or p.key("q"))
    for answer, engine in (("2", "qwen"), ("", "kokoro"), ("qwen", "qwen")):
        monkeypatch.setattr("builtins.input", lambda prompt="", a=answer: a)
        assert cli.main(["voices", "pick"]) == 0 and seen[-1] == engine
    monkeypatch.setattr("builtins.input", lambda prompt="": "q")
    assert cli.main(["voices", "pick"]) == 0 and len(seen) == 3
    assert "1. kokoro" in capsys.readouterr().out
    assert cli.main(["voices", "pick", "piper"]) == 2
    assert "no engine 'piper'" in capsys.readouterr().err


def test_voices_pick_needs_a_terminal(capsys):
    assert cli.main(["voices", "pick"]) == 2
    assert "voices pick needs a terminal" in capsys.readouterr().err
