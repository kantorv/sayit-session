"""What's kept on disk: which recordings are each session's (the index), when they were last heard, and
`sayit-session storage` (SES-15, STORAGE-MODEL.md)."""
import copy
import json
import os
import queue
import time

import pytest

from conftest import Transcript, make_wav
from sayit_session import cli, paths, settings as sm, storage
from sayit_session.core import Reader, parts_of
from sayit_session.player import Playback

OTHER = "bb000000-0000-4000-8000-000000000002"
LONG = "First sentence here. " + " ".join(f"Then point number {i} follows." for i in range(20))


def values(**roles):
    v = copy.deepcopy(sm.DEFAULTS)
    v["read"]["model"] = "none"  # said as written: the texts are known here
    v["roles"].update(roles)
    return v


def index(session: str) -> list[dict]:
    return storage.read_lines(paths.sessions_dir() / f"{session}{storage.INDEX}")


def attach(session, engine, **kw):
    r = Reader(values(**kw), engine)
    return r, r.attach(session.path, follow=False)


def live_turn(session, engine, said: str, answer: str) -> tuple[Reader, dict]:
    """A new turn, as it arrives while attached: prepared and voiced by the voicer."""
    events = queue.Queue()
    r = Reader(values(), engine, publish=events.put)
    r.attach(session.path)
    time.sleep(0.1)
    session.turn(said, answer)
    end = time.monotonic() + 5
    while time.monotonic() < end:
        e = events.get(timeout=5)
        if e["type"] == "turn":
            assert r.wait_idle()
            return r, e["turn"]
    raise AssertionError("no turn")


# the index
def test_a_recording_is_listed_for_its_session_once(session, engine):
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine, you=True)
    you, reply = turn["segments"]
    info = r.voice(reply)
    r.voice(reply)  # heard again: not listed again
    r.voice(you)
    first, second = index(session.path.stem)
    assert first["key"] == info["key"] and first["turn"] == turn["id"] and first["speaker"] == "reader"
    assert (first["voice"], first["speed"], first["kind"]) == ("kokoro:af_heart", 1.0, "whole")
    assert first["bytes"] == r.audio_path(info["key"]).stat().st_size and "of" not in first and first["at"]
    assert second["speaker"] == "you" and second["voice"] == "kokoro:am_michael"


def test_another_speed_is_listed_as_one(session, engine):
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    reply = turn["segments"][0]
    fast = r.voice(reply, speed=1.3)
    r.voice(reply, speed=1.0)  # its own speed, asked for by number: the whole
    assert [(e["kind"], e["speed"]) for e in index(session.path.stem)] == [("tempo", 1.3), ("whole", 1.0)]
    assert index(session.path.stem)[0]["key"] == fast["key"]


def test_a_long_new_line_lists_its_parts_and_their_whole(session, engine):
    r, turn = live_turn(session, engine, "go", LONG)
    entries = index(session.path.stem)
    n = len(parts_of(turn["segments"][0]["text"]))
    assert [e["kind"] for e in entries] == ["part"] * n + ["whole"] and n > 1
    whole = entries[-1]["key"]
    assert whole == turn["segments"][0]["audio"]["key"] and {e["of"] for e in entries[:-1]} == {whole}


def test_attaching_lists_recordings_made_before_the_index(session, engine):
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    r.voice(turn["segments"][0])
    (paths.sessions_dir() / f"{session.path.stem}{storage.INDEX}").unlink()
    attach(session, engine)
    attach(session, engine)  # once, however often it's attached
    assert [e["kind"] for e in index(session.path.stem)] == ["whole"]


def test_an_index_that_cant_be_written_never_stops_a_line(session, engine, monkeypatch):
    def full(*a, **kw):
        raise OSError("no space left")
    monkeypatch.setattr(storage.AudioIndex, "add", full)
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    assert r.voice(turn["segments"][0])["status"] == "ready"


def test_the_index_isnt_taken_for_a_session_record(session, engine):
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    r.voice(turn["segments"][0])
    assert [s["id"] for s in storage.survey()["sessions"]] == [session.path.stem]


def test_playing_a_recording_says_when_it_was_heard(tmp_path):
    wav = tmp_path / "a.wav"
    wav.write_bytes(make_wav())
    os.utime(wav, (1, 1))
    p = Playback(lambda key: wav, "true")
    p.load("a", play=False)
    assert wav.stat().st_mtime == 1  # loaded, not heard
    p.play()
    assert time.time() - wav.stat().st_mtime < 60
    p.close()


# the survey
def recording(name: str, seconds: float = 0.1) -> int:
    p = paths.cache_dir("audio") / f"{name}.wav"
    p.write_bytes(make_wav(seconds))
    return p.stat().st_size


def lists(session: str, *entries: dict):
    with (paths.sessions_dir() / f"{session}{storage.INDEX}").open("a") as f:
        f.writelines(json.dumps(e) + "\n" for e in entries)


def test_the_survey_tells_owned_shared_redundant_and_orphans():
    size = {name: recording(name, s) for name, s in
            (("whole", 0.2), ("part", 0.1), ("early", 0.1), ("both", 0.1), ("fast", 0.1), ("old", 0.3))}
    lists("a", {"key": "whole", "kind": "whole"}, {"key": "part", "kind": "part", "of": "whole"},
          {"key": "early", "kind": "part", "of": "never-joined"}, {"key": "both", "kind": "part", "of": "whole"},
          {"key": "deleted", "kind": "whole"})
    lists("b", {"key": "whole", "kind": "whole"}, {"key": "both", "kind": "whole"}, {"key": "fast", "kind": "tempo"})
    with (paths.sessions_dir() / f"b{storage.INDEX}").open("a") as f:
        f.write('{"key": "cut sho')  # a crash
    got = storage.survey()
    assert got["kinds"] == {"whole": {"count": 2, "bytes": size["whole"] + size["both"]},
                            "part": {"count": 2, "bytes": size["part"] + size["early"]},
                            "tempo": {"count": 1, "bytes": size["fast"]}}
    assert got["redundant"] == {"count": 1, "bytes": size["part"]}  # its whole is there, and it's nobody's whole
    assert got["orphans"] == {"count": 1, "bytes": size["old"]}
    kinds = sum(t["bytes"] for t in got["kinds"].values())
    assert kinds + got["orphans"]["bytes"] == sum(size.values())  # each counted once
    a, b = sorted(got["sessions"], key=lambda s: s["id"])
    assert a["keys"] == {"whole", "part", "early", "both"} and b["keys"] == {"whole", "both", "fast"}
    assert a["shared"] == b["shared"] == {"count": 2, "bytes": size["whole"] + size["both"]}
    assert a["redundant"]["count"] == 1 and b["redundant"]["count"] == 0
    assert a["transcript"] is None


def test_a_folders_room_says_what_is_linked_elsewhere(tmp_path):
    ours, other = tmp_path / "ours", tmp_path / "other"
    ours.mkdir()
    other.mkdir()
    for name in ("own", "twice", "linked"):
        (ours / name).write_bytes(b"x" * 10000)
    os.link(ours / "twice", ours / "again")  # both ours: counted once, not elsewhere
    os.link(ours / "linked", other / "linked")
    one = (ours / "own").stat().st_blocks * 512
    assert storage.folder_room(ours) == (3 * one, one)
    assert storage.folder_room(tmp_path / "none") == (0, 0)


# the command
def test_storage_shows_the_totals_and_the_sessions(projects, session, engine, capsys):
    other = Transcript(projects / "-home-me-x" / f"{OTHER}.jsonl", title="The other one")
    for t in (session, other):
        t.turn("go", "Gone.")
        r, (turn,) = attach(t, engine)
        r.voice(turn["segments"][0])
    r.voice(turn["segments"][0], speed=1.3)
    recording("old")
    other.path.unlink()  # Claude Code removed it
    before = sorted((p, p.stat().st_mtime) for p in paths.data_home().rglob("*"))
    capsys.readouterr()
    assert cli.main(["storage"]) == 0
    out = capsys.readouterr().out
    assert "3 recordings" in out and "in no session's list: 0.0 MB (1)" in out
    rows = [line for line in out.splitlines() if "rec." in line]
    assert rows[0].split()[0] == OTHER[:8] and "(transcript gone)" in rows[0] and "2 rec." in rows[0]
    assert rows[1].split()[0] == session.path.stem[:8] and "Fixing the tests" in rows[1]
    assert sorted((p, p.stat().st_mtime) for p in paths.data_home().rglob("*")) == before  # only read


def test_storage_of_one_session(session, engine, capsys):
    session.turn("go", "Gone.")
    session.turn("and?", "Nothing more.")
    r, turns = attach(session, engine)
    r.voice(turns[0]["segments"][0])
    r.voice(turns[0]["segments"][0], speed=1.3)
    capsys.readouterr()
    assert cli.main(["storage", "ea55"]) == 0
    out = capsys.readouterr().out
    assert session.path.stem in out and "2 replies" in out and "2 recordings" in out
    assert "other speeds 0.0 MB (1)" in out and "shared" not in out


def test_storage_of_a_session_it_cant_name(session, engine, capsys):
    lists("aa1", {"key": "x", "kind": "whole"})
    lists("aa2", {"key": "x", "kind": "whole"})
    assert cli.main(["storage", "zz"]) == 2
    assert "nothing is kept for a session 'zz'" in capsys.readouterr().err
    assert cli.main(["storage", "aa"]) == 2
    assert "matches 2 sessions" in capsys.readouterr().err


def test_storage_with_nothing_kept(capsys):
    assert cli.main(["storage"]) == 0
    out = capsys.readouterr().out
    assert "0 recordings" in out and "sessions, the most room" not in out


@pytest.mark.parametrize("seconds, said", [(29, "0 min"), (155 * 60, "2 h 35 min"), (59.8 * 60, "1 h 0 min")])
def test_spoken_time(seconds, said):
    assert cli.spoken_time(seconds) == said


def test_a_late_line_is_listed_where_its_session_was_attached(session, engine, monkeypatch, tmp_path):
    """A voicer outliving its test wrote into the user's real data folder (2026-12-23): the folder is the attach's."""
    session.turn("go", "Gone.")
    r, (turn,) = attach(session, engine)
    folder = paths.sessions_dir()
    monkeypatch.setenv("SAYIT_SESSION_DATA", str(tmp_path / "elsewhere"))
    r.voice(turn["segments"][0])
    assert (folder / f"{session.path.stem}{storage.INDEX}").exists() and not (tmp_path / "elsewhere").exists()
