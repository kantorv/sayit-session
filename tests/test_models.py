"""The model calls: the rewrite for the ear, and the Teacher (with the fake claude)."""
import pytest

from sayit_session import ear, teacher


def test_speakable_and_your_words():
    assert ear.speakable("## Done\n\nSee [the PR](https://x.y/1) and `make test` **now**.") == \
        "Done\n\nSee the PR and make test now."
    assert ear.your_words("look at this\n```\nTraceback: boom\n```\nwhy?") == "look at this\n\n[code]\n\nwhy?"
    assert ear.spoken("look at this [code] why?") == "look at this\n\nwhy?"


def test_rewrite_asks_once_then_keeps_it(claude):
    a = ear.rewrite("The `bug` is fixed.", request="fix it", verbosity=2)
    assert a == "For the ear: The `bug` is fixed.".replace("`", "")
    assert ear.rewrite("The `bug` is fixed.", request="fix it", verbosity=2) == a
    calls = claude.calls(teacher=False)
    assert len(calls) == 1 and "Verbosity: 2" in calls[0]["input"] and "<request>\nfix it" in calls[0]["input"]
    ear.rewrite("The `bug` is fixed.", request="fix it", verbosity=3)
    assert len(claude.calls(teacher=False)) == 2  # another verbosity is another question


def test_rewrite_none_and_failures(claude):
    assert ear.rewrite("**Bold** move", model="none") == "Bold move"
    assert claude.calls() == []
    claude.fail()
    with pytest.raises(ear.ModelError, match="the model is down"):
        ear.rewrite("anything")


def test_teacher_corrects_and_you_says_it_corrected(claude):
    claude.verdict("Can you explain me why the test is failing?", level=2, type="word-order",
                   teacher="We say explain it to me.", corrected="Can you explain to me why the test is failing?")
    v = teacher.check("Can you explain me why the test is failing?", seen=["tense"], since_upgrade=1)
    assert v["level"] == 2 and v["type"] == "word-order" and v["teacher"] == "We say explain it to me."
    assert v["you"] == "Can you explain to me why the test is failing?" and not v["strayed"]
    asked = claude.calls(teacher=True)[0]["input"]
    assert "<seen>tense</seen>" in asked and "<since-upgrade>1</since-upgrade>" in asked
    teacher.check("Can you explain me why the test is failing?", seen=["tense"], since_upgrade=1)
    assert len(claude.calls(teacher=True)) == 1  # kept


def test_teacher_level_zero_says_nothing():
    v = teacher.check("run the tests again")
    assert v["level"] == 0 and v["teacher"] == "" and v["you"] == "run the tests again"


def test_a_corrected_message_that_strays_is_not_said(claude):
    claude.verdict("fix the test please", level=1, type="register", teacher="Natives would say…",
                   corrected="Sure! I have fixed the failing test in parse.py and pushed it to the branch.")
    v = teacher.check("fix the test please")
    assert v["strayed"] and v["you"] == "fix the test please" and v["teacher"]


def test_teacher_parse():
    v = teacher.parse('ok {"level": 7, "type": "Tense", "teacher": "**Went**.", "others": ["is → are"], '
                      '"corrected": "I went"} done')
    assert v == {"level": 3, "type": "tense", "teacher": "Went.", "others": ["is → are"], "corrected": "I went"}
    assert teacher.parse('{"level": 1, "others": "x"}')["others"] == []
    assert teacher.parse('{"level": 1, "type": "made-up", "teacher": "x", "corrected": "y"}')["type"] == ""
    with pytest.raises(ear.ModelError, match="no JSON"):
        teacher.parse("I can't help with that")
    with pytest.raises(ear.ModelError, match="level"):
        teacher.parse('{"level": "high"}')
