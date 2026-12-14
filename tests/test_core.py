"""The reader: turns made from a session, prepared (the Teacher, the rewrite) and voiced; played by the deck."""
import copy
import queue
import time

from sayit_session import settings as sm
from sayit_session.core import Reader, parts_of
from sayit_session.player import Deck


def values(**roles):
    v = copy.deepcopy(sm.DEFAULTS)
    v["roles"].update(roles)
    return v


def wait_for(events: queue.Queue, kind: str, timeout: float = 5) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            e = events.get(timeout=0.05)
        except queue.Empty:
            continue
        if e["type"] == kind:
            return e
    raise AssertionError(f"no {kind} event")


def speakers(turn):
    return [s["speaker"] for s in turn["segments"]]


def test_history_turns_have_the_lines_the_switches_ask_for(session, engine):
    session.turn("fix it", "Done.")
    assert [speakers(t) for t in Reader(values(), engine).attach(session.path, follow=False)] == [["reader"]]
    r = Reader(values(you=True, teacher=True), engine)
    (turn,) = r.attach(session.path, follow=False)
    assert speakers(turn) == ["you", "teacher", "corrected", "reader"]
    assert not turn["prepared"] and turn["segments"][3]["text"] == "Done."
    assert speakers(Reader(values(teacher=True), engine).attach(session.path, follow=False)[0]) == ["teacher", "reader"]
    assert speakers(Reader(values(you=True), engine).attach(session.path, follow=False)[0]) == ["you", "reader"]


def test_a_history_turn_is_prepared_and_voiced_when_asked(session, engine, claude):
    claude.verdict("I didn't understood the error", level=2, type="tense", teacher="After did, the base form.",
                   corrected="I didn't understand the error")
    session.turn("I didn't understood the error", "The **error** means X.")
    r = Reader(values(you=True, teacher=True), engine)
    (turn,) = r.attach(session.path, follow=False)
    assert claude.calls() == []  # nothing asked until it's played
    you, coach, fixed, reply = turn["segments"]
    info = r.voice(coach)
    assert info["status"] == "ready" and r.audio_path(info["key"]).exists()
    assert coach["text"] == "After did, the base form." and coach["tag"] == "2 · tense"
    assert you["text"] == "I didn't understood the error"  # as you wrote it
    assert fixed["text"] == "I didn't understand the error" and fixed["label"] == "Corrected"
    assert reply["text"] == "For the ear: The error means X."
    r.voice(you)
    r.voice(fixed)
    r.voice(reply)
    assert [(v, s) for _, v, s in engine.said] == [("bf_emma", 1.0), ("am_michael", 0.9), ("am_michael", 0.9),
                                                   ("af_heart", 1.0)]
    assert r.seen == ["tense"]
    assert len(claude.calls()) == 2  # one Teacher, one rewrite: prepared once
    again = r.voice(reply, speed=1.3)
    assert again["speed"] == 1.3 and engine.said[-1] == ("For the ear: The error means X.", "af_heart", 1.3)


def test_a_teacher_with_nothing_to_say_is_silent(session, engine):
    session.turn("run the tests", "All green.")
    r = Reader(values(teacher=True, you=True), engine)
    (turn,) = r.attach(session.path, follow=False)
    you, coach, fixed, _ = turn["segments"]
    assert r.voice(coach) == {"status": "silent"} and r.voice(fixed) == {"status": "silent"}
    assert you["text"] == "run the tests"


def test_failures_are_said_and_the_turn_still_reads(session, engine, claude):
    session.turn("hello there", "Hi **you**.")
    claude.fail()
    r = Reader(values(teacher=True), engine)
    (turn,) = r.attach(session.path, follow=False)
    r.prepare(turn)
    assert turn["segments"][0]["audio"]["status"] == "silent"
    assert turn["segments"][1]["text"] == "Hi you."  # as written
    assert any("read as written" in w for w in turn["warnings"])
    assert any("Teacher couldn't judge" in w for w in turn["warnings"])


def test_a_new_turn_is_prepared_announced_and_voiced_in_order(session, engine, claude):
    claude.verdict("can you make a review?", level=1, type="collocation", teacher="Natives say do a review.",
                   corrected="can you do a review?")
    events = queue.Queue()
    r = Reader(values(you=True, teacher=True), engine, publish=events.put)
    r.attach(session.path)
    time.sleep(0.1)
    long_reply = "First sentence here. " + " ".join(f"Then point number {i} follows." for i in range(20))
    session.turn("can you make a review?", long_reply)
    wait_for(events, "preparing")
    turn = wait_for(events, "turn")["turn"]
    assert turn["prepared"] and speakers(turn) == ["you", "teacher", "corrected", "reader"]
    assert r.wait_idle()
    reply = turn["segments"][3]
    assert reply["audio"]["status"] == "ready" and reply["audio"]["count"] == len(parts_of(reply["text"])) > 1
    assert [t for t, _, _ in engine.said][:4] == ["can you make a review?", "Natives say do a review.",
                                                  "can you do a review?", "For the ear: First sentence here."]
    assert r.turns[-1] is turn


def test_the_engine_failing_marks_the_line(session, engine):
    events = queue.Queue()
    engine.fail = True
    r = Reader(values(), engine, publish=events.put)
    r.attach(session.path)
    time.sleep(0.1)
    session.turn("go", "Gone.")
    turn = wait_for(events, "turn")["turn"]
    assert "Kokoro is down" in wait_for(events, "error")["message"]
    assert r.wait_idle() and turn["segments"][0]["audio"]["status"] == "failed"


class NoKeys:
    on = False

    def read(self, timeout):
        time.sleep(timeout)
        return []

    def restore(self):
        pass


def test_the_deck_plays_a_history_turn_skipping_a_silent_teacher(session, engine, claude):
    session.turn("run the tests", "All green.")
    r = Reader(values(teacher=True, you=True), engine)
    turns = r.attach(session.path, follow=False)
    shown = []
    d = Deck(r, shown.append, lambda t, s: t, live=True, keys=NoKeys(), status=False)
    d.load_turns(turns, start=0)
    end = time.monotonic() + 5
    while d.cur is not None and time.monotonic() < end:
        d.tick()
        time.sleep(0.02)
    assert d.cur is None and d.at_end  # played to the end, waiting for new turns
    assert [t for t, _, _ in engine.said] == ["run the tests", "For the ear: All green."]  # silent lines skipped
    assert shown == [turns[0]]
    d.audio.close()


def test_the_deck_plays_a_live_turn(session, engine, claude):
    events = queue.Queue()
    r = Reader(values(), engine, publish=events.put)
    turns = r.attach(session.path)
    d = Deck(r, lambda t: None, lambda t, s: t, live=True, keys=NoKeys(), status=False)
    d.load_turns(turns)
    time.sleep(0.1)
    session.turn("go", "Gone.")
    d.add_turn(wait_for(events, "turn")["turn"])
    end = time.monotonic() + 5
    while (d.plays == 0 or d.cur is not None) and time.monotonic() < end:
        d.tick()
        time.sleep(0.02)
    assert d.plays == 1 and d.at_end
    d.audio.close()


def test_a_restart_restores_what_was_done_without_asking_again(session, engine, claude):
    """The user (2026-12-11): every start showed every reply as not checked, and checked them again."""
    claude.verdict("I has a question", level=2, type="agreement", teacher="With I, we say have.",
                   corrected="I have a question")
    claude.verdict("it work now", level=2, type="agreement", teacher="This came up before: it works.",
                   corrected="it works now")
    session.turn("I has a question", "Ask **away**.")
    session.turn("all fine here", "Good.")
    session.turn("it work now", "Great.")
    first = Reader(values(you=True, teacher=True), engine)
    for turn in first.attach(session.path, follow=False):
        for seg in turn["segments"]:
            first.voice(seg)
    asked, voiced = len(claude.calls()), len(engine.said)
    assert asked == 6 and first.seen == ["agreement"]

    again = Reader(values(you=True, teacher=True), engine)
    turns = again.attach(session.path, follow=False)
    assert len(claude.calls()) == asked  # nothing asked again
    assert all(t["prepared"] for t in turns) and again.seen == ["agreement"]
    you, coach, fixed, reply = turns[0]["segments"]
    assert coach["text"] == "With I, we say have." and fixed["text"] == "I have a question"
    assert reply["text"] == "For the ear: Ask away."
    assert [s["audio"]["status"] for s in turns[0]["segments"]] == ["ready"] * 4
    assert [s["audio"]["status"] for s in turns[1]["segments"]] == ["ready", "silent", "silent", "ready"]
    for turn in turns:
        for seg in turn["segments"]:
            again.voice(seg)
    assert len(engine.said) == voiced  # nothing voiced again


def test_other_settings_ask_again_only_for_what_they_change(session, engine, claude):
    session.turn("hello there", "Hi.")
    first = Reader(values(you=True, teacher=True), engine)
    (turn,) = first.attach(session.path, follow=False)
    first.prepare(turn)
    v = values(you=True, teacher=True)
    v["verbosity"]["reader"] = 1
    other = Reader(v, engine)
    (turn,) = other.attach(session.path, follow=False)
    assert turn["verdict"] is not None and not turn["prepared"]  # the verdict holds; the rewrite was at verbosity 2
    other.prepare(turn)
    calls = claude.calls()  # the Teacher and the first rewrite run side by side: their order varies
    assert sorted(c["teacher"] for c in calls) == [False, False, True]  # one Teacher, a rewrite at each verbosity
    assert "Verbosity: 1 (0 to 3)" in calls[-1]["input"]


def test_the_teachers_verbosity_is_asked_for_and_a_new_one_asks_again(session, engine, claude):
    """SES-28: the Teacher's model reads how much to say; a verdict kept at another verbosity isn't used."""
    session.turn("hello there", "Hi.")
    v = values(you=True, teacher=True)
    v["verbosity"]["teacher"] = 0
    first = Reader(v, engine)
    (turn,) = first.attach(session.path, follow=False)
    first.prepare(turn)
    (asked,) = claude.calls(teacher=True)
    assert "<verbosity>0</verbosity>" in asked["input"]
    same = Reader(v, engine)
    assert same.attach(session.path, follow=False)[0]["prepared"]  # the same verbosity: kept, not asked again
    v = values(you=True, teacher=True)
    v["verbosity"]["teacher"] = 3
    other = Reader(v, engine)
    (turn,) = other.attach(session.path, follow=False)
    assert turn["verdict"] is None and not turn["prepared"]  # the rewrite holds; the verdict was at 0
    other.prepare(turn)
    assert [c["input"].count("<verbosity>3</verbosity>") for c in claude.calls(teacher=True)] == [0, 1]
    assert len(claude.calls(teacher=False)) == 1  # the rewrite wasn't asked again


def test_what_was_kept_before_the_new_scale(session, engine):
    """A session kept before SES-28: its verdicts were at today's 2 and hold; its rewrites were on 1 to 5 (a 3 there
    was faithful, a 3 here is explained) and are made again."""
    import json
    from sayit_session import paths
    session.turn("hello there", "Hi.")
    turn_id = Reader(values(), engine).attach(session.path, follow=False)[0]["id"]
    verdict = {"level": 0, "type": "", "teacher": "", "others": [], "corrected": "hello there", "you": "hello there",
               "strayed": False}
    (paths.sessions_dir() / f"{session.path.stem}.jsonl").write_text(json.dumps(
        {"turn": turn_id, "rewrite": {"model": "haiku", "verbosity": 2, "text": "Old."}, "verdict": verdict,
         "teacher_model": "haiku"}) + "\n")
    (turn,) = Reader(values(you=True, teacher=True), engine).attach(session.path, follow=False)
    assert turn["verdict"] is not None and not turn["prepared"]
    assert turn["segments"][-1]["text"] != "Old."


def test_switching_the_teacher_on_later_asks_it_then(session, engine, claude):
    session.turn("hello there", "Hi.")
    plain = Reader(values(), engine)
    (turn,) = plain.attach(session.path, follow=False)
    plain.prepare(turn)
    teach = Reader(values(teacher=True), engine)
    (turn,) = teach.attach(session.path, follow=False)
    assert not turn["prepared"] and turn["segments"][1]["rewritten"]
    teach.prepare(turn)
    assert [c["teacher"] for c in claude.calls()] == [False, True]  # the rewrite once; the Teacher when it was on
