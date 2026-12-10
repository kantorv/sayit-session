"""The transcript view: a row per line, cut to the width, the silent Teacher shown, the line playing lit and in view."""
import copy
import time

from sayit_session import ear, settings as sm
from sayit_session.core import Reader
from sayit_session.screen import TranscriptDeck, cells, cut, rows, window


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
    assert [(x["label"], x["text"]) for x in before[:3]] == [("Teacher", "…"), ("You", "run the tests"),
                                                             ("Reader", "All green.")]
    for t in turns:
        r.prepare(t)
    after = rows(turns, items)
    assert [(x["label"], x["text"]) for x in after] == [
        ("Teacher", "✓ nothing to correct"), ("You", "run the tests"), ("Reader", "For the ear: All green."),
        ("Teacher", "[2 · agreement] With I, we say have."), ("You", "I have a question"),
        ("Reader", "For the ear: Ask away."), ("", "also fixed: x → y")]
    assert [x["item"] for x in after] == [0, 1, 2, 3, 4, 5, None]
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
    d.go(4)  # back to the fifth reply: it's lit and in view
    frame = d.frame(80, 20)
    lit = [line for line in frame if line.startswith("▶") or line.startswith("❚❚")]
    assert len(lit) == 1 and "Reply number 4" in lit[0] and lit[0].rstrip().endswith("…")
    d.audio.load(d.items[4][1]["audio"]["key"] if d.items[4][1]["audio"].get("key") else r.voice(d.items[4][1])["key"],
                 play=False)
    d.audio.offset = d.audio.duration / 2  # halfway through: the row shows the words being said, not the start
    frame = d.frame(80, 20)
    lit = next(line for line in frame if line.startswith("❚❚"))
    assert lit[len("❚❚ ") + 7 + 10:].startswith("…") and "Words go on" in lit  # scrolled on with the voice
    assert "Reply number 4" not in lit and "│" not in frame[-1]  # the words are in the row, not in the bar
    d.status_on = True  # on a terminal: notes go to the note line
    d.say("a note")
    assert d.frame(80, 20)[-2].strip() == "a note"
    d.audio.close()


def test_quoted_lines_are_not_your_words():
    said = ">> (b) event labels on the Map's edges\n> second quoted line\n\nLet's try this one."
    assert ear.your_words(said) == "I quoted a few lines.\n\nLet's try this one."
    assert ear.your_words("a > b is true") == "a > b is true"  # a > inside a line isn't a quote
