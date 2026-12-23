"""sayit-session clean: what each scope removes and what it never touches, the question, the locks (SES-15,
STORAGE-MODEL.md §8)."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import Transcript
from sayit_session import cli, paths, storage
from test_storage import OTHER, attach, index, lists, recording

A, B = "aa000000-0000-4000-8000-00000000000a", "bb000000-0000-4000-8000-00000000000b"


def wavs() -> set[str]:
    return {p.stem for p in paths.cache_dir("audio").glob("*.wav")}


def record(session: str, *turns: str) -> Path:
    p = paths.sessions_dir() / f"{session}.jsonl"
    p.write_text("".join(json.dumps({"turn": t, "n": i}) + "\n" for i, t in enumerate(turns)))
    return p


@pytest.fixture
def kept(projects):
    """Two sessions, A's transcript still there and B's gone; every kind of recording; what a clean never touches."""
    Transcript(projects / "-home-me-project" / f"{A}.jsonl")
    for name in ("a-whole", "a-part", "a-early", "a-fast", "shared", "b-whole", "orphan"):
        recording(name)
    lists(A, {"key": "a-whole", "kind": "whole"}, {"key": "a-part", "kind": "part", "of": "a-whole"},
          {"key": "a-early", "kind": "part", "of": "never-joined"}, {"key": "a-fast", "kind": "tempo"},
          {"key": "shared", "kind": "whole"})
    lists(B, {"key": "shared", "kind": "whole"}, {"key": "b-whole", "kind": "whole"})
    record(A, "t1", "t2", "t1")
    record(B, "t9")
    (paths.cache_dir("rewrites") / "r.txt").write_text("x")
    (paths.cache_dir("teacher") / "t.json").write_text("{}")
    (paths.cache_dir("audio") / "half.part").write_bytes(b"x")
    keep = [paths.settings_file(), paths.presets_dir() / "p.toml", paths.models_dir("kokoro") / "m.onnx",
            paths.runtime_dir("kokoro") / "bin" / "python", paths.log_file("kokoro"),
            paths.data_home() / "backups" / "b.tgz"]
    for p in keep:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("mine")
    keep.append(projects / "-home-me-project" / f"{A}.jsonl")
    before = {p: p.read_bytes() for p in keep}
    yield
    assert {p: p.read_bytes() for p in keep} == before  # whatever the test cleaned
    assert not list(paths.sessions_dir().glob("*.tmp"))


ALL = {"a-whole", "a-part", "a-early", "a-fast", "shared", "b-whole", "orphan"}


@pytest.mark.parametrize("args, gone", [
    (["aa00"], {"a-whole", "a-part", "a-early", "a-fast"}),
    (["aa00", "--audio"], {"a-whole", "a-part", "a-early", "a-fast"}),
    (["--gone"], {"b-whole"}),
    (["--redundant"], {"a-part"}),
    (["--speeds"], {"a-fast"}),
    (["--orphans"], {"orphan"}),
    (["--all"], ALL),
])
def test_each_scope_removes_its_own_and_no_more(kept, capsys, args, gone):
    size = sum((paths.cache_dir("audio") / f"{k}.wav").stat().st_size for k in gone)
    everything = {p: p.read_bytes() for p in paths.data_home().rglob("*") if p.is_file()}
    assert cli.main(["clean", *args, "--dry-run"]) == 0
    said = f"{len(gone)} recordings, {cli.room(size)}"
    assert f"would remove: {said}" in capsys.readouterr().out
    assert {p: p.read_bytes() for p in paths.data_home().rglob("*") if p.is_file()} == everything
    assert cli.main(["clean", *args, "--yes"]) == 0
    out = capsys.readouterr().out
    assert f"to remove: {said}" in out and f"removed {len(gone)} recordings: {cli.room(size)} freed" in out
    assert wavs() == ALL - gone
    for session in (A, B):  # no list names a recording that went
        assert not {r["key"] for r in index(session)} & gone
    assert not list(paths.sessions_dir().glob("*.lock"))


def names() -> set[str]:
    return {p.name for p in paths.sessions_dir().iterdir()}


def test_a_session_goes_with_its_record_and_the_other_stays(kept):
    assert cli.main(["clean", A, "-y"]) == 0
    assert names() == {f"{B}.jsonl", f"{B}.audio.jsonl"}
    assert {r["key"] for r in index(B)} == {"shared", "b-whole"}


def test_only_the_audio_keeps_the_record_a_line_per_turn(kept):
    assert cli.main(["clean", A, "--audio", "-y"]) == 0
    assert f"{A}.audio.jsonl" not in names()
    assert storage.read_lines(paths.sessions_dir() / f"{A}.jsonl") == [{"turn": "t1", "n": 2}, {"turn": "t2", "n": 1}]


def test_all_takes_the_texts_and_the_records_too(kept):
    assert cli.main(["clean", "--all", "-y"]) == 0
    assert names() == set()
    assert [p for p in (paths.data_home() / "cache").rglob("*") if p.is_file()] == []


def test_older_than_goes_by_when_it_was_last_heard(kept, capsys):
    day = time.time() - 15 * 86400
    for key in ("a-whole", "orphan"):
        os.utime(paths.cache_dir("audio") / f"{key}.wav", (day, day))
    assert cli.main(["clean", "--older-than", "3w", "-y"]) == 0
    assert "nothing to remove" in capsys.readouterr().out
    assert cli.main(["clean", "--older-than", "14d", "-y"]) == 0
    assert wavs() == ALL - {"a-whole", "orphan"} and "a-whole" not in {r["key"] for r in index(A)}


def test_it_asks_and_only_yes_removes(kept, monkeypatch, capsys):
    def no_terminal(_):
        raise EOFError
    for answer in (lambda _: "", lambda _: "n", no_terminal):
        monkeypatch.setattr("builtins.input", answer)
        assert cli.main(["clean", "--all"]) == 1
        assert "nothing removed" in capsys.readouterr().out and wavs() == ALL
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert cli.main(["clean", "--orphans"]) == 0
    assert wavs() == ALL - {"orphan"}


@pytest.mark.parametrize("args, why", [
    ([], "one thing at a time"), (["aa00", "--speeds"], "one thing at a time"), (["--gone", "--all"], "one thing"),
    (["--all", "--audio"], "--audio goes with a SESSION"), (["zz"], "nothing is kept for a session 'zz'"),
    (["--older-than", "14"], "isn't an age"), (["--older-than", "0d"], "isn't an age"),
    (["--older-than", ""], "isn't an age"), (["", "-y"], "nothing is kept for a session ''")])
def test_what_it_refuses(kept, capsys, args, why):
    assert cli.main(["clean", *args]) == 2
    assert why in capsys.readouterr().err and wavs() == ALL


def test_an_empty_name_never_means_the_only_session(session, engine, capsys):
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    r.voice(turn["segments"][0])
    r.detach()
    assert cli.main(["clean", "", "-y"]) == 2 and len(wavs()) == 1


def test_gone_refuses_when_no_transcript_is_found_at_all(kept, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SAYIT_SESSION_CLAUDE_PROJECTS", str(tmp_path / "not-mounted"))
    assert cli.main(["clean", "--gone", "-y"]) == 2
    assert "not taking every session for gone" in capsys.readouterr().err and wavs() == ALL


def test_what_cant_be_removed_is_said_and_stays_listed(kept, monkeypatch, capsys):
    real = Path.unlink

    def unlink(self, *a, **kw):
        if self.name == "a-whole.wav":
            raise PermissionError(f"not allowed: {self}")
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "unlink", unlink)
    assert cli.main(["clean", A, "-y"]) == 1
    got = capsys.readouterr()
    assert "removed 3 recordings" in got.out and "not removed: not allowed" in got.err
    assert {r["key"] for r in index(A)} == {"a-whole", "shared"} and f"{A}.jsonl" in names()


def test_a_recording_taken_up_since_it_was_shown_stays(kept, monkeypatch):
    def meanwhile(_):
        lists(B, {"key": "a-whole", "kind": "whole"})  # another session uses it now
        recording("a-new")
        lists(A, {"key": "a-new", "kind": "whole"})  # and this wasn't in what was shown
        return "y"
    monkeypatch.setattr("builtins.input", meanwhile)
    assert cli.main(["clean", A]) == 0
    assert wavs() == {"a-whole", "a-new", "shared", "b-whole", "orphan"}


# the locks
def test_not_while_a_session_is_on(projects, session, engine, capsys):
    other = Transcript(projects / "-home-me-x" / f"{OTHER}.jsonl")
    readers = []
    for t, said in ((session, "Gone."), (other, "Other.")):
        t.turn("go", said)
        r, (turn,) = attach(t, engine)
        r.voice(turn["segments"][0])
        readers.append(r)
    readers[0].detach()  # the second is still on
    recording("orphan")
    for args in (["bb00"], ["--orphans"], ["--all"]):
        assert cli.main(["clean", *args, "-y"]) == 1
        assert "quit it first (nothing removed)" in capsys.readouterr().err
    assert cli.main(["clean", "bb00", "--dry-run"]) == 0  # looking is fine
    assert len(wavs()) == 3
    assert cli.main(["clean", session.path.stem, "-y"]) == 0  # another session than the one that's on
    assert len(wavs()) == 2
    readers[1].detach()
    assert cli.main(["clean", "--all", "-y"]) == 0 and wavs() == set()


def test_two_on_one_session_and_one_leaving(session, engine):
    session.turn("go", "Gone.")
    (one, _), (two, (turn,)) = attach(session, engine), attach(session, engine)
    two.voice(turn["segments"][0])
    one.detach()
    assert cli.main(["clean", "--all", "-y"]) == 1
    two.detach()
    assert cli.main(["clean", "--all", "-y"]) == 0


def test_a_killed_one_leaves_no_lock(kept):
    code = f"from sayit_session import storage; h = storage.hold({A!r}); print('on', flush=True); input()"
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         cwd=Path(__file__).resolve().parent.parent)
    assert p.stdout.readline() == "on\n"
    assert cli.main(["clean", A, "-y"]) == 1 and wavs() == ALL
    p.send_signal(signal.SIGKILL)
    p.wait(5)
    assert cli.main(["clean", A, "-y"]) == 0


def test_attaching_again_after_a_clean_voices_and_lists_again(session, engine):
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    r.voice(turn["segments"][0])
    r.detach()
    assert cli.main(["clean", session.path.stem, "-y"]) == 0
    (turn,) = r.attach(session.path, follow=False)  # the same sayit-session, back with c
    assert turn["segments"][0]["audio"]["status"] == "none"
    assert r.voice(turn["segments"][0])["status"] == "ready"
    assert len(engine.said) == 2 and len(index(session.path.stem)) == len(wavs()) == 1
