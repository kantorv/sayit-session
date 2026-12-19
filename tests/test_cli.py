"""The command: the session list, the picker, the settings view, the banner, the engines over HTTP, and setup's files."""
import copy
import io
import os

import pytest

from conftest import FakeEngine, Transcript
from sayit_session import cli, paths, settings as sm, setup, tts
from sayit_session.core import Reader


def test_sessions_lists_them(session, capsys):
    session.turn("hi", "hello")
    assert cli.main(["sessions"]) == 0
    out = capsys.readouterr().out
    assert "ea55d16c" in out and "Fixing the tests" in out


def test_pick_by_number_id_or_enter(projects, session):
    other = Transcript(projects / "-home-me-x" / "bb000000-0000-4000-8000-000000000002.jsonl", title="Other")
    other.turn("a", "b")
    os.utime(session.path, (1, 1))  # the older one
    assert cli.pick(inp=lambda _: "").stem.startswith("bb")  # every folder's (--all)
    assert cli.pick(inp=lambda _: "2").stem.startswith("ea55")
    assert cli.pick(inp=lambda _: "ea55").stem.startswith("ea55")
    assert cli.pick(inp=lambda _: "q") is None
    answers = iter(["zz", "1"])
    assert cli.pick(inp=lambda _: next(answers)).stem.startswith("bb")  # a wrong id asks again


def test_settings_shows_where_values_come_from(capsys):
    assert cli.main(["settings"]) == 0
    out = capsys.readouterr().out
    assert "verbosity.reader" in out and "verbosity.teacher" in out and "not set up: sayit-session setup" in out
    assert paths.settings_file().exists()


def test_run_refuses_bad_settings_and_unknown_sessions(capsys):
    assert cli.main(["--preset", "nope"]) == 2
    assert "no preset 'nope'" in capsys.readouterr().err
    assert cli.main(["zzzz"]) == 2
    assert "no session 'zzzz'" in capsys.readouterr().err


def test_banner_shows_the_session_engine_and_switches(session, engine):
    session.turn("hi", "hello")
    v = copy.deepcopy(sm.DEFAULTS)
    v["roles"]["teacher"] = True
    r = Reader(v, engine)
    r.attach(session.path, follow=False)
    view = cli.View(r, tts.Engines({"kokoro": engine}), v, "english")
    text = "\n".join(view.lines())
    assert "ea55d16c Fixing the tests" in text and "1 reply" in text
    assert "kokoro ✓ cpu" in text and "haiku · verbosity 2 · preset english" in text
    assert "you ○ off" in text and "teacher ● on" in text


def test_kokoro_over_http(kokoro):
    k = tts.Kokoro({"port": kokoro.port})
    assert k.start() and k.state == "ready" and k.info["managed"] is False  # one already running: used as it is
    wav = k.synthesize("Hello. " * 400, tts.Spec("kokoro", "bf_emma", 1.2))
    assert len(kokoro.requests) > 1 and tts.wav_length(wav) > 0.2  # long text: in pieces, joined
    assert kokoro.requests[0]["voice"] == "bf_emma" and kokoro.requests[0]["speed"] == 1.2
    assert [v["id"] for v in k.voices()] == ["af_heart", "bf_emma"]


def test_kokoro_not_set_up_says_so():
    k = tts.Kokoro({"port": setup.free_port()})
    assert not k.start() and "sayit-session setup kokoro" in k.reason
    with pytest.raises(tts.EngineError, match="setup"):
        k.synthesize("hi", tts.Spec("kokoro", "af_heart"))


def test_a_voice_names_its_engine():
    assert tts.parse_spec("kokoro:bf_emma@1.1") == tts.Spec("kokoro", "bf_emma", 1.1)
    assert tts.parse_spec("kokoro:af_heart") == tts.Spec("kokoro", "af_heart", 1.0)
    assert str(tts.Spec("kokoro", "af_heart", 0.9)) == "kokoro:af_heart@0.9"
    for bad, why in (("af_heart", "engine:voice"), ("kokoro:", "engine:voice"), (":af_heart", "engine:voice"),
                     ("piper:amy", "no engine 'piper'"), ("kokoro:af_heart@9", "outside"),
                     ("kokoro:af_heart@x", "isn't a number")):
        with pytest.raises(ValueError, match=why):
            tts.parse_spec(bad)


def test_setup_links_good_files_and_refuses_others(tmp_path, monkeypatch):
    src = tmp_path / "have"
    src.mkdir()
    for name in setup.FILES:
        (src / name).write_bytes(b"x")
    monkeypatch.setattr(setup, "FILES", {n: {"size": 1, "sha256": setup.sha256(src / n)} for n in setup.FILES})
    folder = setup.model_files(src, setup.Report(io.StringIO()))
    assert folder == paths.models_dir("kokoro") and tts.missing_files(folder) == []
    (src / "voices-v1.0.bin").write_bytes(b"y")
    (folder / "voices-v1.0.bin").unlink()
    with pytest.raises(setup.SetupError, match="not the expected file"):
        setup.model_files(src, setup.Report(io.StringIO()))


def test_set_writes_the_global_file(capsys):
    assert cli.main(["set", "verbosity.teacher", "0"]) == 0
    assert "verbosity.teacher = 0" in capsys.readouterr().out
    assert sm.resolve()[0]["verbosity"]["teacher"] == 0
    assert cli.main(["set", "verbosity.read", "0"]) == 2
    assert "verbosity.reader" in capsys.readouterr().err


def test_banner_says_the_teachers_verbosity_when_it_differs(session, engine):
    session.turn("hi", "hello")
    v = copy.deepcopy(sm.DEFAULTS)
    v["verbosity"] = {"reader": 1, "teacher": 0}
    r = Reader(v, engine)
    r.attach(session.path, follow=False)
    assert "haiku · verbosity 1, teacher 0" in "\n".join(cli.View(r, tts.Engines({"kokoro": engine}), v,
                                                                   None).lines())


def test_verbosity_flags_say_what_is_wrong(capsys):
    assert cli.main(["-v", "partner=1"]) == 2
    assert "the roles with a verbosity are reader and teacher" in capsys.readouterr().err
    assert cli.main(["-v", "much"]) == 2
    assert "-v takes N or ROLE=N, 0 to 3" in capsys.readouterr().err
    assert cli.main(["-v", "teacher=9"]) == 2
    assert "verbosity.teacher goes from 0 to 3" in capsys.readouterr().err


def folder_with_sessions(projects, root, name, *ids):
    """A real folder, and Claude Code sessions started in it (oldest first)."""
    folder = root / name
    folder.mkdir()
    real = os.path.realpath(folder)
    made = []
    for n, sid in enumerate(ids, 1):
        t = Transcript(projects / cli.transcript.slug(real) / f"{sid}-0000-4000-8000-00000000000{n}.jsonl", title=sid)
        t.turn("a", "b")
        os.utime(t.path, (n * 10, n * 10))
        made.append(t.path)
    return real, made


def test_a_folder_lists_its_sessions_only(projects, session, tmp_path, monkeypatch):
    """SES-30 (the user, 2026-12-14): sayit-session FOLDER lists that folder's sessions, no argument this folder's; c
    lists them again. Another folder's newer session isn't among them."""
    folder, (older, newer) = folder_with_sessions(projects, tmp_path, "work", "0dd00000", "aa000000")
    session.turn("hi", "hello")  # elsewhere, and newest of all
    assert cli.choose(folder) == (folder, None)
    assert cli.choose(str(tmp_path / "work") + "/") == (folder, None)
    monkeypatch.chdir(folder)
    assert cli.choose(None) == (folder, None) and cli.choose(".") == (folder, None)
    assert cli.pick(folder, inp=lambda _: "") == newer
    assert cli.pick(folder, inp=lambda _: "2") == older
    answers = iter(["3", "q"])
    assert cli.pick(folder, inp=lambda _: next(answers)) is None


def test_y_takes_the_folders_newest(projects, session, tmp_path):
    folder, (_, newer) = folder_with_sessions(projects, tmp_path, "work", "0dd00000", "aa000000")
    session.turn("hi", "hello")
    assert cli.newest(folder) == newer
    assert cli.newest(None) == session.path  # --all -y: the newest anywhere
    (tmp_path / "empty").mkdir()
    assert cli.newest(str(tmp_path / "empty")) is None


def test_a_folder_with_no_session_says_so(capsys, tmp_path, monkeypatch):
    """With -y, or without a terminal (as here), a folder with no session is an error naming it."""
    monkeypatch.chdir(tmp_path)
    assert cli.main(["-y"]) == 2
    assert f"no Claude Code session started in {os.path.realpath(tmp_path)}" in capsys.readouterr().err
    assert cli.main(["."]) == 2 and cli.main([]) == 2  # no terminal to ask in: as -y
    assert "(sayit-session --all: every folder's)" in capsys.readouterr().err


def test_an_id_still_names_a_session_and_bad_folders_are_refused(projects, session, tmp_path, capsys):
    session.turn("hi", "hello")
    assert cli.choose("ea55") == (None, session.path)
    assert cli.choose(None, every=True) == (None, None)
    with pytest.raises(cli.transcript.SourceError, match="no folder"):
        cli.choose(str(tmp_path / "missing"))
    with pytest.raises(cli.transcript.SourceError, match="no session 'zz'"):
        cli.choose("zz")
    assert cli.main(["--all", str(tmp_path)]) == 2
    assert "--all lists every folder's sessions: give it no folder" in capsys.readouterr().err
    assert cli.main([str(tmp_path / "missing")]) == 2
    assert "no folder" in capsys.readouterr().err


def test_engines_start_their_voices_checked(kokoro):
    """Only the engines the voices name; a voice the engine lacks, or a speed it can't do, fails it at start."""
    v = copy.deepcopy(sm.DEFAULTS)
    v["engines"]["kokoro"]["port"] = kokoro.port
    v["voices"] = {"reader": "kokoro:af_heart@1.0", "you": "kokoro:bf_emma@0.9", "teacher": "kokoro:bf_emma"}
    engines = tts.Engines.for_voices(v)
    assert [name for name, _ in engines] == ["kokoro"]
    engines.start()
    assert not engines.failed()
    engines.synthesize("Hi.", tts.Spec("kokoro", "bf_emma", 0.9))
    assert kokoro.requests[-1] == {"text": "Hi.", "voice": "bf_emma", "speed": 0.9}
    with pytest.raises(tts.EngineError, match="isn't one of this session's engines"):
        engines.synthesize("Hi.", tts.Spec("qwen", "x"))
    v["voices"]["teacher"] = "kokoro:af_nobody"
    engines = tts.Engines.for_voices(v)
    engines.start()
    assert [e.reason for e in engines.failed()] == [
        "Kokoro has no voice af_nobody (the teacher's): sayit-session voices list kokoro"]
    kokoro.speeds = [0.8, 1.5]
    v["voices"]["teacher"] = "kokoro:bf_emma@1.8"
    engines = tts.Engines.for_voices(v)
    engines.start()
    assert "speaks at 0.8 to 1.5, not 1.8 (the teacher's)" in engines.failed()[0].reason


def test_the_banner_shows_each_engine(session, engine):
    session.turn("hi", "hello")
    v = copy.deepcopy(sm.DEFAULTS)
    r = Reader(v, engine)
    r.attach(session.path, follow=False)
    other = FakeEngine()
    other.state, other.reason = "failed", "Qwen isn't set up"
    text = "\n".join(cli.View(r, tts.Engines({"kokoro": engine, "qwen": other}), v, None).lines())
    assert "kokoro ✓ cpu · qwen ✗ Qwen isn't set up" in text


def test_engines_and_voices_commands(kokoro, capsys):
    sm.ensure_global()
    assert cli.main(["set", "engines.kokoro.port", str(kokoro.port)]) == 0
    capsys.readouterr()
    assert cli.main(["engines"]) == 0
    out = capsys.readouterr().out
    assert "kokoro" in out and "not set up: sayit-session setup kokoro" in out
    assert f"port {kokoro.port} · running · in [voices]" in out
    assert cli.main(["voices", "list"]) == 0  # not set up here, but one answers on its port
    out = capsys.readouterr().out
    assert "kokoro   af_heart" in out and "kokoro   bf_emma" in out


def test_setup_takes_an_engine(capsys):
    with pytest.raises(SystemExit):
        cli.main(["setup", "piper"])
    assert "invalid choice: 'piper'" in capsys.readouterr().err
    with pytest.raises(setup.SetupError, match="no engine 'piper'"):
        setup.setup("piper")


def test_voices_list_one_engine_or_say_why(kokoro, capsys):
    sm.ensure_global()
    assert cli.main(["voices"]) == 2  # bare voices is gone
    assert "voices list [ENGINE], voices pick, or voices --play" in capsys.readouterr().err
    assert cli.main(["voices", "list", "piper"]) == 2
    assert "no engine 'piper'" in capsys.readouterr().err
    assert cli.main(["voices", "list", "kokoro"]) == 1  # not set up, nothing on its port
    assert "kokoro isn't set up: sayit-session setup kokoro" in capsys.readouterr().err
    sm.set_value("engines.kokoro.port", str(kokoro.port))
    assert cli.main(["voices", "list", "kokoro"]) == 0
    assert "kokoro   bf_emma" in capsys.readouterr().out


@pytest.fixture
def player_log(tmp_path, monkeypatch):
    """A player command that writes down each file it's given and its length."""
    log = tmp_path / "played.log"
    script = tmp_path / "bin" / "fake-player"
    script.write_text(f"#!/bin/sh\necho \"$1 $(wc -c < \"$1\")\" >> {log}\n")
    script.chmod(0o755)
    monkeypatch.setenv("SAYIT_SESSION_PLAYER", str(script))
    return log


def test_voices_play_says_each_in_order(kokoro, capsys, player_log):
    sm.ensure_global()
    sm.set_value("engines.kokoro.port", str(kokoro.port))
    assert cli.main(["voices", "--play", "kokoro:bf_emma", "kokoro:af_heart@1.2"]) == 0
    out = capsys.readouterr().out
    assert out.index("▶ kokoro:bf_emma@1") < out.index("▶ kokoro:af_heart@1.2")
    assert [(r["voice"], r["speed"]) for r in kokoro.requests] == [("bf_emma", 1.0), ("af_heart", 1.2)]
    assert "This is bf emma." in kokoro.requests[0]["text"]
    played = player_log.read_text().splitlines()
    assert len(played) == 2 and all(int(line.split()[1]) > 44 for line in played)  # a WAV each, not empty


def test_voices_play_refuses_before_playing_anything(kokoro, capsys, player_log):
    sm.ensure_global()
    sm.set_value("engines.kokoro.port", str(kokoro.port))
    assert cli.main(["voices", "--play", "kokoro:bf_emma", "kokoro:af_nobody"]) == 2
    assert "Kokoro has no voice af_nobody: sayit-session voices list kokoro" in capsys.readouterr().err
    assert cli.main(["voices", "--play", "af_bella"]) == 2
    assert "a voice is engine:voice" in capsys.readouterr().err
    assert cli.main(["voices", "list", "--play", "kokoro:bf_emma"]) == 2
    assert not player_log.exists() and kokoro.requests == []
