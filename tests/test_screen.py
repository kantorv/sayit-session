"""The transcript view: a row per line, cut to the width, the silent Teacher shown, the line playing lit and in view."""
import copy
import time

from sayit_session import ear, settings as sm
from sayit_session.core import Reader
from sayit_session.screen import TranscriptDeck, cells, cut, rows, window, wrap_words


class NoKeys:
    on = False

    def read(self, timeout):
        time.sleep(timeout)
        return []

    def restore(self):
        pass


def plain(text, style):
    return text


def reader(engine, **roles):
    v = copy.deepcopy(sm.DEFAULTS)
    v["roles"].update(roles)
    return Reader(v, engine)


def test_cut_to_one_line():
    assert cut("short", 10) == "short"
    assert cut("a long\n\nreply that goes on", 10) == "a long re…"
    assert cells(cut("日本語のテキストです", 9)) <= 9


def test_rows_show_who_says_what_and_the_silent_teacher(session, engine, claude):
    claude.verdict("I has a question", level=2, type="agreement", teacher="With I, we say have.",
                   others=["x → y"], corrected="I have a question")
    session.turn("run the tests", "All **green**.")
    session.turn("I has a question", "Ask away.")
    r = reader(engine, teacher=True, you=True)
    turns = r.attach(session.path, follow=False)
    items = [(ti, s) for ti, t in enumerate(turns) for s in t["segments"]]
    before = rows(turns, items)
    assert [(x["label"], x["text"]) for x in before[:4]] == [
        ("You", "run the tests"), ("Teacher", "not checked yet"), ("Corrected", "not checked yet"),
        ("Reader", "All green.")]
    for t in turns:
        r.prepare(t)
    after = rows(turns, items)
    assert [(x["label"], x["text"]) for x in after] == [
        ("You", "run the tests"), ("Teacher", "✓ nothing to correct"), ("Corrected", "✓ nothing to correct"),
        ("Reader", "For the ear: All green."), ("", ""),
        ("You", "I has a question"), ("Teacher", "[2 · agreement] With I, we say have."),
        ("Corrected", "I have a question"), ("Reader", "For the ear: Ask away."), ("", "also fixed: x → y")]
    assert [x["item"] for x in after] == [0, 1, 2, 3, None, 4, 5, 6, 7, None]
    assert after[4]["style"] == "divider"  # between two turns, and only there
    assert after[0]["time"] and not after[1]["time"]  # the time on a reply's first row only


def test_your_message_shows_when_you_is_off(session, engine):
    session.turn("hello", "Hi.")
    r = reader(engine)
    turns = r.attach(session.path, follow=False)
    assert [(x["label"], x["item"]) for x in rows(turns, [(0, turns[0]["segments"][0])])] == \
        [("you wrote", None), ("Reader", 0)]


def test_window_keeps_the_line_in_view():
    assert window(5, 10, 2) == 0
    assert window(100, 10, None) == 90           # nothing playing: the end
    assert window(100, 10, 50) == 47             # a third from the top
    assert window(100, 10, 99) == 90


def test_frame_lights_the_line_playing(session, engine, claude):
    for i in range(30):
        session.turn(f"message {i}", f"Reply number {i}. " + "Words go on and on. " * 20)
    r = reader(engine)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: ["BANNER"], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns)
    frame = d.frame(80, 20)
    assert len(frame) == 20 and frame[0] == "BANNER"
    assert all(cells(line) <= 80 for line in frame)
    assert "Reply number 29." in "\n".join(frame) and "Reply number 2." not in "\n".join(frame)
    d.go(4)  # back to the fifth reply: it's in view, and says it's being voiced
    frame = d.frame(80, 20)
    lit = [line for line in frame if line.startswith("◌") and "Reply number" in line]
    assert len(lit) == 1 and "Reply number 4" in lit[0] and lit[0].rstrip().endswith("…")
    assert "VOICING · turn 5/30" in frame[-1]
    assert d.settle()
    d.audio.load(d.items[4][1]["audio"]["key"] if d.items[4][1]["audio"].get("key") else r.voice(d.items[4][1])["key"],
                 play=False)
    d.audio.offset = d.audio.duration / 2  # halfway through: the row shows the words being said, not the start
    frame = d.frame(80, 20)
    lit = next(line for line in frame if line.startswith("❚❚"))  # the mark takes two columns
    assert lit[3 + 7 + 11:].startswith("…") and "Words go on" in lit  # scrolled on with the voice
    assert "Reply number 4" not in lit and "│" not in frame[-1]  # the words are in the row, not in the bar
    d.status_on = True  # on a terminal: notes go to the note line
    d.say("a note")
    assert d.frame(80, 20)[-2].strip() == "a note"
    d.audio.close()


def test_quoted_lines_are_not_your_words():
    said = ">> (b) event labels on the Map's edges\n> second quoted line\n\nLet's try this one."
    assert ear.your_words(said) == "[quote]\n\nLet's try this one."
    assert ear.spoken(ear.your_words(said)) == "Let's try this one."
    assert ear.your_words("a > b is true") == "a > b is true"  # a > inside a line isn't a quote
    two = "> rename the end from landed to met.\ndo it\n\n  >>- move the run slot\nYes, and test it."
    assert ear.your_words(two) == "[quote]\n\ndo it\n\n[quote]\n\nYes, and test it."
    assert ear.spoken(ear.your_words(two)) == "do it\n\nYes, and test it."


def test_your_message_is_shown_with_placeholders_and_said_without(session, engine):
    session.turn("> a quoted line\nyes, do it", "Done.")
    session.turn("> only a quote", "Hm.")
    r = reader(engine, you=True)
    turns = r.attach(session.path, follow=False)
    you = turns[0]["segments"][0]
    assert you["shown"] == "[quote]\n\nyes, do it" and you["text"] == "yes, do it"
    assert rows(turns[:1], [(0, s) for s in turns[0]["segments"]])[0]["text"] == "[quote]\n\nyes, do it"
    assert r.voice(turns[1]["segments"][0]) == {"status": "silent"}  # only a quote: nothing to say


def test_arrows_lines_up_down_sentences_left_right(session, engine):
    session.turn("one", "First line.")
    session.turn("two", "Alpha is first. Beta comes second! Gamma is third? Delta ends it.")
    session.turn("three", "Last line.")
    r = reader(engine)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns, start=1)
    assert d.settle() and d.cur == 1
    d.audio.toggle()  # paused: positions stay where they're put
    d.audio.duration = 8.0  # a recording of 8 s
    starts = d.sentence_starts()  # "For the ear:" (the fake rewrite's, a colon ends it) and the four sentences
    assert len(starts) == 5 and starts[0] == 0.0 and all(a < b for a, b in zip(starts, starts[1:]))
    d.key("right")
    assert d.audio.position() == starts[1]
    d.key("right")
    d.key("right")
    d.key("right")
    assert d.audio.position() == starts[4]
    d.audio.offset = starts[4] + 1.2
    d.key("left")  # well into it: back to its start
    assert d.audio.position() == starts[4]
    d.key("left")  # just begun: the one before
    assert d.audio.position() == starts[3]
    d.key("right")
    d.key("right")  # past the last sentence: on to the next line
    assert d.settle() and d.cur == 2
    d.key("up")
    assert d.settle() and d.cur == 1
    d.audio.toggle()
    d.audio.duration = 8.0
    d.audio.offset = 0.0
    d.key("left")  # the first sentence: the line before
    assert d.settle() and d.cur == 0
    d.key("down")
    d.key("down")
    assert d.cur == 2
    d.key("up")
    assert d.cur == 1
    tempo = d.tempo
    d.key("+")
    assert d.tempo == round(tempo + 0.1, 1)
    d.key("-")
    assert d.tempo == tempo
    d.audio.close()


def test_each_line_says_what_its_doing(session, engine, claude):
    session.turn("first", "One.")
    session.turn("second", "Two.")
    r = reader(engine, teacher=True)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns)
    assert [d.line_state(n) for n in range(4)] == ["none"] * 4
    turns[1]["preparing"] = True
    assert d.line_state(2) == d.line_state(3) == "preparing"
    turns[1]["preparing"] = False
    d.go(3)
    assert d.line_state(3) in ("voicing", "preparing")
    d.status_on = True
    d.key("space")  # it can't play yet: it says why
    assert "still being" in d.note
    assert d.settle()
    assert d.line_state(2) == "silent" and d.line_state(3) in ("ready", "playing")
    d.audio.toggle()
    assert d.line_state(3) == "paused"
    d.go(len(d.items))
    d.key("space")
    assert "nothing is playing" in d.note
    d.audio.close()


def test_y_plays_the_corrected_message_when_there_is_one(session, engine, claude):
    claude.verdict("I has a question", level=2, type="agreement", teacher="We say have.", corrected="I have a question")
    session.turn("I has a question", "Ask.")
    session.turn("all good here", "Fine.")
    r = reader(engine, teacher=True, you=True)
    turns = r.attach(session.path, follow=False)
    for t in turns:
        r.prepare(t)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns, start=0)
    assert d.your_line("you")["speaker"] == "corrected"
    d.go(4)  # the second turn: nothing to correct, so y plays what you wrote
    assert d.your_line("you")["speaker"] == "you"
    d.audio.close()


def test_a_corrected_message_that_strayed_is_shown_not_said(session, engine, claude):
    claude.verdict("fix it please", level=1, type="register", teacher="Natives say…",
                   corrected="Sure, I fixed the parser and pushed the branch to origin for review.")
    session.turn("fix it please", "Done.")
    r = reader(engine, teacher=True, you=True)
    (turn,) = r.attach(session.path, follow=False)
    r.prepare(turn)
    fixed = turn["segments"][2]
    assert fixed["audio"]["status"] == "silent"
    texts = [x["text"] for x in rows([turn], [(0, s) for s in turn["segments"]])]
    assert "– not used: it strayed from what you wrote" in texts


def test_every_row_has_an_icon_and_no_state_word(session, engine, claude):
    session.turn("run the tests", "All green.")
    r = reader(engine, teacher=True, you=True)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns)
    before = [line for line in d.frame(100, 10) if line.strip()][:4]
    assert [line[0] for line in before] == ["○"] * 4  # not yet
    d.go(1)  # the Teacher: nothing to say, skipped
    assert d.settle()
    marks = [line[0] for line in d.frame(100, 10)[:4]]
    assert marks[:3] == ["○", "–", "–"] and marks[3] in ("▶", "●")  # You not played; the Reader playing or done
    assert not any(w in line for line in d.frame(100, 10)[:4] for w in ("preparing", "voicing", "waiting", "paused"))
    d.audio.close()


def test_up_passes_lines_with_nothing_to_say(session, engine, claude):
    """The user's bug (2026-12-11): ↑ on a Reader whose Teacher and Corrected had nothing to say bounced back to it."""
    session.turn("first message", "One.")
    session.turn("all good here", "Two.")
    r = reader(engine, teacher=True, you=True)
    turns = r.attach(session.path, follow=False)
    for t in turns:
        r.prepare(t)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns, start=7)  # the second turn's Reader: above it Corrected and Teacher, both silent
    assert d.settle() and d.items[d.cur][1]["speaker"] == "reader"
    d.key("up")
    assert d.settle() and (d.cur, d.items[d.cur][1]["speaker"]) == (4, "you")  # over both, to your message
    d.key("up")
    assert d.settle() and d.items[d.cur][1]["speaker"] == "reader" and d.items[d.cur][0] == 0
    d.go(1, step=-1)  # going back onto a silent line at the very start: forward again, not stuck
    d.go(2, step=-1)
    assert d.settle() and d.cur == 0
    d.key("down")
    assert d.settle() and d.cur == 3  # down skips them forward as before
    d.audio.close()


def test_up_over_a_line_found_silent_only_when_prepared(session, engine, claude):
    """A turn not prepared yet: its Teacher turns out silent only when the player gets to it; still no bounce."""
    session.turn("first message", "One.")
    session.turn("all good here", "Two.")
    r = reader(engine, teacher=True)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns, start=3)  # the second turn's Reader (items: teacher, reader, teacher, reader)
    assert d.settle() and d.cur == 3
    d.key("up")  # its Teacher, silent once prepared: on, back, to the first Reader
    assert d.settle() and d.cur == 1
    d.audio.close()


def test_wrap_words():
    assert wrap_words([["one", "two", "three"], ["four"]], 9) == [[0, 1], [2], [3]]  # a paragraph starts a line
    assert wrap_words([["a", "verylongwordindeed", "b"]], 5) == [[0], [1], [2]]
    assert wrap_words([], 10) == [[]]


def test_x_expands_each_line_to_its_whole_text(session, engine):
    long_reply = "Reply number one. " + "Words go on and on. " * 12 + "\n\nA second paragraph here."
    session.turn("short", long_reply)
    session.turn("again", "Short reply.")
    r = reader(engine)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: ["B"], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns)
    collapsed = d.frame(80, 30)
    assert sum("Words go on" in line for line in collapsed) == 1
    d.status_on = True
    d.key("x")
    assert d.expanded and "expanded" in d.note
    expanded = d.frame(80, 30)
    text_lines = [line for line in expanded if "Words go on" in line or "paragraph" in line]
    assert len(text_lines) >= 4 and all(cells(line) <= 80 for line in expanded)
    assert not any(line.rstrip().endswith("…") for line in text_lines)  # broken at words, not cut
    joined = " ".join(line[3 + 7 + 11:].strip() for line in text_lines)
    assert "Words go on and on. " * 3 in joined + " " and "A second paragraph here." in joined
    assert any(line.startswith(" " * 21 + "A second paragraph") for line in expanded)  # its own line, indented
    assert "Short reply." in "\n".join(expanded)
    d.key("x")
    assert not d.expanded
    d.audio.close()


def test_expanded_keeps_the_word_being_said_in_view(session, engine):
    long_reply = " ".join(f"Sentence {i} goes here." for i in range(120))
    session.turn("short", long_reply)
    r = reader(engine)
    turns = r.attach(session.path, follow=False)
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.load_turns(turns, start=0)
    assert d.settle()
    d.expanded = True
    d.audio.load(d.items[0][1]["audio"]["key"], play=False)
    d.audio.duration = 100.0
    d.audio.offset = 90.0  # near the end of a line much taller than the screen
    frame = d.frame(80, 12)
    assert "Sentence 10 " not in "\n".join(frame)  # the start scrolled away
    assert any(f"Sentence {i} " in line for line in frame for i in range(100, 120))  # where the voice is
    d.audio.close()


def test_an_event_shows_as_a_system_row_and_isnt_said_or_judged(session, engine, claude):
    session.turn('<task-notification><status>completed</status><summary>Agent "docs" completed</summary>'
                 '</task-notification>', "The docs agent is done.")
    r = reader(engine, you=True, teacher=True)
    (turn,) = r.attach(session.path, follow=False)
    assert speakers_of(turn) == ["reader"]  # no You, no Teacher, no Corrected
    r.prepare(turn)
    assert claude.calls(teacher=True) == []
    shown = rows([turn], [(0, s) for s in turn["segments"]])
    assert [(x["label"], x["text"]) for x in shown] == [("system", "A background agent finished: docs."),
                                                         ("Reader", "For the ear: The docs agent is done.")]


def speakers_of(turn):
    return [s["speaker"] for s in turn["segments"]]


def test_shown_index_skips_what_isnt_said():
    from sayit_session.screen import shown_index
    assert shown_index("one two three", "one two three", 1) == 1
    assert shown_index("[2 · tense] We say went.", "We say went.", 0) == 3  # after the Teacher's tag
    assert shown_index("[quote] do it [quote] Yes, please.", "do it Yes, please.", 2) == 4  # past the placeholders
    assert shown_index("something else", "not the same", 0) == -1


def test_expanded_lights_the_word_in_teacher_and_you_rows(session, engine, claude):
    """The user's bug (2026-12-11): in the expanded view only Reader and Corrected lit the word being said."""
    claude.verdict("[quote]\n\nI has many question here", level=2, type="agreement", teacher="With I, we say have.",
                   corrected="[quote]\n\nI have many questions here")
    session.turn("> a quoted line\nI has many question here", "Ask.")
    r = reader(engine, you=True, teacher=True)
    turns = r.attach(session.path, follow=False)
    r.prepare(turns[0])
    lit = []
    d = TranscriptDeck(r, plain, lambda: [], live=True, keys=NoKeys(), status=False)
    d.style = lambda text, kind: f"<{text}>" if kind == "now" else text  # marks the lit word
    d.load_turns(turns, start=0)
    d.expanded = True
    for n in range(2):  # You, then the Teacher
        d.go(n)
        assert d.settle()
        d.audio.toggle()  # paused: the position stays
        d.audio.duration, d.audio.offset = 10.0, 9.9  # near the end: the last word
        lit.append([line for line in d.frame(100, 20) if "<" in line])
    assert "<here>" in lit[0][0]  # You: "[quote]" shown, not said
    assert "<have.>" in lit[1][0]  # the Teacher: its tag shown, not said
    d.audio.close()
