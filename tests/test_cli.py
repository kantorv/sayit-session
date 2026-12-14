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
