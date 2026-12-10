import time

import pytest

from conftest import Transcript
from sayit_session import transcript


def test_sessions_newest_first_and_found_by_prefix(projects, session):
    other = Transcript(projects / "-home-me-other" / "bb000000-0000-4000-8000-000000000002.jsonl", cwd="/home/me/other",
                       title="Another one")
    other.turn("hello", "hi")
    found = transcript.list_sessions()
    assert [s["id"][:2] for s in found] == ["bb", "ea"]
    assert found[0]["title"] == "Another one" and found[0]["cwd"] == "/home/me/other"
    assert [s["id"][:2] for s in transcript.list_sessions(cwd="/home/me/project")] == ["ea"]
    assert transcript.find_transcript("ea55").stem == session.path.stem
    with pytest.raises(transcript.SourceError, match="no session"):
        transcript.find_transcript("zz")


def test_history_is_each_reply_with_your_words(session):
    session.turn("Can you explain me the bug?", "The **bug** is in `parse`.")
    session.turn("fix it", "Fixed.")
    turns = transcript.Transcript(session.path).history()
    assert [(t["said"], t["text"]) for t in turns] == [("Can you explain me the bug?", "The **bug** is in `parse`."),
                                                       ("fix it", "Fixed.")]


def test_follow_gives_new_turns_only(session):
    session.turn("old", "old reply")
    got = []
    src = transcript.Transcript(session.path)
    src.start(got.append, poll=0.02, settle=0.2)
    time.sleep(0.1)
    session.turn("new one", "new reply")
    end = time.monotonic() + 3
    while not got and time.monotonic() < end:
        time.sleep(0.02)
    assert [(r["said"], r["text"]) for r in got] == [("new one", "new reply")]
    src.stop()
    session.turn("after stop", "ignored")
    time.sleep(0.3)
    assert len(got) == 1
