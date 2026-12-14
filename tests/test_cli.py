"""The command: the session list, the picker, the settings view, the banner, Kokoro over HTTP, and setup's files."""
import copy
import os

import pytest

from conftest import Transcript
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
    assert cli.pick(inp=lambda _: "").stem.startswith("bb")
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
    view = cli.View(r, engine, v, "english")
    text = "\n".join(view.lines())
    assert "ea55d16c Fixing the tests" in text and "1 reply" in text
    assert "kokoro ✓ cpu" in text and "haiku · verbosity 2 · preset english" in text
    assert "you ○ off" in text and "teacher ● on" in text


def test_kokoro_over_http(kokoro):
    k = tts.Kokoro(kokoro.port)
    assert k.start() and k.state == "ready" and k.info["managed"] is False  # one already running: used as it is
    wav = k.synthesize("Hello. " * 400, tts.Spec("bf_emma", 1.2))
    assert len(kokoro.requests) > 1 and tts.wav_length(wav) > 0.2  # long text: in pieces, joined
    assert kokoro.requests[0]["voice"] == "bf_emma" and kokoro.requests[0]["speed"] == 1.2
    assert [v["id"] for v in k.voices()] == ["af_heart"]


def test_kokoro_not_set_up_says_so():
    k = tts.Kokoro(setup.free_port())
    assert not k.start() and "sayit-session setup" in k.reason
    with pytest.raises(tts.EngineError, match="setup"):
        k.synthesize("hi", tts.Spec("af_heart"))


def test_spec():
    assert tts.parse_spec("bf_emma@1.1") == tts.Spec("bf_emma", 1.1)
    assert tts.parse_spec("af_heart") == tts.Spec("af_heart", 1.0)
    with pytest.raises(ValueError):
        tts.parse_spec("af_heart@9")


def test_setup_links_good_files_and_refuses_others(tmp_path, monkeypatch):
    src = tmp_path / "have"
    src.mkdir()
    for name in setup.FILES:
        (src / name).write_bytes(b"x")
    monkeypatch.setattr(setup, "FILES", {n: {"size": 1, "sha256": setup.sha256(src / n)} for n in setup.FILES})
    folder = setup.model_files(src, lambda s: None)
    assert folder == paths.models_dir() and tts.missing_files(folder) == []
    (src / "voices-v1.0.bin").write_bytes(b"y")
    (folder / "voices-v1.0.bin").unlink()
    with pytest.raises(setup.SetupError, match="not the expected file"):
        setup.model_files(src, lambda s: None)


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
    assert "haiku · verbosity 1, teacher 0" in "\n".join(cli.View(r, engine, v, None).lines())


def test_verbosity_flags_say_what_is_wrong(capsys):
    assert cli.main(["-v", "partner=1"]) == 2
    assert "the roles with a verbosity are reader and teacher" in capsys.readouterr().err
    assert cli.main(["-v", "much"]) == 2
    assert "-v takes N or ROLE=N, 0 to 3" in capsys.readouterr().err
    assert cli.main(["-v", "teacher=9"]) == 2
    assert "verbosity.teacher goes from 0 to 3" in capsys.readouterr().err
