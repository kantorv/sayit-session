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


VOICES = [{"engine": "qwen", "id": "Aiden", "lang": "en", "gender": "male", "about": "sunny American"},
          {"engine": "kokoro", "id": "zf_xiaobei", "lang": "cmn", "gender": "female"},
          {"engine": "kokoro", "id": "af_bella", "lang": "en-us", "gender": "female"},
          {"engine": "kokoro", "id": "bf_emma", "lang": "en-gb", "gender": "female"},
          {"engine": "kokoro", "id": "af_heart", "lang": "en-us", "gender": "female"},
          {"engine": "kokoro", "id": "am_michael", "lang": "en-us", "gender": "male"}]


class FakeSampler:
    def __init__(self):
        self.played, self.state = [], ""

    def play(self, spec):
        self.played.append(str(spec))

    def stop(self):
        self.state = ""


def make(sampler=None):
    current = {r: tts.parse_spec(sm.DEFAULTS["voices"][r]) for r in picker.ROLES}
    suggested = dict(current)
    return picker.VoicePicker(current, VOICES, suggested, sampler)


def test_english_voices_come_first_kokoros_before_qwens():
    p = make()
    assert [f"{v['engine']}:{v['id']}" for v in p.voices] == [
        "kokoro:af_bella", "kokoro:af_heart", "kokoro:am_michael", "kokoro:bf_emma", "qwen:Aiden", "kokoro:zf_xiaobei"]


def test_choosing_each_roles_voice_with_keys():
    s = FakeSampler()
    p = make(s)
    assert p.roles == ["reader", "teacher", "you"] and p.focused() == tts.Spec("kokoro", "af_heart", 1.0)
    p.key("\n")  # the reader keeps af_heart; on to the teacher (bf_emma in focus)
    assert p.roles[p.role] == "teacher" and p.focused().voice == "bf_emma"
    p.key("up")
    p.key("up")
    p.key("up")  # af_bella
    p.key("p")
    assert s.played == ["kokoro:af_bella@1"]
    p.key("\n")
    assert p.roles[p.role] == "you" and p.focused() == tts.Spec("kokoro", "am_michael", 0.9)  # the role's speed
    p.key("down")
    p.key("down")  # qwen:Aiden
    p.key("space")
    assert s.played[-1] == "qwen:Aiden@0.9"
    p.key("\n")  # the last role: saved
    assert p.done == "save"
    assert {r: str(v) for r, v in p.changes().items()} == {"teacher": "kokoro:af_bella@1", "you": "qwen:Aiden@0.9"}


def test_roles_move_without_choosing_and_q_leaves_nothing_chosen():
    p = make()
    p.key("left")
    assert p.roles[p.role] == "you"
    p.key("\t")
    assert p.roles[p.role] == "reader"
    p.key("down")
    p.key("q")
    assert p.done == "quit" and p.changes() == {}


def test_the_screen_shows_roles_changes_and_marks():
    p = make()
    p.key("\n")
    p.key("up")
    p.key("up")
    p.key("up")
    p.key("\n")
    text = "\n".join(p.lines(120, 30, plain))
    assert "  teacher  kokoro:bf_emma@1  →  kokoro:af_bella@1" in text
    assert "▸ you      kokoro:am_michael@0.9" in text and "voices for the you" in text
    p.role = 1
    text = "\n".join(p.lines(120, 30, plain))
    assert "kokoro:af_bella" in text and "● chosen" in text and "★ suggested" in text
    assert len(p.lines(120, 9, plain)) == 9  # the voices scroll in what's left of the screen


def test_a_sample_is_voiced_and_played_in_the_background(tmp_path, monkeypatch):
    k = FakeKokoro()
    try:
        played = tmp_path / "played.log"
        player = tmp_path / "bin" / "fake-player"
        player.write_text(f"#!/bin/sh\necho \"$1\" >> {played}\n")
        player.chmod(0o755)
        e = tts.Kokoro({"port": k.port})
        e.start()
        s = picker.Sampler(tts.Engines({"kokoro": e}), str(player))
        s.play(tts.Spec("kokoro", "bf_emma", 1.1))
        end = time.monotonic() + 5
        while not played.exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert played.exists() and k.requests[0]["voice"] == "bf_emma" and k.requests[0]["speed"] == 1.1
        assert "This is bf emma." in k.requests[0]["text"]
        s.play(tts.Spec("kokoro", "bf_emma", 1.1))  # the same sample again: not voiced again
        time.sleep(0.2)
        assert len(k.requests) == 1
        s.close()
        assert not s.folder.exists()
    finally:
        k.close()


def test_voices_pick_writes_the_chosen_voices(kokoro, monkeypatch, capsys):
    sm.ensure_global()
    sm.set_value("engines.kokoro.port", str(kokoro.port))
    sm.set_value("voices.you", "kokoro:bf_emma@0.9")  # the fake has af_heart and bf_emma
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    def keys(p, paint):
        for k in ("\n", "up", "\n"):  # the reader as it is; the teacher: af_heart; save at once with s
            p.key(k)
        p.key("s")
    monkeypatch.setattr(picker, "show", keys)
    assert cli.main(["voices", "pick"]) == 0
    out = capsys.readouterr().out
    assert "voices.teacher = 'kokoro:af_heart@1'  (was kokoro:bf_emma@1)" in out
    assert sm.resolve()[0]["voices"]["teacher"] == "kokoro:af_heart@1"
    assert sm.resolve()[0]["voices"]["reader"] == "kokoro:af_heart@1.0"  # untouched


def test_voices_pick_needs_a_terminal(capsys):
    assert cli.main(["voices", "pick"]) == 2
    assert "voices pick needs a terminal" in capsys.readouterr().err
