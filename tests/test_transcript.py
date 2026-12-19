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


NOTIFICATION = ('<task-notification> <task-id>a50e</task-id> <status>failed</status> <summary>Agent "v3: machines '
                'as file projects" failed: Agent terminated early due to an API error</summary> </task-notification>')


def test_an_event_is_not_your_message(session):
    """The user's bug (2026-12-11): a background agent's task-notification was said and judged as theirs."""
    session.turn("please build it", "Started.")
    session.turn(NOTIFICATION, "The agent hit the limit; I'll resume it later.")
    first, second = transcript.Transcript(session.path).history()
    assert first["said"] == "please build it" and first["event"] == ""
    assert second["said"] == "" and second["event"].startswith("A background agent failed: v3: machines")


def test_an_event_marked_by_its_origin_field(session):
    prompt = session.entry("user", message={"role": "user", "content": "Another session says hi"},
                           origin={"kind": "peer"})
    reply = session.entry("assistant", message={"role": "assistant", "content": [{"type": "text", "text": "Noted."}],
                                                "stop_reason": "end_turn"})
    session.write(prompt, reply, session.entry("system", subtype="turn_duration", durationMs=10))
    (turn,) = transcript.Transcript(session.path).history()
    assert turn["said"] == "" and turn["event"] == "A subagent reported back."


def test_a_followed_event_and_the_reply_after_it(session):
    got = []
    src = transcript.Transcript(session.path)
    src.start(got.append, poll=0.02, settle=0.2)
    time.sleep(0.1)
    session.turn(NOTIFICATION, "The agent failed.")
    end = time.monotonic() + 3
    while not got and time.monotonic() < end:
        time.sleep(0.02)
    src.stop()
    assert got and got[0]["said"] == "" and got[0]["event"].startswith("A background agent failed")
