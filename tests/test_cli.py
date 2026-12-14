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


def test_dot_is_the_newest_session_started_in_this_folder(projects, session):
    """sayit-session . (the user, 2026-12-14): this folder's newest session, no list, without looking at any other
    folder's."""
    older = Transcript(projects / "-home-me-project" / "0dd00000-0000-4000-8000-000000000003.jsonl", title="Older")
    older.turn("a", "b")
    elsewhere = Transcript(projects / "-home-me-x" / "bb000000-0000-4000-8000-000000000002.jsonl", title="Other")
    elsewhere.turn("c", "d")
    session.turn("hi", "hello")
    os.utime(older.path, (1, 1))
    os.utime(session.path, (5, 5))  # the newest here; the other folder's is newer still
    assert cli.first_session(".", cwd="/home/me/project") == session.path
    assert cli.first_session("bb00") == elsewhere.path and cli.first_session(None) is None
    with pytest.raises(cli.transcript.SourceError, match="no Claude Code session started in /home/me/empty"):
        cli.first_session(".", cwd="/home/me/empty")


def test_dot_in_a_folder_with_no_session_says_so(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["."]) == 2
    assert "no Claude Code session started in" in capsys.readouterr().err


def test_without_a_terminal_here_takes_this_folders_newest(projects, session):
    """The bug: with no terminal to ask in, --here was ignored and the newest session anywhere was taken."""
    session.turn("hi", "hello")
    elsewhere = Transcript(projects / "-home-me-x" / "bb000000-0000-4000-8000-000000000002.jsonl", title="Other")
    elsewhere.turn("c", "d")
    os.utime(session.path, (1, 1))
    assert cli.newest(here=True, cwd="/home/me/project") == session.path
    assert cli.newest(here=False) == elsewhere.path
    assert cli.newest(here=True, cwd="/home/me/empty") is None
